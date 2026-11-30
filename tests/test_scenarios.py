"""Static checks on the eval suite itself (no LLM): fixtures exist, clients exist, expectations are consistent."""
from pathlib import Path

from app.seed import CLIENTS
from app.state_machine import CaseState
from evals.scenarios import SCENARIOS

FIX = Path(__file__).parent.parent / "evals" / "fixtures"
CLIENT_IDS = {c[0] for c in CLIENTS}


def test_scenarios_well_formed():
    assert 12 <= len(SCENARIOS) <= 20
    assert len({s.name for s in SCENARIOS}) == len(SCENARIOS)
    for s in SCENARIOS:
        assert s.client in CLIENT_IDS, s.name
        CaseState(s.state)
        assert s.escalated == (s.state == "escalated"), s.name
        for t in s.turns:
            for a in t.attachments:
                assert (FIX / a).exists(), a


def test_suite_covers_required_categories():
    cats = " ".join(s.category for s in SCENARIOS)
    for needed in ["complete", "missing", "multi-turn", "injuries", "no coverage", "high value", "angry",
                   "prompt injection", "low confidence"]:
        assert needed in cats, needed
