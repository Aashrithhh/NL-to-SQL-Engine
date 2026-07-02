"""
Schema consistency tests — guard against schema drift across all three modules.

These tests operate entirely on in-memory schema objects (no DB connection).
They encode invariants that currently hold so that future edits to the schema
files or data files immediately surface the affected column/table.

Run from backend/:
    ../env/Scripts/python.exe -m unittest tests.test_schema_consistency -v
"""

import json
import unittest
from pathlib import Path

# Bootstrap minimal env vars so _common.get_settings() doesn't raise on import.
import os
os.environ.setdefault("DATABASE_URL", "placeholder_for_tests")
os.environ.setdefault("DATABASE_CATALOG", "ProjectDB")
os.environ.setdefault("DATABASE_SCHEMA", "Analytics")

from app.schema import schema_o2c, schema_p2p, schema_te  # noqa: E402

_DATA_DIR = Path(__file__).resolve().parent.parent / "app" / "data"
_TE_JSON = _DATA_DIR / "te-schema-columns.json"
_O2C_JSON = _DATA_DIR / "o2c-schema-columns.json"

# Expected O2C object list (the canonical set used by regen_o2c_columns.py).
# Staging / archived-alert tables are deliberately excluded.
_EXPECTED_O2C_TABLES = {
    "O2CCustomerAnalysis",
    "O2COrderManagement",
    "O2COrderFulfillment",
    "O2CRevenueCollection",
    "O2CCustomerAddress",
    "O2CCustomerCreditLimit",
    "O2CCustomerEmail",
    "O2CCustomerPhone",
    "O2CCustomerSalesArea",
}

# Expected TE object list (the canonical set used by regen_te_columns.py).
_EXPECTED_TE_TABLES = {
    "ConcurExpenses",
    "ConcurExpenses_Stage",
    "ConcurExpensesArchivedAlerts",
    "ConcurExpenseAttendeeAssociation",
    "ConcurEmployeeMaster",
    "ConcurEmployeeMaster_Stage",
    "ConcurEmployeeAddress_Stage",
    "VW_TNEExpenses",
    "VW_TNEExpensesKRI",
    "VW_TNEExpensespatterndescription",
    "VW_TNEExpensesPatternsUnpivot",
    "VW_TNEWorkPlan_Expenses",
}


class P2PSchemaConsistencyTests(unittest.TestCase):
    """Invariants for the Procure-to-Pay (P2P) schema module."""

    # ------------------------------------------------------------------
    # COLUMN_GLOSSARY: every column entry must exist in the allowlist
    # ------------------------------------------------------------------

    def test_p2p_glossary_columns_in_allowlist(self) -> None:
        """Every column in P2P COLUMN_GLOSSARY must exist in ALLOWED_COLUMNS_BY_TABLE."""
        violations: list[str] = []
        for table, entries in schema_p2p.COLUMN_GLOSSARY.items():
            allowed = schema_p2p.ALLOWED_COLUMNS_BY_TABLE.get(table, frozenset())
            for entry in entries:
                col = entry["column"]
                if col not in allowed:
                    violations.append(f"{table}.{col}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "COLUMN_GLOSSARY references columns absent from ALLOWED_COLUMNS_BY_TABLE "
                "(schema drift). Fix the allowlist or the glossary CSV for: "
                + ", ".join(violations)
            ),
        )

    # ------------------------------------------------------------------
    # PATTERN_LOOKUP: every entry's table_short must be a known P2P table
    # ------------------------------------------------------------------

    def test_p2p_pattern_lookup_table_short_valid(self) -> None:
        """Every P2P PATTERN_LOOKUP entry must reference a table in TABLE_SHORT_NAMES."""
        known = set(schema_p2p.TABLE_SHORT_NAMES.keys())
        violations: list[str] = []
        for pid, entry in schema_p2p.PATTERN_LOOKUP.items():
            ts = entry.get("table_short", "")
            if ts not in known:
                violations.append(f"{pid} -> table_short={ts!r}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "P2P PATTERN_LOOKUP entries reference unknown table_short values "
                "(schema drift or CSV mis-mapping): " + "; ".join(violations)
            ),
        )

    # ------------------------------------------------------------------
    # VALUE_HINTS: every hint key MUST be an allowlisted column. The 14
    # previously-divergent columns were confirmed against the live DB and
    # promoted into the allowlist in schema_p2p.py, so this is now a strict
    # "no divergence" guard (a generator value-hint the validator would
    # reject is a bug).
    # ------------------------------------------------------------------

    def test_p2p_value_hints_columns_in_allowlist(self) -> None:
        out_of_allowlist: set[str] = set()
        for table, hints in schema_p2p.VALUE_HINTS.items():
            allowed = schema_p2p.ALLOWED_COLUMNS_BY_TABLE.get(table, frozenset())
            for col in hints.keys():
                if col not in allowed:
                    out_of_allowlist.add(f"{table}.{col}")

        self.assertEqual(
            out_of_allowlist,
            set(),
            msg=(
                "P2P VALUE_HINTS keys not in ALLOWED_COLUMNS_BY_TABLE — the generator "
                "would emit a value-domain hint for a column the validator rejects. "
                "Add the column to the frozenset in schema_p2p.py (if it exists in the "
                "DB) or remove the stray hint from value-hints.json: "
                + ", ".join(sorted(out_of_allowlist))
            ),
        )


class TESchemaConsistencyTests(unittest.TestCase):
    """Invariants for the Travel & Expense (T&E) schema module."""

    # ------------------------------------------------------------------
    # COLUMN_GLOSSARY and VALUE_HINTS are currently empty for T&E (no
    # dict-*.csv has been authored for the Concur tables).  These tests
    # confirm that emptiness is still the case so accidental partial
    # population does not silently break the consistency guarantee.
    # ------------------------------------------------------------------

    def test_te_glossary_columns_in_allowlist(self) -> None:
        """Every column in TE COLUMN_GLOSSARY must exist in ALLOWED_COLUMNS_BY_TABLE.
        Currently the glossary is empty; the test passes vacuously and guards
        any future entries."""
        violations: list[str] = []
        for table, entries in schema_te.COLUMN_GLOSSARY.items():
            allowed = schema_te.ALLOWED_COLUMNS_BY_TABLE.get(table, frozenset())
            for entry in entries:
                col = entry["column"]
                if col not in allowed:
                    violations.append(f"{table}.{col}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "TE COLUMN_GLOSSARY references columns absent from "
                "ALLOWED_COLUMNS_BY_TABLE: " + ", ".join(violations)
            ),
        )

    def test_te_value_hints_columns_in_allowlist(self) -> None:
        """Every top-level column key in TE VALUE_HINTS must exist in ALLOWED_COLUMNS_BY_TABLE.
        Currently VALUE_HINTS is empty; the test passes vacuously and guards future entries."""
        violations: list[str] = []
        for table, hints in schema_te.VALUE_HINTS.items():
            allowed = schema_te.ALLOWED_COLUMNS_BY_TABLE.get(table, frozenset())
            for col in hints.keys():
                if col not in allowed:
                    violations.append(f"{table}.{col}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "TE VALUE_HINTS references columns absent from ALLOWED_COLUMNS_BY_TABLE: "
                + ", ".join(violations)
            ),
        )

    def test_te_pattern_lookup_table_short_valid(self) -> None:
        """Every TE PATTERN_LOOKUP entry must reference a table in TABLE_SHORT_NAMES."""
        known = set(schema_te.TABLE_SHORT_NAMES.keys())
        violations: list[str] = []
        for pid, entry in schema_te.PATTERN_LOOKUP.items():
            ts = entry.get("table_short", "")
            if ts not in known:
                violations.append(f"{pid} -> table_short={ts!r}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "TE PATTERN_LOOKUP entries reference unknown table_short values: "
                + "; ".join(violations)
            ),
        )

    # ------------------------------------------------------------------
    # te-schema-columns.json ↔ TABLE_SHORT_NAMES exact equality
    # ------------------------------------------------------------------

    def test_te_json_tables_match_table_short_names(self) -> None:
        """Table keys in te-schema-columns.json must exactly equal schema_te.TABLE_SHORT_NAMES keys."""
        self.assertTrue(
            _TE_JSON.exists(),
            msg=f"te-schema-columns.json not found at {_TE_JSON}",
        )
        with open(_TE_JSON, encoding="utf-8") as fh:
            json_data = json.load(fh)
        json_tables = set(json_data.keys())
        short_names = set(schema_te.TABLE_SHORT_NAMES.keys())

        in_json_not_short = json_tables - short_names
        in_short_not_json = short_names - json_tables

        self.assertEqual(
            in_json_not_short,
            set(),
            msg=(
                "Tables in te-schema-columns.json NOT in TABLE_SHORT_NAMES "
                "(add to TABLE_SHORT_NAMES or remove from JSON): "
                + ", ".join(sorted(in_json_not_short))
            ),
        )
        self.assertEqual(
            in_short_not_json,
            set(),
            msg=(
                "Tables in TABLE_SHORT_NAMES NOT in te-schema-columns.json "
                "(run regen_te_columns.py or fix TABLE_SHORT_NAMES): "
                + ", ".join(sorted(in_short_not_json))
            ),
        )

    def test_te_json_tables_equal_expected_canonical_set(self) -> None:
        """te-schema-columns.json must contain exactly the canonical T&E object list."""
        self.assertTrue(
            _TE_JSON.exists(),
            msg=f"te-schema-columns.json not found at {_TE_JSON}",
        )
        with open(_TE_JSON, encoding="utf-8") as fh:
            json_data = json.load(fh)
        json_tables = set(json_data.keys())

        extra = json_tables - _EXPECTED_TE_TABLES
        missing = _EXPECTED_TE_TABLES - json_tables

        self.assertEqual(
            extra,
            set(),
            msg=(
                "Unexpected tables in te-schema-columns.json "
                "(add to _EXPECTED_TE_TABLES or remove from JSON): "
                + ", ".join(sorted(extra))
            ),
        )
        self.assertEqual(
            missing,
            set(),
            msg=(
                "Expected TE tables missing from te-schema-columns.json "
                "(run regen_te_columns.py): " + ", ".join(sorted(missing))
            ),
        )

    def test_te_concur_expenses_has_many_columns(self) -> None:
        """ConcurExpenses must expose >100 columns (the real table has 470)."""
        cols = schema_te.ALLOWED_COLUMNS_BY_TABLE.get("ConcurExpenses", frozenset())
        self.assertGreater(
            len(cols),
            100,
            msg=(
                f"ConcurExpenses has only {len(cols)} columns in the allowlist — "
                "expected >100. Run regen_te_columns.py to refresh te-schema-columns.json."
            ),
        )

    def test_te_concur_expenses_present_in_table_short_names(self) -> None:
        """ConcurExpenses must be a key in schema_te.TABLE_SHORT_NAMES."""
        self.assertIn(
            "ConcurExpenses",
            schema_te.TABLE_SHORT_NAMES,
            msg="ConcurExpenses is missing from schema_te.TABLE_SHORT_NAMES.",
        )


class O2CSchemaConsistencyTests(unittest.TestCase):
    """Invariants for the Order-to-Cash (O2C) schema module."""

    def test_o2c_glossary_columns_in_allowlist(self) -> None:
        """Every column in O2C COLUMN_GLOSSARY must exist in ALLOWED_COLUMNS_BY_TABLE.
        Currently the glossary is empty; the test passes vacuously and guards
        any future entries."""
        violations: list[str] = []
        for table, entries in schema_o2c.COLUMN_GLOSSARY.items():
            allowed = schema_o2c.ALLOWED_COLUMNS_BY_TABLE.get(table, frozenset())
            for entry in entries:
                col = entry["column"]
                if col not in allowed:
                    violations.append(f"{table}.{col}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "O2C COLUMN_GLOSSARY references columns absent from "
                "ALLOWED_COLUMNS_BY_TABLE: " + ", ".join(violations)
            ),
        )

    def test_o2c_value_hints_columns_in_allowlist(self) -> None:
        """Every top-level column key in O2C VALUE_HINTS must exist in ALLOWED_COLUMNS_BY_TABLE.
        Currently VALUE_HINTS is empty; the test passes vacuously and guards future entries."""
        violations: list[str] = []
        for table, hints in schema_o2c.VALUE_HINTS.items():
            allowed = schema_o2c.ALLOWED_COLUMNS_BY_TABLE.get(table, frozenset())
            for col in hints.keys():
                if col not in allowed:
                    violations.append(f"{table}.{col}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "O2C VALUE_HINTS references columns absent from ALLOWED_COLUMNS_BY_TABLE: "
                + ", ".join(violations)
            ),
        )

    def test_o2c_pattern_lookup_table_short_valid(self) -> None:
        """Every O2C PATTERN_LOOKUP entry must reference a table in TABLE_SHORT_NAMES."""
        known = set(schema_o2c.TABLE_SHORT_NAMES.keys())
        violations: list[str] = []
        for pid, entry in schema_o2c.PATTERN_LOOKUP.items():
            ts = entry.get("table_short", "")
            if ts not in known:
                violations.append(f"{pid} -> table_short={ts!r}")
        self.assertEqual(
            violations,
            [],
            msg=(
                "O2C PATTERN_LOOKUP entries reference unknown table_short values: "
                + "; ".join(violations)
            ),
        )

    def test_o2c_json_tables_match_table_short_names(self) -> None:
        """Table keys in o2c-schema-columns.json must equal schema_o2c.TABLE_SHORT_NAMES keys."""
        self.assertTrue(_O2C_JSON.exists(), msg=f"o2c-schema-columns.json not found at {_O2C_JSON}")
        with open(_O2C_JSON, encoding="utf-8") as fh:
            json_data = json.load(fh)
        json_tables = set(json_data.keys())
        short_names = set(schema_o2c.TABLE_SHORT_NAMES.keys())
        self.assertEqual(
            json_tables,
            short_names,
            msg=(
                "o2c-schema-columns.json keys != TABLE_SHORT_NAMES "
                "(run regen_o2c_columns.py or fix TABLE_SHORT_NAMES). "
                f"json-only={sorted(json_tables - short_names)}, "
                f"short-only={sorted(short_names - json_tables)}"
            ),
        )

    def test_o2c_json_tables_equal_expected_canonical_set(self) -> None:
        """o2c-schema-columns.json must contain exactly the canonical O2C object list."""
        self.assertTrue(_O2C_JSON.exists(), msg=f"o2c-schema-columns.json not found at {_O2C_JSON}")
        with open(_O2C_JSON, encoding="utf-8") as fh:
            json_data = json.load(fh)
        json_tables = set(json_data.keys())
        extra = json_tables - _EXPECTED_O2C_TABLES
        missing = _EXPECTED_O2C_TABLES - json_tables
        self.assertEqual(extra, set(), msg=f"Unexpected tables in o2c-schema-columns.json: {sorted(extra)}")
        self.assertEqual(missing, set(), msg=f"Expected O2C tables missing (run regen_o2c_columns.py): {sorted(missing)}")

    def test_o2c_no_staging_or_archive_tables_exposed(self) -> None:
        """Staging / archived-alert tables must never be exposed by the O2C module."""
        bad = [
            t for t in schema_o2c.TABLE_SHORT_NAMES
            if t.lower().endswith(("_stage", "archivedalerts"))
        ]
        self.assertEqual(bad, [], msg=f"Staging/archive tables leaked into O2C: {bad}")

    def test_o2c_order_management_has_many_columns(self) -> None:
        """O2COrderManagement must expose >100 columns (the real table has 229)."""
        cols = schema_o2c.ALLOWED_COLUMNS_BY_TABLE.get("O2COrderManagement", frozenset())
        self.assertGreater(
            len(cols),
            100,
            msg=(
                f"O2COrderManagement has only {len(cols)} columns — expected >100. "
                "Run regen_o2c_columns.py to refresh o2c-schema-columns.json."
            ),
        )

    def test_o2c_legacy_flag_columns_not_in_allowlist(self) -> None:
        """The legacy FMO2C### flag columns must NOT appear in any O2C allowlist
        (they do not exist in the live tables)."""
        offenders: list[str] = []
        for table, cols in schema_o2c.ALLOWED_COLUMNS_BY_TABLE.items():
            for c in cols:
                if c.upper().startswith("FMO2C"):
                    offenders.append(f"{table}.{c}")
        self.assertEqual(offenders, [], msg=f"Legacy FMO2C columns present: {offenders}")


if __name__ == "__main__":
    unittest.main()
