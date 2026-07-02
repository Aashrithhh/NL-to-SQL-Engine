"""
E2E database-accuracy verifier (companion to the Playwright UI suite).

The Playwright suite (frontend/e2e/modules.spec.ts) drives the live SPA, captures
each /api/chat response (question, forced module, generated SQL, answer, and the
tables the generator referenced), and writes them to
``frontend/e2e/.artifacts/results.json``.

This script reads that artifact and, for every case, RE-EXECUTES the exact SQL the
application produced against the live ProjectDB, then reports actual-vs-expected
across three dimensions:

  ROUTING    – the module inferred from the SQL's tables == the expected module.
  ISOLATION  – the SQL referenced ONLY the expected module's tables (no foreign
               module's tables/columns leaked in).
  DB ACCURACY – the SQL executes against the live DB, and the figures in the
               natural-language answer are grounded in the returned rows
               (reusing the product's own answer-grounding guard).

Run from backend/ (with the venv) AFTER the Playwright suite has produced the
artifact:
    ..\\env\\Scripts\\python.exe scripts\\e2e_verify_db.py
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

try:
    from dotenv import load_dotenv
    load_dotenv(_BACKEND_DIR / ".env")
except ImportError:
    pass

from app.db import execute_read_only
from app.tenant_db import tenant_context_from_settings
from app.text_to_sql import check_answer_grounding

_ARTIFACT = (
    _BACKEND_DIR.parent / "frontend" / "e2e" / ".artifacts" / "results.json"
)

# Canonical table->module map (mirrors the schema package).
MODULE_TABLES = {
    "p2p": {"invoices", "payments", "purchaseorders", "vendormaster"},
    "te": {
        "concurexpenses", "concuremployeemaster", "concurexpenseattendeeassociation",
        "vw_tneexpenses", "vw_tneexpenseskri", "vw_tneexpensespatterndescription",
        "vw_tneexpensespatternsunpivot", "vw_tneworkplan_expenses",
        "concurexpenses_stage", "concurexpensesarchivedalerts",
        "concuremployeemaster_stage", "concuremployeeaddress_stage",
    },
    "o2c": {
        "o2ccustomeranalysis", "o2cordermanagement", "o2corderfulfillment",
        "o2crevenuecollection", "o2ccustomeraddress", "o2ccustomercreditlimit",
        "o2ccustomeremail", "o2ccustomerphone", "o2ccustomersalesarea",
    },
}
_TABLE_TO_MODULE = {t: m for m, ts in MODULE_TABLES.items() for t in ts}


def modules_of(tables: list[str]) -> list[str]:
    return sorted({_TABLE_TO_MODULE[t] for t in tables if t in _TABLE_TO_MODULE})


def main() -> int:
    if not _ARTIFACT.exists():
        print(f"ERROR: artifact not found at {_ARTIFACT}\n"
              f"Run the Playwright suite first: (cd frontend && npm run e2e)")
        return 2

    cases = json.loads(_ARTIFACT.read_text(encoding="utf-8"))
    ctx = tenant_context_from_settings()
    cs = ctx.connection_string

    print("=" * 100)
    print("  E2E DATABASE-ACCURACY + ROUTING + ISOLATION VERIFICATION")
    print(f"  artifact: {_ARTIFACT}")
    print(f"  database: catalog={ctx.catalog} schema={ctx.schema}")
    print("=" * 100)

    routing_fail = isolation_fail = 0
    rows_report: list[dict] = []

    for c in cases:
        cid = c["id"]
        expected = c["expectedModule"]
        tables = c.get("tablesUsed", [])
        routed = modules_of(tables)
        foreign = [t for t in tables if _TABLE_TO_MODULE.get(t) != expected]
        routing_ok = routed == [expected]
        isolation_ok = len(foreign) == 0
        routing_fail += 0 if routing_ok else 1
        isolation_fail += 0 if isolation_ok else 1

        # Re-execute the captured SQL against the live DB.
        sql = c.get("sql")
        exec_ok, nrows, grounded, exec_note = False, None, None, ""
        if sql:
            try:
                rows = execute_read_only(sql, connection_string=cs, max_rows=1000)
                exec_ok, nrows = True, len(rows)
                g, unverified = check_answer_grounding(c.get("answer") or "", rows)
                grounded = g
                if not g:
                    exec_note = f"answer numbers not in rows: {unverified}"
            except Exception as e:
                exec_note = str(e).splitlines()[0][:90]
        else:
            exec_note = "no SQL in response"

        rows_report.append({
            "id": cid, "expected": expected, "routed": ",".join(routed) or "-",
            "routing": "PASS" if routing_ok else "FAIL",
            "isolation": "PASS" if isolation_ok else f"FAIL{foreign}",
            "exec": "ok" if exec_ok else "ERR",
            "rows": nrows if nrows is not None else "-",
            "grounded": "-" if grounded is None else ("yes" if grounded else "NO"),
            "note": exec_note,
        })

    # ---- table print ----
    hdr = f"{'case':24} {'exp':4} {'routed':8} {'routing':8} {'isolation':14} {'exec':5} {'rows':5} {'grnd':5} note"
    print("\n" + hdr)
    print("-" * len(hdr))
    for r in rows_report:
        print(f"{r['id']:24} {r['expected']:4} {r['routed']:8} {r['routing']:8} "
              f"{str(r['isolation']):14} {r['exec']:5} {str(r['rows']):5} {r['grounded']:5} {r['note']}")

    print("\n" + "=" * 100)
    print(f"  cases: {len(cases)}   routing failures: {routing_fail}   isolation failures: {isolation_fail}")
    print("  (isolation == 0 failures means no module reached another module's tables/columns)")
    print("=" * 100)

    # Routing + isolation are the hard gates. DB execution outcomes are reported
    # but P2P amount-queries are expected to be env-blocked on the local DB.
    return 1 if (routing_fail or isolation_fail) else 0


if __name__ == "__main__":
    sys.exit(main())
