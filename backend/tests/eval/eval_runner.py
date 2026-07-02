"""
Eval runner for routing + validation correctness.

Checks three things per case (no LLM, no DB required):

  (a) module_for_tables(expected_tables) == expected_module
      — the deterministic table→module mapping is self-consistent with the labels.

  (b) validate_sql_allowlist(gold_sql, catalog, schema, module=expected_module)
      returns (True, "") — gold SQL is accepted under the declared module.

  (c) The same gold_sql is REJECTED under EVERY other known module
      (cross-module lock — generalized to N modules, not just one opposite).

Usage (standalone):
    python -m tests.eval.eval_runner          # from backend/
    python tests/eval/eval_runner.py          # from backend/
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Locate cases.json next to this file regardless of cwd
# ---------------------------------------------------------------------------
_CASES_PATH = Path(__file__).with_name("cases.json")

# ---------------------------------------------------------------------------
# Module constants (imported at runtime so the product code path is exercised)
# ---------------------------------------------------------------------------
from app.schema import KNOWN_MODULES, module_for_tables
from app.sql_validate import validate_sql_allowlist


def _other_modules(module: str) -> list[str]:
    """Every known module except the given one (generalizes the old single
    'opposite' to an arbitrary number of modules)."""
    return [m for m in KNOWN_MODULES if m != module]


_CATALOG = "ProjectDB"
_SCHEMA = "Analytics"


def run_eval(
    cases: list[dict[str, Any]],
    isolation_negatives: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate a list of labelled cases.

    Returns::

        {
            "total": int,
            "passed": int,
            "failed": int,
            "failures": [
                {
                    "id": str,
                    "check": str,          # "routing" | "validation_accept" | "validation_reject"
                    "expected": str,
                    "actual": str,
                    "detail": str,
                }
            ]
        }
    """
    failures: list[dict[str, str]] = []

    for case in cases:
        cid: str = case["id"]
        expected_module: str = case["expected_module"]
        expected_tables: list[str] = case["expected_tables"]
        gold_sql: str = case["gold_sql"]
        other_modules: list[str] = _other_modules(expected_module)

        # ------------------------------------------------------------------ #
        # (a) Routing self-consistency                                         #
        # ------------------------------------------------------------------ #
        inferred = module_for_tables(expected_tables)
        if inferred != expected_module:
            failures.append(
                {
                    "id": cid,
                    "check": "routing",
                    "expected": expected_module,
                    "actual": inferred,
                    "detail": (
                        f"module_for_tables({expected_tables!r}) returned "
                        f"'{inferred}', expected '{expected_module}'"
                    ),
                }
            )

        # ------------------------------------------------------------------ #
        # (b) Gold SQL accepted under expected module                          #
        # ------------------------------------------------------------------ #
        ok, err = validate_sql_allowlist(gold_sql, _CATALOG, _SCHEMA, module=expected_module)
        if not ok:
            failures.append(
                {
                    "id": cid,
                    "check": "validation_accept",
                    "expected": "PASS",
                    "actual": "FAIL",
                    "detail": err,
                }
            )

        # ------------------------------------------------------------------ #
        # (c) Gold SQL REJECTED under EVERY other module (cross-module lock)    #
        # ------------------------------------------------------------------ #
        for other_module in other_modules:
            ok_opp, _err_opp = validate_sql_allowlist(
                gold_sql, _CATALOG, _SCHEMA, module=other_module
            )
            if ok_opp:
                failures.append(
                    {
                        "id": cid,
                        "check": "validation_reject",
                        "expected": "FAIL (cross-module lock)",
                        "actual": "PASS (leaked through)",
                        "detail": (
                            f"gold_sql for module '{expected_module}' was accepted "
                            f"under other module '{other_module}' — cross-module lock broken"
                        ),
                    }
                )

    # ------------------------------------------------------------------ #
    # (d) Explicit negative cross-module isolation cases                   #
    #     Submit SQL that references another module's tables/columns under  #
    #     a given module and assert the validator REJECTS it.               #
    # ------------------------------------------------------------------ #
    n_negative = 0
    for neg in isolation_negatives or []:
        n_negative += 1
        nid: str = neg["id"]
        submit_module: str = neg["submit_module"]
        sql: str = neg["sql"]
        needle: str = neg.get("must_reject_contains", "")
        ok, err = validate_sql_allowlist(sql, _CATALOG, _SCHEMA, module=submit_module)
        if ok:
            failures.append(
                {
                    "id": nid,
                    "check": "isolation_negative",
                    "expected": "REJECT (foreign module reference)",
                    "actual": "ACCEPTED (isolation breach)",
                    "detail": (
                        f"SQL submitted under module '{submit_module}' referenced another "
                        f"module's tables/columns but was ACCEPTED: {sql}"
                    ),
                }
            )
        elif needle and needle not in err:
            failures.append(
                {
                    "id": nid,
                    "check": "isolation_negative",
                    "expected": f"reject mentioning {needle!r}",
                    "actual": f"rejected with: {err}",
                    "detail": "rejected (good) but for an unexpected reason",
                }
            )

    total = len(cases) + n_negative
    failed = len(failures)
    return {
        "total": total,
        "cases": len(cases),
        "isolation_negatives": n_negative,
        "passed": total - failed,
        "failed": failed,
        "failures": failures,
    }


def load_cases(path: Path | None = None) -> list[dict[str, Any]]:
    """Load and return the cases list from cases.json."""
    target = path or _CASES_PATH
    with open(target, encoding="utf-8") as fh:
        data = json.load(fh)
    return data["cases"]


def load_isolation_negatives(path: Path | None = None) -> list[dict[str, Any]]:
    """Load and return the explicit negative cross-module isolation cases."""
    target = path or _CASES_PATH
    with open(target, encoding="utf-8") as fh:
        data = json.load(fh)
    return data.get("isolation_negatives", [])


def _print_report(summary: dict[str, Any]) -> None:
    print()
    print("=" * 60)
    print("  ROUTING + VALIDATION EVAL REPORT")
    print("=" * 60)
    print(f"  Total checks: {summary['total']}  "
          f"(cases={summary.get('cases', '?')}, isolation_negatives={summary.get('isolation_negatives', 0)})")
    print(f"  Passed      : {summary['passed']}")
    print(f"  Failed      : {summary['failed']}")
    print("=" * 60)
    if summary["failures"]:
        print()
        print("FAILURES:")
        for i, f in enumerate(summary["failures"], 1):
            print(f"\n  [{i}] case={f['id']}  check={f['check']}")
            print(f"      expected : {f['expected']}")
            print(f"      actual   : {f['actual']}")
            print(f"      detail   : {f['detail']}")
    else:
        print()
        print("  All checks passed.")
    print()


if __name__ == "__main__":
    cases = load_cases()
    negatives = load_isolation_negatives()
    summary = run_eval(cases, negatives)
    _print_report(summary)
    sys.exit(0 if summary["failed"] == 0 else 1)
