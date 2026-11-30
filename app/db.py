"""SQLite persistence (SQLAlchemy 2.x). The Case row is the agent's long-term memory."""
from __future__ import annotations

import os
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import JSON, Boolean, Date, DateTime, Float, ForeignKey, Integer, LargeBinary, String, Text, create_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

from app.config import settings


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class Insurer(Base):
    __tablename__ = "insurers"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    claims_email: Mapped[str] = mapped_column(String)


class Client(Base):
    __tablename__ = "clients"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    name: Mapped[str] = mapped_column(String)
    phone: Mapped[str] = mapped_column(String)
    email: Mapped[str] = mapped_column(String)
    policies: Mapped[list[Policy]] = relationship(back_populates="client")


class Policy(Base):
    __tablename__ = "policies"
    policy_number: Mapped[str] = mapped_column(String, primary_key=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id"))
    insurer_id: Mapped[str] = mapped_column(ForeignKey("insurers.id"))
    vehicle_plate: Mapped[str] = mapped_column(String)
    vehicle_model: Mapped[str] = mapped_column(String)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String, default="active")  # active | suspended | cancelled
    # {"responsabilidade_civil": {"limit_eur": 6450000, "excess_eur": 0}, "danos_proprios": {...}, ...}
    coverages: Mapped[dict[str, Any]] = mapped_column(JSON)
    client: Mapped[Client] = relationship(back_populates="policies")
    insurer: Mapped[Insurer] = relationship()


class Case(Base):
    __tablename__ = "cases"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(ForeignKey("clients.id"))
    state: Mapped[str] = mapped_column(String, default="new")
    busy: Mapped[bool] = mapped_column(Boolean, default=False)  # an agent run is in progress
    policy_number: Mapped[str | None] = mapped_column(String, nullable=True)
    fields: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # merged ClaimFields
    flags: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # injury, sentiment, injection, confidence...
    coverage: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # last CoverageResult
    missing_fields: Mapped[list[str]] = mapped_column(JSON, default=list)
    submission: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # ParticipacaoSinistro
    escalation: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)  # {reasons, summary}
    agent_notes: Mapped[str] = mapped_column(Text, default="")  # running summary the agent keeps
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow, onupdate=utcnow)
    client: Mapped[Client] = relationship()
    messages: Mapped[list[Message]] = relationship(back_populates="case", order_by="Message.id")
    traces: Mapped[list[TraceEvent]] = relationship(back_populates="case", order_by="TraceEvent.id")


class Message(Base):
    """A message in the case conversation. direction: inbound (client) | outbound (agent draft to client)."""

    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"))
    direction: Mapped[str] = mapped_column(String)
    text: Mapped[str] = mapped_column(Text)
    processed: Mapped[bool] = mapped_column(Boolean, default=False)  # inbound: has the agent seen it?
    sent: Mapped[bool] = mapped_column(Boolean, default=False)  # outbound: approved & sent by advisor
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    case: Mapped[Case] = relationship(back_populates="messages")
    attachments: Mapped[list[Attachment]] = relationship(back_populates="message")


class Attachment(Base):
    __tablename__ = "attachments"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    message_id: Mapped[int] = mapped_column(ForeignKey("messages.id"))
    filename: Mapped[str] = mapped_column(String)
    media_type: Mapped[str] = mapped_column(String)
    data: Mapped[bytes] = mapped_column(LargeBinary)
    message: Mapped[Message] = relationship(back_populates="attachments")


class TraceEvent(Base):
    """One step of an agent run: llm_call, tool_call, retry, validation_error, guardrail, state_change, run_*."""

    __tablename__ = "trace_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    case_id: Mapped[int] = mapped_column(ForeignKey("cases.id"))
    run_id: Mapped[str] = mapped_column(String)
    step: Mapped[int] = mapped_column(Integer, default=0)
    kind: Mapped[str] = mapped_column(String)
    name: Mapped[str] = mapped_column(String, default="")
    input: Mapped[Any] = mapped_column(JSON, nullable=True)
    output: Mapped[Any] = mapped_column(JSON, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    case: Mapped[Case] = relationship(back_populates="traces")


def make_engine(url: str | None = None):
    url = url or settings.database_url
    if url.startswith("sqlite:///") and not url.startswith("sqlite:///:memory:"):
        path = url.removeprefix("sqlite:///")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    return create_engine(url, connect_args={"check_same_thread": False} if url.startswith("sqlite") else {})


engine = make_engine()
SessionLocal = sessionmaker(bind=engine, expire_on_commit=False)


def init_db(eng=None) -> None:
    Base.metadata.create_all(eng or engine)
