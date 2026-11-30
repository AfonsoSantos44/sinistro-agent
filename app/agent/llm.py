"""LLM access layer.

- `AnthropicLLM`: real Claude calls with our own exponential backoff (SDK retries disabled so every attempt is
  visible in the trace), optional server-side refusal fallback, prompt caching of the stable prefix.
- `ScriptedLLM`: deterministic stand-in used by unit tests to exercise the orchestrator without network.

Both return an `LLMResponse` with content blocks as plain dicts, so the orchestrator never depends on SDK types.
"""
from __future__ import annotations

import random
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

import anthropic

from app.config import FALLBACK_CAPABLE_MODELS, api_key, settings

# Callback signature used for tracing: (kind, name, input, output, error, latency_ms, usage)
TraceFn = Callable[..., None]
RETRYABLE_STATUS = {408, 409, 429}


@dataclass
class LLMResponse:
    content: list[dict[str, Any]]
    stop_reason: str
    usage: dict[str, int] = field(default_factory=dict)
    model: str = ""

    def text(self) -> str:
        return "".join(b.get("text", "") for b in self.content if b.get("type") == "text")

    def tool_uses(self) -> list[dict[str, Any]]:
        return [b for b in self.content if b.get("type") == "tool_use"]


class LLMError(Exception):
    """Raised when the LLM call failed for good (non-retryable error or retries exhausted)."""


class LLM(Protocol):
    def create(self, *, system: str, messages: list[dict], tools: list[dict] | None = None,
               max_tokens: int | None = None, trace: TraceFn | None = None, label: str = "llm") -> LLMResponse: ...


def redact_for_log(obj: Any) -> Any:
    """Drop base64 payloads and thinking signatures from what we store in traces."""
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "data" and isinstance(v, str) and len(v) > 200:
                out[k] = f"<base64 {len(v)} chars>"
            elif k == "signature":
                continue
            else:
                out[k] = redact_for_log(v)
        return out
    if isinstance(obj, list):
        return [redact_for_log(x) for x in obj]
    return obj


def _is_retryable(e: Exception) -> bool:
    if isinstance(e, anthropic.APIConnectionError):  # includes timeouts
        return True
    if isinstance(e, anthropic.APIStatusError):
        return e.status_code in RETRYABLE_STATUS or e.status_code >= 500
    return False


def call_with_backoff(fn: Callable[[], Any], *, max_attempts: int, base_s: float, trace: TraceFn | None,
                      label: str, sleep: Callable[[float], None] = time.sleep) -> Any:
    """Exponential backoff with jitter. Retries transient errors only; 4xx (except 408/409/429) fail fast."""
    last: Exception | None = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except Exception as e:  # noqa: BLE001 - classified below
            last = e
            if not _is_retryable(e) or attempt == max_attempts:
                break
            delay = min(base_s * 2 ** (attempt - 1) + random.uniform(0, base_s / 2), 30.0)
            if trace:
                trace("retry", label, {"attempt": attempt, "delay_s": round(delay, 2)}, None,
                      f"{type(e).__name__}: {e}", None, None)
            sleep(delay)
    raise LLMError(f"{type(last).__name__}: {last}") from last


class AnthropicLLM:
    def __init__(self, model: str | None = None, client: anthropic.Anthropic | None = None):
        self.model = model or settings.model
        # max_retries=0: retries are ours (logged per attempt), not hidden inside the SDK.
        self.client = client or anthropic.Anthropic(api_key=api_key(), max_retries=0, timeout=180.0)
        self.use_fallback = settings.refusal_fallback and self.model in FALLBACK_CAPABLE_MODELS

    def create(self, *, system: str, messages: list[dict], tools: list[dict] | None = None,
               max_tokens: int | None = None, trace: TraceFn | None = None, label: str = "llm") -> LLMResponse:
        kwargs: dict[str, Any] = dict(
            model=self.model,
            max_tokens=max_tokens or settings.max_tokens,
            system=[{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            messages=messages,
        )
        if tools:
            kwargs["tools"] = tools
        if settings.effort:
            kwargs["output_config"] = {"effort": settings.effort}

        def _call():
            if self.use_fallback:
                return self.client.beta.messages.create(
                    **kwargs, betas=["server-side-fallback-2026-07-01"], fallbacks="default")
            return self.client.messages.create(**kwargs)

        t0 = time.perf_counter()
        try:
            resp = call_with_backoff(_call, max_attempts=settings.llm_max_attempts, base_s=settings.llm_backoff_base_s,
                                     trace=trace, label=label)
        except LLMError as e:
            if trace:
                trace("llm_call", label, _log_input(messages), None, str(e), (time.perf_counter() - t0) * 1000, None)
            raise
        latency = (time.perf_counter() - t0) * 1000
        content = [b.to_dict() for b in resp.content]
        # input_tokens excludes cached tokens; keep cache reads/writes too so cost estimates are honest.
        usage = {"input_tokens": resp.usage.input_tokens, "output_tokens": resp.usage.output_tokens,
                 "cache_read_input_tokens": getattr(resp.usage, "cache_read_input_tokens", None) or 0,
                 "cache_creation_input_tokens": getattr(resp.usage, "cache_creation_input_tokens", None) or 0}
        out = LLMResponse(content=content, stop_reason=resp.stop_reason or "", usage=usage, model=resp.model)
        if trace:
            trace("llm_call", label, _log_input(messages),
                  {"stop_reason": out.stop_reason, "model": out.model, "usage": usage,
                   "content": redact_for_log(content)},
                  None, latency, usage)
        return out


def _log_input(messages: list[dict]) -> dict:
    """Log only the newest message (history is already in earlier trace events)."""
    return {"n_messages": len(messages), "last": redact_for_log(messages[-1]) if messages else None}


class ScriptedLLM:
    """Test double. `responder(system, messages, tools)` returns a list of content blocks or raises."""

    def __init__(self, responder: Callable[[str, list[dict], list[dict] | None], list[dict] | Exception]):
        self.responder = responder
        self.calls: list[dict] = []

    def create(self, *, system: str, messages: list[dict], tools: list[dict] | None = None,
               max_tokens: int | None = None, trace: TraceFn | None = None, label: str = "llm") -> LLMResponse:
        self.calls.append({"label": label, "messages": messages, "tools": tools})

        def _call():
            r = self.responder(system, messages, tools)
            if isinstance(r, Exception):
                raise r
            return r

        try:
            blocks = call_with_backoff(_call, max_attempts=settings.llm_max_attempts, base_s=0.0, trace=trace,
                                       label=label, sleep=lambda s: None)
        except LLMError as e:
            if trace:
                trace("llm_call", label, _log_input(messages), None, str(e), 0.0, None)
            raise
        stop = "tool_use" if any(b.get("type") == "tool_use" for b in blocks) else "end_turn"
        resp = LLMResponse(content=blocks, stop_reason=stop, usage={"input_tokens": 0, "output_tokens": 0},
                           model="scripted")
        if trace:
            trace("llm_call", label, _log_input(messages), {"stop_reason": stop, "content": blocks}, None, 0.0,
                  resp.usage)
        return resp
