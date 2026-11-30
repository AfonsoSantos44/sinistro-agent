"""Runtime configuration, read once from environment (and .env if present)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover - dotenv is optional at runtime
    pass


def _bool(name: str, default: bool) -> bool:
    return os.getenv(name, str(default)).strip().lower() in {"1", "true", "yes", "on"}


def api_key() -> str | None:
    """ANTHROPIC_API_KEY, or SINISTRO_API_KEY as an alias (useful where the standard name is reserved)."""
    return os.getenv("ANTHROPIC_API_KEY") or os.getenv("SINISTRO_API_KEY") or None


@dataclass(frozen=True)
class Settings:
    database_url: str = field(default_factory=lambda: os.getenv("DATABASE_URL", "sqlite:///./data/sinistro.db"))
    model: str = field(default_factory=lambda: os.getenv("ANTHROPIC_MODEL", "claude-opus-5-5"))
    # Effort controls thinking depth / token spend. Empty string = don't send it.
    effort: str = field(default_factory=lambda: os.getenv("LLM_EFFORT", "medium"))
    # Server-side refusal fallback (beta). Only supported on recent models.
    refusal_fallback: bool = field(default_factory=lambda: _bool("LLM_REFUSAL_FALLBACK", True))
    max_tokens: int = field(default_factory=lambda: int(os.getenv("LLM_MAX_TOKENS", "8000")))
    # Orchestration guards
    max_steps: int = field(default_factory=lambda: int(os.getenv("AGENT_MAX_STEPS", "10")))
    llm_max_attempts: int = field(default_factory=lambda: int(os.getenv("LLM_MAX_ATTEMPTS", "4")))
    llm_backoff_base_s: float = field(default_factory=lambda: float(os.getenv("LLM_BACKOFF_BASE_S", "1.0")))
    extraction_max_reasks: int = field(default_factory=lambda: int(os.getenv("EXTRACTION_MAX_REASKS", "2")))
    # Business rules
    high_value_threshold_eur: float = field(default_factory=lambda: float(os.getenv("HIGH_VALUE_THRESHOLD_EUR", "5000")))
    min_confidence: float = field(default_factory=lambda: float(os.getenv("MIN_EXTRACTION_CONFIDENCE", "0.6")))
    max_attachment_bytes: int = 5 * 1024 * 1024


settings = Settings()

# Models known to accept the server-side refusal fallback beta.
FALLBACK_CAPABLE_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-fable-5-2"}
