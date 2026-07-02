"""
Text-to-SQL pipeline: rewrite → plan → resolve → generate → validate → execute → retry.
"""
from __future__ import annotations

import json
import logging
import re
import time
from decimal import Decimal
from typing import Any

from openai import AzureOpenAI, OpenAI

from app.config import get_settings
from app.db import execute_read_only
from app.presentation import build_presentation
from app.schema import (
    DEFAULT_MODULE,
    build_generator_prompt,
    build_planner_prompt,
    normalize_module,
    pattern_lookup_for_module,
    tables_for_module,
)
from app.sql_validate import validate_sql_allowlist
from app.tenant_db import TenantSqlContext, tenant_context_from_settings

logger = logging.getLogger(__name__)

try:  # CTE-aware outer-query row-limit rewriting (regex fallback if missing)
    import sqlglot as _sqlglot

    _HAS_SQLGLOT = True
except Exception:  # pragma: no cover - import guard
    _sqlglot = None  # type: ignore[assignment]
    _HAS_SQLGLOT = False


VizHint = str


def _error_presentation(message: str) -> dict[str, Any]:
    return {"version": 1, "blocks": [{"type": "narrative", "text": message}]}


def _redact_connection_string(connection_string: str) -> str:
    parts: list[str] = []
    for raw in (connection_string or "").split(";"):
        segment = raw.strip()
        if not segment:
            continue
        if "=" not in segment:
            parts.append(segment)
            continue
        key, _, value = segment.partition("=")
        key_clean = key.strip()
        key_norm = key_clean.lower().replace(" ", "")
        if key_norm in ("password", "pwd"):
            parts.append(f"{key_clean}=***")
        else:
            parts.append(f"{key_clean}={value.strip()}")
    return ";".join(parts) + (";" if parts else "")

ANSWER_SYSTEM_PROMPT = """You reply as a helpful colleague in plain, conversational English.
The user asked a question; you are given the rows that answer it (as JSON). Summarize what the data shows using the exact numbers, names, and dates from the data; do not invent values.
Rules:
- Do not mention SQL, queries, databases, tables, views, or technical retrieval.
- Do not start with phrases like "Returns" or "This query shows". Write as if you already know the answer.
- Usually one short paragraph; two only if the user clearly asked for several distinct facts.
- If many rows are shown but truncated, say there are more results and offer to narrow down if useful.
- If "Recent conversation" is provided, use it only to interpret follow-ups (e.g. "same for Germany"); still ground numbers only in the Data JSON."""

VIZ_HINT_SYSTEM_PROMPT = """You choose a preferred visualization for analytics results.
Return ONLY valid JSON: {"hint":"bar"|"timeline"|"none"}.
Rules:
- Choose "timeline" only if the user intent is trend/change over time.
- Choose "bar" only if the user intent is category/ranking comparison.
- Choose "none" for totals, single KPIs, or unclear intent.
- Do not add any keys besides "hint"."""

MODULE_CLASSIFIER_SYSTEM_PROMPT = """You route an analytics question to exactly ONE data module.

Modules:
- "p2p" (Procure-to-Pay): vendors / suppliers, vendor master data, purchase orders, goods \
receipts (GRN), supplier invoices, disbursements / payments TO vendors, accounts payable, \
three-way match, duplicate invoices or payments, vendor risk and vendor onboarding.
- "te" (Travel & Expense): employee expense reports, corporate-card / p-card transactions, \
merchants, reimbursements, mileage / car rental, per-diem, expense policy violations, employee \
(cardholder) spend.
- "o2c" (Order-to-Cash): customers / distributors, sales orders, order management, order \
fulfillment / deliveries, customer billing & invoices issued TO customers, accounts receivable, \
revenue collection, cash application, credit limits / credit exposure, collections, and \
payments RECEIVED FROM customers.

Disambiguation: the customer/sell-side (orders, receivables, collections, money coming IN) is \
"o2c"; the vendor/buy-side (purchasing, payables, money going OUT) is "p2p"; employee expense \
spend is "te".

Decide by the semantics of what is being asked, not by surface keywords. If the request is \
generic, mixed, or genuinely ambiguous, choose "p2p" (the primary, fully-built module).
Return only the tool call."""

ROUTE_UNDERSTANDING_SYSTEM_PROMPT = """You are a query-intent routing agent for enterprise analytics.
Understand the user's request semantically and produce a structured intent profile.
Rules:
- Do not rely on token matching; infer meaning from semantics.
- Keep labels concise but not restricted to predefined keyword classes.
- If unclear, note ambiguity and lower confidence."""

ROUTE_POLICY_SYSTEM_PROMPT = """You are a deterministic policy mapper for analytics UI routing.
Input includes user question, intent profile, and data shape summary.
Rules:
- Use semantic intent + user preference from intent profile, not raw keyword matching.
- When the user explicitly asks for a bar/column chart (e.g. "bar graph", "bar chart format"), set force_mode="bar" and viz_hint="bar" if their wording is unambiguous.
- Choose force_mode only when confidence is high and preference is explicit.
- For broad visualization preference without explicit chart wording, keep force_mode="auto" and set viz_hint accordingly.
- Prefer safe defaults: unknown or low confidence => force_mode="auto", viz_hint="none"."""

QUERY_STATE_SYSTEM_PROMPT = """You maintain compact structured state for an enterprise analytics chat.
Given the resolved user question, generated SQL, planner tables/patterns, and summary, describe what the query is trying to do.
Rules:
- Capture reusable semantic intent, not wording.
- Include only constraints that are explicit in the question or SQL.
- Keep values exactly as represented by the query; do not translate, normalize, or invent filter values.
- This state will be used to interpret follow-up requests like "same for last year" or "make it top 20"."""

SQL_REPAIR_USER_PROMPT = """Your previous response was invalid.
Return ONLY valid JSON with exactly two keys:
{"sql":"<single read-only SELECT query>","summary":"<short optional summary>"}
Do not include markdown fences or extra keys."""


# ---------------------------------------------------------------------------
# LLM client helpers
# ---------------------------------------------------------------------------

def _get_client():
    s = get_settings()
    # Bound every LLM call so a stalled request can't hang the synchronous
    # /api/chat handler for the SDK default of 600s + 2 retries.
    timeout = s.openai_timeout_seconds
    max_retries = s.openai_max_retries
    if s.use_azure_openai and s.azure_openai_endpoint and s.openai_api_key:
        return AzureOpenAI(
            api_key=s.openai_api_key,
            api_version=s.azure_openai_api_version,
            azure_endpoint=s.azure_openai_endpoint.rstrip("/"),
            timeout=timeout,
            max_retries=max_retries,
        )
    if s.openai_api_key:
        return OpenAI(api_key=s.openai_api_key, timeout=timeout, max_retries=max_retries)
    raise RuntimeError("OPENAI_API_KEY (and optionally Azure endpoint) must be set")


def _llm_call(
    system_prompt: str,
    user_content: str,
    max_tokens: int = 1024,
    temperature: float = 0.1,
) -> str:
    """Single LLM call helper. Returns the raw response text."""
    client = _get_client()
    s = get_settings()
    use_azure = bool(s.use_azure_openai and s.azure_openai_endpoint)
    deployment = s.azure_openai_deployment if use_azure else None
    model = deployment or "gpt-4o"

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]

    if deployment:
        resp = client.chat.completions.create(
            model=deployment,
            messages=messages,
            max_completion_tokens=max_tokens,
        )
    else:
        resp = client.chat.completions.create(
            model=model,
            messages=messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )
    return (resp.choices[0].message.content or "").strip()


def _llm_tool_call(
    system_prompt: str,
    user_content: str,
    *,
    tool_name: str,
    tool_description: str,
    tool_parameters: dict[str, Any],
    max_tokens: int = 512,
) -> dict[str, Any] | None:
    """Call model with required tool invocation and parse tool args."""
    client = _get_client()
    s = get_settings()
    use_azure = bool(s.use_azure_openai and s.azure_openai_endpoint)
    deployment = s.azure_openai_deployment if use_azure else None
    model = deployment or "gpt-4o"
    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": tool_name,
                "description": tool_description,
                "parameters": tool_parameters,
            },
        }
    ]
    try:
        if deployment:
            resp = client.chat.completions.create(
                model=deployment,
                messages=messages,
                tools=tools,
                tool_choice={"type": "function", "function": {"name": tool_name}},
                max_completion_tokens=max_tokens,
            )
        else:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                tools=tools,
                tool_choice={"type": "function", "function": {"name": tool_name}},
                temperature=0,
                max_tokens=max_tokens,
            )
    except Exception:
        logger.warning("llm_tool_call_failed tool=%s", tool_name, exc_info=True)
        return None
    message = resp.choices[0].message
    tool_calls = message.tool_calls or []
    if not tool_calls:
        logger.warning("llm_tool_call_missing tool=%s", tool_name)
        return None
    args_text = tool_calls[0].function.arguments or ""
    try:
        parsed = json.loads(args_text)
    except Exception:
        logger.warning("llm_tool_call_args_parse_failed tool=%s args=%r", tool_name, args_text[:300])
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_json_response(content: str) -> dict | None:
    """Parse a JSON object from LLM output, stripping optional markdown fences."""
    text = content.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


def _parse_sql_response(content: str) -> tuple[str | None, str | None]:
    """Extract sql and summary from the generator's JSON response."""
    data = _parse_json_response(content)
    if data is None:
        return None, None
    sql = data.get("sql") or data.get("SQL")
    summary = data.get("summary") or data.get("Summary") or ""
    return (sql.strip() if sql else None, summary.strip() or None)


def _latest_query_state(conversation_history: list[dict] | None) -> dict[str, Any] | None:
    if not conversation_history:
        return None
    for msg in reversed(conversation_history):
        if not isinstance(msg, dict):
            continue
        if msg.get("role") != "assistant":
            continue
        state = msg.get("query_state")
        if isinstance(state, dict):
            return state
    return None


def _query_state_prompt_block(conversation_history: list[dict] | None) -> str:
    state = _latest_query_state(conversation_history)
    if not state:
        return ""
    allowed_keys = (
        "resolved_question",
        "intent",
        "subject",
        "metric",
        "filters",
        "group_by",
        "order_by",
        "limit",
        "tables",
        "patterns",
        "summary",
        "sql",
    )
    compact = {k: state.get(k) for k in allowed_keys if state.get(k) not in (None, "", [], {})}
    try:
        return json.dumps(compact, default=str, ensure_ascii=False)
    except TypeError:
        return json.dumps({"unavailable": True})


def _build_fallback_query_state(
    *,
    original_message: str,
    resolved_message: str,
    tables: list[str],
    pattern_ids: list[str],
    sql: str | None,
    summary: str | None,
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    first_row = (rows or [{}])[0] if rows else {}
    return {
        "version": 1,
        "original_question": original_message,
        "resolved_question": resolved_message,
        "intent": "",
        "subject": "",
        "metric": "",
        "filters": [],
        "group_by": [],
        "order_by": [],
        "limit": _extract_top_limit(sql or "") if sql else None,
        "tables": tables,
        "patterns": pattern_ids,
        "summary": summary or "",
        "sql": sql,
        "result_shape": {
            "row_count": len(rows or []),
            "columns": list(first_row.keys()) if isinstance(first_row, dict) else [],
        },
    }


def infer_query_state(
    *,
    original_message: str,
    resolved_message: str,
    tables: list[str],
    pattern_ids: list[str],
    sql: str | None,
    summary: str | None,
    rows: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    fallback = _build_fallback_query_state(
        original_message=original_message,
        resolved_message=resolved_message,
        tables=tables,
        pattern_ids=pattern_ids,
        sql=sql,
        summary=summary,
        rows=rows,
    )
    if not sql:
        return fallback

    payload = {
        "original_question": original_message,
        "resolved_question": resolved_message,
        "planner": {"tables": tables, "patterns": pattern_ids},
        "sql": sql,
        "summary": summary or "",
    }
    parsed = _llm_tool_call(
        QUERY_STATE_SYSTEM_PROMPT,
        json.dumps(payload, default=str, ensure_ascii=False),
        tool_name="record_query_state",
        tool_description="Record compact reusable semantic state for the analytics query.",
        tool_parameters={
            "type": "object",
            "properties": {
                "intent": {"type": "string"},
                "subject": {"type": "string"},
                "metric": {"type": "string"},
                "filters": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "field": {"type": "string"},
                            "operator": {"type": "string"},
                            "value": {"type": "string"},
                        },
                        "required": ["field", "operator", "value"],
                        "additionalProperties": False,
                    },
                },
                "group_by": {"type": "array", "items": {"type": "string"}},
                "order_by": {"type": "array", "items": {"type": "string"}},
                "limit": {
                    "type": "integer",
                    "description": "Explicit row/ranking limit. Use 0 when there is no explicit limit.",
                },
                "time_context": {"type": "string"},
                "followup_summary": {"type": "string"},
            },
            "required": [
                "intent",
                "subject",
                "metric",
                "filters",
                "group_by",
                "order_by",
                "limit",
                "time_context",
                "followup_summary",
            ],
            "additionalProperties": False,
        },
        max_tokens=384,
    )
    if not isinstance(parsed, dict):
        return fallback

    state = dict(fallback)
    for key in (
        "intent",
        "subject",
        "metric",
        "filters",
        "group_by",
        "order_by",
        "limit",
        "time_context",
        "followup_summary",
    ):
        state[key] = parsed.get(key)
    if state.get("limit") == 0:
        state["limit"] = None
    return state


def _summarize_rows_for_viz_hint(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not rows:
        return {"row_count": 0, "columns": [], "sample_rows": []}
    first = rows[0]
    columns: list[dict[str, str]] = []
    for key in first.keys():
        value = first.get(key)
        columns.append({"name": str(key), "python_type": type(value).__name__})
    return {
        "row_count": len(rows),
        "columns": columns,
        "sample_rows": rows[:5],
    }


def suggest_visualization_hint(user_message: str, rows: list[dict[str, Any]]) -> VizHint:
    if not rows:
        return "none"
    payload = {
        "question": (user_message or "").strip(),
        "data_shape": _summarize_rows_for_viz_hint(rows),
    }
    try:
        raw = _llm_call(
            VIZ_HINT_SYSTEM_PROMPT,
            json.dumps(payload, default=str),
            max_tokens=64,
            temperature=0,
        )
    except Exception:
        logger.warning("viz_hint_call_failed, defaulting to none", exc_info=True)
        return "none"
    parsed = _parse_json_response(raw)
    if not isinstance(parsed, dict):
        logger.warning("viz_hint_parse_failed response=%r", raw[:200])
        return "none"
    hint = parsed.get("hint")
    if hint in ("bar", "timeline", "none"):
        return hint
    logger.warning("viz_hint_invalid value=%r", hint)
    return "none"


def infer_user_presentation_intent(user_message: str) -> tuple[dict[str, Any], str, float]:
    msg = (user_message or "").strip()
    if not msg:
        profile = {
            "task_type": "unspecified",
            "analytic_goal": "",
            "response_preference": "",
            "entities": [],
            "constraints": [],
            "ambiguities": ["empty request"],
            "confidence": 0.0,
        }
        return profile, "unspecified", 0.0
    parsed = _llm_tool_call(
        ROUTE_UNDERSTANDING_SYSTEM_PROMPT,
        json.dumps({"question": msg}, default=str),
        tool_name="route_understanding",
        tool_description="Return semantic intent profile for analytics routing.",
        tool_parameters={
            "type": "object",
            "properties": {
                "intent_profile": {
                    "type": "object",
                    "properties": {
                        "task_type": {"type": "string"},
                        "analytic_goal": {"type": "string"},
                        "response_preference": {"type": "string"},
                        "entities": {"type": "array", "items": {"type": "string"}},
                        "constraints": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {"name": {"type": "string"}, "value": {"type": "string"}},
                                "required": ["name", "value"],
                                "additionalProperties": False,
                            },
                        },
                        "ambiguities": {"type": "array", "items": {"type": "string"}},
                        "confidence": {"type": "number"},
                    },
                    "required": [
                        "task_type",
                        "analytic_goal",
                        "response_preference",
                        "entities",
                        "constraints",
                        "ambiguities",
                        "confidence",
                    ],
                    "additionalProperties": False,
                }
            },
            "required": ["intent_profile"],
            "additionalProperties": False,
        },
        max_tokens=256,
    )
    if not isinstance(parsed, dict):
        logger.warning("presentation_intent_call_failed, defaulting to auto")
        profile = {
            "task_type": "unclassified",
            "analytic_goal": "",
            "response_preference": "",
            "entities": [],
            "constraints": [],
            "ambiguities": ["intent call failed"],
            "confidence": 0.0,
        }
        return profile, "unclassified", 0.0
    profile = parsed.get("intent_profile")
    if not isinstance(profile, dict):
        logger.warning("presentation_intent_invalid_profile response=%r", str(parsed)[:200])
        profile = {
            "task_type": "unclassified",
            "analytic_goal": "",
            "response_preference": "",
            "entities": [],
            "constraints": [],
            "ambiguities": ["missing intent_profile"],
            "confidence": 0.0,
        }
    intent = profile.get("task_type")
    confidence_raw = profile.get("confidence")
    confidence = 0.0
    if isinstance(confidence_raw, (int, float)):
        confidence = max(0.0, min(1.0, float(confidence_raw)))
    if not isinstance(intent, str) or not intent.strip():
        intent = "unclassified"
    profile["confidence"] = confidence
    return profile, intent.strip().lower()[:40], confidence


# ---------------------------------------------------------------------------
# Query rewriter  (unchanged logic)
# ---------------------------------------------------------------------------

REWRITE_SYSTEM_PROMPT = """\
You are a query rewriter for a data analytics chatbot.
Given a conversation history and the user's latest message, rewrite the latest message into a single, fully self-contained question.
Resolve ALL pronouns, demonstratives, and implicit references using conversation context.
Include specific entity identifiers (e.g. vendor IDs, years, country names) from the conversation when the user refers to them implicitly.
If structured query state is provided, treat it as the authoritative description of the previous analytical request.
For follow-ups that change only one dimension, filter, limit, time period, presentation, or comparison target, preserve all other analytical choices from that structured state.

If the latest message is already self-contained, return it unchanged.
Output ONLY the rewritten question - no explanation, no quotes."""


def rewrite_followup(
    user_message: str,
    conversation_history: list[dict],
) -> str:
    """Resolve contextual references in a follow-up into a self-contained question."""
    if not conversation_history:
        return user_message

    history_lines: list[str] = []
    for m in conversation_history[-6:]:
        role = m.get("role", "")
        content = (m.get("content") or "").strip()
        if role in ("user", "assistant") and content:
            cap = 1200 if role == "assistant" else 800
            if len(content) > cap:
                content = content[:cap] + "..."
            history_lines.append(f"{role}: {content}")

    if not history_lines:
        return user_message

    state_block = _query_state_prompt_block(conversation_history)
    state_section = ""
    if state_block:
        state_section = f"Structured state from the previous analytical answer:\n{state_block}\n\n"

    user_content = (
        state_section
        + "Conversation so far:\n"
        + "\n\n".join(history_lines)
        + f"\n\nLatest user message:\n{user_message}"
    )

    try:
        rewritten = _llm_call(REWRITE_SYSTEM_PROMPT, user_content, max_tokens=200, temperature=0)
        if rewritten:
            return rewritten
    except Exception:
        logger.warning("query_rewrite_failed, falling back to original message", exc_info=True)

    return user_message


# ---------------------------------------------------------------------------
# Module router - choose P2P vs T&E schema (semantic, not keyword matching)
# ---------------------------------------------------------------------------

def classify_module(user_message: str) -> str:
    """Classify a question into the 'p2p', 'te', or 'o2c' schema module.

    Uses a semantic LLM tool call (no keyword matching). Defaults to the primary
    module (P2P) when the classifier is unavailable or returns nothing usable.
    """
    msg = (user_message or "").strip()
    if not msg:
        return DEFAULT_MODULE
    parsed = _llm_tool_call(
        MODULE_CLASSIFIER_SYSTEM_PROMPT,
        json.dumps({"question": msg}, default=str),
        tool_name="route_module",
        tool_description="Route the analytics question to the p2p, te, or o2c data module.",
        tool_parameters={
            "type": "object",
            "properties": {
                "module": {"type": "string", "enum": ["p2p", "te", "o2c"]},
                "confidence": {"type": "number"},
                "reason": {"type": "string"},
            },
            "required": ["module", "confidence", "reason"],
            "additionalProperties": False,
        },
        max_tokens=120,
    )
    if not isinstance(parsed, dict):
        logger.warning("module_classify_failed, defaulting to %s", DEFAULT_MODULE)
        return DEFAULT_MODULE
    module = normalize_module(parsed.get("module")) or DEFAULT_MODULE
    logger.info(
        "module_classified module=%s confidence=%s reason=%r",
        module, parsed.get("confidence"), str(parsed.get("reason"))[:160],
    )
    return module


def resolve_effective_module(requested_module: str | None, resolved_message: str) -> str:
    """Honor an explicit request module; otherwise classify semantically."""
    explicit = normalize_module(requested_module)
    if explicit is not None:
        logger.info("module_selected source=request module=%s", explicit)
        return explicit
    return classify_module(resolved_message)


# ---------------------------------------------------------------------------
# Step 1: Planner - identify tables + patterns
# ---------------------------------------------------------------------------

def plan_query(
    user_message: str,
    catalog: str,
    schema: str,
    module: str | None = None,
) -> dict[str, Any]:
    """Call the planner LLM to determine which tables and patterns are relevant.

    Tables and patterns are scoped to the routed module's schema. Falls back to
    all of that module's tables with no patterns on any failure.
    """
    module_tables = tables_for_module(module)
    module_lookup = pattern_lookup_for_module(module)
    fallback: dict[str, Any] = {
        "tables": list(module_tables.keys()),
        "patterns": [],
    }

    planner_prompt = build_planner_prompt(catalog, schema, module=module)
    try:
        raw = _llm_call(planner_prompt, user_message, max_tokens=256, temperature=0)
        logger.info("planner_raw_response response=%r", raw[:500])
    except Exception:
        logger.warning("planner_call_failed, using fallback", exc_info=True)
        return fallback

    parsed = _parse_json_response(raw)
    if parsed is None:
        logger.warning("planner_json_parse_failed response=%r", raw[:500])
        return fallback

    tables = parsed.get("tables")
    patterns = parsed.get("patterns")

    if not isinstance(tables, list) or not tables:
        logger.warning("planner_no_tables, using fallback")
        return fallback

    valid_tables: list[str] = []
    for t in tables:
        if isinstance(t, str) and t in module_tables:
            valid_tables.append(t)
    if not valid_tables:
        logger.warning("planner_invalid_tables tables=%r, using fallback", tables)
        return fallback

    valid_patterns: list[str] = []
    if isinstance(patterns, list):
        for p in patterns:
            if isinstance(p, str) and p in module_lookup:
                valid_patterns.append(p)

    return {"tables": valid_tables, "patterns": valid_patterns}


# ---------------------------------------------------------------------------
# Metadata resolver - pure Python lookup, no LLM call
# ---------------------------------------------------------------------------

def resolve_patterns(pattern_ids: list[str], module: str | None = None) -> list[dict[str, Any]]:
    """Look up operational metadata for each pattern ID from the routed module."""
    module_lookup = pattern_lookup_for_module(module)
    resolved: list[dict[str, Any]] = []
    for pid in pattern_ids:
        entry = module_lookup.get(pid)
        if entry is None:
            logger.warning("pattern_not_found id=%s", pid)
            continue
        resolved.append({"pattern_id": pid, **entry})
    return resolved


# ---------------------------------------------------------------------------
# Step 2: SQL Generator
# ---------------------------------------------------------------------------

def generate_sql(
    user_message: str,
    system_prompt: str,
    conversation_history: list[dict] | None = None,
) -> tuple[str | None, str | None, str | None, str]:
    """Call the SQL generator LLM. Returns (sql, summary, error, raw_content)."""
    client = _get_client()
    s = get_settings()
    use_azure = bool(s.use_azure_openai and s.azure_openai_endpoint)
    deployment = s.azure_openai_deployment if use_azure else None
    model = deployment or "gpt-4o"

    messages: list[dict[str, str]] = [{"role": "system", "content": system_prompt}]
    state_block = _query_state_prompt_block(conversation_history)
    if state_block:
        messages.append(
            {
                "role": "system",
                "content": (
                    "Structured context from the previous analytical answer follows as JSON. "
                    "Use it to interpret follow-ups. If the user only changes one part of the "
                    "request, preserve the previous metric, grouping, filters, tables, and "
                    f"ordering unless the user explicitly changes them:\n{state_block}"
                ),
            }
        )
    if conversation_history:
        for msg in conversation_history[-20:]:
            role = msg.get("role", "user")
            content = msg.get("content", "")
            if role in ("user", "assistant") and content:
                messages.append({"role": role, "content": content})
    messages.append({"role": "user", "content": user_message})

    try:
        if deployment:
            resp = client.chat.completions.create(
                model=deployment,
                messages=messages,
                max_completion_tokens=1024,
            )
        else:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.1,
            )
        content = (resp.choices[0].message.content or "").strip()
    except Exception as e:
        return None, None, str(e), ""

    sql, summary = _parse_sql_response(content)
    if not sql:
        return None, None, "Could not parse SQL from model response.", content
    return sql, summary, None, content


def _attempt_sql_repair(
    user_message: str,
    system_prompt: str,
    conversation_history: list[dict] | None,
    invalid_response: str,
) -> tuple[str | None, str | None, str | None]:
    repair_user = (
        f"{SQL_REPAIR_USER_PROMPT}\n\n"
        f"Original user question:\n{user_message}\n\n"
        f"Previous invalid response:\n{(invalid_response or '')[:1200]}"
    )
    sql, summary, err, _ = generate_sql(repair_user, system_prompt, conversation_history)
    return sql, summary, err


# ---------------------------------------------------------------------------
# Logging helper
# ---------------------------------------------------------------------------

def _log_sql_line(event: str, sql: str | None, **kwargs: object) -> None:
    if not get_settings().log_sql:
        return
    if not sql:
        return
    one_line = " ".join(sql.split())
    if kwargs:
        suffix = " " + " ".join(f"{k}={v!r}" for k, v in kwargs.items())
    else:
        suffix = ""
    logger.info("%s%s sql=%s", event, suffix, one_line)


# ---------------------------------------------------------------------------
# Conversational answer formatter
# ---------------------------------------------------------------------------

def format_answer_conversational(
    user_message: str,
    rows: list[dict],
    conversation_history: list[dict] | None = None,
) -> str:
    msg = (user_message or "").strip()
    if not rows:
        return (
            "I checked the data, but nothing came back for that - "
            "you might try rephrasing or narrowing the question."
        )
    client = _get_client()
    s = get_settings()
    use_azure = bool(s.use_azure_openai and s.azure_openai_endpoint)
    deployment = s.azure_openai_deployment if use_azure else None
    model = deployment or "gpt-4o"

    max_rows = 60
    sample = rows[:max_rows]
    payload: dict = {
        "row_count": len(rows),
        "sample_rows": sample,
    }
    if len(rows) > max_rows:
        payload["note"] = f"Only the first {max_rows} rows are included; total rows: {len(rows)}."

    try:
        payload_json = json.dumps(payload, default=str)
    except TypeError:
        payload_json = json.dumps(
            [{"_error": "Could not serialize rows"}],
            default=str,
        )

    context_lines: list[str] = []
    if conversation_history:
        for m in conversation_history[-8:]:
            r = m.get("role", "")
            c = (m.get("content") or "").strip()
            if r not in ("user", "assistant") or not c:
                continue
            cap = 1200 if r == "assistant" else 800
            if len(c) > cap:
                c = c[:cap] + "..."
            context_lines.append(f"{r}: {c}")
    context_block = ""
    if context_lines:
        context_block = "\n\nRecent conversation:\n" + "\n\n".join(context_lines)

    messages = [
        {"role": "system", "content": ANSWER_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": f"User question:\n{msg}{context_block}\n\nData (JSON):\n{payload_json}",
        },
    ]
    try:
        if deployment:
            resp = client.chat.completions.create(
                model=deployment,
                messages=messages,
                max_completion_tokens=512,
            )
        else:
            resp = client.chat.completions.create(
                model=model,
                messages=messages,
                temperature=0.3,
                max_tokens=512,
            )
        text = (resp.choices[0].message.content or "").strip()
        if text:
            return text
    except Exception:
        pass

    if len(rows) == 1 and len(rows[0]) == 1:
        key, val = next(iter(rows[0].items()))
        return f"**{key}** is {val}."
    if len(rows) <= 5:
        lines = []
        for i, row in enumerate(rows, 1):
            parts = [f"{k}: {v}" for k, v in row.items() if v is not None]
            lines.append(f"{i}. " + ", ".join(parts) if parts else f"{i}. (empty row)")
        return "Here's what I found:\n\n" + "\n".join(lines)
    return f"I found **{len(rows)}** matching rows. Ask if you want a specific slice or ranking."


# ---------------------------------------------------------------------------
# Answer grounding (hallucination guard)
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def _collect_numeric_values(rows: list[dict] | None) -> set[float]:
    vals: set[float] = set()
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        for v in row.values():
            if isinstance(v, bool):
                continue
            if isinstance(v, (int, float)):
                vals.add(round(float(v), 2))
            elif isinstance(v, Decimal):
                vals.add(round(float(v), 2))
            else:
                s = str(v).replace(",", "").strip().lstrip("$")
                try:
                    vals.add(round(float(s), 2))
                except (ValueError, TypeError):
                    pass
    vals.add(float(len(rows or [])))  # row counts are legitimately mentioned
    return vals


def check_answer_grounding(answer: str | None, rows: list[dict] | None) -> tuple[bool, list[str]]:
    """Heuristic hallucination guard.

    Flags *significant* numbers (magnitude >= 1000, excluding 4-digit years) that
    appear in the natural-language answer but cannot be matched to any value in the
    result rows. This is a SOFT diagnostic signal (logged, surfaced in the payload)
    — NOT a hard gate, because rounding and derived figures can legitimately differ.
    """
    if not answer or not rows:
        return True, []
    data_vals = _collect_numeric_values(rows)
    if not data_vals:
        return True, []
    unverified: list[str] = []
    for token in _NUM_RE.findall(answer):
        raw = token.replace(",", "")
        try:
            num = float(raw)
        except ValueError:
            continue
        if abs(num) < 1000:
            continue  # ignore small counts / top-N / scaled-word ("18.66 million")
        if num == int(num) and 1900 <= num <= 2100:
            continue  # ignore plausible years
        if any(abs(num - dv) <= max(1.0, abs(dv) * 0.01) for dv in data_vals):
            continue
        if any(abs(round(num) - round(dv)) <= 1 for dv in data_vals):
            continue
        unverified.append(token)
    return (len(unverified) == 0), unverified


# ---------------------------------------------------------------------------
# Structural guardrails
# ---------------------------------------------------------------------------

_SELECT_TOP_RE = re.compile(
    r"^\s*SELECT\s+(DISTINCT\s+)?TOP\s*(?:\(\s*(\d+)\s*\)|(\d+))\s+",
    re.IGNORECASE,
)


def _check_pattern_usage(sql: str, pattern_ids: list[str]) -> None:
    """Log whether the SQL references any of the planner-selected patterns.

    Soft check only - patterns may be unpopulated in the dataset, so the
    generator is allowed to answer from business columns alone.
    """
    if not pattern_ids:
        return

    sql_upper = sql.upper()
    for pid in pattern_ids:
        if pid.upper() in sql_upper:
            logger.info("guardrail_pattern_used id=%s", pid)
            return

    logger.info(
        "guardrail_pattern_not_used planned=%r - generator answered from business columns",
        pattern_ids,
    )


def _check_extra_tables(sql: str, planned_tables: list[str], schema_name: str) -> None:
    """Log a warning if the SQL references tables the planner did not select."""
    table_re = re.compile(
        rf"\[{re.escape(schema_name)}\]\.\[(\w+)\]",
        re.IGNORECASE,
    )
    found = {m.group(1) for m in table_re.finditer(sql)}
    planned_set = {t.lower() for t in planned_tables}
    for tbl in found:
        if tbl.lower() not in planned_set:
            logger.warning(
                "guardrail_extra_table table=%s not in planner selection %r",
                tbl,
                planned_tables,
            )


def _extract_top_limit(sql: str) -> int | None:
    """Row limit (T-SQL ``TOP n``) on the OUTER query, or None.

    CTE-aware: a leading ``WITH`` no longer hides the outer ``TOP`` (the inner
    CTE's own ``TOP`` is correctly ignored). Falls back to the bare-SELECT regex
    when sqlglot is unavailable or cannot parse the statement.
    """
    if _HAS_SQLGLOT and sql:
        try:
            parsed = _sqlglot.parse_one(sql, read="tsql")
            limit = parsed.args.get("limit") if parsed is not None else None
            if limit is not None and limit.expression is not None:
                return int(limit.expression.name)
            return None
        except Exception:
            pass  # fall through to regex
    m = _SELECT_TOP_RE.match(sql)
    if not m:
        return None
    raw = m.group(2) or m.group(3)
    if not raw:
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _strip_outer_top(sql: str) -> str:
    """Remove the OUTER query's ``TOP`` (keeps any ``TOP`` inside CTE bodies)."""
    if _HAS_SQLGLOT and sql:
        try:
            parsed = _sqlglot.parse_one(sql, read="tsql")
            if parsed is not None:
                if parsed.args.get("limit") is None:
                    return sql
                parsed.set("limit", None)
                return parsed.sql(dialect="tsql")
        except Exception:
            pass  # fall through to regex
    return _SELECT_TOP_RE.sub(lambda m: f"SELECT {m.group(1) or ''}", sql, count=1)


def _inject_outer_top(sql: str, limit: int) -> str:
    """Apply ``TOP (limit)`` to the OUTER query (works for CTE statements too)."""
    if _HAS_SQLGLOT and sql:
        try:
            parsed = _sqlglot.parse_one(sql, read="tsql")
            if parsed is not None:
                return parsed.limit(limit).sql(dialect="tsql")
        except Exception:
            pass  # fall through to regex
    m = re.match(r"^\s*SELECT\s+(DISTINCT\s+)?", sql, re.IGNORECASE)
    if not m:
        return sql
    distinct = m.group(1) or ""
    prefix_len = m.end()
    return f"{sql[: m.start()]}SELECT {distinct}TOP ({limit}) {sql[prefix_len:]}"


def _build_export_metadata(
    sql: str,
    rows: list[dict[str, Any]],
    tenant: TenantSqlContext,
) -> dict[str, Any] | None:
    top_limit = _extract_top_limit(sql)
    if top_limit is None:
        return None

    export_sql = _strip_outer_top(sql)
    probe_sql = _inject_outer_top(export_sql, top_limit + 1)
    has_more = False
    try:
        probe_rows = execute_read_only(
            probe_sql,
            connection_string=tenant.connection_string,
            max_rows=top_limit + 1,
        )
        has_more = len(probe_rows) > top_limit
    except Exception:
        logger.warning("export_probe_failed sql=%s", " ".join(probe_sql.split()), exc_info=True)

    return {
        "can_export_all": has_more,
        "has_more": has_more,
        "preview_count": len(rows),
        "preview_limit": top_limit,
        "export_sql": export_sql,
    }


def _explicit_bar_chart_requested(message: str) -> bool:
    """True when the user clearly asked for a bar/column-style chart (not keyword-only heuristics for all 'bar' tokens)."""
    text = (message or "").strip().lower()
    if not text:
        return False
    patterns = (
        r"\bbar\s+(graph|chart|plot|diagram|visuali[sz]ation|format)\b",
        r"\b(column|histogram)\s+chart\b",
        r"\bchart\s+type\s*[:=]?\s*bar\b",
        r"\bas\s+a\s+bar\s+chart\b",
        r"\bin\s+bar\s+chart\b",
        r"\bvertical\s+bar\b",
    )
    return any(re.search(p, text) for p in patterns)


def _merge_explicit_bar_chart_policy(
    user_message: str,
    viz_hint: str,
    force_mode: str,
) -> tuple[str, str]:
    """Override LLM policy when the user explicitly requested a bar chart (handles tool failures and conservative models)."""
    if not _explicit_bar_chart_requested(user_message):
        return viz_hint, force_mode
    return "bar", "bar"


def _sql_preflight_check(sql: str | None) -> tuple[bool, str | None]:
    if not sql or not sql.strip():
        return False, "SQL is empty."
    text = sql.strip()
    # Allow a leading CTE (WITH ... SELECT) in addition to a bare SELECT. CTEs
    # are read-only; any write inside one is still caught by the forbidden
    # keyword scan below and by validate_sql_allowlist.
    if not re.match(r"^\s*(?:SELECT|WITH)\b", text, re.IGNORECASE):
        return False, "Only SELECT statements are allowed."
    if ";" in text[:-1]:
        return False, "Multiple SQL statements are not allowed."
    if re.search(r"\b(INSERT|UPDATE|DELETE|DROP|ALTER|CREATE|TRUNCATE|MERGE|EXEC)\b", text, re.IGNORECASE):
        return False, "SQL contains forbidden write/admin keywords."
    return True, None


def _derive_viz_decision_reason(
    viz_hint: VizHint,
    presentation: dict[str, Any],
    *,
    intent_label: str = "unclassified",
    intent_confidence: float = 0.0,
) -> str:
    blocks = presentation.get("blocks")
    if not isinstance(blocks, list):
        return "no_blocks"
    rendered_type: str | None = None
    for block in blocks:
        if isinstance(block, dict):
            block_type = block.get("type")
            if isinstance(block_type, str) and block_type != "narrative":
                rendered_type = block_type
                break
    if rendered_type is None:
        return f"intent={intent_label}; confidence={intent_confidence:.2f}; hint={viz_hint}; rendered=narrative_only"
    if viz_hint == "none":
        return f"intent={intent_label}; confidence={intent_confidence:.2f}; hint=none; rendered={rendered_type}; reason=no_visual_hint"
    if viz_hint == "timeline" and rendered_type == "timeline":
        return f"intent={intent_label}; confidence={intent_confidence:.2f}; hint=timeline; rendered=timeline; reason=compatible"
    if viz_hint == "bar" and rendered_type == "chart_bar":
        return f"intent={intent_label}; confidence={intent_confidence:.2f}; hint=bar; rendered=chart_bar; reason=compatible"
    return f"intent={intent_label}; confidence={intent_confidence:.2f}; hint={viz_hint}; rendered={rendered_type}; reason=fallback_incompatible_or_not_selected"


def _resolve_viz_policy(
    user_message: str,
    rows: list[dict[str, Any]],
) -> tuple[VizHint, str, str, float]:
    intent_profile, intent_label, confidence = infer_user_presentation_intent(user_message)
    data_shape = _summarize_rows_for_viz_hint(rows)
    payload = {
        "question": user_message,
        "intent_profile": intent_profile,
        "data_shape": data_shape,
    }
    parsed = _llm_tool_call(
        ROUTE_POLICY_SYSTEM_PROMPT,
        json.dumps(payload, default=str),
        tool_name="route_policy",
        tool_description="Map semantic intent to safe presentation policy controls.",
        tool_parameters={
            "type": "object",
            "properties": {
                "force_mode": {"type": "string", "enum": ["auto", "table", "bar", "timeline"]},
                "viz_hint": {"type": "string", "enum": ["none", "bar", "timeline"]},
                "policy_reason": {"type": "string"},
            },
            "required": ["force_mode", "viz_hint", "policy_reason"],
            "additionalProperties": False,
        },
        max_tokens=96,
    )
    if not isinstance(parsed, dict):
        logger.warning("route_policy_call_failed, defaulting to safe auto")
        viz_hint, force_mode = "none", "auto"
    else:
        force_mode = parsed.get("force_mode")
        viz_hint = parsed.get("viz_hint")
        if force_mode not in ("auto", "table", "bar", "timeline"):
            force_mode = "auto"
        if viz_hint not in ("none", "bar", "timeline"):
            viz_hint = "none"
    viz_hint, force_mode = _merge_explicit_bar_chart_policy(user_message, viz_hint, force_mode)
    return viz_hint, force_mode, intent_label, confidence


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def run_text_to_sql(
    user_message: str,
    conversation_history: list[dict] | None = None,
    retry_once_on_db_error: bool = True,
    *,
    tenant: TenantSqlContext | None = None,
    module: str | None = None,
) -> dict:
    """Full pipeline: route → rewrite → plan → resolve → generate → validate → execute → retry.

    ``module`` is an optional explicit P2P/T&E/O2C selection from the request; when
    omitted the question is routed semantically. Returns dict with keys:
    answer, presentation, sql, data, error.
    """
    hist = conversation_history or []
    t = tenant if tenant is not None else tenant_context_from_settings()
    redacted_connection_string = _redact_connection_string(t.connection_string)

    pipeline_start = time.monotonic()
    timings: dict[str, int] = {}

    # 1. Rewrite follow-up into self-contained question
    _t = time.monotonic()
    resolved_message = rewrite_followup(user_message, hist)
    timings["rewrite_ms"] = round((time.monotonic() - _t) * 1000)
    logger.info("query_rewrite original=%r resolved=%r", user_message, resolved_message)

    # 1b. Route to the P2P / T&E / O2C schema module (explicit request wins, else semantic)
    _t = time.monotonic()
    effective_module = resolve_effective_module(module, resolved_message)
    timings["route_ms"] = round((time.monotonic() - _t) * 1000)
    logger.info("module_route effective_module=%s", effective_module)

    # 2. Planner: identify tables + patterns (scoped to the routed module)
    _t = time.monotonic()
    plan = plan_query(resolved_message, t.catalog, t.schema, module=effective_module)
    timings["plan_ms"] = round((time.monotonic() - _t) * 1000)
    tables: list[str] = plan["tables"]
    pattern_ids: list[str] = plan["patterns"]
    logger.info("planner_result module=%s tables=%r patterns=%r", effective_module, tables, pattern_ids)

    # 3. Resolve pattern metadata (from the routed module)
    resolved_patterns = resolve_patterns(pattern_ids, module=effective_module)
    if resolved_patterns:
        logger.info(
            "patterns_resolved count=%d ids=%r",
            len(resolved_patterns),
            [rp["pattern_id"] for rp in resolved_patterns],
        )

    # 4. Build focused generator prompt (scoped to the routed module's schema)
    gen_prompt = build_generator_prompt(tables, resolved_patterns, t.catalog, t.schema, module=effective_module)

    # 5. Generate SQL
    _t = time.monotonic()
    sql, summary, gen_error, raw_gen_output = generate_sql(resolved_message, gen_prompt, hist)
    timings["gen_ms"] = round((time.monotonic() - _t) * 1000)
    if gen_error:
        logger.warning("sql_generate_failed error=%r raw=%r", gen_error, (raw_gen_output or "")[:500])
        if gen_error == "Could not parse SQL from model response.":
            sql_repair, summary_repair, repair_err = _attempt_sql_repair(
                resolved_message,
                gen_prompt,
                hist,
                raw_gen_output,
            )
            if repair_err is None and sql_repair:
                sql = sql_repair
                summary = summary_repair
                gen_error = None
                logger.info("sql_parse_recovered_via_repair")
            else:
                msg = "Could not generate a valid SQL statement. Please rephrase the request."
                return {
                    "answer": None,
                    "presentation": _error_presentation(msg),
                    "sql": None,
                    "export": None,
                    "data": None,
                    "error": msg,
                    "error_code": "NO_VALID_SQL",
                    "connection_string_used": redacted_connection_string,
                    "viz_decision_reason": "not_applicable:error_before_presentation",
                }
        else:
            logger.warning("sql_generate_failed_non_parse error=%r", gen_error)
            return {
                "answer": None,
                "presentation": _error_presentation(gen_error),
                "sql": None,
                "export": None,
                "data": None,
                "error": gen_error,
                "error_code": "SQL_GENERATION_FAILED",
                "connection_string_used": redacted_connection_string,
                "viz_decision_reason": "not_applicable:error_before_presentation",
            }

    ok_preflight, preflight_err = _sql_preflight_check(sql)
    if not ok_preflight:
        msg = f"Validation: {preflight_err}"
        logger.warning("sql_preflight_failed error=%r sql=%s", preflight_err, " ".join((sql or "").split()))
        return {
            "answer": None,
            "presentation": _error_presentation(msg),
            "sql": sql,
            "export": None,
            "data": None,
            "error": msg,
            "error_code": "SQL_PREFLIGHT_FAILED",
            "connection_string_used": redacted_connection_string,
            "viz_decision_reason": "not_applicable:error_before_presentation",
        }

    _log_sql_line("sql_candidate", sql)

    # 5b. Guardrails - soft pattern usage check + extra table check
    _check_extra_tables(sql, tables, t.schema)
    _check_pattern_usage(sql, pattern_ids)

    # 6. Validate (hard per-module table + column lock)
    ok, err = validate_sql_allowlist(sql, t.catalog, t.schema, module=effective_module)
    if not ok:
        logger.warning("sql_validation_failed error=%r sql=%s", err, " ".join((sql or "").split()))
        msg = f"Validation: {err}"
        return {
            "answer": None,
            "presentation": _error_presentation(msg),
            "sql": sql,
            "export": None,
            "data": None,
            "error": msg,
            "error_code": "SQL_VALIDATION_FAILED",
            "connection_string_used": redacted_connection_string,
            "viz_decision_reason": "not_applicable:validation_failed",
        }

    # 7. Execute
    _t = time.monotonic()
    try:
        rows = execute_read_only(sql, connection_string=t.connection_string)
        timings["exec_ms"] = round((time.monotonic() - _t) * 1000)
    except Exception as e:
        db_error = str(e)
        logger.warning(
            "sql_execute_failed attempt=1 error=%r sql=%s",
            db_error,
            " ".join((sql or "").split()),
        )
        if retry_once_on_db_error:
            retry_history = hist + [
                {"role": "user", "content": resolved_message},
                {"role": "assistant", "content": json.dumps({"sql": sql, "summary": summary or ""})},
            ]
            retry_user = (
                f"The previous SQL failed with error: {db_error}. "
                "Please correct the SQL and respond with the same JSON format (sql and summary)."
            )
            sql2, summary2, gen_error2, _ = generate_sql(retry_user, gen_prompt, retry_history)
            if gen_error2:
                msg = f"Execution failed: {db_error}. Retry failed: {gen_error2}"
                return {
                    "answer": None,
                    "presentation": _error_presentation(msg),
                    "sql": sql,
                    "export": None,
                    "data": None,
                    "error": msg,
                    "error_code": "SQL_RETRY_GENERATION_FAILED",
                    "connection_string_used": redacted_connection_string,
                }
            ok2_preflight, err2_preflight = _sql_preflight_check(sql2)
            if not ok2_preflight:
                msg = f"Execution failed: {db_error}. Corrected SQL preflight failed: {err2_preflight}"
                return {
                    "answer": None,
                    "presentation": _error_presentation(msg),
                    "sql": sql2,
                    "export": None,
                    "data": None,
                    "error": msg,
                    "error_code": "SQL_RETRY_PREFLIGHT_FAILED",
                    "connection_string_used": redacted_connection_string,
                }
            ok2, err2 = validate_sql_allowlist(sql2 or "", t.catalog, t.schema, module=effective_module)
            if not ok2:
                msg = f"Execution failed: {db_error}. Corrected SQL invalid: {err2}"
                logger.warning(
                    "sql_validation_failed_after_retry error=%r sql=%s",
                    err2, " ".join((sql2 or "").split()),
                )
                return {
                    "answer": None,
                    "presentation": _error_presentation(msg),
                    "sql": sql,
                    "export": None,
                    "data": None,
                    "error": msg,
                    "error_code": "SQL_RETRY_VALIDATION_FAILED",
                    "connection_string_used": redacted_connection_string,
                }
            _log_sql_line("sql_retry_candidate", sql2, after_error=db_error[:500])
            try:
                rows = execute_read_only(sql2, connection_string=t.connection_string)
                logger.info("sql_executed_ok attempt=2 row_count=%d", len(rows or []))
                answer = format_answer_conversational(resolved_message, rows or [], hist)
                grounded, unverified_numbers = check_answer_grounding(answer, rows or [])
                if not grounded:
                    logger.warning(
                        "answer_grounding_unverified module=%s numbers=%r", effective_module, unverified_numbers
                    )
                viz_hint, force_mode, intent_label, intent_confidence = _resolve_viz_policy(resolved_message, rows or [])
                presentation = build_presentation(
                    resolved_message,
                    rows or [],
                    viz_hint=viz_hint,
                    force_mode=force_mode,
                )
                viz_decision_reason = _derive_viz_decision_reason(
                    viz_hint,
                    presentation,
                    intent_label=intent_label,
                    intent_confidence=intent_confidence,
                )
                export_meta = _build_export_metadata(sql2, rows or [], t)
                query_state = infer_query_state(
                    original_message=user_message,
                    resolved_message=resolved_message,
                    tables=tables,
                    pattern_ids=pattern_ids,
                    sql=sql2,
                    summary=summary2,
                    rows=rows or [],
                )
                timings["total_ms"] = round((time.monotonic() - pipeline_start) * 1000)
                logger.info("pipeline_timing module=%s attempt=2 grounded=%s %s", effective_module, grounded, timings)
                return {
                    "answer": answer,
                    "presentation": presentation,
                    "sql": sql2,
                    "query_state": query_state,
                    "export": export_meta,
                    "data": rows,
                    "error": None,
                    "error_code": None,
                    "connection_string_used": None,
                    "viz_decision_reason": viz_decision_reason,
                    "module": effective_module,
                    "answer_grounded": grounded,
                    "grounding_unverified_numbers": unverified_numbers,
                    "timings": timings,
                }
            except Exception as e2:
                msg = f"Retry execution failed: {e2}"
                logger.warning(
                    "sql_execute_failed attempt=2 error=%r sql=%s",
                    str(e2), " ".join((sql2 or "").split()),
                )
                return {
                    "answer": None,
                    "presentation": _error_presentation(msg),
                    "sql": sql2,
                    "export": None,
                    "data": None,
                    "error": msg,
                    "error_code": "SQL_RETRY_EXECUTION_FAILED",
                    "connection_string_used": redacted_connection_string,
                    "viz_decision_reason": "not_applicable:retry_execution_failed",
                }
        msg = f"Execution failed: {db_error}"
        return {
            "answer": None,
            "presentation": _error_presentation(msg),
            "sql": sql,
            "export": None,
            "data": None,
            "error": msg,
            "error_code": "SQL_EXECUTION_FAILED",
            "connection_string_used": redacted_connection_string,
            "viz_decision_reason": "not_applicable:execution_failed",
        }

    logger.info("sql_executed_ok attempt=1 row_count=%d", len(rows or []))
    answer = format_answer_conversational(resolved_message, rows or [], hist)
    grounded, unverified_numbers = check_answer_grounding(answer, rows or [])
    if not grounded:
        logger.warning(
            "answer_grounding_unverified module=%s numbers=%r", effective_module, unverified_numbers
        )
    viz_hint, force_mode, intent_label, intent_confidence = _resolve_viz_policy(resolved_message, rows or [])
    presentation = build_presentation(
        resolved_message,
        rows or [],
        viz_hint=viz_hint,
        force_mode=force_mode,
    )
    viz_decision_reason = _derive_viz_decision_reason(
        viz_hint,
        presentation,
        intent_label=intent_label,
        intent_confidence=intent_confidence,
    )
    export_meta = _build_export_metadata(sql, rows or [], t)
    query_state = infer_query_state(
        original_message=user_message,
        resolved_message=resolved_message,
        tables=tables,
        pattern_ids=pattern_ids,
        sql=sql,
        summary=summary,
        rows=rows or [],
    )
    timings["total_ms"] = round((time.monotonic() - pipeline_start) * 1000)
    logger.info("pipeline_timing module=%s attempt=1 grounded=%s %s", effective_module, grounded, timings)
    return {
        "answer": answer,
        "presentation": presentation,
        "sql": sql,
        "query_state": query_state,
        "export": export_meta,
        "data": rows,
        "error": None,
        "error_code": None,
        "connection_string_used": None,
        "viz_decision_reason": viz_decision_reason,
        "module": effective_module,
        "answer_grounded": grounded,
        "grounding_unverified_numbers": unverified_numbers,
        "timings": timings,
    }
