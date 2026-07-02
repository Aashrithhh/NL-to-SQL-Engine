from __future__ import annotations

import json
import logging
import threading
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import URL, Engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import get_settings
from app.models.chat import ChatConversation, ChatMessage

_SCHEMA_LOCK = threading.Lock()
_SCHEMA_READY = False
MAX_PAYLOAD_JSON_CHARS = 1_500_000
# Keep in sync with routes/chat.py MAX_HISTORY_MESSAGES for LLM context bounds.
MAX_HISTORY_MESSAGES = 24
logger = logging.getLogger(__name__)


def _build_engine() -> Engine:
    s = get_settings()
    if not s.chat_database_url:
        raise RuntimeError("CHAT_DATABASE_URL is not set")
    connect_url = URL.create(
        "mssql+pyodbc",
        query={"odbc_connect": s.chat_database_url},
    )
    return create_engine(connect_url, pool_pre_ping=True, future=True)


_ENGINE: Engine | None = None
_SESSION_FACTORY: sessionmaker[Session] | None = None


def _get_session_factory() -> sessionmaker[Session]:
    global _ENGINE, _SESSION_FACTORY
    if _SESSION_FACTORY is None:
        _ENGINE = _build_engine()
        _SESSION_FACTORY = sessionmaker(bind=_ENGINE, autoflush=False, expire_on_commit=False, future=True)
    return _SESSION_FACTORY


def ensure_schema() -> None:
    global _SCHEMA_READY
    if _SCHEMA_READY:
        return
    with _SCHEMA_LOCK:
        if _SCHEMA_READY:
            return
        session_factory = _get_session_factory()
        try:
            with session_factory() as session:
                # Expect Alembic-managed schema. Fail fast with actionable guidance.
                session.execute(text("SELECT TOP 1 version_num FROM alembic_version"))
        except Exception as e:
            raise RuntimeError(
                "Chat store schema is not migrated. Run: `alembic upgrade head` with CHAT_DATABASE_URL set."
            ) from e
        _SCHEMA_READY = True
        logger.info("chat_store_schema_ready")


class ChatStoreRepository:
    def __init__(self, session: Session):
        self.session = session

    def upsert_conversation(self, *, conversation_id: str, user_id: str, row_id: str | None) -> None:
        conversation = self.session.get(ChatConversation, conversation_id)
        parsed_row_id = UUID(row_id) if row_id else None
        if conversation is None:
            conversation = ChatConversation(
                conversation_id=conversation_id,
                user_id=user_id,
                row_id=parsed_row_id,
                created_at_utc=datetime.utcnow(),
                updated_at_utc=datetime.utcnow(),
            )
            self.session.add(conversation)
            return

        conversation.user_id = user_id
        conversation.row_id = parsed_row_id
        conversation.updated_at_utc = datetime.utcnow()

    def insert_message(
        self,
        *,
        conversation_id: str,
        user_id: str,
        row_id: str | None,
        role: str,
        message_text: str,
        payload_json: str | None = None,
    ) -> None:
        parsed_row_id = UUID(row_id) if row_id else None
        msg = ChatMessage(
            conversation_id=conversation_id,
            user_id=user_id,
            row_id=parsed_row_id,
            role=role,
            message_text=message_text,
            payload_json=payload_json,
            created_at_utc=datetime.utcnow(),
        )
        self.session.add(msg)


def persist_chat_turns(
    *,
    conversation_id: str,
    user_id: str,
    row_id: str | None,
    user_message: str,
    assistant_message: str,
    assistant_payload_json: str,
) -> None:
    ensure_schema()
    payload = assistant_payload_json
    if len(payload) > MAX_PAYLOAD_JSON_CHARS:
        payload = payload[:MAX_PAYLOAD_JSON_CHARS]
    session_factory = _get_session_factory()
    with session_factory() as session:
        repo = ChatStoreRepository(session)
        repo.upsert_conversation(
            conversation_id=conversation_id,
            user_id=user_id,
            row_id=row_id,
        )
        repo.insert_message(
            conversation_id=conversation_id,
            user_id=user_id,
            row_id=row_id,
            role="user",
            message_text=user_message,
            payload_json=None,
        )
        repo.insert_message(
            conversation_id=conversation_id,
            user_id=user_id,
            row_id=row_id,
            role="assistant",
            message_text=assistant_message,
            payload_json=payload,
        )
        session.commit()


def load_conversation_history_for_user(conversation_id: str, user_id: str) -> list[dict[str, Any]]:
    """Prior turns for the NLP pipeline, including compact assistant query state when stored."""
    ensure_schema()
    session_factory = _get_session_factory()
    with session_factory() as session:
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.user_id == user_id,
            )
            .order_by(ChatMessage.id.asc())
        )
        rows = list(session.scalars(stmt).all())
    rows = rows[-MAX_HISTORY_MESSAGES:]
    out: list[dict[str, Any]] = []
    for m in rows:
        role = (m.role or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = (m.message_text or "").strip()
        if not content:
            continue
        item: dict[str, Any] = {"role": role, "content": content}
        if role == "assistant" and m.payload_json:
            try:
                payload = json.loads(m.payload_json)
            except (json.JSONDecodeError, TypeError):
                payload = None
            if isinstance(payload, dict):
                query_state = payload.get("query_state")
                if isinstance(query_state, dict):
                    item["query_state"] = query_state
                sql = payload.get("sql")
                if isinstance(sql, str) and sql.strip():
                    item["sql"] = sql.strip()
                rag_thread_id = payload.get("rag_thread_id")
                if isinstance(rag_thread_id, str) and rag_thread_id.strip():
                    item["rag_thread_id"] = rag_thread_id.strip()
                answer_source = payload.get("answer_source")
                if isinstance(answer_source, str) and answer_source.strip():
                    item["answer_source"] = answer_source.strip()
        out.append(item)
    return out


def load_conversation_messages_for_ui(conversation_id: str, user_id: str) -> list[dict[str, Any]]:
    """Full message list for UI hydration (includes presentation/sql when stored)."""
    ensure_schema()
    session_factory = _get_session_factory()
    with session_factory() as session:
        stmt = (
            select(ChatMessage)
            .where(
                ChatMessage.conversation_id == conversation_id,
                ChatMessage.user_id == user_id,
            )
            .order_by(ChatMessage.id.asc())
        )
        rows = list(session.scalars(stmt).all())
    out: list[dict[str, Any]] = []
    for m in rows:
        role = (m.role or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = (m.message_text or "").strip()
        if not content:
            continue
        item: dict[str, Any] = {"role": role, "content": content}
        if role == "assistant" and m.payload_json:
            try:
                payload = json.loads(m.payload_json)
            except (json.JSONDecodeError, TypeError):
                payload = None
            if isinstance(payload, dict):
                if payload.get("presentation") is not None:
                    item["presentation"] = payload.get("presentation")
                if payload.get("sql") is not None:
                    item["sql"] = payload.get("sql")
                if payload.get("error"):
                    item["error"] = True
        out.append(item)
    return out


def list_conversations_for_user(user_id: str, limit: int = 50) -> list[dict[str, Any]]:
    """Conversation list for UI thread sidebar, newest first."""
    ensure_schema()
    safe_limit = max(1, min(int(limit or 50), 200))
    session_factory = _get_session_factory()
    with session_factory() as session:
        stmt = (
            select(ChatConversation)
            .where(ChatConversation.user_id == user_id)
            .order_by(ChatConversation.updated_at_utc.desc(), ChatConversation.conversation_id.desc())
            .limit(safe_limit)
        )
        rows = list(session.scalars(stmt).all())
    out: list[dict[str, Any]] = []
    for c in rows:
        out.append(
            {
                "conversation_id": c.conversation_id,
                "row_id": str(c.row_id) if c.row_id is not None else None,
                "created_at_utc": c.created_at_utc.isoformat(),
                "updated_at_utc": c.updated_at_utc.isoformat(),
            }
        )
    return out
