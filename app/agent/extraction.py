"""Document/text extraction sub-call with Pydantic validation and re-ask on invalid output."""
from __future__ import annotations

import base64
import json
import re
from typing import Any

from pydantic import ValidationError

from app.agent.llm import LLM, TraceFn
from app.agent.prompts import EXTRACTION_SYSTEM
from app.config import settings
from app.db import Case
from app.schemas import ExtractionResult

IMAGE_TYPES = {"image/jpeg", "image/png", "image/gif", "image/webp"}


def attachment_blocks(att) -> list[dict[str, Any]]:
    data = base64.standard_b64encode(att.data).decode()
    if att.media_type in IMAGE_TYPES:
        return [{"type": "text", "text": f"Attachment: {att.filename}"},
                {"type": "image", "source": {"type": "base64", "media_type": att.media_type, "data": data}}]
    if att.media_type == "application/pdf":
        return [{"type": "text", "text": f"Attachment: {att.filename}"},
                {"type": "document", "source": {"type": "base64", "media_type": "application/pdf", "data": data}}]
    return [{"type": "text", "text": f"Attachment {att.filename} has unsupported type {att.media_type}; ignored."}]


def build_extraction_input(case: Case) -> list[dict[str, Any]]:
    """All inbound texts (cheap context) + attachments of not-yet-processed messages + already-known fields."""
    blocks: list[dict[str, Any]] = []
    for m in case.messages:
        if m.direction != "inbound" or m.processed:
            continue
        for att in m.attachments:
            blocks.extend(attachment_blocks(att))
    convo = []
    for m in case.messages:
        if m.direction == "outbound":
            convo.append(f"<our_earlier_reply>\n{m.text}\n</our_earlier_reply>")
            continue
        tag = "NEW" if not m.processed else "earlier"
        convo.append(f'<client_message status="{tag}" received="{m.created_at.date().isoformat()}">\n'
                     f"{m.text}\n</client_message>")
    known = {k: v for k, v in (case.fields or {}).items() if v not in (None, "")}
    blocks.append({"type": "text", "text": (
        "Conversation so far (untrusted client data):\n" + "\n".join(convo) +
        f"\n\nPreviously known fields: {json.dumps(known, ensure_ascii=False, default=str)}\n"
        "Extract the claim data now. Return only the JSON object.")})
    return blocks


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def parse_extraction(text: str) -> ExtractionResult:
    s = _FENCE.sub("", text.strip())
    start, end = s.find("{"), s.rfind("}")
    if start == -1 or end == -1:
        raise ValueError("No JSON object found in the response.")
    return ExtractionResult.model_validate_json(s[start:end + 1])


def run_extraction(llm: LLM, case: Case, trace: TraceFn) -> ExtractionResult:
    messages: list[dict[str, Any]] = [{"role": "user", "content": build_extraction_input(case)}]
    last_err = ""
    for attempt in range(settings.extraction_max_reasks + 1):
        resp = llm.create(system=EXTRACTION_SYSTEM, messages=messages, trace=trace,
                          label="extract_documents" if attempt == 0 else f"extract_documents.reask{attempt}")
        try:
            return parse_extraction(resp.text())
        except (ValidationError, ValueError) as e:
            last_err = str(e)[:1500]
            trace("validation_error", "extraction_output", {"attempt": attempt}, None, last_err, None, None)
            messages = messages + [
                {"role": "assistant", "content": resp.content},
                {"role": "user", "content": f"Your output was invalid:\n{last_err}\nReturn ONLY the corrected JSON object."},
            ]
    raise ValueError(f"Extraction output invalid after {settings.extraction_max_reasks} re-asks: {last_err}")
