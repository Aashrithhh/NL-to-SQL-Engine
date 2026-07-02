"""
Allowlist validation for generated SQL.

Two-tier, fail-closed design:

  * If ``sqlglot`` is installed, the SQL is **parsed into an AST** (T-SQL dialect)
    and validated structurally — real table/column references are pulled from the
    tree, set operations / CTEs / subqueries are handled correctly, and any parse
    failure rejects the statement.  This is the preferred path.
  * If ``sqlglot`` is not available (e.g. restricted environments where it can't
    be installed), a **hardened regex validator** runs instead.  It is stricter
    than naïve string scanning but cannot match the AST path's precision.

Both tiers enforce the same policy: single read-only SELECT, no write/DDL
keywords, tables and columns restricted to the (optionally module-scoped)
allowlist, pattern-prefixed flag columns auto-allowed (FMP2P*, P2PPVPO*, FMTE*).

``module`` ('p2p'/'te') applies a HARD per-module lock; ``module=None`` validates
against the merged P2P + T&E allowlist (legacy behavior).
"""
from __future__ import annotations

import logging
import re

from app.config import get_settings
from app.schema import (
    ALL_ALLOWED_COLUMNS,
    PATTERN_COLUMN_RE,
    TABLE_SHORT_NAMES,
    get_schema_module,
    tables_for_module,
)

logger = logging.getLogger(__name__)

try:  # pragma: no cover - import guard
    import sqlglot
    from sqlglot import exp

    _HAS_SQLGLOT = True
except Exception:  # pragma: no cover
    sqlglot = None  # type: ignore[assignment]
    exp = None  # type: ignore[assignment]
    _HAS_SQLGLOT = False


_DANGEROUS_KW = re.compile(
    r"\b(INSERT|UPDATE|DELETE|DROP|TRUNCATE|ALTER|CREATE|EXEC|EXECUTE|MERGE|GRANT|REVOKE|DENY)\b",
    re.IGNORECASE,
)

# System / metadata surfaces that must never be queried regardless of module.
_SYSTEM_REF_RE = re.compile(
    r"\b(INFORMATION_SCHEMA|sys\.|sysobjects|syscolumns|master\.|msdb\.|tempdb\.|OPENROWSET|OPENQUERY|OPENDATASOURCE|xp_|sp_)",
    re.IGNORECASE,
)


# ---------------------------------------------------------------------------
# Allowlist resolution (shared by both tiers)
# ---------------------------------------------------------------------------

def _module_allowlist(module: str | None) -> tuple[dict[str, str], frozenset[str]]:
    """Return (table_short_names, allowed_columns) for the given module.

    ``module=None`` keeps the legacy, module-agnostic behavior: the merged set
    of all P2P + T&E tables and columns.  A specific module ('p2p'/'te') yields a
    HARD lock — only that module's tables and columns are accepted, so a routed
    query can never reference the other module's tables.
    """
    if module is None:
        return TABLE_SHORT_NAMES, ALL_ALLOWED_COLUMNS
    mod = get_schema_module(module)
    allowed_cols = frozenset().union(*mod.ALLOWED_COLUMNS_BY_TABLE.values())
    return tables_for_module(module), allowed_cols


def _normalize_identifier(name: str) -> str:
    s = name.strip().rstrip(";,")
    if s.startswith("[") and s.endswith("]"):
        s = s[1:-1].strip()
    return s.rstrip(";,")


def _build_allowed_table_set(catalog: str, schema: str, table_short_names: dict[str, str]) -> set[str]:
    """Build the set of acceptable normalized table references (lower-cased).

    For each table we accept:
      - schema.Table              (e.g. Analytics.Payments)
      - catalog.schema.Table      (e.g. CLN0002_PRJ1142.Analytics.Payments)
      - Table                     (bare name)
    """
    allowed: set[str] = set()
    for short in table_short_names.values():
        allowed.add(short.lower())
        allowed.add(f"{schema}.{short}".lower())
        allowed.add(f"{catalog}.{schema}.{short}".lower())
    return allowed


def _resolve_scope(
    catalog: str | None, schema: str | None, module: str | None
) -> tuple[str, str, dict[str, str], frozenset[str], set[str]]:
    cfg = get_settings()
    cat = catalog if catalog is not None else cfg.database_catalog
    sch = schema if schema is not None else cfg.database_schema
    table_short_names, allowed_columns = _module_allowlist(module)
    allowed_tables = _build_allowed_table_set(cat, sch, table_short_names)
    return cat, sch, table_short_names, allowed_columns, allowed_tables


# ---------------------------------------------------------------------------
# Tier 1: AST validation (sqlglot)
# ---------------------------------------------------------------------------

# Node types that mean the statement is not a pure read.
def _forbidden_ast_types() -> tuple:
    if not _HAS_SQLGLOT:
        return ()
    names = (
        "Insert", "Update", "Delete", "Drop", "Create", "Alter", "Merge",
        "Command", "TruncateTable", "Set", "AlterTable", "Into",
    )
    return tuple(getattr(exp, n) for n in names if hasattr(exp, n))


def _ast_table_ref_ok(node, allowed_tables: set[str]) -> bool:
    name = (node.name or "").lower()
    db = (node.text("db") or "").lower()
    catalog = (node.text("catalog") or "").lower()
    if catalog or db:
        candidate = ".".join(p for p in (catalog, db, name) if p)
        return candidate in allowed_tables
    return name in allowed_tables


def _validate_ast(
    sql: str,
    allowed_tables: set[str],
    allowed_columns: frozenset[str],
    table_short_names: dict[str, str],
    known_schema_parts: set[str],
    scope: str,
) -> tuple[bool | None, str]:
    """AST validation. Returns (True/False, msg), or (None, "") to defer to regex.

    A parse failure is a hard reject (fail closed). An internal analysis error
    (e.g. an unexpected sqlglot shape) defers to the regex validator instead of
    crashing the request.
    """
    try:
        statements = [s for s in sqlglot.parse(sql, read="tsql") if s is not None]
    except Exception as e:
        return False, f"Could not parse SQL: {str(e)[:160]}"

    if len(statements) != 1:
        return False, "Exactly one statement is allowed."

    root = statements[0]
    try:
        forbidden = _forbidden_ast_types()
        for node in root.find_all(*forbidden) if forbidden else []:
            return False, f"Statement type not allowed: {node.key.upper()}"

        if getattr(root, "key", "") not in ("select", "union", "intersect", "except"):
            return False, "Only SELECT statements are allowed."

        # Names introduced locally (CTEs) and column aliases are always fine.
        cte_names = {c.alias_or_name.lower() for c in root.find_all(exp.CTE)}
        alias_names = {
            a.alias.lower() for a in root.find_all(exp.Alias) if a.alias
        }

        for tbl in root.find_all(exp.Table):
            name = (tbl.name or "").lower()
            if name in cte_names and not tbl.text("db") and not tbl.text("catalog"):
                continue
            if not _ast_table_ref_ok(tbl, allowed_tables):
                ref = tbl.sql(dialect="tsql")
                return False, f"Table not allowed{scope}: {ref}"

        allowed_cols_lower = {c.lower() for c in allowed_columns}
        table_names_lower = {n.lower() for n in table_short_names.values()}
        for col in root.find_all(exp.Column):
            cname = (col.name or "").strip()
            if not cname or cname == "*":
                continue
            cl = cname.lower()
            if (
                cl in allowed_cols_lower
                or PATTERN_COLUMN_RE.match(cname)
                or cl in alias_names
                or cl in cte_names
                or cl in table_names_lower
                or cl in known_schema_parts
            ):
                continue
            return False, f"Column not allowed{scope}: {cname}"
    except Exception:
        logger.warning("ast_validation_internal_error; deferring to regex", exc_info=True)
        return None, ""

    return True, ""


# ---------------------------------------------------------------------------
# Tier 2: hardened regex validation (fallback when sqlglot is unavailable)
# ---------------------------------------------------------------------------

def _normalize_table_ref(raw: str) -> str:
    ref = raw.strip().rstrip(";,")
    parts = [p.strip() for p in ref.split(".") if p.strip()]
    parts = [_normalize_identifier(p) for p in parts]
    return ".".join(parts)


def _extract_tables_from_sql(sql_clean: str) -> set[str]:
    """Extract normalized table references from FROM / JOIN clauses."""
    pattern = (
        r"\b(?:FROM|JOIN)\s+"
        r"((?:\[[^\]]+\]|\w+)"
        r"(?:\.(?:\[[^\]]+\]|\w+))"
        r"(?:\.(?:\[[^\]]+\]|\w+))?)"
    )
    tables: set[str] = set()
    for m in re.finditer(pattern, sql_clean, re.IGNORECASE):
        tables.add(_normalize_table_ref(m.group(1)))
    bare = re.findall(
        r"\b(?:FROM|JOIN)\s+((?:\[[^\]]+\]|\w+))\s",
        sql_clean,
        re.IGNORECASE,
    )
    for b in bare:
        norm = _normalize_identifier(b)
        if "." not in norm:
            tables.add(norm)
    return tables


def _extract_columns_from_sql(sql_clean: str) -> set[str]:
    """Extract potential column identifiers from the SQL text."""
    columns: set[str] = set()
    for m in re.finditer(r"\[([^\]]+)\]", sql_clean):
        columns.add(m.group(1).strip())
    for m in re.finditer(r"\b[A-Za-z_]\w*\.\[([^\]]+)\]", sql_clean):
        columns.add(m.group(1).strip())
    for m in re.finditer(r"\b[A-Za-z_]\w*\.([A-Za-z_]\w*)\b", sql_clean):
        columns.add(m.group(1).strip())
    return columns


def _extract_select_aliases(sql_clean: str) -> set[str]:
    """Extract column aliases declared in SELECT expressions (AS [x] / AS x)."""
    aliases: set[str] = set()
    for m in re.finditer(r"\bAS\s+(\[[^\]]+\]|[A-Za-z_]\w*)", sql_clean, re.IGNORECASE):
        aliases.add(_normalize_identifier(m.group(1)))
    return aliases


def _validate_regex(
    sql_clean: str,
    allowed_tables: set[str],
    allowed_columns: frozenset[str],
    table_short_names: dict[str, str],
    known_schema_parts: set[str],
    scope: str,
) -> tuple[bool, str]:
    tables = _extract_tables_from_sql(sql_clean)
    for t in tables:
        if not t:
            continue
        if t.lower() not in allowed_tables:
            return False, f"Table not allowed{scope}: {t}"

    columns = _extract_columns_from_sql(sql_clean)
    select_aliases = _extract_select_aliases(sql_clean)
    all_cols_lower = {c.lower() for c in allowed_columns}
    table_names_lower = {n.lower() for n in table_short_names.values()}
    select_aliases_lower = {a.lower() for a in select_aliases}

    for c in columns:
        if not c:
            continue
        cl = c.lower()
        if cl in known_schema_parts:
            continue
        if cl in table_names_lower:
            continue
        if cl in select_aliases_lower:
            continue
        if PATTERN_COLUMN_RE.match(c):
            continue
        if cl in all_cols_lower:
            continue
        return False, f"Column not allowed{scope}: {c}"

    return True, ""


# ---------------------------------------------------------------------------
# Public entry point
# ---------------------------------------------------------------------------

def validate_sql_allowlist(
    sql: str,
    catalog: str | None = None,
    schema: str | None = None,
    module: str | None = None,
) -> tuple[bool, str]:
    """Return (is_valid, error_message). Empty error when valid."""

    if not sql or not sql.strip():
        return False, "SQL is empty."

    if _DANGEROUS_KW.search(sql):
        kw = _DANGEROUS_KW.search(sql).group(1)  # type: ignore[union-attr]
        return False, f"Dangerous keyword detected: {kw}"

    # Strip comments before any scanning (defeats `-- ` / `/* */` smuggling).
    sql_clean = re.sub(r"--[^\n]*", " ", sql)
    sql_clean = re.sub(r"/\*.*?\*/", " ", sql_clean, flags=re.DOTALL)

    # Reject stacked statements (any semicolon other than a single trailing one).
    if ";" in sql_clean.strip().rstrip(";").strip():
        return False, "Multiple statements are not allowed."

    if _SYSTEM_REF_RE.search(sql_clean):
        m = _SYSTEM_REF_RE.search(sql_clean)
        return False, f"System/metadata reference not allowed: {m.group(1)}"  # type: ignore[union-attr]

    cat, sch, table_short_names, allowed_columns, allowed_tables = _resolve_scope(
        catalog, schema, module
    )
    scope = f" for module '{module}'" if module else ""
    known_schema_parts = {cat.lower(), sch.lower()}

    if not _HAS_SQLGLOT:
        # Fail closed: the regex tier cannot safely validate CTEs / set-ops /
        # subqueries (it mistakes CTE names for tables), so without the AST
        # backend we refuse rather than silently degrade. sqlglot is a declared
        # dependency (requirements.txt).
        logger.error("sql_validation_backend_missing: sqlglot not importable; refusing to validate")
        return False, "SQL validation backend unavailable (sqlglot not installed)."

    ok, err = _validate_ast(
        sql_clean, allowed_tables, allowed_columns, table_short_names,
        known_schema_parts, scope,
    )
    if ok is not None:
        return ok, err

    # ok is None -> sqlglot present but deferred on an unexpected AST shape;
    # the regex tier is the last-resort fallback for that rare case only.
    return _validate_regex(
        sql_clean, allowed_tables, allowed_columns, table_short_names,
        known_schema_parts, scope,
    )
