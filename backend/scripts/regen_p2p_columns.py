"""
Regenerate backend/app/data/p2p-schema-columns.json from the live database.

This script introspects INFORMATION_SCHEMA.COLUMNS for the four canonical
Procure-to-Pay (P2P) tables in the [Analytics] schema and writes a
{table: [column, ...]} JSON file that schema_p2p.py loads at import time to
build ALLOWED_COLUMNS_BY_TABLE.

It is the P2P counterpart of scripts/regen_te_columns.py and
scripts/regen_o2c_columns.py. Historically P2P used a hand-curated column
allowlist built on the Power BI / production column names (e.g. AmountExcl_OC,
PO_Number, DatePay, FMP2P###). The local SIT ProjectDB renamed/restructured
these columns (AmountExcl_RC, PONumber, PaymentRunDate, P2PFMIN### flags, ...),
so the hand-curated list no longer matched the live DB and every P2P query failed
at execution with "Invalid column name". Wiring P2P to the live schema (the same
data-driven approach T&E and O2C already use) removes that drift.

Run from backend/:
    ../env/Scripts/python.exe scripts/regen_p2p_columns.py

Prerequisites:
  - backend/.env must be present and DATABASE_URL must point to a live
    SQL Server instance that contains the Analytics schema objects listed below
    (i.e. the same instance the app connects to).
  - The virtualenv at repo-root env/ must be activated (or use the explicit
    interpreter path shown above).

When to re-run:
  - After a schema migration that adds, removes, or renames columns in any of
    the P2P tables listed in OBJECTS.
  - After restoring a fresh database backup from the tenant.
  - Any time the NL->SQL pipeline starts generating queries for columns that
    the allowlist does not recognise (a column-not-found error in sql_validate).

The script does NOT modify any other file; re-running it is safe and idempotent
as long as the live schema has not changed.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

try:
    from dotenv import load_dotenv  # type: ignore[import]
    load_dotenv(_BACKEND_DIR / ".env")
except ImportError:
    pass

# Canonical object list — the four P2P facts/dimensions.
# Matches the set expected by tests/test_schema_consistency.py.
OBJECTS: list[str] = [
    "Invoices",
    "Payments",
    "PurchaseOrders",
    "VendorMaster",
]

_OUT_PATH = _BACKEND_DIR / "app" / "data" / "p2p-schema-columns.json"
_ANALYTICS_SCHEMA = "Analytics"


def main() -> None:
    from app.tenant_db import tenant_context_from_settings
    from app.db import execute_read_only

    ctx = tenant_context_from_settings()
    cs = ctx.connection_string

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

    result: dict[str, list[str]] = {}
    for row in rows:
        tbl = row["TABLE_NAME"]
        col = row["COLUMN_NAME"]
        result.setdefault(tbl, []).append(col)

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
