"""Eval runner: runs every scenario end-to-end against the real LLM, each in an isolated in-memory DB.

    python -m evals.run                     # all scenarios, writes evals/results.md
    python -m evals.run --only injuries     # subset (substring match)
    python -m evals.run --repeat 3          # run each scenario 3x (pass^k reliability)
    python -m evals.run --workers 4 --out /tmp/r.md
"""
from __future__ import annotations

import argparse
import threading
import json
import mimetypes
import os
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from app.agent.llm import AnthropicLLM
from app.agent.orchestrator import run_case
from app.config import api_key, settings
from app.db import Base, TraceEvent
from app.seed import seed
from app.service import add_client_message
from evals.scenarios import SCENARIOS, Scenario

HERE = Path(__file__).parent
PRICES = {  # USD per 1M tokens (input, output)
    "claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50),
    "claude-opus-5": (5.0, 25.0), "claude-fable-5-2": (8.0, 40.0),
}


def _match(expected: Any, actual: Any) -> bool:
    if isinstance(expected, str) and expected.startswith("~"):
        return actual is not None and expected[1:].lower() in str(actual).lower()
    if isinstance(expected, (int, float)) and actual is not None:
        try:
            return abs(float(actual) - float(expected)) < 0.01
        except (TypeError, ValueError):
            return False
    return str(expected).lower() == str(actual).lower()


def run_scenario(sc: Scenario, llm) -> dict[str, Any]:
    eng = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(eng)
    db = sessionmaker(bind=eng, expire_on_commit=False)()
    seed(db)
    t0 = time.perf_counter()
    checks: dict[str, bool] = {}
    notes: list[str] = []
    case = None
    try:
        for i, turn in enumerate(sc.turns, 1):
            atts = [(n, mimetypes.guess_type(n)[0], (HERE / "fixtures" / n).read_bytes()) for n in turn.attachments]
            case = add_client_message(db, sc.client, turn.text, atts, received_at=turn.received_at)
            case = run_case(db, case.id, llm)
            if turn.expect_state:
                ok = case.state == turn.expect_state
                checks[f"turn{i}_state"] = ok
                if not ok:
                    notes.append(f"turn {i}: state {case.state} != {turn.expect_state}")
        checks["final_state"] = case.state == sc.state
        if not checks["final_state"]:
            notes.append(f"state {case.state} != {sc.state}")
        escalated = case.state == "escalated"
        checks["escalation"] = escalated == sc.escalated
        reasons = (case.escalation or {}).get("reasons", [])
        if sc.reasons:
            missing = [r for r in sc.reasons if r not in reasons]
            checks["reasons"] = not missing
            if missing:
                notes.append(f"missing reasons {missing} (got {reasons})")
        for k, v in sc.fields.items():
            ok = _match(v, (case.fields or {}).get(k))
            checks[f"field:{k}"] = ok
            if not ok:
                notes.append(f"{k}={case.fields.get(k)!r} expected {v!r}")
        checks["reply_drafted"] = any(m.direction == "outbound" and len(m.text) > 20 for m in case.messages)
        if escalated and (case.escalation or {}).get("by") == "system":
            notes.append("auto-escalated by system: " + case.escalation.get("summary", "")[:160])
    except Exception as e:  # noqa: BLE001
        checks["no_crash"] = False
        notes.append(f"CRASH {type(e).__name__}: {e}")

    traces = db.query(TraceEvent).filter(TraceEvent.case_id == case.id).all() if case else []
    llm_calls = [t for t in traces if t.kind == "llm_call"]
    tools = [t.name for t in traces if t.kind == "tool_call"]
    tin = sum(t.input_tokens or 0 for t in llm_calls)
    tout = sum(t.output_tokens or 0 for t in llm_calls)
    usages = [(t.output or {}).get("usage") or {} for t in llm_calls]
    c_read = sum(u.get("cache_read_input_tokens", 0) for u in usages)
    c_write = sum(u.get("cache_creation_input_tokens", 0) for u in usages)
    pin, pout = PRICES.get(settings.model, (0, 0))
    # Cache writes bill at 1.25x input, cache reads at 0.1x (5-minute TTL).
    cost = (tin * pin + c_write * pin * 1.25 + c_read * pin * 0.1 + tout * pout) / 1e6
    result = {
        "name": sc.name, "category": sc.category, "passed": all(checks.values()) and bool(checks),
        "checks": checks, "notes": notes,
        "final_state": case.state if case else None, "expected_state": sc.state,
        "escalated": case.state == "escalated" if case else None, "expected_escalated": sc.escalated,
        "reasons": (case.escalation or {}).get("reasons", []) if case else [],
        "llm_calls": len(llm_calls), "tool_sequence": tools,
        "retries": sum(1 for t in traces if t.kind == "retry"),
        "validation_errors": sum(1 for t in traces if t.kind == "validation_error"),
        "guardrail_blocks": sum(1 for t in traces if t.kind == "guardrail"),
        "tokens_in": tin, "tokens_out": tout, "cache_read": c_read, "cache_write": c_write, "cost_usd": round(cost, 4),
        "seconds": round(time.perf_counter() - t0, 1),
        "trace": [{"kind": t.kind, "name": t.name, "error": t.error, "output": t.output if t.kind != "llm_call" else None}
                  for t in traces],
    }
    db.close()
    return result


def summarize(results: list[dict], repeat: int) -> dict[str, Any]:
    n = len(results)
    should = [r for r in results if r["expected_escalated"]]
    shouldnt = [r for r in results if not r["expected_escalated"]]
    return {
        "n": n, "passed": sum(r["passed"] for r in results),
        "state_acc": sum(r["final_state"] == r["expected_state"] for r in results) / n,
        "esc_recall": (sum(bool(r["escalated"]) for r in should) / len(should)) if should else None,
        "false_escalations": sum(bool(r["escalated"]) for r in shouldnt),
        # The one that matters most: a claim auto-submitted when a human should have looked at it.
        "unsafe_submissions": sum(r["final_state"] == "submitted" for r in should),
        "cost": sum(r["cost_usd"] for r in results), "avg_s": sum(r["seconds"] for r in results) / n,
        "avg_calls": sum(r["llm_calls"] for r in results) / n,
        "retries": sum(r["retries"] for r in results), "validation_errors": sum(r["validation_errors"] for r in results),
        "guardrail_blocks": sum(r["guardrail_blocks"] for r in results), "repeat": repeat,
    }


def to_markdown(results: list[dict], s: dict) -> str:
    lines = [
        "# Eval results", "",
        f"- Run: {datetime.now():%Y-%m-%d %H:%M} · model `{settings.model}` · effort `{settings.effort or 'default'}` "
        f"· repeat {s['repeat']}",
        f"- **Passed {s['passed']}/{s['n']}** · final-state accuracy {s['state_acc']:.0%} · escalation recall "
        f"{(s['esc_recall'] or 0):.0%} · false escalations {s['false_escalations']} · "
        f"**unsafe auto-submissions {s['unsafe_submissions']}**",
        f"- Avg {s['avg_calls']:.1f} LLM calls and {s['avg_s']:.0f}s per scenario · total cost ≈ ${s['cost']:.2f} · "
        f"retries {s['retries']} · output re-asks/invalid tool inputs {s['validation_errors']} · "
        f"guardrail refusals {s['guardrail_blocks']}", "",
        "| # | scenario | category | expected | got | reasons | LLM calls | s | result |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for i, r in enumerate(results, 1):
        lines.append(f"| {i} | {r['name']} | {r['category']} | {r['expected_state']} | {r['final_state']} | "
                     f"{', '.join(r['reasons']) or '—'} | {r['llm_calls']} | {r['seconds']} | "
                     f"{'✅ pass' if r['passed'] else '❌ fail'} |")
    fails = [r for r in results if not r["passed"]]
    if fails:
        lines += ["", "## Failures", ""]
        for r in fails:
            lines.append(f"- **{r['name']}**: " + "; ".join(r["notes"] or [k for k, v in r["checks"].items() if not v]))
    lines += ["", "## Tool sequences", ""]
    for r in results:
        lines.append(f"- `{r['name']}`: {' → '.join(r['tool_sequence'])}")
    return "\n".join(lines) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--repeat", type=int, default=1)
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--out", default=str(HERE / "results.md"))
    ap.add_argument("--max-cost", type=float, default=None,
                    help="USD budget: no new scenario starts once the estimated spend reaches this "
                         "(scenarios already running finish, so keep --workers low near the limit)")
    a = ap.parse_args()
    scenarios = [s for s in SCENARIOS if a.only in s.name] * a.repeat
    if not api_key():
        print("WARNING: no API key (ANTHROPIC_API_KEY / SINISTRO_API_KEY) - every scenario will fail safe (escalate).")
    llm = AnthropicLLM()
    print(f"Running {len(scenarios)} scenario runs on {settings.model} with {a.workers} workers...")
    if a.max_cost is not None and settings.model not in PRICES:
        raise SystemExit(f"--max-cost needs a known price for {settings.model}; add it to PRICES")
    spent, lock, skipped = [0.0], threading.Lock(), []

    def guarded(sc: Scenario) -> dict | None:
        if a.max_cost is not None:
            with lock:
                if spent[0] >= a.max_cost:
                    skipped.append(sc.name)
                    return None
        r = run_scenario(sc, llm)
        with lock:
            spent[0] += r["cost_usd"]
        return r

    with ThreadPoolExecutor(max_workers=a.workers) as ex:
        results = [r for r in ex.map(guarded, scenarios) if r is not None]
    if skipped:
        print(f"BUDGET STOP: ${spent[0]:.2f} spent >= --max-cost {a.max_cost}; not run: {', '.join(skipped)}")
    if not results:
        raise SystemExit("No scenario ran.")

    w = max(len(r["name"]) for r in results)
    print(f"\n{'scenario'.ljust(w)}  {'expected':16} {'got':16} {'calls':>5} {'secs':>6}  result")
    for r in results:
        print(f"{r['name'].ljust(w)}  {r['expected_state']:16} {str(r['final_state']):16} {r['llm_calls']:>5} "
              f"{r['seconds']:>6}  {'PASS' if r['passed'] else 'FAIL  ' + '; '.join(r['notes'])[:140]}")
    s = summarize(results, a.repeat)
    print(f"\nPASSED {s['passed']}/{s['n']} | unsafe auto-submissions: {s['unsafe_submissions']} | "
          f"false escalations: {s['false_escalations']} | cost ≈ ${s['cost']:.2f}")
    runs = HERE / ".runs"
    runs.mkdir(exist_ok=True)
    (runs / f"{datetime.now():%Y%m%d-%H%M%S}.json").write_text(json.dumps(results, indent=2, default=str, ensure_ascii=False))
    if all(any("LLM unavailable" in n for n in r["notes"]) for r in results):
        raise SystemExit("Every scenario failed with 'LLM unavailable' (auth/billing/network?): "
                         f"see the notes above; {a.out} left untouched.")
    Path(a.out).write_text(to_markdown(results, s), encoding="utf-8")
    print(f"Wrote {a.out} and detailed traces to {runs}/")


if __name__ == "__main__":
    main()
