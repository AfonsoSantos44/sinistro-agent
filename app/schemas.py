"""Pydantic schemas: the contracts between the LLM, the tools and the database."""
from __future__ import annotations

import re
from datetime import date
from enum import Enum
from typing import Literal

from pydantic import BaseModel, Field, field_validator

PLATE_RE = re.compile(r"^[A-Z0-9]{2}-[A-Z0-9]{2}-[A-Z0-9]{2}$")


class IncidentType(str, Enum):
    colisao_veiculo = "colisao_veiculo"  # collision with another vehicle (third party involved)
    choque_objeto = "choque_objeto"  # hit a wall, pole, parked object...
    despiste = "despiste"  # ran off the road, single vehicle
    quebra_vidros = "quebra_vidros"  # glass breakage
    furto_roubo = "furto_roubo"  # theft / robbery
    fenomeno_natural = "fenomeno_natural"  # storm, flood, hail, fallen tree
    vandalismo = "vandalismo"
    outro = "outro"


class Fault(str, Enum):
    cliente = "cliente"
    terceiro = "terceiro"
    partilhada = "partilhada"
    desconhecida = "desconhecida"


def normalize_plate(v: str | None) -> str | None:
    if v is None:
        return None
    s = re.sub(r"[^A-Za-z0-9]", "", v).upper()
    if len(s) == 6:
        return f"{s[0:2]}-{s[2:4]}-{s[4:6]}"
    return v.strip().upper()


class ClaimFields(BaseModel):
    """Everything we try to extract from the client's messages and documents. All optional: absence = missing."""

    policy_number: str | None = None
    vehicle_plate: str | None = None
    incident_date: date | None = None
    incident_time: str | None = None
    incident_location: str | None = None
    incident_type: IncidentType | None = None
    description: str | None = None
    damage_description: str | None = None
    estimated_damage_eur: float | None = Field(default=None, ge=0)
    fault: Fault | None = None
    third_party_plate: str | None = None
    third_party_insurer: str | None = None
    third_party_name: str | None = None
    declaracao_amigavel: bool | None = None  # was a Declaração Amigável filled & signed?
    police_report_number: str | None = None
    injuries: bool | None = None
    injuries_description: str | None = None
    witnesses: str | None = None

    @field_validator("vehicle_plate", "third_party_plate")
    @classmethod
    def _plate(cls, v: str | None) -> str | None:
        return normalize_plate(v)


class ExtractionFlags(BaseModel):
    injuries_mentioned: bool = False
    sentiment: Literal["calm", "neutral", "upset", "angry"] = "neutral"
    injection_suspected: bool = False
    injection_evidence: str | None = None
    confidence: float = Field(ge=0, le=1)
    unreadable_attachments: list[str] = Field(default_factory=list)
    notes: str | None = None


class ExtractionResult(BaseModel):
    """What the extraction sub-call must return (validated; re-asked on failure)."""

    fields: ClaimFields
    flags: ExtractionFlags


class CoverageResult(BaseModel):
    status: Literal["covered", "not_covered", "ambiguous"]
    coverage_used: str | None = None
    excess_eur: float | None = None
    below_excess: bool = False
    reasons: list[str] = Field(default_factory=list)


# ---------- Tool inputs (validated before execution; errors are returned to the model) ----------

class ExtractDocumentsInput(BaseModel):
    focus: str | None = Field(default=None, description="Optional hint about what to look for.")


class LookupPolicyInput(BaseModel):
    policy_number: str | None = None
    vehicle_plate: str | None = None

    @field_validator("vehicle_plate")
    @classmethod
    def _plate(cls, v: str | None) -> str | None:
        return normalize_plate(v)


class CheckCoverageInput(BaseModel):
    policy_number: str


EscalationReason = Literal[
    "injuries", "high_value", "no_coverage", "ambiguous_coverage", "angry_client",
    "low_confidence", "prompt_injection", "policy_not_found", "agent_failure", "other",
]


class RequestMissingInfoInput(BaseModel):
    missing_fields: list[str] = Field(min_length=1)
    message_to_client: str = Field(min_length=20, description="Reply in European Portuguese.")


class SubmitClaimInput(BaseModel):
    summary_for_insurer: str = Field(min_length=20, description="Factual narrative of the incident in Portuguese.")
    message_to_client: str = Field(min_length=20, description="Confirmation to the client in European Portuguese.")


class EscalateInput(BaseModel):
    reasons: list[EscalationReason] = Field(min_length=1)
    summary_for_advisor: str = Field(min_length=20)
    message_to_client: str = Field(min_length=20, description="Holding reply to the client in European Portuguese.")


class ParticipacaoSinistro(BaseModel):
    """Structured claim submission sent to the insurer."""

    insurer: str
    insurer_email: str
    policy_number: str
    policyholder: str
    vehicle_plate: str
    incident_date: date
    incident_time: str | None
    incident_location: str
    incident_type: IncidentType
    coverage_used: str
    excess_eur: float
    fault: Fault | None
    third_party_plate: str | None
    third_party_insurer: str | None
    declaracao_amigavel: bool | None
    police_report_number: str | None
    damage_description: str
    estimated_damage_eur: float | None
    narrative: str
