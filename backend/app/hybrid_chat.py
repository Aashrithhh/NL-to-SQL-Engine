from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.tenant_db import TenantSqlContext
from app.text_to_sql import _llm_call, _llm_tool_call, run_text_to_sql

logger = logging.getLogger(__name__)


ARBITER_SYSTEM_PROMPT = """You are an answer-source arbiter for a hybrid enterprise chat system.

You receive:
- the user question
- an executed SQL answer grounded in structured tenant database rows
- a RAG answer grounded in retrieved workspace documents

Choose the answer source that best satisfies the user's actual intent.

Return only the tool call.
Do not use keyword matching.
Decide by semantic fit, evidence, and whether the candidate actually answers the question.

Guidance:
- Choose sql when the SQL candidate directly answers with structured business data, metrics, records, trends, or database-derived facts.
- Choose rag when the RAG candidate directly answers from policies, documents, procedures, definitions, contracts, or workspace knowledge.
- Choose hybrid only when both candidates contribute necessary, non-overlapping information.
- Do not choose a candidate just because it is fluent.
- Do not choose a candidate if it is irrelevant, generic, or unsupported by its source.
"""


ARBITER_TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "source": {"type": "string", "enum": ["sql", "rag", "hybrid"]},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "reason": {"type": "string"},
    },
    "required": ["source", "confidence", "reason"],
    "additionalProperties": False,
}


HYBRID_SYNTHESIS_SYSTEM_PROMPT = """You write the final user-facing answer for a hybrid SQL + RAG chat response.

Use both provided candidates only when they are relevant.
Preserve exact numbers, names, and dates from the SQL answer.
Use RAG only as document/workspace context; do not let it override concrete SQL results.
Do not mention SQL, RAG, retrieval, pipelines, or internal source selection.
Write a concise answer in plain English.
"""


def _error_presentation(message: str) -> dict[str, Any]:
    return {"version": 1, "blocks": [{"type": "narrative", "text": message}]}


def _rag_as_chat_result(rag_result: dict[str, Any], *, selection_reason: str | None = None) -> dict[str, Any]:
    answer = str(rag_result.get("answer") or "")
    return {
        "answer": answer,
        "presentation": _error_presentation(answer),
        "sql": None,
        "query_state": None,
        "export": None,
        "data": None,
        "error": None,
        "error_code": None,
        "connection_string_used": None,
        "viz_decision_reason": "not_applicable:rag_selected",
        "answer_source": "rag",
        "rag_thread_id": rag_result.get("thread_id"),
        "selection_reason": selection_reason,
    }


def _with_answer_narrative(result: dict[str, Any], answer: str) -> dict[str, Any]:
    presentation = result.get("presentation")
    if not isinstance(presentation, dict):
        return _error_presentation(answer)
    blocks = presentation.get("blocks")
    if not isinstance(blocks, list):
        return _error_presentation(answer)

    next_blocks: list[Any] = []
    replaced = False
    for block in blocks:
        if isinstance(block, dict) and block.get("type") == "narrative" and not replaced:
            next_blocks.append({"type": "narrative", "text": answer})
            replaced = True
        else:
            next_blocks.append(block)
    if not replaced:
        next_blocks.insert(0, {"type": "narrative", "text": answer})
    return {**presentation, "blocks": next_blocks}


def _hybrid_chat_result(
    sql_result: dict[str, Any],
    rag_result: dict[str, Any],
    *,
    user_message: str,
    selection_reason: str | None = None,
) -> dict[str, Any]:
    answer = synthesize_hybrid_answer(
        user_message=user_message,
        sql_result=sql_result,
        rag_result=rag_result,
    )
    if not answer:
        logger.warning("hybrid_synthesis_failed; preserving sql answer")
        answer = str(sql_result.get("answer") or "")
    result = {
        **sql_result,
        "answer": answer,
        "presentation": _with_answer_narrative(sql_result, answer),
        "answer_source": "hybrid",
        "rag_thread_id": rag_result.get("thread_id"),
        "selection_reason": selection_reason,
    }
    return result


def _latest_rag_thread_id(conversation_history: list[dict[str, Any]] | None) -> str | None:
    for msg in reversed(conversation_history or []):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "assistant":
            continue
        thread_id = msg.get("rag_thread_id")
        if isinstance(thread_id, str) and thread_id.strip():
            return thread_id.strip()
    return None


def _safe_sql_result(exc: BaseException) -> dict[str, Any]:
    msg = "The SQL analytics pipeline failed before it could return a result."
    logger.warning("sql_pipeline_unhandled_failure type=%s", type(exc).__name__, exc_info=True)
    return {
        "answer": None,
        "presentation": _error_presentation(msg),
        "sql": None,
        "export": None,
        "data": None,
        "error": msg,
        "error_code": "SQL_PIPELINE_UNHANDLED_FAILURE",
        "connection_string_used": None,
        "viz_decision_reason": "not_applicable:sql_unhandled_failure",
    }


def _run_sql_safely(
    user_message: str,
    conversation_history: list[dict[str, Any]] | None,
    tenant: TenantSqlContext,
    module: str | None = None,
) -> dict[str, Any]:
    try:
        return run_text_to_sql(
            user_message,
            conversation_history=conversation_history,
            tenant=tenant,
            module=module,
        )
    except Exception as exc:
        return _safe_sql_result(exc)


def _rag_is_configured() -> bool:
    """Seam for wiring an external document-RAG provider.

    No provider client ships with this repository; return True (and implement
    _run_rag_safely) after wiring one to enable the hybrid SQL/RAG arbiter.
    """
    return False


def _run_rag_safely(
    user_message: str,
    conversation_history: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    return {"answer": None, "thread_id": None, "error": "rag_not_configured"}


def judge_answer_source(
    *,
    user_message: str,
    sql_result: dict[str, Any],
    rag_result: dict[str, Any],
) -> dict[str, Any] | None:
    payload = {
        "question": user_message,
        "sql_candidate": {
            "answer": sql_result.get("answer"),
            "sql": sql_result.get("sql"),
            "has_presentation": bool(sql_result.get("presentation")),
            "error": sql_result.get("error"),
        },
        "rag_candidate": {
            "answer": rag_result.get("answer"),
            "thread_id": rag_result.get("thread_id"),
            "error": rag_result.get("error"),
        },
    }
    decision = _llm_tool_call(
        ARBITER_SYSTEM_PROMPT,
        json.dumps(payload, default=str),
        tool_name="choose_answer_source",
        tool_description="Choose whether SQL, RAG, or both should answer the user.",
        tool_parameters=ARBITER_TOOL_SCHEMA,
        max_tokens=300,
    )
    if not isinstance(decision, dict):
        return None
    source = decision.get("source")
    if source not in {"sql", "rag", "hybrid"}:
        return None
    return decision


def synthesize_hybrid_answer(
    *,
    user_message: str,
    sql_result: dict[str, Any],
    rag_result: dict[str, Any],
) -> str | None:
    payload = {
        "question": user_message,
        "sql_answer": sql_result.get("answer"),
        "rag_answer": rag_result.get("answer"),
    }
    try:
        answer = _llm_call(
            HYBRID_SYNTHESIS_SYSTEM_PROMPT,
            json.dumps(payload, default=str),
            max_tokens=700,
            temperature=0.1,
        )
    except Exception:
        logger.warning("hybrid_synthesis_llm_failed", exc_info=True)
        return None
    return answer.strip() or None


def choose_final_result(
    *,
    user_message: str,
    sql_result: dict[str, Any],
    rag_result: dict[str, Any],
) -> dict[str, Any]:
    sql_ok = not sql_result.get("error") and bool(sql_result.get("answer"))
    rag_ok = not rag_result.get("error") and bool(rag_result.get("answer"))

    if sql_ok and not rag_ok:
        return {
            **sql_result,
            "answer_source": "sql",
            "rag_thread_id": rag_result.get("thread_id"),
            "selection_reason": "rag_unavailable_sql_preserved",
        }

    if rag_ok and not sql_ok:
        return _rag_as_chat_result(rag_result, selection_reason="sql_unavailable_rag_selected")

    if not sql_ok and not rag_ok:
        return {
            **sql_result,
            "answer_source": "sql",
            "rag_thread_id": rag_result.get("thread_id"),
            "selection_reason": "both_unavailable_sql_error_returned",
        }

    decision = judge_answer_source(
        user_message=user_message,
        sql_result=sql_result,
        rag_result=rag_result,
    )
    if decision is None:
        logger.warning("hybrid_arbiter_failed; preserving current sql-first behavior")
        return {
            **sql_result,
            "answer_source": "sql",
            "rag_thread_id": rag_result.get("thread_id"),
            "selection_reason": "arbiter_failed_preserved_existing_sql_behavior",
        }

    source = decision["source"]
    reason = str(decision.get("reason") or "")
    if source == "rag":
        return _rag_as_chat_result(rag_result, selection_reason=reason)
    if source == "hybrid":
        return _hybrid_chat_result(sql_result, rag_result, user_message=user_message, selection_reason=reason)
    return {
        **sql_result,
        "answer_source": "sql",
        "rag_thread_id": rag_result.get("thread_id"),
        "selection_reason": reason,
    }


def run_chat_with_optional_rag(
    user_message: str,
    *,
    conversation_history: list[dict[str, Any]] | None,
    tenant: TenantSqlContext,
    module: str | None = None,
) -> dict[str, Any]:
    if not _rag_is_configured():
        return run_text_to_sql(
            user_message,
            conversation_history=conversation_history,
            tenant=tenant,
            module=module,
        )

    with ThreadPoolExecutor(max_workers=2) as executor:
        sql_future = executor.submit(_run_sql_safely, user_message, conversation_history, tenant, module)
        rag_future = executor.submit(_run_rag_safely, user_message, conversation_history)
        sql_result = sql_future.result()
        rag_result = rag_future.result()

    return choose_final_result(
        user_message=user_message,
        sql_result=sql_result,
        rag_result=rag_result,
    )
