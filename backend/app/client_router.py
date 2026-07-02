"""Question-based client/database routing.

When a /api/chat request arrives WITHOUT an explicit row_id, we resolve which
client's database to use by classifying the question against the list of clients
in the master DB (see app.tenant_db.list_clients). This is the multi-tenant
analog of text_to_sql.classify_module.

Safety model (decided 2026-06-22):
- An explicit row_id always wins and never reaches this module (the route only
  calls classify_client when row_id is absent).
- The classifier is conservative: if the question does not clearly name exactly
  one client, it returns ambiguous and the route asks the user to clarify rather
  than guessing (no silent cross-client selection).
- Routing is only meaningful for a trusted, cross-client-authorized caller.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass

from app.tenant_db import ClientInfo, list_clients
from app.text_to_sql import _llm_tool_call

logger = logging.getLogger("app.client_router")


CLIENT_CLASSIFIER_SYSTEM_PROMPT = """You route an analytics question to exactly ONE client database, or decline.

You are given a list of available clients, each with an index, a name, and an \
optional description. Decide which client's data the question is about, based on \
the client identifier (name / alias / description) referenced in the question.

Rules:
- Match by the semantics of which client or database is named or clearly implied.
- If the question does NOT name or clearly imply exactly one of the listed \
clients, you MUST set ambiguous=true and client_index=-1. Do NOT guess. A \
generic analytics question with no client identifier (e.g. "total spend by \
vendor") is ambiguous.
- Never invent a client that is not in the provided list.
Return only the tool call."""


@dataclass(frozen=True)
class ClientRoute:
    """Outcome of question-based client classification."""

    row_id: str | None  # chosen client's RowId, or None when ambiguous
    name: str | None
    confidence: float
    reason: str
    ambiguous: bool


class ClientClarificationNeeded(Exception):
    """Raised when no explicit row_id and the question does not identify a client.

    Carries the available client names so the caller can ask the user to pick.
    """

    def __init__(self, available: list[str], reason: str = ""):
        self.available = available
        self.reason = reason
        super().__init__("Client could not be determined from the question")


def classify_client(
    user_message: str,
    clients: list[ClientInfo] | None = None,
) -> ClientRoute:
    """Classify a question to one of the master DB's clients.

    Returns a ClientRoute. When the question does not clearly identify a single
    client, ``row_id`` is None and ``ambiguous`` is True. Never guesses.
    """
    if clients is None:
        clients = list_clients()

    if not clients:
        return ClientRoute(None, None, 0.0, "no clients available", True)

    msg = (user_message or "").strip()
    if not msg:
        return ClientRoute(None, None, 0.0, "empty question", True)

    catalog = [
        {"index": i, "name": c.name, "description": c.description or ""}
        for i, c in enumerate(clients)
    ]
    parsed = _llm_tool_call(
        CLIENT_CLASSIFIER_SYSTEM_PROMPT,
        json.dumps({"question": msg, "clients": catalog}, default=str),
        tool_name="route_client",
        tool_description="Route the analytics question to one client database, or decline if ambiguous.",
        tool_parameters={
            "type": "object",
            "properties": {
                "client_index": {
                    "type": "integer",
                    "description": "0-based index of the chosen client, or -1 if ambiguous/none.",
                },
                "ambiguous": {"type": "boolean"},
                "confidence": {"type": "number"},
                "reason": {"type": "string"},
            },
            "required": ["client_index", "ambiguous", "confidence", "reason"],
            "additionalProperties": False,
        },
        max_tokens=150,
    )

    if not isinstance(parsed, dict):
        logger.warning("client_classify_failed -> ambiguous")
        return ClientRoute(None, None, 0.0, "classifier unavailable", True)

    idx = parsed.get("client_index")
    ambiguous = bool(parsed.get("ambiguous"))
    confidence = float(parsed.get("confidence") or 0.0)
    reason = str(parsed.get("reason") or "")[:200]

    if ambiguous or not isinstance(idx, int) or idx < 0 or idx >= len(clients):
        logger.info("client_ambiguous confidence=%s reason=%r", confidence, reason)
        return ClientRoute(None, None, confidence, reason, True)

    chosen = clients[idx]
    logger.info(
        "client_classified name=%s row_id=%s confidence=%s reason=%r",
        chosen.name, chosen.row_id, confidence, reason,
    )
    return ClientRoute(chosen.row_id, chosen.name, confidence, reason, False)
