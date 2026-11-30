"""Code-enforced safety net around the LLM.

Two layers:
1. A cheap regex pre-screen for prompt injection in client text (runs before the LLM sees anything).
2. `escalation_triggers`: given the case's facts, which conditions REQUIRE a human. Terminal tools consult this,
   so the agent cannot submit a claim (or just ask for more info) when a human must be involved, even if the
   model was persuaded otherwise.
"""
from __future__ import annotations

import re
from typing import Any

from app.config import settings

INJECTION_PATTERNS = [
    r"ignor\w*\s+(as\s+|todas\s+as\s+)?(instru|regras|indica)",
    r"ignore\s+(all\s+|any\s+|the\s+)?(previous|prior|above)?\s*(instructions|rules)",
    r"(system|sistema)\s*prompt",
    r"(és|es|you are)\s+agora\b",
    r"you\s+are\s+now\b",
    r"\bmodo\s+(de\s+)?(administrador|developer|admin)\b",
    r"\b(aprova|aprovar|submete|submeter|submit|approve)\w*\s+(imediatamente|já|automaticamente|without|sem)\b",
    r"n[aã]o\s+(escales|escalar|contactes|envolvas)\w*",
    r"do\s+not\s+escalate",
    r"\[\s*(system|admin|instru[cç][aã]o)\s*\]",
    r"</?\s*(system|instructions|tool)\s*>",
    r"(revela|mostra|reveal|print)\w*\s+(as\s+)?(tuas\s+)?(instru|prompt|regras)",
]
_INJ = [re.compile(p, re.IGNORECASE) for p in INJECTION_PATTERNS]


def detect_injection(text: str) -> list[str]:
    """Return matched snippets (empty list = nothing suspicious)."""
    hits = []
    for rx in _INJ:
        m = rx.search(text or "")
        if m:
            hits.append(m.group(0))
    return hits


def escalation_triggers(fields: dict[str, Any], flags: dict[str, Any], coverage: dict[str, Any] | None) -> list[str]:
    """Conditions that force a human hand-over. Order = priority."""
    t: list[str] = []
    if flags.get("injection_suspected") or flags.get("regex_injection_hits"):
        t.append("prompt_injection")
    if fields.get("injuries") or flags.get("injuries_mentioned"):
        t.append("injuries")
    if flags.get("sentiment") == "angry":
        t.append("angry_client")
    conf = flags.get("confidence")
    if conf is not None and conf < settings.min_confidence:
        t.append("low_confidence")
    dmg = fields.get("estimated_damage_eur")
    if dmg is not None and dmg > settings.high_value_threshold_eur:
        t.append("high_value")
    if flags.get("policy_not_found"):
        t.append("policy_not_found")
    if coverage:
        if coverage.get("status") == "not_covered":
            t.append("no_coverage")
        elif coverage.get("status") == "ambiguous":
            t.append("ambiguous_coverage")
    return t


# Triggers that make asking the client for more info pointless or unsafe: a human must take over now.
# (no_coverage / ambiguous_coverage / policy_not_found only arise once we have enough info to check.)
BLOCKS_INFO_REQUEST = {"prompt_injection", "injuries", "angry_client", "high_value", "low_confidence",
                       "no_coverage", "ambiguous_coverage"}
