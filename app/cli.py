"""Run the agent from the terminal.

    python -m app.cli c1 "Bati num poste ontem em Braga..." [--attach file.pdf ...] [--new]
"""
from __future__ import annotations

import argparse
import json
import mimetypes
from pathlib import Path

from app.agent.orchestrator import run_case
from app.db import SessionLocal, init_db
from app.seed import seed
from app.service import add_client_message


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("client_id")
    ap.add_argument("text")
    ap.add_argument("--attach", nargs="*", default=[])
    ap.add_argument("--new", action="store_true", help="force a new case")
    a = ap.parse_args()
    init_db()
    db = SessionLocal()
    seed(db)
    atts = [(Path(p).name, mimetypes.guess_type(p)[0] or "application/octet-stream", Path(p).read_bytes()) for p in a.attach]
    case = add_client_message(db, a.client_id, a.text, atts, case_id=0 if a.new else None)
    case = run_case(db, case.id)
    print(json.dumps({"case": case.id, "state": case.state, "fields": case.fields, "coverage": case.coverage,
                      "escalation": case.escalation, "reply": case.messages[-1].text}, ensure_ascii=False, indent=2,
                     default=str))


if __name__ == "__main__":
    main()
