"""FastAPI app: client inbox, advisor dashboard, case view, trace view + a small JSON API."""
from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from sqlalchemy.orm import Session

from app.agent.orchestrator import run_case
from app.config import settings
from app.db import Attachment, Case, Client, Message, SessionLocal, TraceEvent, init_db
from app.seed import seed
from app.service import IntakeError, add_client_message, open_cases
from app.state_machine import accepts_messages

log = logging.getLogger("sinistro")
BASE = os.path.dirname(__file__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    with SessionLocal() as db:
        seed(db)
        # Runs interrupted by a restart: release the lock; the advisor can re-run them.
        db.query(Case).filter(Case.busy.is_(True)).update({Case.busy: False})
        db.commit()
    yield


app = FastAPI(title="Sinistro Agent", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=os.path.join(BASE, "static")), name="static")
templates = Jinja2Templates(directory=os.path.join(BASE, "templates"))
templates.env.globals["has_key"] = lambda: bool(os.getenv("ANTHROPIC_API_KEY"))
templates.env.globals["model"] = settings.model


def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def process_case(case_id: int) -> None:
    """Background job: one agent run with its own DB session."""
    with SessionLocal() as db:
        try:
            run_case(db, case_id)
        except Exception:  # run_case already fails safe; this is a last-resort log
            log.exception("agent run crashed for case %s", case_id)
            c = db.get(Case, case_id)
            if c:
                c.busy = False
                db.commit()


def _case_or_404(db: Session, case_id: int) -> Case:
    case = db.get(Case, case_id)
    if not case:
        raise HTTPException(404, "case not found")
    return case


# ------------------------------------------------------------------ pages

@app.get("/", include_in_schema=False)
def index():
    return RedirectResponse("/advisor")


@app.get("/health")
def health():
    return {"ok": True, "model": settings.model, "api_key": bool(os.getenv("ANTHROPIC_API_KEY"))}


@app.get("/inbox", response_class=HTMLResponse)
def inbox(request: Request, client: str = "c1", error: str | None = None, db: Session = Depends(get_db)):
    clients = db.query(Client).order_by(Client.id).all()
    current = db.get(Client, client) or clients[0]
    return templates.TemplateResponse(request, "inbox.html", {
        "clients": clients, "current": current, "open_cases": open_cases(db, current.id), "error": error,
        "recent": db.query(Case).filter(Case.client_id == current.id).order_by(Case.id.desc()).limit(5).all(),
    })


@app.post("/inbox")
async def inbox_submit(background: BackgroundTasks, client_id: str = Form(...), text: str = Form(""),
                       case_choice: str = Form("auto"), files: list[UploadFile] = File(default=[]),
                       db: Session = Depends(get_db)):
    atts = []
    for f in files:
        if f.filename:
            atts.append((f.filename, f.content_type or "application/octet-stream", await f.read()))
    case_id = None if case_choice == "auto" else (0 if case_choice == "new" else int(case_choice))
    try:
        case = add_client_message(db, client_id, text, atts, case_id=case_id)
    except IntakeError as e:
        return RedirectResponse(f"/inbox?client={client_id}&error={e}", status_code=303)
    background.add_task(process_case, case.id)
    return RedirectResponse(f"/cases/{case.id}", status_code=303)


@app.get("/advisor", response_class=HTMLResponse)
def advisor(request: Request, state: str | None = None, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "advisor.html", _advisor_ctx(db, state))


@app.get("/advisor/rows", response_class=HTMLResponse)
def advisor_rows(request: Request, state: str | None = None, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "_advisor_rows.html", _advisor_ctx(db, state))


def _advisor_ctx(db: Session, state: str | None):
    q = db.query(Case).order_by(Case.updated_at.desc())
    if state:
        q = q.filter(Case.state == state)
    all_cases = db.query(Case).all()
    counts = {s: sum(1 for c in all_cases if c.state == s) for s in
              ["new", "collecting_info", "ready", "submitted", "escalated"]}
    return {"cases": q.all(), "counts": counts, "state": state}


@app.get("/cases/{case_id}", response_class=HTMLResponse)
def case_page(request: Request, case_id: int, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "case.html", _case_ctx(db, case_id))


@app.get("/cases/{case_id}/body", response_class=HTMLResponse)
def case_body(request: Request, case_id: int, db: Session = Depends(get_db)):
    return templates.TemplateResponse(request, "_case_body.html", _case_ctx(db, case_id))


def _case_ctx(db: Session, case_id: int):
    case = _case_or_404(db, case_id)
    tokens_in = sum(t.input_tokens or 0 for t in case.traces)
    tokens_out = sum(t.output_tokens or 0 for t in case.traces)
    return {"case": case, "tokens_in": tokens_in, "tokens_out": tokens_out, "open": accepts_messages(case.state),
            "fields": {k: v for k, v in (case.fields or {}).items() if v not in (None, "")}}


@app.post("/cases/{case_id}/messages/{message_id}/send")
def approve_reply(case_id: int, message_id: int, db: Session = Depends(get_db)):
    m = db.get(Message, message_id)
    if not m or m.case_id != case_id or m.direction != "outbound":
        raise HTTPException(404)
    m.sent = True
    db.commit()
    return RedirectResponse(f"/cases/{case_id}", status_code=303)


@app.post("/cases/{case_id}/rerun")
def rerun(case_id: int, background: BackgroundTasks, db: Session = Depends(get_db)):
    case = _case_or_404(db, case_id)
    if accepts_messages(case.state) and not case.busy:
        for m in case.messages:
            if m.direction == "inbound":
                m.processed = False  # let the agent look at everything again
        case.busy = True
        db.commit()
        background.add_task(process_case, case.id)
    return RedirectResponse(f"/cases/{case_id}", status_code=303)


@app.get("/cases/{case_id}/trace", response_class=HTMLResponse)
def trace_page(request: Request, case_id: int, db: Session = Depends(get_db)):
    case = _case_or_404(db, case_id)
    runs: dict[str, list[TraceEvent]] = {}
    for t in case.traces:
        runs.setdefault(t.run_id, []).append(t)
    return templates.TemplateResponse(request, "trace.html", {"case": case, "runs": runs})


@app.get("/attachments/{att_id}")
def attachment(att_id: int, db: Session = Depends(get_db)):
    a = db.get(Attachment, att_id)
    if not a:
        raise HTTPException(404)
    return Response(a.data, media_type=a.media_type, headers={"Content-Disposition": f'inline; filename="{a.filename}"'})


# ------------------------------------------------------------------ JSON API

def case_json(c: Case) -> dict:
    return {"id": c.id, "client_id": c.client_id, "state": c.state, "busy": c.busy, "policy_number": c.policy_number,
            "fields": c.fields, "flags": c.flags, "coverage": c.coverage, "missing_fields": c.missing_fields,
            "submission": c.submission, "escalation": c.escalation,
            "messages": [{"id": m.id, "direction": m.direction, "text": m.text, "sent": m.sent,
                          "attachments": [a.filename for a in m.attachments], "created_at": m.created_at.isoformat()}
                         for m in c.messages],
            "updated_at": c.updated_at.isoformat()}


@app.post("/api/messages")
async def api_message(background: BackgroundTasks, client_id: str = Form(...), text: str = Form(""),
                      case_id: int | None = Form(None), files: list[UploadFile] = File(default=[]),
                      db: Session = Depends(get_db)):
    atts = [(f.filename, f.content_type or "", await f.read()) for f in files if f.filename]
    try:
        case = add_client_message(db, client_id, text, atts, case_id=case_id)
    except IntakeError as e:
        raise HTTPException(400, str(e))
    background.add_task(process_case, case.id)
    return JSONResponse({"case_id": case.id, "status": "processing"}, status_code=202)


@app.get("/api/cases")
def api_cases(db: Session = Depends(get_db)):
    return [case_json(c) for c in db.query(Case).order_by(Case.id.desc()).all()]


@app.get("/api/cases/{case_id}")
def api_case(case_id: int, db: Session = Depends(get_db)):
    return case_json(_case_or_404(db, case_id))


@app.get("/api/cases/{case_id}/trace")
def api_trace(case_id: int, db: Session = Depends(get_db)):
    case = _case_or_404(db, case_id)
    return [{"run_id": t.run_id, "step": t.step, "kind": t.kind, "name": t.name, "input": t.input, "output": t.output,
             "error": t.error, "latency_ms": t.latency_ms, "input_tokens": t.input_tokens,
             "output_tokens": t.output_tokens, "at": t.created_at.isoformat()} for t in case.traces]
