"""
Schema package: P2P + T&E schema, pattern metadata, and prompt templates for
the two-step planner / SQL-generator pipeline.

Modules:
  - ``schema_p2p``  – Procure-to-Pay (Invoices, Payments, PurchaseOrders, VendorMaster)
  - ``schema_te``   – Travel & Expense (Expenses) — partially complete (see that file)
  - ``schema_o2c``  – Order-to-Cash (customer analysis, sales orders, fulfillment,
                      revenue collection + customer-attribute tables) — see that file
  - ``_common``     – shared loaders + generic prompt builders

This ``__init__`` is the public interface.  It does two things:

1. Re-exports the SAME symbols the rest of the app already imported from the
   old flat ``app.schema`` module — ``TABLE_SHORT_NAMES``,
   ``ALLOWED_COLUMNS_BY_TABLE``, ``ALL_ALLOWED_COLUMNS``, ``PATTERN_COLUMN_RE``,
   ``PATTERN_LOOKUP``, ``VALUE_HINTS``, ``build_planner_prompt``,
   ``build_generator_prompt`` — as the MERGED (P2P + T&E) values, so existing
   callers and the module-agnostic SQL validator keep working unchanged.

2. Adds module-aware routing helpers (``resolve_module``, ``get_schema_module``,
   ``module_for_tables`` …) and module-scoped prompt builders so the pipeline
   can route a query to P2P or T&E.

Pattern prefixes auto-allowed by the validator: FMP2P*, P2PPVPO*, FMTE*,
O2C{AC,FM,ST,CI,HR,IC}{CA,OM,OF,RC}*
"""

from __future__ import annotations

from typing import Any

from app.schema import _common, schema_o2c, schema_p2p, schema_te
from app.schema._common import (
    DEFAULT_MODULE,
    KNOWN_MODULES,
    MODULE_O2C,
    MODULE_P2P,
    MODULE_TE,
    PATTERN_COLUMN_RE,
)

# ---------------------------------------------------------------------------
# Module registry
# ---------------------------------------------------------------------------

_MODULES: dict[str, Any] = {
    MODULE_P2P: schema_p2p,
    MODULE_TE: schema_te,
    MODULE_O2C: schema_o2c,
}


def normalize_module(value: str | None) -> str | None:
    """Map a user/request-supplied module label to a canonical id, or None.

    Accepts common spellings: 'p2p', 'procure-to-pay', 't&e', 'te', 'expense',
    'travel & expense', etc.  Returns None when the value is unrecognized so the
    caller can fall back to semantic classification.
    """
    if not value:
        return None
    v = value.strip().lower().replace("&", "").replace("-", " ").replace("_", " ")
    v = " ".join(v.split())
    if v in ("p2p", "p 2 p", "procure to pay", "procuretopay", "ap", "accounts payable"):
        return MODULE_P2P
    if v in ("te", "t e", "t and e", "travel expense", "travel and expense",
             "travel", "expense", "expenses", "tande"):
        return MODULE_TE
    if v in ("o2c", "o 2 c", "order to cash", "ordertocash", "otc",
             "sales order", "sales orders", "customer billing", "billing",
             "accounts receivable", "ar", "receivables", "collections",
             "customer payment", "customer payments", "revenue collection"):
        return MODULE_O2C
    if v in KNOWN_MODULES:
        return v
    return None


def get_schema_module(module: str | None = None) -> Any:
    """Return the schema submodule object for a module id (defaults to P2P)."""
    return _MODULES.get((module or DEFAULT_MODULE), schema_p2p)


def tables_for_module(module: str | None = None) -> dict[str, str]:
    return dict(get_schema_module(module).TABLE_SHORT_NAMES)


def pattern_lookup_for_module(module: str | None = None) -> dict[str, dict[str, Any]]:
    return dict(get_schema_module(module).PATTERN_LOOKUP)


def module_for_tables(tables: list[str]) -> str:
    """Deterministic (non-LLM) module inference from a set of table names.

    Any O2C table present → 'o2c'; else any T&E table present → 'te'; otherwise
    'p2p' (the established default).  Used as a robust check on planner output,
    not as the primary router.
    """
    lowered = {t.lower() for t in tables}
    o2c_tables = {t.lower() for t in schema_o2c.TABLE_SHORT_NAMES}
    if lowered & o2c_tables:
        return MODULE_O2C
    te_tables = {t.lower() for t in schema_te.TABLE_SHORT_NAMES}
    if lowered & te_tables:
        return MODULE_TE
    return MODULE_P2P


# ---------------------------------------------------------------------------
# Merged (back-compat) symbols — combined across both modules
# ---------------------------------------------------------------------------

TABLE_SHORT_NAMES: dict[str, str] = {
    **schema_p2p.TABLE_SHORT_NAMES,
    **schema_te.TABLE_SHORT_NAMES,
    **schema_o2c.TABLE_SHORT_NAMES,
}

ALLOWED_COLUMNS_BY_TABLE: dict[str, frozenset[str]] = {
    **schema_p2p.ALLOWED_COLUMNS_BY_TABLE,
    **schema_te.ALLOWED_COLUMNS_BY_TABLE,
    **schema_o2c.ALLOWED_COLUMNS_BY_TABLE,
}

ALL_ALLOWED_COLUMNS: frozenset[str] = frozenset().union(
    *ALLOWED_COLUMNS_BY_TABLE.values()
)

PATTERN_LOOKUP: dict[str, dict[str, Any]] = {
    **schema_p2p.PATTERN_LOOKUP,
    **schema_te.PATTERN_LOOKUP,
    **schema_o2c.PATTERN_LOOKUP,
}

PATTERN_MANIFEST: dict[str, dict[str, str]] = {
    **schema_p2p.PATTERN_MANIFEST,
    **schema_te.PATTERN_MANIFEST,
    **schema_o2c.PATTERN_MANIFEST,
}

COLUMN_GLOSSARY: dict[str, list[dict[str, str]]] = {
    **schema_p2p.COLUMN_GLOSSARY,
    **schema_te.COLUMN_GLOSSARY,
    **schema_o2c.COLUMN_GLOSSARY,
}

VALUE_HINTS: dict[str, Any] = {
    **schema_p2p.VALUE_HINTS,
    **schema_te.VALUE_HINTS,
    **schema_o2c.VALUE_HINTS,
}

# Kept for any consumer that imported the old global; P2P owns the full list.
DATA_AWARENESS_HINTS: list[str] = list(schema_p2p.DATA_AWARENESS_HINTS)


# ---------------------------------------------------------------------------
# Module-aware prompt builders (default to P2P to preserve prior behavior)
# ---------------------------------------------------------------------------


def build_planner_prompt(catalog: str, schema: str, module: str | None = None) -> str:
    return _common.build_planner_prompt(get_schema_module(module), catalog, schema)


def build_generator_prompt(
    tables: list[str],
    resolved_patterns: list[dict[str, Any]],
    catalog: str,
    schema: str,
    module: str | None = None,
) -> str:
    return _common.build_generator_prompt(
        get_schema_module(module), tables, resolved_patterns, catalog, schema
    )


__all__ = [
    # routing
    "MODULE_P2P",
    "MODULE_TE",
    "MODULE_O2C",
    "DEFAULT_MODULE",
    "KNOWN_MODULES",
    "normalize_module",
    "get_schema_module",
    "tables_for_module",
    "pattern_lookup_for_module",
    "module_for_tables",
    # merged back-compat symbols
    "TABLE_SHORT_NAMES",
    "ALLOWED_COLUMNS_BY_TABLE",
    "ALL_ALLOWED_COLUMNS",
    "PATTERN_COLUMN_RE",
    "PATTERN_LOOKUP",
    "PATTERN_MANIFEST",
    "COLUMN_GLOSSARY",
    "VALUE_HINTS",
    "DATA_AWARENESS_HINTS",
    # builders
    "build_planner_prompt",
    "build_generator_prompt",
]
