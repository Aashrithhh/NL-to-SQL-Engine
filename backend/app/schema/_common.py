"""
Shared, module-agnostic machinery for the schema package.

This holds everything that is NOT specific to a single business module
(P2P or T&E): qualified-name helpers, the combined pattern-column regex used
by the SQL validator, the CSV / dictionary / value-hint loaders, and the
generic planner / generator prompt builders.

The two business modules (``schema_p2p`` and ``schema_te``) import from here
and provide their own table sets, column allowlists, descriptions, join rules,
glossaries, and value hints.  The package ``__init__`` then merges them back
into the combined symbols the rest of the app already imports.

Pattern prefixes auto-allowed by the validator: FMP2P*, P2PPVPO*, FMTE*,
O2C{AC,FM,ST,CI,HR,IC}{CA,OM,OF,RC}* (the real, deployed O2C flag columns).
"""

from __future__ import annotations

import csv
import json
import logging
import re
from pathlib import Path
from typing import Any

from app.config import get_settings

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Module identifiers
# ---------------------------------------------------------------------------

MODULE_P2P = "p2p"
MODULE_TE = "te"
MODULE_O2C = "o2c"
# P2P is the established, fully-built module; it is the safe default whenever a
# request does not specify a module and intent classification is unavailable.
DEFAULT_MODULE = MODULE_P2P
KNOWN_MODULES = (MODULE_P2P, MODULE_TE, MODULE_O2C)

# ---------------------------------------------------------------------------
# Qualified-name helper + combined pattern-column regex
# ---------------------------------------------------------------------------


def qualified(table_name: str) -> str:
    s = get_settings()
    return f"[{s.database_catalog}].[{s.database_schema}].[{table_name}]"


# Combined across ALL modules on purpose: the SQL validator is module-agnostic
# (a generated query is validated the same way regardless of how it was routed).
#
# P2P / T&E flag columns follow the CSV PatternID convention (FMP2P*, P2PPVPO*,
# FMTE*).  O2C is different: the legacy CSV PatternIDs are ``FMO2C*`` but those
# columns DO NOT exist in the deployed O2C tables.  The flag columns that are
# actually present follow the ``O2C<area><table><n>`` scheme — e.g. O2CFMOM215
# (OrderManagement), O2CFMOF233 (OrderFulfillment), O2CFMRC242 (RevenueCollection),
# O2CFMCA256 (CustomerAnalysis), O2CACOM101, O2CSTOM990, O2CCICA112, O2CHRCA3067.
# The 2-letter table code (CA/OM/OF/RC) scopes the match to real O2C tables, so we
# auto-allow THOSE (the ones that exist) and deliberately do NOT auto-allow FMO2C*.
PATTERN_COLUMN_RE = re.compile(
    r"^(?:FMP2P|P2PPVPO|FMTE|O2C[A-Z]{2}(?:CA|OM|OF|RC))\w+$", re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# Paths + base-table mapping
# ---------------------------------------------------------------------------

_DATA_DIR = Path(__file__).resolve().parent.parent / "data"
_CSV_PATH = _DATA_DIR / "patterns-export.csv"

# Power-BI "viz <name>" table label  ->  short name (used by glossary loader).
VIZ_TABLE_TO_SHORT: dict[str, str] = {
    "viz invoices":     "Invoices",
    "viz payments":     "Payments",
    "viz po":           "PurchaseOrders",
    "viz vendormaster": "VendorMaster",
}

# SPT_BaseTable value (lower-cased) -> short name. Used to bucket patterns.
# FMTE patterns are tagged "analytics.expenses" in the CSV; the real T&E fact
# table is ConcurExpenses, so they are bucketed there (see schema_te).
#
# O2C: the CSV tags FMO2C patterns against the legacy fact names
# ``Analytics.SalesOrder`` (Orders sub-module) and ``Analytics.SalesReceipt``
# (Payments sub-module).  Neither legacy table exists in the deployed database.
# Their verified current equivalents (confirmed from column metadata and the
# DM.SAPO2CMapping* / Pattern.O2C* stored procedures) are:
#   Analytics.SalesOrder   -> O2COrderManagement   (the sales-order fact)
#   Analytics.SalesReceipt -> O2CRevenueCollection (the receipts/collection fact)
# so the FMO2C patterns are bucketed there for planner CONTEXT.  Their legacy
# ``[FMO2C###]`` flag columns are scrubbed in schema_o2c because they do not
# exist in the current tables (see schema_o2c.sanitize_o2c_patterns).
BASE_TABLE_TO_SHORT: dict[str, str] = {
    "analytics.payments":       "Payments",
    "analytics.invoices":       "Invoices",
    "analytics.purchaseorders": "PurchaseOrders",
    "analytics.vendormaster":   "VendorMaster",
    "analytics.expenses":       "ConcurExpenses",
    "analytics.salesorder":     "O2COrderManagement",
    "analytics.salesreceipt":   "O2CRevenueCollection",
}

_PATTERN_FLAG_RE = re.compile(
    r"^(?:P2P[A-Z]{2}(?:IN|PY|PO|VA)\d|FMP2P|P2PPVPO|FMTE|O2C[A-Z]{2}(?:CA|OM|OF|RC))\w*",
    re.IGNORECASE,
)

_FORMAT_TO_TYPE: dict[str, str] = {
    "short date": "date",
    "long date":  "date",
    "m/d/yyyy":   "date",
    "general date": "date",
}

# ---------------------------------------------------------------------------
# Small coercion / formatting helpers
# ---------------------------------------------------------------------------


def coerce_bool(val: str) -> bool:
    return val.strip().lower() in ("1", "true", "yes")


def coerce_int(val: str, default: int = 0) -> int:
    try:
        return int(val.strip())
    except (ValueError, TypeError):
        return default


def condense_description(long_desc: str, kri: str, max_len: int = 80) -> str:
    prefix = kri.strip() if kri and kri.strip().upper() != "NULL" else ""
    desc = long_desc.strip() if long_desc else ""
    text = f"{prefix}: {desc}" if prefix else desc
    if len(text) > max_len:
        text = text[: max_len - 1] + "…"
    return text


def infer_type_hint(fmt: str, desc: str) -> str:
    if not fmt and not desc:
        return ""
    fl = (fmt or "").strip().lower()
    if fl in _FORMAT_TO_TYPE:
        return _FORMAT_TO_TYPE[fl]
    if "#,0" in fl or "$#" in fl:
        return "numeric"
    if "%" in fl:
        return "percentage"
    dl = (desc or "").lower()
    if "date" in dl and ("when" in dl or "on which" in dl or "the date" in dl):
        return "date"
    if "amount" in dl or "value" in dl or "sum of" in dl or "score" in dl:
        return "numeric"
    if "count" in dl or "total number" in dl:
        return "integer"
    if "flag" in dl or "indicates whether" in dl or "marks whether" in dl:
        return "flag"
    return ""


def _resolve_column_name(
    dict_col: str,
    rename_map: dict[str, str],
    allowed_lower_map: dict[str, str],
) -> str | None:
    """Map a Power BI dictionary column name to its real SQL Server column name.

    Returns the exact-cased SQL column name, or None if no match exists.
    """
    mapped = rename_map.get(dict_col, dict_col)
    exact_sql = allowed_lower_map.get(mapped.lower())
    if exact_sql is not None:
        return exact_sql
    if mapped != dict_col:
        return None
    return allowed_lower_map.get(dict_col.lower())


# ---------------------------------------------------------------------------
# Loaders (parse the data files ONCE; modules slice the results)
# ---------------------------------------------------------------------------


def load_all_patterns(csv_path: Path | None = None) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, Any]]]:
    """Load patterns-export.csv for ALL tables and return (manifest, lookup).

    manifest – compressed dict grouped by ``{table_short}_Flags`` for the planner prompt
    lookup   – full operational dict keyed by PatternID
    """
    path = csv_path or _CSV_PATH
    manifest: dict[str, dict[str, str]] = {}
    lookup: dict[str, dict[str, Any]] = {}

    if not path.exists():
        logger.warning("patterns_csv_not_found path=%s", path)
        return manifest, lookup

    with open(path, newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        for row in reader:
            pattern_id = (row.get("PatternID") or "").strip()
            if not pattern_id:
                continue
            if not coerce_bool(row.get("IsEnabled", "0")):
                continue

            base_table_raw = (row.get("SPT_BaseTable") or "").strip()
            table_short = BASE_TABLE_TO_SHORT.get(base_table_raw.lower(), "")
            if not table_short:
                continue

            description_long = (row.get("PatternDescriptionLong") or "").strip()
            kri = (row.get("KRI") or "").strip()
            parameters1 = (row.get("Parameters1") or "").strip()
            amount_field = (row.get("RiskTransactionAmountField") or "").strip()

            manifest_key = f"{table_short}_Flags"
            manifest.setdefault(manifest_key, {})[pattern_id] = condense_description(description_long, kri)

            lookup[pattern_id] = {
                "description": description_long,
                "test_condition": (row.get("TestCondition") or "").strip(),
                "parameters": parameters1 if parameters1.upper() != "NULL" else "",
                "base_table": base_table_raw,
                "table_short": table_short,
                "amount_field": amount_field if amount_field.upper() != "NULL" else "",
                "risk_entity": (row.get("RiskEntity") or "").strip(),
                "risk_entity_column": (row.get("RiskEntityColumn") or "").strip(),
                "transaction_field": (row.get("RiskTransactionField") or "").strip(),
                "risk_score": coerce_int(row.get("DefaultRiskScore", "0")),
                "kri": kri,
                "sub_module": (row.get("SubModule") or "").strip(),
                "prefix": (row.get("Prefix") or "").strip(),
                "is_duplicate_test": coerce_bool(row.get("IsDuplicateTest", "0")),
            }

    logger.info("patterns_loaded manifest_groups=%d lookup_entries=%d", len(manifest), len(lookup))
    return manifest, lookup


def slice_patterns(
    manifest: dict[str, dict[str, str]],
    lookup: dict[str, dict[str, Any]],
    tables: set[str],
) -> tuple[dict[str, dict[str, str]], dict[str, dict[str, Any]]]:
    """Return (manifest, lookup) restricted to the given table short-names."""
    sliced_lookup = {pid: e for pid, e in lookup.items() if e.get("table_short") in tables}
    wanted_keys = {f"{t}_Flags" for t in tables}
    sliced_manifest = {k: v for k, v in manifest.items() if k in wanted_keys}
    return sliced_manifest, sliced_lookup


def load_column_glossary(
    dict_files: dict[str, tuple[str, str, str]],
    rename_maps: dict[str, dict[str, str]],
    allowed_by_table: dict[str, frozenset[str]],
) -> dict[str, list[dict[str, str]]]:
    """Load column-dictionary CSVs and return a glossary per table.

    Returns { "Invoices": [{"column": ..., "description": ..., "type": ...}, ...] }
    Only real DB columns are included; Power BI calculated columns and pattern
    flags are excluded.  Tables with no dictionary file simply do not appear.
    """
    glossary: dict[str, list[dict[str, str]]] = {}

    for table_short, (filename, table_header, col_header) in dict_files.items():
        path = _DATA_DIR / filename
        if not path.exists():
            logger.warning("dict_csv_not_found path=%s", path)
            continue

        allowed = allowed_by_table.get(table_short, frozenset())
        allowed_lower_map: dict[str, str] = {c.lower(): c for c in allowed}
        rename_map = rename_maps.get(table_short, {})

        entries: list[dict[str, str]] = []
        seen_cols: set[str] = set()

        with open(path, newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            for row in reader:
                table_raw = (row.get(table_header) or "").strip()
                if VIZ_TABLE_TO_SHORT.get(table_raw.lower(), "") != table_short:
                    continue

                dict_col = (row.get(col_header) or "").strip()
                if not dict_col:
                    continue
                if (row.get("Calculated Column Build in Power BI") or "").strip():
                    continue
                if _PATTERN_FLAG_RE.match(dict_col):
                    continue

                desc = (row.get("Description") or "").strip()
                if not desc or desc == "#N/A":
                    continue

                sql_col = _resolve_column_name(dict_col, rename_map, allowed_lower_map)
                if sql_col is None or sql_col.lower() in seen_cols:
                    continue
                seen_cols.add(sql_col.lower())

                entries.append({
                    "column": sql_col,
                    "description": desc,
                    "type": infer_type_hint((row.get("FormatString") or "").strip(), desc),
                })

        glossary[table_short] = entries
        logger.info("column_glossary_loaded table=%s columns=%d", table_short, len(entries))

    return glossary


def load_table_columns(filename: str) -> dict[str, frozenset[str]]:
    """Load a {table_name: [columns...]} JSON file into {table: frozenset(columns)}.

    Used by the T&E module, whose column allowlists are introspected from the
    live database (470+ columns on ConcurExpenses) rather than hand-curated.
    """
    path = _DATA_DIR / filename
    if not path.exists():
        logger.warning("table_columns_not_found path=%s", path)
        return {}
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    out = {tbl: frozenset(cols) for tbl, cols in raw.items() if isinstance(cols, list)}
    logger.info("table_columns_loaded file=%s tables=%d", filename, len(out))
    return out


def load_all_value_hints() -> tuple[dict[str, dict[str, Any]], list[str]]:
    """Load value-hints.json. Returns (per-table hints dict, data_awareness list)."""
    path = _DATA_DIR / "value-hints.json"
    if not path.exists():
        logger.warning("value_hints_not_found path=%s", path)
        return {}, []
    with open(path, encoding="utf-8") as fh:
        raw = json.load(fh)
    awareness = raw.pop("_data_awareness", [])
    raw.pop("_comment", None)
    return raw, awareness


def slice_value_hints(raw: dict[str, dict[str, Any]], tables: set[str]) -> dict[str, dict[str, Any]]:
    return {t: raw[t] for t in tables if t in raw}


# Parse the shared data files exactly once at import time.
ALL_PATTERN_MANIFEST, ALL_PATTERN_LOOKUP = load_all_patterns()
ALL_VALUE_HINTS_RAW, ALL_DATA_AWARENESS = load_all_value_hints()


# ---------------------------------------------------------------------------
# Generic prompt builders (operate on a "schema module" object)
# ---------------------------------------------------------------------------
#
# A schema module (schema_p2p / schema_te) must expose:
#   MODULE                 : str
#   PLANNER_DB_LABEL       : str   (e.g. "Procure-to-Pay (P2P)")
#   FLAG_PREFIX_PHRASE     : str   (e.g. "FMP2P or P2PPVPO")
#   TABLE_SHORT_NAMES      : dict[str, str]
#   TABLE_DESCRIPTIONS     : str   (with {catalog}/{schema} placeholders)
#   JOIN_KEYS              : str
#   JOIN_RULES             : list[tuple[set[str], str]]
#   PATTERN_MANIFEST       : dict
#   COLUMN_GLOSSARY        : dict[str, list[dict[str, str]]]
#   VALUE_HINTS            : dict
#   DATA_AWARENESS_HINTS   : list[str]


def build_planner_prompt(mod: Any, catalog: str, schema: str) -> str:
    table_desc = mod.TABLE_DESCRIPTIONS.format(catalog=catalog, schema=schema)
    manifest_json = json.dumps(mod.PATTERN_MANIFEST, indent=None, ensure_ascii=False)
    table_count = len(mod.TABLE_SHORT_NAMES)
    return f"""\
You are a query planner for a {mod.PLANNER_DB_LABEL} analytics database.

{table_desc}

{mod.JOIN_KEYS}

The transaction tables contain standard columns AND pre-calculated risk/logic flag columns \
(prefixed {mod.FLAG_PREFIX_PHRASE}). The flag definitions are listed below as a manifest \
grouped by table. Each entry maps a flag column name to a short description of what it detects.

=== Pattern Flag Manifest ===
{manifest_json}
=== End Manifest ===

Given the user's natural-language question, return a JSON object:
{{
  "tables": ["<TableShortName>", ...],
  "patterns": ["<PatternID>", ...]
}}

- "tables": which of the {table_count} tables are needed to answer the question.
- "patterns": which pattern flag IDs (if any) are relevant. May be empty.

Return ONLY the JSON object. No explanation, no markdown fences."""


def _build_glossary_block(mod: Any, table_short: str) -> str:
    entries = mod.COLUMN_GLOSSARY.get(table_short, [])
    if not entries:
        return ""
    lines: list[str] = []
    for e in entries:
        suffix = f" ({e.get('type', '')})" if e.get("type") else ""
        lines.append(f"  - {e['column']}{suffix}: {e['description']}")
    return "\n".join(lines)


def _build_value_hints_block(mod: Any, table_short: str) -> str:
    hints = mod.VALUE_HINTS.get(table_short, {})
    if not hints:
        return ""
    lines: list[str] = []
    for col, info in hints.items():
        if not isinstance(info, dict):
            continue
        vals = info.get("values", [])
        note = info.get("note", "")
        if vals:
            vals_str = ", ".join(repr(v) if v else "''" for v in vals)
            line = f"  - {col}: [{vals_str}]"
            if note:
                line += f"  — {note}"
            lines.append(line)
            aliases = info.get("aliases", {})
            if isinstance(aliases, dict) and aliases:
                allowed_values = {str(v) for v in vals}
                alias_parts = [
                    f"{name} -> {mapped_value!r}"
                    for name, mapped_value in aliases.items()
                    if str(mapped_value) in allowed_values
                ]
                if alias_parts:
                    lines.append(f"    aliases: {', '.join(alias_parts)}")
    return "\n".join(lines)


def build_generator_prompt(
    mod: Any,
    tables: list[str],
    resolved_patterns: list[dict[str, Any]],
    catalog: str,
    schema: str,
) -> str:
    parts: list[str] = []
    parts.append(
        "You are an expert T-SQL analyst. Generate a single SELECT statement to answer the user's question."
    )

    parts.append(f"\nDatabase: [{catalog}].[{schema}]")
    parts.append("Always use 3-part names in FROM/JOIN, e.g. "
                 f"[{catalog}].[{schema}].[TableName]")

    parts.append("\n--- Tables available for this query ---")
    table_desc = mod.TABLE_DESCRIPTIONS.format(catalog=catalog, schema=schema)
    for t in tables:
        for line in table_desc.splitlines():
            canonical = mod.TABLE_SHORT_NAMES.get(t, t)
            if f"[{canonical}]" in line:
                parts.append(line.strip())
                break

    for t in tables:
        glossary_block = _build_glossary_block(mod, t)
        if glossary_block:
            parts.append(f"\n--- Column definitions for [{t}] ---")
            parts.append("Use ONLY these columns (plus pattern flags if resolved). "
                         "Do not guess column names.")
            parts.append(glossary_block)

        value_block = _build_value_hints_block(mod, t)
        if value_block:
            parts.append(f"\n  Known value domains for [{t}]:")
            parts.append(value_block)
            parts.append("  Do NOT invent categorical values. Use only the values listed above "
                         "or omit the filter if the value is unknown.")
            parts.append("  If aliases are listed, translate the user's wording to the listed stored "
                         "value before writing the WHERE clause, e.g. China -> 'CN'.")

    relevant_joins: list[str] = []
    table_set = {t.lower() for t in tables}
    for required_pair, join_expr in mod.JOIN_RULES:
        if {p.lower() for p in required_pair}.issubset(table_set):
            relevant_joins.append(join_expr)
    if relevant_joins:
        parts.append("\n--- Join keys ---")
        for j in relevant_joins:
            parts.append(f"- {j}")

    if resolved_patterns:
        parts.append("\n--- Resolved pattern flags for this query ---")
        parts.append(
            "These pre-calculated flag columns MAY identify relevant rows. "
            "However, a flag column can be empty/unpopulated in this dataset. "
            "Strategy: write a query that answers the question using standard business "
            "columns first (GROUP BY, aggregation, HAVING, etc.), then ADD a pattern "
            "flag filter as an optional enhancement. If the flag is empty for all rows, "
            "the query must still return meaningful results without it. "
            "One approach: use the flag in a SELECT or as a LEFT-side filter, not as a "
            "mandatory WHERE that would zero-out results."
        )
        for rp in resolved_patterns:
            pid = rp.get("pattern_id", "")
            block = f"  {pid} (on {rp.get('table_short', '')}): {rp.get('description', '')}"
            block += f"\n    Filter: {rp.get('test_condition', '')}"
            if rp.get("parameters"):
                block += f"\n    Additional filter hint: {rp.get('parameters')}"
            if rp.get("amount_field"):
                block += f"\n    Amount column: {rp.get('amount_field')}"
            if rp.get("risk_entity_column"):
                block += f"\n    Entity key expression: {rp.get('risk_entity_column')}"
            parts.append(block)

    if mod.DATA_AWARENESS_HINTS:
        parts.append("\n--- Data quality notes (important) ---")
        for hint in mod.DATA_AWARENESS_HINTS:
            parts.append(f"- {hint}")

    parts.append("""
--- Rules ---
- Generate ONLY one SELECT statement. No INSERT/UPDATE/DELETE. No multiple statements.
- Use square brackets for any column with spaces or special characters.
- Prefer TOP N when returning raw rows (e.g. TOP 50).
- Use table aliases (e.g. i for Invoices, p for Payments, po for PurchaseOrders, v for VendorMaster, e for Expenses).
- Only JOIN tables that are listed above. Do not add extra tables.
- Do not fabricate categorical filter values. If you are unsure what values a column contains, omit that filter or use IS NOT NULL.
- For coded country columns such as VendorCountry, translate user country names to the known code or alias shown in the value domain before filtering.

Respond with a JSON object: { "sql": "<the SQL query>", "summary": "<brief internal note>" }
Do not include markdown fences. Output only the JSON.""")

    return "\n".join(parts)
