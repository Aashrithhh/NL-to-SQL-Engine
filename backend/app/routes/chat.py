import logging
import csv
import io
import json
import re
import uuid
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field

from app.auth import require_jwt
from app.config import get_settings
from app.db import get_connection
from app.chat_store import (
    list_conversations_for_user,
    load_conversation_history_for_user,
    load_conversation_messages_for_ui,
    persist_chat_turns,
)
from app.export_context import create_export_context, get_export_context
from app.sql_validate import validate_sql_allowlist
from app.tenant_db import (
    TenantSqlContext,
    list_clients,
    tenant_context_for_row_id,
    tenant_context_from_settings,
)
from app.client_router import ClientClarificationNeeded, classify_client
from app.hybrid_chat import run_chat_with_optional_rag

router = APIRouter(prefix="/api", tags=["chat"])
logger = logging.getLogger(__name__)


class ChatTurn(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: str = Field(
        ...,
        description="Message role. Supported roles in history are `user` and `assistant`.",
        examples=["user"],
    )
    content: str = Field(
        ...,
        description="Message text.",
        examples=["Show total spend by vendor for 2024."],
    )


class ChatRequestBody(BaseModel):
    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={
            "example": {
                "message": "Top 10 vendors by invoice amount this quarter",
                "row_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                "user_id": "john.doe",
                "conversation_id": "8f2c5b3e-9d1a-4c7e-b4f0-123456789abc",
            }
        },
    )
    message: str = Field(..., description="Current user prompt in natural language.")
    module: str | None = Field(
        default=None,
        description=(
            "Optional analytics module selector for schema routing: `p2p` "
            "(Procure-to-Pay), `te` (Travel & Expense), or `o2c` (Order-to-Cash). "
            "When omitted, the backend routes the question to a module "
            "semantically. Common spellings (e.g. `procure-to-pay`, `t&e`, "
            "`order-to-cash`, `accounts receivable`, `collections`) are accepted."
        ),
        examples=["p2p", "te", "o2c"],
    )
    row_id: UUID | None = Field(
        default=None,
        description=(
            "Tenant routing key. If provided, the API resolves tenant DB from "
            "SIT_MasterDB.Client.ClientProjectConnection by RowId."
        ),
    )
    user_id: str = Field(
        ...,
        description=(
            "Third-party user identifier; required on every request. "
            "When `CHAT_DATABASE_URL` is set, prior turns are loaded from the server "
            "for this user and `conversation_id`; `history` is ignored."
        ),
        examples=["john.doe"],
    )
    conversation_id: str | None = Field(
        default=None,
        description=(
            "Ongoing thread id from a prior response. Omit to start a new conversation "
            "(server generates an id when `CHAT_DATABASE_URL` is configured)."
        ),
        examples=["8f2c5b3e-9d1a-4c7e-b4f0-123456789abc"],
    )
    history: list[ChatTurn] = Field(
        default_factory=list,
        description=(
            "Optional prior turns used only when `CHAT_DATABASE_URL` is not set "
            "(local dev). Ignored when the server loads history from the chat store."
        ),
    )


class ExportCsvRequestBody(BaseModel):
    model_config = ConfigDict(
        extra="ignore",
        json_schema_extra={"example": {"token": "AyxZy8Uh-8R4y9vK5uV4m9k8W9lQw8Y2"}},
    )
    token: str = Field(
        ...,
        description="Export token returned in the table export metadata from /api/chat.",
    )


class ApiErrorResponse(BaseModel):
    detail: str = Field(..., description="Error detail.")


class ChatUiMessageItem(BaseModel):
    model_config = ConfigDict(extra="ignore")
    role: str
    content: str
    presentation: dict[str, Any] | None = None
    sql: str | None = None
    error: bool | None = None


class ChatConversationItem(BaseModel):
    conversation_id: str = Field(..., description="Server conversation/thread identifier.")
    row_id: str | None = Field(
        default=None,
        description="Tenant routing key (when present on originating chat requests).",
    )
    created_at_utc: str = Field(..., description="Conversation create timestamp in UTC ISO-8601.")
    updated_at_utc: str = Field(..., description="Last update timestamp in UTC ISO-8601.")


class ChatResponseBody(BaseModel):
    conversation_id: str | None = Field(
        default=None,
        description=(
            "Effective thread id. Set when `CHAT_DATABASE_URL` is configured "
            "(new UUID generated if omitted). Null when chat persistence is disabled."
        ),
    )
    answer: str | None = Field(
        default=None,
        description="Natural-language answer based on query results.",
    )
    presentation: dict[str, Any] | None = Field(
        default=None,
        description="UI-friendly presentation payload with narrative/table blocks.",
    )
    sql: str | None = Field(
        default=None,
        description="Generated SQL statement when EXPOSE_SQL=true; otherwise null.",
    )
    error: str | None = Field(
        default=None,
        description="Pipeline error message when request cannot be fulfilled.",
    )
    error_code: str | None = Field(
        default=None,
        description="Machine-readable pipeline error code (for client handling).",
    )
    connection_string_used: str | None = Field(
        default=None,
        description=(
            "Redacted database connection string used for query execution when a pipeline "
            "error occurs (for connectivity/debug troubleshooting)."
        ),
    )
    viz_decision_reason: str | None = Field(
        default=None,
        description="Backend visualization decision trace (hint, rendered block, and fallback reason).",
    )
    answer_source: str | None = Field(
        default=None,
        description="Selected answer source when hybrid SQL/RAG mode is enabled (`sql`, `rag`, or `hybrid`).",
    )
    rag_thread_id: str | None = Field(
        default=None,
        description="External RAG thread id captured for server-side follow-up context.",
    )
    selection_reason: str | None = Field(
        default=None,
        description="Brief source-selection reason when hybrid SQL/RAG mode is enabled.",
    )


def _persist_chat_if_possible(
    *,
    user_id: str,
    conversation_id: str | None,
    row_id: UUID | None,
    user_message: str,
    result_payload: dict[str, Any],
) -> None:
    s = get_settings()
    if not s.chat_database_url:
        logger.info("chat_persist_skipped reason=missing_chat_database_url")
        return
    if not user_id:
        logger.info("chat_persist_skipped reason=missing_user_id")
        return
    if not conversation_id:
        logger.info("chat_persist_skipped reason=missing_conversation_id")
        return

    answer = result_payload.get("answer")
    err = result_payload.get("error")
    assistant_message = str(answer or err or "No response.")
    payload_json = json.dumps(
        {
            "answer": result_payload.get("answer"),
            "presentation": result_payload.get("presentation"),
            "sql": result_payload.get("sql") if s.expose_sql else None,
            "query_state": result_payload.get("query_state"),
            "error": result_payload.get("error"),
            "error_code": result_payload.get("error_code"),
            "connection_string_used": result_payload.get("connection_string_used"),
            "viz_decision_reason": result_payload.get("viz_decision_reason"),
            "answer_source": result_payload.get("answer_source"),
            "rag_thread_id": result_payload.get("rag_thread_id"),
            "selection_reason": result_payload.get("selection_reason"),
        },
        default=str,
    )
    row_id_text = str(row_id) if row_id else None
    persist_chat_turns(
        conversation_id=conversation_id,
        user_id=user_id,
        row_id=row_id_text,
        user_message=user_message,
        assistant_message=assistant_message,
        assistant_payload_json=payload_json,
    )


MAX_HISTORY_MESSAGES = 24
MAX_ASSISTANT_CONTENT_CHARS = 4000
MAX_USER_CONTENT_CHARS = 4000


def _turn_field(turn: ChatTurn | dict[str, Any], field: str, default: Any = "") -> Any:
    if isinstance(turn, dict):
        return turn.get(field, default)
    return getattr(turn, field, default)


def normalize_chat_history(raw: list[ChatTurn] | list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Bounded prior turns for SQL + answer context (roles user|assistant only)."""
    out: list[dict[str, Any]] = []
    for turn in raw[-MAX_HISTORY_MESSAGES:]:
        role = (_turn_field(turn, "role") or "").strip().lower()
        if role not in ("user", "assistant"):
            continue
        content = (_turn_field(turn, "content") or "").strip()
        if not content:
            continue
        limit = MAX_ASSISTANT_CONTENT_CHARS if role == "assistant" else MAX_USER_CONTENT_CHARS
        if len(content) > limit:
            content = content[:limit] + "..."
        item: dict[str, Any] = {"role": role, "content": content}
        query_state = _turn_field(turn, "query_state", None)
        if role == "assistant" and isinstance(query_state, dict):
            item["query_state"] = query_state
        sql = _turn_field(turn, "sql", None)
        if role == "assistant" and isinstance(sql, str) and sql.strip():
            item["sql"] = sql.strip()
        rag_thread_id = _turn_field(turn, "rag_thread_id", None)
        if role == "assistant" and isinstance(rag_thread_id, str) and rag_thread_id.strip():
            item["rag_thread_id"] = rag_thread_id.strip()
        answer_source = _turn_field(turn, "answer_source", None)
        if role == "assistant" and isinstance(answer_source, str) and answer_source.strip():
            item["answer_source"] = answer_source.strip()
        out.append(item)
    return out


_FILENAME_SAFE_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_filename_from_question(question: str) -> str:
    base = (question or "export").strip().lower()
    if not base:
        base = "export"
    base = _FILENAME_SAFE_RE.sub("_", base).strip("_")
    if not base:
        base = "export"
    return f"{base[:64]}.csv"


def _resolve_tenant(row_id: UUID | None, message: str | None = None) -> TenantSqlContext:
    # Migration override: force all traffic onto the local DATABASE_URL,
    # ignoring row_id-based remote tenant routing.
    if get_settings().force_local_db:
        try:
            return tenant_context_from_settings()
        except RuntimeError as e:
            raise HTTPException(
                status_code=400,
                detail="FORCE_LOCAL_DB is set but DATABASE_URL is not configured",
            ) from e
    # An explicit row_id is authoritative and always wins (isolation boundary).
    if row_id is not None:
        try:
            return tenant_context_for_row_id(row_id)
        except RuntimeError as e:
            raise HTTPException(
                status_code=503,
                detail=str(e) or "Master database is not configured",
            ) from e
        except ValueError as e:
            raise HTTPException(status_code=404, detail="Unknown row_id") from e
    # No row_id: try to resolve the client from the question text. If the master
    # DB isn't configured/usable, fall back to the single-tenant DATABASE_URL.
    try:
        clients = list_clients()
    except RuntimeError:
        clients = []
    except Exception:
        logger.warning("client_list_failed; falling back to DATABASE_URL", exc_info=True)
        clients = []
    if clients:
        route = classify_client(message or "", clients)
        if route.row_id is not None:
            try:
                return tenant_context_for_row_id(UUID(route.row_id))
            except (RuntimeError, ValueError):
                logger.warning("client_route_resolve_failed row_id=%s", route.row_id, exc_info=True)
                # fall through to clarification rather than a wrong DB
        raise ClientClarificationNeeded([c.name for c in clients], route.reason)
    try:
        return tenant_context_from_settings()
    except RuntimeError as e:
        raise HTTPException(
            status_code=400,
            detail="DATABASE_URL is not set; send row_id or configure DATABASE_URL",
        ) from e


def _stream_csv(sql: str, connection_string: str | None):
    s = get_settings()
    with get_connection(connection_string) as conn:
        conn.timeout = s.query_timeout_seconds
        cur = conn.cursor()
        cur.execute(sql)
        if not cur.description:
            yield "No data\n"
            return

        cols = [c[0] for c in cur.description]
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(cols)
        yield buf.getvalue()
        buf.seek(0)
        buf.truncate(0)

        while True:
            batch = cur.fetchmany(1000)
            if not batch:
                break
            for row in batch:
                writer.writerow(list(row))
            yield buf.getvalue()
            buf.seek(0)
            buf.truncate(0)


@router.post(
    "/chat",
    summary="Run natural-language analytics query",
    description=(
        "Executes the NLP-to-SQL pipeline for a single user message.\n\n"
        "Authentication: `Authorization: Bearer <JWT>`.\n"
        "For machine callers, obtain JWT via `POST /api/auth/token` using "
        "`grant_type=client_credentials`, `client_id`, and `client_secret`.\n"
        "`user_id` is **required** on every request.\n"
        "Tenant routing: provide `row_id` to resolve tenant database from master DB; "
        "omit `row_id` to use configured `DATABASE_URL` fallback.\n"
        "When `CHAT_DATABASE_URL` is set, prior turns are loaded from the chat store "
        "for `(user_id, conversation_id)`; omit `conversation_id` to start a new thread "
        "(server returns a new `conversation_id`). `history` in the body is ignored in "
        "that mode. Without `CHAT_DATABASE_URL`, use `history` for prior turns (local dev)."
    ),
    response_model=ChatResponseBody,
    responses={
        200: {"description": "Chat result payload."},
        400: {"model": ApiErrorResponse, "description": "Invalid input or missing local database configuration."},
        401: {"model": ApiErrorResponse, "description": "Missing, invalid, or expired JWT token."},
        404: {"model": ApiErrorResponse, "description": "Unknown row_id."},
        503: {"model": ApiErrorResponse, "description": "Master database lookup path is not configured."},
    },
)
def chat(
    body: ChatRequestBody,
    jwt_payload: dict[str, Any] = Depends(require_jwt),
):
    uid = (body.user_id or "").strip()
    if not uid:
        raise HTTPException(status_code=400, detail="user_id is required")

    s = get_settings()
    message = (body.message or "").strip()
    if not message:
        return {
            "conversation_id": None,
            "answer": None,
            "presentation": {
                "version": 1,
                "blocks": [{"type": "narrative", "text": "Missing or invalid 'message'."}],
            },
            "sql": None,
            "error": "Missing or invalid 'message'.",
        }

    effective_conversation_id: str | None = None
    if s.chat_database_url:
        cid_in = (body.conversation_id or "").strip() or None
        effective_conversation_id = cid_in or str(uuid.uuid4())
        try:
            loaded = load_conversation_history_for_user(effective_conversation_id, uid)
            history = normalize_chat_history(loaded)
        except Exception:
            logger.warning(
                "chat_history_load_failed user_id=%s conversation_id=%s",
                uid,
                effective_conversation_id,
                exc_info=True,
            )
            history = normalize_chat_history(body.history or [])
    else:
        history = normalize_chat_history(body.history or [])

    sub = jwt_payload.get("sub")
    try:
        tenant = _resolve_tenant(body.row_id, message)
    except ClientClarificationNeeded as clar:
        names = ", ".join(clar.available) if clar.available else "(none configured)"
        return {
            "conversation_id": effective_conversation_id if s.chat_database_url else None,
            "answer": (
                "I can query more than one client database, and your question "
                f"doesn't say which one to use. Available clients: {names}. "
                "Please re-ask and name the client you mean."
            ),
            "presentation": None,
            "sql": None,
            "error": None,
            "error_code": "CLIENT_CLARIFICATION_NEEDED",
            "connection_string_used": None,
            "viz_decision_reason": None,
            "answer_source": "client_router",
            "rag_thread_id": None,
            "selection_reason": clar.reason or None,
        }
    logger.info(
        "chat_request sub=%s row_id=%s user_id=%s conversation_id=%s prior_messages=%d message_chars=%d",
        sub,
        body.row_id,
        uid,
        effective_conversation_id if s.chat_database_url else body.conversation_id,
        len(history),
        len(message),
    )

    result = run_chat_with_optional_rag(
        message, conversation_history=history, tenant=tenant, module=body.module
    )
    export = result.get("export") or {}
    presentation = result.get("presentation")
    export_token: str | None = None
    if isinstance(export, dict) and export.get("can_export_all") and export.get("export_sql"):
        rid = str(body.row_id) if body.row_id else ""
        export_token = create_export_context(
            user_sub=str(sub or ""),
            sql=str(export["export_sql"]),
            question=message,
            connection_string=tenant.connection_string,
            catalog=tenant.catalog,
            schema=tenant.schema,
            row_id=rid,
            user_id=uid,
        )
        if isinstance(presentation, dict):
            blocks = presentation.get("blocks")
            if isinstance(blocks, list):
                for block in blocks:
                    if isinstance(block, dict) and block.get("type") == "table":
                        block["export"] = {
                            "can_export_all": True,
                            "has_more": bool(export.get("has_more")),
                            "preview_count": int(export.get("preview_count") or 0),
                            "preview_limit": int(export.get("preview_limit") or 0),
                            "export_token": export_token,
                        }
                        break

    err = result.get("error")
    response_sql = result.get("sql") if s.expose_sql else None
    try:
        _persist_chat_if_possible(
            user_id=uid,
            conversation_id=effective_conversation_id if s.chat_database_url else None,
            row_id=body.row_id,
            user_message=message,
            result_payload=result,
        )
    except Exception:
        logger.warning(
            "chat_persist_failed user_id=%s conversation_id=%s row_id=%s",
            uid,
            effective_conversation_id if s.chat_database_url else body.conversation_id,
            body.row_id,
            exc_info=True,
        )

    return {
        "conversation_id": effective_conversation_id if s.chat_database_url else None,
        "answer": result.get("answer"),
        "presentation": presentation,
        "sql": response_sql,
        "error": err,
        "error_code": result.get("error_code"),
        "connection_string_used": result.get("connection_string_used"),
        "viz_decision_reason": result.get("viz_decision_reason"),
        "answer_source": result.get("answer_source"),
        "rag_thread_id": result.get("rag_thread_id"),
        "selection_reason": result.get("selection_reason"),
    }


@router.get(
    "/chat/conversations",
    summary="List persisted conversations for a user",
    description=(
        "Returns conversation threads for a `user_id` from the chat store, newest first. "
        "Use this endpoint to hydrate a conversation list/sidebar before calling "
        "`/api/chat/messages` for a specific thread.\n\n"
        "Requires `CHAT_DATABASE_URL` and `Authorization: Bearer <JWT>`."
    ),
    response_model=list[ChatConversationItem],
    responses={
        200: {"description": "Conversation list ordered by recent activity."},
        400: {"model": ApiErrorResponse, "description": "Missing or invalid user_id."},
        401: {"model": ApiErrorResponse, "description": "Missing, invalid, or expired JWT token."},
        503: {"model": ApiErrorResponse, "description": "Chat store unavailable or not migrated."},
    },
)
def list_chat_conversations(
    user_id: str = Query(..., description="Same user_id used with POST /api/chat."),
    limit: int = Query(
        default=50,
        ge=1,
        le=200,
        description="Max conversations to return (1-200, default 50).",
    ),
    jwt_payload: dict[str, Any] = Depends(require_jwt),
):
    _ = jwt_payload
    uid = (user_id or "").strip()
    if not uid:
        raise HTTPException(status_code=400, detail="user_id is required")
    if not get_settings().chat_database_url:
        raise HTTPException(
            status_code=503,
            detail="Chat persistence is not configured (CHAT_DATABASE_URL)",
        )
    try:
        return list_conversations_for_user(uid, limit=limit)
    except RuntimeError as e:
        raise HTTPException(
            status_code=503,
            detail=str(e) or "Chat store is not available",
        ) from e
    except Exception as e:
        logger.warning(
            "chat_conversations_list_failed user_id=%s limit=%s",
            uid,
            limit,
            exc_info=True,
        )
        raise HTTPException(
            status_code=503,
            detail="Failed to load chat conversations",
        ) from e


@router.get(
    "/chat/messages",
    summary="List persisted chat messages for UI hydration",
    description=(
        "Returns messages for a `(user_id, conversation_id)` pair from the chat store. "
        "Requires `CHAT_DATABASE_URL` on the server. Authentication: Bearer JWT."
    ),
    response_model=list[ChatUiMessageItem],
    responses={
        200: {"description": "Ordered message list."},
        400: {"model": ApiErrorResponse, "description": "Missing user_id or conversation_id."},
        401: {"model": ApiErrorResponse, "description": "Missing, invalid, or expired JWT token."},
        503: {"model": ApiErrorResponse, "description": "Chat store unavailable or not migrated."},
    },
)
def list_chat_messages(
    conversation_id: str = Query(..., description="Thread id from POST /api/chat response."),
    user_id: str = Query(..., description="Same user_id as used in POST /api/chat."),
    jwt_payload: dict[str, Any] = Depends(require_jwt),
):
    _ = jwt_payload
    uid = (user_id or "").strip()
    cid = (conversation_id or "").strip()
    if not uid:
        raise HTTPException(status_code=400, detail="user_id is required")
    if not cid:
        raise HTTPException(status_code=400, detail="conversation_id is required")
    if not get_settings().chat_database_url:
        raise HTTPException(
            status_code=503,
            detail="Chat persistence is not configured (CHAT_DATABASE_URL)",
        )
    try:
        items = load_conversation_messages_for_ui(cid, uid)
    except RuntimeError as e:
        raise HTTPException(
            status_code=503,
            detail=str(e) or "Chat store is not available",
        ) from e
    except Exception as e:
        logger.warning(
            "chat_messages_list_failed user_id=%s conversation_id=%s",
            uid,
            cid,
            exc_info=True,
        )
        raise HTTPException(
            status_code=503,
            detail="Failed to load chat messages",
        ) from e
    return items


@router.post(
    "/export/csv",
    summary="Export full query result as CSV",
    description=(
        "Streams CSV for an export token issued by `/api/chat`.\n\n"
        "Authentication: `Authorization: Bearer <JWT>` must match the same subject "
        "used when token was created.\n"
        "The token also carries tenant context (connection + catalog + schema), so "
        "the export is executed against the same tenant scope as the originating chat."
    ),
    responses={
        200: {
            "description": "CSV file stream.",
            "content": {"text/csv": {"schema": {"type": "string", "format": "binary"}}},
        },
        400: {"model": ApiErrorResponse, "description": "Missing token or failed SQL allowlist validation."},
        401: {"model": ApiErrorResponse, "description": "Missing, invalid, or expired JWT token."},
        404: {"model": ApiErrorResponse, "description": "Export token expired or invalid."},
    },
)
def export_csv(
    body: ExportCsvRequestBody,
    jwt_payload: dict[str, Any] = Depends(require_jwt),
):
    token = (body.token or "").strip()
    if not token:
        raise HTTPException(status_code=400, detail="Missing export token")

    sub = str(jwt_payload.get("sub") or "")
    ctx = get_export_context(token, sub)
    if ctx is None:
        raise HTTPException(status_code=404, detail="Export token expired or invalid")

    ok, err = validate_sql_allowlist(ctx.sql, ctx.catalog, ctx.schema)
    if not ok:
        raise HTTPException(status_code=400, detail=f"Export SQL failed validation: {err}")

    filename = _safe_filename_from_question(ctx.question)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    return StreamingResponse(
        _stream_csv(ctx.sql, ctx.connection_string),
        media_type="text/csv",
        headers=headers,
    )
