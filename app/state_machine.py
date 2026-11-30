"""Explicit case state machine. The LLM never sets state directly: tools request transitions, this module enforces them."""
from __future__ import annotations

from enum import Enum


class CaseState(str, Enum):
    new = "new"
    collecting_info = "collecting_info"
    ready = "ready"
    submitted = "submitted"
    escalated = "escalated"


TERMINAL = {CaseState.submitted, CaseState.escalated}

TRANSITIONS: dict[CaseState, set[CaseState]] = {
    CaseState.new: {CaseState.collecting_info, CaseState.ready, CaseState.escalated},
    CaseState.collecting_info: {CaseState.collecting_info, CaseState.ready, CaseState.escalated},
    CaseState.ready: {CaseState.submitted, CaseState.escalated, CaseState.collecting_info},
    CaseState.submitted: set(),
    CaseState.escalated: set(),
}


class InvalidTransition(Exception):
    pass


def can_transition(src: str | CaseState, dst: str | CaseState) -> bool:
    return CaseState(dst) in TRANSITIONS[CaseState(src)]


def transition(src: str | CaseState, dst: str | CaseState) -> CaseState:
    if not can_transition(src, dst):
        raise InvalidTransition(f"{CaseState(src).value} -> {CaseState(dst).value} is not allowed")
    return CaseState(dst)


def accepts_messages(state: str | CaseState) -> bool:
    """A client message can be attached to a case only if it is not closed."""
    return CaseState(state) not in TERMINAL
