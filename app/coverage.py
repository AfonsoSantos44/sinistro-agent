"""Deterministic business rules. No LLM here: these are the parts that must be exactly right and unit-tested."""
from __future__ import annotations

from datetime import date
from typing import Any

from app.schemas import ClaimFields, CoverageResult, Fault, IncidentType

# Which coverage (in priority order) pays for the client's own damage, per incident type.
OWN_DAMAGE_COVERAGE: dict[IncidentType, list[str]] = {
    IncidentType.choque_objeto: ["danos_proprios"],
    IncidentType.despiste: ["danos_proprios"],
    IncidentType.vandalismo: ["danos_proprios"],
    IncidentType.quebra_vidros: ["quebra_vidros", "danos_proprios"],
    IncidentType.furto_roubo: ["furto_roubo"],
    IncidentType.fenomeno_natural: ["fenomenos_naturais", "danos_proprios"],
}

BASE_REQUIRED = ["vehicle_plate", "incident_date", "incident_location", "incident_type", "description", "damage_description"]
LABELS_PT = {
    "vehicle_plate": "matrícula do veículo",
    "incident_date": "data do sinistro",
    "incident_location": "local do sinistro",
    "incident_type": "tipo de sinistro",
    "description": "descrição do que aconteceu",
    "damage_description": "descrição dos danos",
    "third_party_plate": "matrícula do outro veículo",
    "third_party_insurer": "seguradora do outro veículo",
    "fault": "indicação de quem foi responsável",
    "police_report_number": "número da participação às autoridades (PSP/GNR)",
}


def required_fields(f: ClaimFields) -> list[str]:
    req = list(BASE_REQUIRED)
    if f.incident_type == IncidentType.colisao_veiculo:
        req += ["third_party_plate", "third_party_insurer", "fault"]
    if f.incident_type == IncidentType.furto_roubo:
        req += ["police_report_number"]
    return req


def missing_fields(f: ClaimFields) -> list[str]:
    data = f.model_dump()
    return [k for k in required_fields(f) if data.get(k) in (None, "", [])]


def _coverage(cov: dict[str, Any], key: str) -> dict[str, Any] | None:
    return cov.get(key)


def check_coverage(policy: dict[str, Any], f: ClaimFields) -> CoverageResult:
    """policy: dict with start_date, end_date, status, coverages. f: merged claim fields."""
    reasons: list[str] = []
    if f.incident_date is None or f.incident_type is None:
        return CoverageResult(status="ambiguous", reasons=["Falta a data ou o tipo de sinistro para verificar a cobertura."])

    start: date = policy["start_date"]
    end: date = policy["end_date"]
    if f.incident_date < start or f.incident_date > end:
        return CoverageResult(
            status="not_covered",
            reasons=[f"Sinistro em {f.incident_date.isoformat()} fora da vigência da apólice ({start.isoformat()} a {end.isoformat()})."],
        )
    if policy["status"] == "cancelled":
        return CoverageResult(status="not_covered", reasons=["Apólice anulada."])
    if policy["status"] == "suspended":
        return CoverageResult(status="ambiguous", reasons=["Apólice suspensa (possível falta de pagamento): confirmar com a seguradora."])

    cov = policy["coverages"]
    if f.incident_type == IncidentType.colisao_veiculo:
        fault = f.fault or Fault.desconhecida
        if fault == Fault.terceiro:
            return CoverageResult(status="covered", coverage_used="responsabilidade_civil_terceiro", excess_eur=0,
                                  reasons=["Terceiro responsável: danos regularizados pela seguradora do terceiro (convenção IDS)."])
        dp = _coverage(cov, "danos_proprios")
        if dp:
            return _with_excess("danos_proprios", dp, f, ["Danos do próprio veículo cobertos por danos próprios."])
        if fault == Fault.cliente:
            return CoverageResult(status="not_covered", coverage_used="responsabilidade_civil",
                                  reasons=["Cliente responsável e apólice sem danos próprios: só os danos do terceiro estão cobertos (RC)."])
        return CoverageResult(status="ambiguous", coverage_used="responsabilidade_civil",
                              reasons=["Responsabilidade não apurada e apólice sem danos próprios: cobertura dos danos do cliente depende da culpa."])

    candidates = OWN_DAMAGE_COVERAGE.get(f.incident_type)
    if not candidates:
        return CoverageResult(status="ambiguous", reasons=["Tipo de sinistro não enquadrável automaticamente."])
    for key in candidates:
        c = _coverage(cov, key)
        if c:
            return _with_excess(key, c, f, reasons)
    return CoverageResult(status="not_covered",
                          reasons=[f"A apólice não inclui a cobertura necessária ({' ou '.join(candidates)})."])


def _with_excess(key: str, c: dict[str, Any], f: ClaimFields, reasons: list[str]) -> CoverageResult:
    excess = float(c.get("excess_eur", 0))
    below = f.estimated_damage_eur is not None and f.estimated_damage_eur <= excess
    if below:
        reasons = reasons + [f"Danos estimados ({f.estimated_damage_eur:.0f} €) não excedem a franquia ({excess:.0f} €)."]
    return CoverageResult(status="covered", coverage_used=key, excess_eur=excess, below_excess=below, reasons=reasons)
