"""Application service: entry points shared by the web app, the CLI and the eval runner."""
from __future__ import annotations

from datetime import datetime

from sqlalchemy.orm import Session

from app.config import settings
from app.db import Attachment, Case, Client, Message
from app.state_machine import accepts_messages

ALLOWED_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp", "application/pdf"}


class IntakeError(ValueError):
    pass


def open_cases(db: Session, client_id: str) -> list[Case]:
    return [c for c in db.query(Case).filter(Case.client_id == client_id).order_by(Case.id.desc()).all()
            if accepts_messages(c.state)]


def add_client_message(db: Session, client_id: str, text: str,
                       attachments: list[tuple[str, str, bytes]] | None = None,
                       case_id: int | None = None, received_at: datetime | None = None) -> Case:
    """Store an inbound message. case_id=None -> continue the client's latest open case, else open a new one.
    case_id=0 -> force a new case."""
    if db.get(Client, client_id) is None:
        raise IntakeError(f"Unknown client {client_id}")
    text = (text or "").strip()
    attachments = attachments or []
    if not text and not attachments:
        raise IntakeError("Empty message")
    for name, mtype, data in attachments:
        if mtype not in ALLOWED_TYPES:
            raise IntakeError(f"{name}: unsupported file type {mtype}")
        if len(data) > settings.max_attachment_bytes:
            raise IntakeError(f"{name}: file too large (max 5 MB)")

    if case_id:
        case = db.get(Case, case_id)
        if case is None or case.client_id != client_id:
            raise IntakeError("Case not found for this client")
        if not accepts_messages(case.state):
            raise IntakeError(f"Case #{case.id} is closed ({case.state})")
    elif case_id is None and (existing := open_cases(db, client_id)):
        case = existing[0]
    else:
        case = Case(client_id=client_id, state="new", fields={}, flags={}, missing_fields=[])
        db.add(case)
        db.flush()

    msg = Message(case_id=case.id, direction="inbound", text=text or "(sem texto, apenas anexos)")
    if received_at:
        msg.created_at = received_at
    db.add(msg)
    db.flush()
    for name, mtype, data in attachments:
        db.add(Attachment(message_id=msg.id, filename=name, media_type=mtype, data=data))
    case.busy = True
    db.commit()
    db.refresh(case)
    return case
