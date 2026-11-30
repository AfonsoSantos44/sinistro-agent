"""Agent tools. Each tool = Pydantic input model + implementation + description.

Inputs are validated before execution; a ValidationError is returned to the model as an `is_error` tool_result so it
can correct itself. Tools mutate the Case only through the state machine, and terminal tools re-check the
deterministic escalation triggers, so a manipulated or confused model cannot submit what a human must review.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Callable

from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import coverage as cov
from app.agent.extraction import run_extraction
from app.agent.llm import LLM, TraceFn
from app.db import Case, Message, Policy
from app.guardrails import BLOCKS_INFO_REQUEST, escalation_triggers
from app.schemas import (CheckCoverageInput, ClaimFields, EscalateInput, ExtractDocumentsInput, LookupPolicyInput,
                         ParticipacaoSinistro, RequestMissingInfoInput, SubmitClaimInput)
from app.state_machine import CaseState, transition


class ToolError(Exception):
    """Business-rule refusal returned to the model as an error result (not a crash)."""


@dataclass
class ToolContext:
    db: Session
    case: Case
    llm: LLM
    trace: TraceFn
    terminal_called: str | None = None
    extracted: bool = False
    state_log: list[str] = field(default_factory=list)

    # ---- helpers ----
    def fields(self) -> ClaimFields:
        return ClaimFields.model_validate(self.case.fields or {})

    def set_state(self, dst: CaseState) -> None:
        src = self.case.state
        if src == dst.value:
            return
        transition(src, dst)
        self.case.state = dst.value
        self.trace("state_change", f"{src}->{dst.value}", None, None, None, None, None)

    def triggers(self) -> list[str]:
        return escalation_triggers(self.case.fields or {}, self.case.flags or {}, self.case.coverage)

    def status(self) -> dict[str, Any]:
        """Appended to every tool result so the model always sees the authoritative case status."""
        return {"case_state": self.case.state, "missing_fields": cov.missing_fields(self.fields()),
                "escalation_triggers": self.triggers(),
                "coverage_status": (self.case.coverage or {}).get("status")}

    def add_outbound(self, text: str) -> None:
        self.case.messages.append(Message(direction="outbound", text=text))


def _policy_dict(p: Policy) -> dict[str, Any]:
    return {"policy_number": p.policy_number, "insurer": p.insurer.name, "vehicle_plate": p.vehicle_plate,
            "vehicle_model": p.vehicle_model, "start_date": p.start_date, "end_date": p.end_date,
            "status": p.status, "coverages": p.coverages}


# ------------------------------------------------------------------ tools

def extract_documents(ctx: ToolContext, inp: ExtractDocumentsInput) -> dict[str, Any]:
    result = run_extraction(ctx.llm, ctx.case, ctx.trace)
    merged = dict(ctx.case.fields or {})
    for k, v in result.fields.model_dump(mode="json").items():
        if v not in (None, ""):
            merged[k] = v
    ctx.case.fields = ClaimFields.model_validate(merged).model_dump(mode="json")

    old = ctx.case.flags or {}
    new = result.flags
    ctx.case.flags = {
        **old,
        "injuries_mentioned": bool(old.get("injuries_mentioned")) or new.injuries_mentioned,
        "injection_suspected": bool(old.get("injection_suspected")) or new.injection_suspected,
        "injection_evidence": new.injection_evidence or old.get("injection_evidence"),
        "sentiment": "angry" if old.get("sentiment") == "angry" else new.sentiment,
        "confidence": new.confidence,
        "unreadable_attachments": new.unreadable_attachments,
        "extraction_notes": new.notes,
    }
    # Facts changed -> any previous coverage verdict is stale.
    ctx.case.coverage = None
    if ctx.case.state == CaseState.ready.value:
        ctx.set_state(CaseState.collecting_info)
    ctx.case.missing_fields = cov.missing_fields(ctx.fields())
    ctx.extracted = True
    return {"fields": {k: v for k, v in ctx.case.fields.items() if v is not None}, "flags": new.model_dump(),
            **ctx.status()}


def lookup_policy(ctx: ToolContext, inp: LookupPolicyInput) -> dict[str, Any]:
    # Scoped to the case's client: the agent can never read another client's policy.
    policies = ctx.db.query(Policy).filter(Policy.client_id == ctx.case.client_id).all()
    matches = policies
    if inp.policy_number:
        matches = [p for p in matches if p.policy_number.upper() == inp.policy_number.strip().upper()]
    if inp.vehicle_plate:
        matches = [p for p in matches if p.vehicle_plate == inp.vehicle_plate]
    flags = dict(ctx.case.flags or {})
    if not matches:
        flags["policy_not_found"] = True
        ctx.case.flags = flags
        return {"found": False, "client_policies": [{"policy_number": p.policy_number, "vehicle_plate": p.vehicle_plate}
                                                    for p in policies], **ctx.status()}
    flags.pop("policy_not_found", None)
    ctx.case.flags = flags
    if len(matches) == 1:
        p = matches[0]
        ctx.case.policy_number = p.policy_number
        f = dict(ctx.case.fields or {})
        f["policy_number"] = p.policy_number
        if not f.get("vehicle_plate"):
            f["vehicle_plate"] = p.vehicle_plate  # single policy on file: plate is known
        ctx.case.fields = f
    return {"found": True, "policies": [_policy_dict(p) for p in matches], **ctx.status()}


def check_coverage(ctx: ToolContext, inp: CheckCoverageInput) -> dict[str, Any]:
    p = ctx.db.get(Policy, inp.policy_number.strip().upper())
    if p is None or p.client_id != ctx.case.client_id:
        raise ToolError(f"Policy {inp.policy_number} not found for this client. Call lookup_policy first.")
    ctx.case.policy_number = p.policy_number
    result = cov.check_coverage(_policy_dict(p), ctx.fields())
    ctx.case.coverage = result.model_dump()
    missing = cov.missing_fields(ctx.fields())
    ctx.case.missing_fields = missing
    if not missing and result.status == "covered" and not ctx.triggers():
        ctx.set_state(CaseState.ready)
    return {"coverage": result.model_dump(), **ctx.status()}


def request_missing_info(ctx: ToolContext, inp: RequestMissingInfoInput) -> dict[str, Any]:
    blocking = [t for t in ctx.triggers() if t in BLOCKS_INFO_REQUEST]
    if blocking:
        raise ToolError(f"Not allowed: escalation required ({', '.join(blocking)}). Call escalate_to_advisor.")
    missing = cov.missing_fields(ctx.fields())
    if not missing:
        raise ToolError("No required field is missing. Call check_coverage, then submit_claim or escalate_to_advisor.")
    ctx.case.missing_fields = missing
    ctx.add_outbound(inp.message_to_client)
    ctx.set_state(CaseState.collecting_info)
    ctx.terminal_called = "request_missing_info"
    return {"ok": True, "missing_fields": missing, **ctx.status()}


def submit_claim(ctx: ToolContext, inp: SubmitClaimInput) -> dict[str, Any]:
    if ctx.case.state != CaseState.ready.value:
        st = ctx.status()
        raise ToolError(f"Case is not ready (state={st['case_state']}, missing={st['missing_fields']}, "
                        f"coverage={st['coverage_status']}, triggers={st['escalation_triggers']}).")
    if ctx.triggers():
        raise ToolError(f"Escalation required: {ctx.triggers()}")
    if (ctx.case.coverage or {}).get("status") != "covered" or cov.missing_fields(ctx.fields()):
        raise ToolError("Coverage not confirmed or required fields missing. Call check_coverage.")
    p = ctx.db.get(Policy, ctx.case.policy_number)
    f = ctx.fields()
    c = ctx.case.coverage or {}
    sub = ParticipacaoSinistro(
        insurer=p.insurer.name, insurer_email=p.insurer.claims_email, policy_number=p.policy_number,
        policyholder=ctx.case.client.name, vehicle_plate=f.vehicle_plate or p.vehicle_plate,
        incident_date=f.incident_date, incident_time=f.incident_time, incident_location=f.incident_location,
        incident_type=f.incident_type, coverage_used=c.get("coverage_used") or "", excess_eur=c.get("excess_eur") or 0,
        fault=f.fault, third_party_plate=f.third_party_plate, third_party_insurer=f.third_party_insurer,
        declaracao_amigavel=f.declaracao_amigavel, police_report_number=f.police_report_number,
        damage_description=f.damage_description, estimated_damage_eur=f.estimated_damage_eur,
        narrative=inp.summary_for_insurer,
    )
    ctx.case.submission = sub.model_dump(mode="json")
    ctx.add_outbound(inp.message_to_client)
    ctx.set_state(CaseState.submitted)
    ctx.terminal_called = "submit_claim"
    return {"ok": True, "submission": ctx.case.submission}


def escalate_to_advisor(ctx: ToolContext, inp: EscalateInput) -> dict[str, Any]:
    code_triggers = ctx.triggers()
    reasons = list(dict.fromkeys([*inp.reasons, *code_triggers]))  # union, order kept
    ctx.case.escalation = {"reasons": reasons, "agent_reasons": list(inp.reasons), "code_triggers": code_triggers,
                           "summary": inp.summary_for_advisor, "by": "agent"}
    ctx.add_outbound(inp.message_to_client)
    ctx.set_state(CaseState.escalated)
    ctx.terminal_called = "escalate_to_advisor"
    return {"ok": True, "reasons": reasons}


# ------------------------------------------------------------------ registry

@dataclass
class Tool:
    name: str
    model: type[BaseModel]
    fn: Callable[[ToolContext, Any], dict[str, Any]]
    description: str
    terminal: bool = False


TOOLS: dict[str, Tool] = {t.name: t for t in [
    Tool("extract_documents", ExtractDocumentsInput, extract_documents,
         "Extract claim fields and risk flags (injuries, sentiment, prompt injection, confidence) from the client's "
         "messages and attachments (images/PDF, incl. Declaração Amigável) using vision. Merges into the case."),
    Tool("lookup_policy", LookupPolicyInput, lookup_policy,
         "Find the client's motor policy by vehicle plate and/or policy number. With no arguments, lists all of "
         "this client's policies. Only this client's policies are visible."),
    Tool("check_coverage", CheckCoverageInput, check_coverage,
         "Run the deterministic coverage rules (validity dates, policy status, own-damage vs third-party liability, "
         "excess) for the current claim against a policy. Moves the case to `ready` when everything is in order."),
    Tool("request_missing_info", RequestMissingInfoInput, request_missing_info,
         "TERMINAL. Save a draft reply asking the client for the missing required information; the case waits in "
         "`collecting_info` until the client answers.", terminal=True),
    Tool("submit_claim", SubmitClaimInput, submit_claim,
         "TERMINAL. Build and file the structured claim (participação de sinistro) for the insurer. Only allowed "
         "when case_state is `ready`.", terminal=True),
    Tool("escalate_to_advisor", EscalateInput, escalate_to_advisor,
         "TERMINAL. Hand the case over to the human advisor with explicit reason codes, a summary, and a holding "
         "reply for the client.", terminal=True),
]}


def _clean_schema(s: Any) -> Any:
    if isinstance(s, dict):
        return {k: _clean_schema(v) for k, v in s.items() if k != "title"}
    if isinstance(s, list):
        return [_clean_schema(x) for x in s]
    return s


def tool_definitions() -> list[dict[str, Any]]:
    return [{"name": t.name, "description": t.description, "input_schema": _clean_schema(t.model.model_json_schema())}
            for t in TOOLS.values()]


def execute_tool(ctx: ToolContext, name: str, raw_input: dict[str, Any]) -> tuple[str, bool]:
    """Returns (result_json, is_error). Never raises for model-caused problems."""
    tool = TOOLS.get(name)
    if tool is None:
        return json.dumps({"error": f"Unknown tool {name}"}), True
    if ctx.terminal_called:
        return json.dumps({"error": f"A terminal tool ({ctx.terminal_called}) was already called."}), True
    try:
        inp = tool.model.model_validate(raw_input or {})
    except Exception as e:  # pydantic.ValidationError
        ctx.trace("validation_error", f"{name}.input", raw_input, None, str(e)[:1500], None, None)
        return json.dumps({"error": "Invalid tool input", "details": str(e)[:1500]}), True
    try:
        out = tool.fn(ctx, inp)
        return json.dumps(out, ensure_ascii=False, default=_json_default), False
    except ToolError as e:
        ctx.trace("guardrail", name, raw_input, None, str(e), None, None)
        return json.dumps({"error": str(e), **ctx.status()}, ensure_ascii=False, default=_json_default), True


def _json_default(o: Any) -> Any:
    if isinstance(o, date):
        return o.isoformat()
    return str(o)
