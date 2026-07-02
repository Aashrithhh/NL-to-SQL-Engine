"""
Regenerate backend/app/data/o2c-schema-columns.json from the live database.

This script introspects INFORMATION_SCHEMA.COLUMNS for the canonical set of
Order-to-Cash (O2C) objects in the [Analytics] schema and writes a
{table: [column, ...]} JSON file that schema_o2c.py loads at import time to
build ALLOWED_COLUMNS_BY_TABLE.

It is the O2C counterpart of scripts/regen_te_columns.py.

Run from backend/:
    ../env/Scripts/python.exe scripts/regen_o2c_columns.py

Prerequisites:
  - backend/.env must be present and DATABASE_URL must point to a live
    SQL Server instance that contains the Analytics schema objects listed below
    (i.e. the same instance the app connects to).
  - The virtualenv at repo-root env/ must be activated (or use the explicit
    interpreter path shown above).

When to re-run:
  - After a schema migration that adds, removes, or renames columns in any of
    the O2C tables listed in OBJECTS.
  - After restoring a fresh database backup from the tenant.
  - Any time the NL->SQL pipeline starts generating queries for columns that
    the allowlist does not recognise (a column-not-found error in sql_validate).

Scope decisions (see schema_o2c.py for the full rationale):
  - The four canonical analytical facts are exported first.
  - The five customer-attribute tables (address / credit-limit / email / phone /
    sales-area) are exported because they add genuine business context
    (geography & sanctions, credit/collections risk, contact & COI matching).
  - Staging (``*_Stage`` / ``*_stage``) and archived-alert (``*ArchivedAlerts``)
    tables are deliberately NOT exported — they are ETL buffers, usually empty,
    and must not be exposed to the planner by default.

The script does NOT modify any other file; re-running it is safe and idempotent
as long as the live schema has not changed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# ---------------------------------------------------------------------------
# Make sure the backend package is importable when running as a script.
# ---------------------------------------------------------------------------
_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

# Load .env so get_settings() picks up DATABASE_URL etc.
try:
    from dotenv import load_dotenv  # type: ignore[import]
    load_dotenv(_BACKEND_DIR / ".env")
except ImportError:
    pass  # dotenv not installed; rely on env vars already being set.

# ---------------------------------------------------------------------------
# Canonical object list — these are the only O2C objects tracked in the JSON.
# Matches the set expected by tests/test_schema_consistency.py.
# ---------------------------------------------------------------------------
OBJECTS: list[str] = [
    # Canonical analytical facts
    "O2CCustomerAnalysis",
    "O2COrderManagement",
    "O2COrderFulfillment",
    "O2CRevenueCollection",
    # Customer-attribute / context tables (keyed by CustomerNumber)
    "O2CCustomerAddress",
    "O2CCustomerCreditLimit",
    "O2CCustomerEmail",
    "O2CCustomerPhone",
    "O2CCustomerSalesArea",
]

_OUT_PATH = _BACKEND_DIR / "app" / "data" / "o2c-schema-columns.json"

# Analytics schema to query — must match the live DB.
_ANALYTICS_SCHEMA = "Analytics"


def main() -> None:
    from app.tenant_db import tenant_context_from_settings
    from app.db import execute_read_only

    ctx = tenant_context_from_settings()
    cs = ctx.connection_string

    # Build a single query that fetches all objects in ORDINAL_POSITION order.
    placeholders = ", ".join(f"'{obj}'" for obj in OBJECTS)
    sql = f"""
SELECT
    TABLE_NAME,
    COLUMN_NAME
FROM INFORMATION_SCHEMA.COLUMNS
WHERE TABLE_SCHEMA = '{_ANALYTICS_SCHEMA}'
  AND TABLE_NAME IN ({placeholders})
ORDER BY TABLE_NAME, ORDINAL_POSITION
"""

    rows = execute_read_only(sql, connection_string=cs, max_rows=50000)

    # Group columns by table, preserving ORDINAL_POSITION order.
    result: dict[str, list[str]] = {}
    for row in rows:
        tbl = row["TABLE_NAME"]
        col = row["COLUMN_NAME"]
        result.setdefault(tbl, []).append(col)

    # Preserve canonical OBJECTS order for the output keys.
    ordered: dict[str, list[str]] = {}
    for obj in OBJECTS:
        if obj in result:
            ordered[obj] = result[obj]
        else:
            print(f"  WARNING: {obj!r} not found in INFORMATION_SCHEMA.COLUMNS — skipped.")

    with open(_OUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(ordered, fh, indent=1, ensure_ascii=False)
        fh.write("\n")

    print(f"\nWrote {_OUT_PATH}")
    for obj in OBJECTS:
        count = len(ordered.get(obj, []))
        status = f"{count} columns" if count else "NOT FOUND"
        print(f"  {obj}: {status}")


if __name__ == "__main__":
    main()
