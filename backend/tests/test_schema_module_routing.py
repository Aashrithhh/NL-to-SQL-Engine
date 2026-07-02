"""
Tests for the schema/ package split and P2P/T&E/O2C query routing.

Covers:
  - package public interface + merged back-compat symbols
  - deterministic module helpers (normalize_module, module_for_tables)
  - module-scoped planner / generator prompts
  - semantic module classifier + explicit-request override
  - plan_query / resolve_patterns scoping to the routed module
  - T&E / O2C incompleteness markers (glossary / value hints / joins)
  - cross-module validation isolation across all three modules
"""
import unittest
from unittest.mock import patch

import app.schema as schema
from app.schema import schema_o2c, schema_p2p, schema_te
from app import text_to_sql
from app.sql_validate import validate_sql_allowlist

CAT, SCH = "ProjectDB", "Analytics"

P2P_TABLES = {"Invoices", "Payments", "PurchaseOrders", "VendorMaster"}


class SchemaPackageInterfaceTests(unittest.TestCase):
    def test_p2p_module_owns_only_p2p_tables(self) -> None:
        self.assertEqual(
            set(schema_p2p.TABLE_SHORT_NAMES),
            {"Invoices", "Payments", "PurchaseOrders", "VendorMaster"},
        )

    def test_te_module_owns_concur_expense_tables(self) -> None:
        names = set(schema_te.TABLE_SHORT_NAMES)
        self.assertIn("ConcurExpenses", names)
        self.assertIn("ConcurEmployeeMaster", names)
        self.assertIn("ConcurExpenseAttendeeAssociation", names)
        # No P2P table leaks into the T&E module.
        self.assertEqual(names & {"Invoices", "Payments", "PurchaseOrders", "VendorMaster"}, set())

    def test_o2c_module_owns_only_o2c_tables(self) -> None:
        names = set(schema_o2c.TABLE_SHORT_NAMES)
        self.assertEqual(
            names,
            {
                "O2CCustomerAnalysis", "O2COrderManagement", "O2COrderFulfillment",
                "O2CRevenueCollection", "O2CCustomerAddress", "O2CCustomerCreditLimit",
                "O2CCustomerEmail", "O2CCustomerPhone", "O2CCustomerSalesArea",
            },
        )
        # No P2P / T&E table leaks into the O2C module.
        self.assertEqual(names & P2P_TABLES, set())
        self.assertNotIn("ConcurExpenses", names)
        # No staging / archived-alert table is exposed.
        self.assertFalse([n for n in names if n.lower().endswith(("_stage", "archivedalerts"))])

    def test_merged_tables_cover_all_modules(self) -> None:
        merged = set(schema.TABLE_SHORT_NAMES)
        self.assertTrue(P2P_TABLES <= merged)
        self.assertIn("ConcurExpenses", merged)
        self.assertIn("O2CCustomerAnalysis", merged)
        self.assertEqual(
            merged,
            set(schema_p2p.TABLE_SHORT_NAMES)
            | set(schema_te.TABLE_SHORT_NAMES)
            | set(schema_o2c.TABLE_SHORT_NAMES),
        )

    def test_all_allowed_columns_is_union(self) -> None:
        union = frozenset().union(*schema.ALLOWED_COLUMNS_BY_TABLE.values())
        self.assertEqual(schema.ALL_ALLOWED_COLUMNS, union)
        # A P2P-only, a T&E-only, and an O2C-only column all resolve through the merged set.
        self.assertIn("PONumber", schema.ALL_ALLOWED_COLUMNS)
        self.assertIn("MerchantName", schema.ALL_ALLOWED_COLUMNS)
        self.assertIn("SalesOrderNumber", schema.ALL_ALLOWED_COLUMNS)

    @unittest.skipUnless(
        schema_p2p.PATTERN_LOOKUP,
        "analytics pattern catalog (data/patterns-export.csv) not bundled",
    )
    def test_pattern_lookup_is_partitioned_by_module(self) -> None:
        p2p_ids = set(schema_p2p.PATTERN_LOOKUP)
        te_ids = set(schema_te.PATTERN_LOOKUP)
        o2c_ids = set(schema_o2c.PATTERN_LOOKUP)
        self.assertTrue(p2p_ids, "expected some P2P patterns")
        self.assertTrue(te_ids, "expected some T&E patterns")
        self.assertTrue(o2c_ids, "expected some O2C patterns")
        self.assertEqual(p2p_ids & te_ids, set(), "pattern ids must not overlap")
        self.assertEqual(p2p_ids & o2c_ids, set(), "pattern ids must not overlap")
        self.assertEqual(te_ids & o2c_ids, set(), "pattern ids must not overlap")
        self.assertEqual(p2p_ids | te_ids | o2c_ids, set(schema.PATTERN_LOOKUP))

    def test_te_patterns_are_expenses_only(self) -> None:
        for entry in schema_te.PATTERN_LOOKUP.values():
            self.assertEqual(entry["table_short"], "ConcurExpenses")

    def test_o2c_patterns_bucketed_to_order_or_revenue(self) -> None:
        for entry in schema_o2c.PATTERN_LOOKUP.values():
            self.assertIn(entry["table_short"], {"O2COrderManagement", "O2CRevenueCollection"})


class ModuleHelperTests(unittest.TestCase):
    def test_normalize_module_accepts_spellings(self) -> None:
        self.assertEqual(schema.normalize_module("p2p"), "p2p")
        self.assertEqual(schema.normalize_module("Procure-to-Pay"), "p2p")
        self.assertEqual(schema.normalize_module("T&E"), "te")
        self.assertEqual(schema.normalize_module("travel and expense"), "te")
        self.assertEqual(schema.normalize_module("expenses"), "te")

    def test_normalize_module_accepts_o2c_spellings(self) -> None:
        for label in (
            "o2c", "O2C", "Order-to-Cash", "order to cash", "sales orders",
            "customer billing", "accounts receivable", "AR", "collections",
            "customer payments", "revenue collection",
        ):
            self.assertEqual(schema.normalize_module(label), "o2c", msg=label)

    def test_normalize_module_rejects_unknown(self) -> None:
        self.assertIsNone(schema.normalize_module("garbage"))
        self.assertIsNone(schema.normalize_module(None))

    def test_module_for_tables_is_deterministic(self) -> None:
        self.assertEqual(schema.module_for_tables(["ConcurExpenses"]), "te")
        self.assertEqual(schema.module_for_tables(["Invoices", "Payments"]), "p2p")
        self.assertEqual(schema.module_for_tables(["O2COrderManagement"]), "o2c")
        # Any T&E table present routes to te (over p2p).
        self.assertEqual(schema.module_for_tables(["Invoices", "ConcurExpenses"]), "te")
        # Any O2C table present routes to o2c (highest precedence).
        self.assertEqual(schema.module_for_tables(["Invoices", "O2CRevenueCollection"]), "o2c")
        self.assertEqual(schema.module_for_tables(["ConcurExpenses", "O2CCustomerAnalysis"]), "o2c")

    def test_get_schema_module_defaults_to_p2p(self) -> None:
        self.assertIs(schema.get_schema_module(None), schema_p2p)
        self.assertIs(schema.get_schema_module("te"), schema_te)
        self.assertIs(schema.get_schema_module("o2c"), schema_o2c)


class ModuleScopedPromptTests(unittest.TestCase):
    def test_p2p_planner_excludes_expenses(self) -> None:
        prompt = schema.build_planner_prompt(CAT, SCH, module="p2p")
        self.assertIn("[Invoices]", prompt)
        self.assertNotIn("[Expenses]", prompt)
        self.assertIn("Procure-to-Pay", prompt)

    def test_te_planner_excludes_p2p_tables(self) -> None:
        prompt = schema.build_planner_prompt(CAT, SCH, module="te")
        self.assertIn("[ConcurExpenses]", prompt)
        self.assertNotIn("[Invoices]", prompt)
        self.assertIn("Travel & Expense", prompt)

    def test_te_generator_is_scoped_to_expenses(self) -> None:
        prompt = schema.build_generator_prompt(["ConcurExpenses"], [], CAT, SCH, module="te")
        self.assertIn("[ConcurExpenses]", prompt)
        # No P2P column glossary leaks into a T&E prompt.
        self.assertNotIn("Column definitions for [VendorMaster]", prompt)

    def test_te_generator_emits_join_when_two_tables(self) -> None:
        prompt = schema.build_generator_prompt(
            ["ConcurExpenses", "ConcurEmployeeMaster"], [], CAT, SCH, module="te"
        )
        self.assertIn("ConcurExpenses.EmployeeNumber = ConcurEmployeeMaster.EmployeeNumber", prompt)

    def test_p2p_generator_default_matches_explicit_p2p(self) -> None:
        # Back-compat: omitting module behaves exactly like module="p2p".
        default = schema.build_generator_prompt(["VendorMaster"], [], CAT, SCH)
        explicit = schema.build_generator_prompt(["VendorMaster"], [], CAT, SCH, module="p2p")
        self.assertEqual(default, explicit)
        self.assertIn("China -> 'CN'", default)  # P2P value-hint guidance preserved

    def test_o2c_planner_excludes_other_modules(self) -> None:
        prompt = schema.build_planner_prompt(CAT, SCH, module="o2c")
        self.assertIn("[O2CCustomerAnalysis]", prompt)
        self.assertIn("Order-to-Cash", prompt)
        self.assertNotIn("[Invoices]", prompt)
        self.assertNotIn("[ConcurExpenses]", prompt)

    def test_o2c_generator_emits_verified_join(self) -> None:
        prompt = schema.build_generator_prompt(
            ["O2COrderManagement", "O2COrderFulfillment"], [], CAT, SCH, module="o2c"
        )
        self.assertIn(
            "O2COrderManagement.SalesOrderNumber = O2COrderFulfillment.SalesOrderNumber",
            prompt,
        )

    def test_o2c_generator_customer_hub_join(self) -> None:
        prompt = schema.build_generator_prompt(
            ["O2CCustomerAnalysis", "O2CRevenueCollection"], [], CAT, SCH, module="o2c"
        )
        self.assertIn(
            "O2CCustomerAnalysis.CustomerNumber = O2CRevenueCollection.CustomerNumber",
            prompt,
        )


class TETablesWiredTests(unittest.TestCase):
    """T&E is now wired to the real Concur tables and is queryable."""

    def test_concur_expenses_has_real_columns(self) -> None:
        cols = schema_te.ALLOWED_COLUMNS_BY_TABLE["ConcurExpenses"]
        # A handful of real, introspected columns must be allowlisted.
        for c in ("EmployeeNumber", "TransactionAmount", "TransactionAmountRC", "MerchantName", "TransactionDate"):
            self.assertIn(c, cols)
        self.assertGreater(len(cols), 100)  # ConcurExpenses is wide (470 cols)

    def test_te_join_rules_reference_concur_expenses(self) -> None:
        self.assertTrue(schema_te.JOIN_RULES)
        joined = " ".join(expr for _, expr in schema_te.JOIN_RULES)
        self.assertIn("ConcurExpenses.EmployeeNumber = ConcurEmployeeMaster.EmployeeNumber", joined)


class TEIncompletenessTests(unittest.TestCase):
    """Remaining T&E gaps are asserted, not fabricated."""

    def test_te_has_no_column_glossary(self) -> None:
        self.assertEqual(schema_te.COLUMN_GLOSSARY, {})

    def test_te_has_no_value_hints(self) -> None:
        self.assertEqual(schema_te.VALUE_HINTS, {})


class O2CWiredTests(unittest.TestCase):
    """O2C is wired to the real Analytics.O2C* tables and is queryable."""

    def test_order_management_has_real_columns(self) -> None:
        cols = schema_o2c.ALLOWED_COLUMNS_BY_TABLE["O2COrderManagement"]
        for c in ("SalesOrderNumber", "CustomerNumber", "OrderDate", "AmountRC"):
            self.assertIn(c, cols)
        self.assertGreater(len(cols), 100)  # OrderManagement is wide (229 cols)

    def test_o2c_join_rules_reference_customer_number(self) -> None:
        self.assertTrue(schema_o2c.JOIN_RULES)
        joined = " ".join(expr for _, expr in schema_o2c.JOIN_RULES)
        self.assertIn(
            "O2CCustomerAnalysis.CustomerNumber = O2COrderManagement.CustomerNumber", joined
        )


class O2CIncompletenessTests(unittest.TestCase):
    """Remaining O2C gaps are asserted, not fabricated."""

    def test_o2c_has_no_column_glossary(self) -> None:
        self.assertEqual(schema_o2c.COLUMN_GLOSSARY, {})

    def test_o2c_has_no_value_hints(self) -> None:
        self.assertEqual(schema_o2c.VALUE_HINTS, {})

    def test_o2c_legacy_flag_columns_scrubbed(self) -> None:
        # Legacy FMO2C### flag columns do not exist in the live tables, so the
        # operational column-bearing fields must be blanked on every O2C pattern.
        for pid, entry in schema_o2c.PATTERN_LOOKUP.items():
            self.assertTrue(entry.get("legacy_flag_scrubbed"), msg=pid)
            self.assertEqual(entry.get("test_condition", ""), "", msg=pid)
            self.assertEqual(entry.get("amount_field", ""), "", msg=pid)
            # Description (planner context) is preserved.
            self.assertTrue(entry.get("description"), msg=pid)


class ModuleClassifierTests(unittest.TestCase):
    def test_classifier_routes_to_te(self) -> None:
        with patch.object(
            text_to_sql, "_llm_tool_call",
            return_value={"module": "te", "confidence": 0.9, "reason": "expense report"},
        ):
            self.assertEqual(text_to_sql.classify_module("show employee expense reports"), "te")

    def test_classifier_routes_to_p2p(self) -> None:
        with patch.object(
            text_to_sql, "_llm_tool_call",
            return_value={"module": "p2p", "confidence": 0.8, "reason": "vendor invoices"},
        ):
            self.assertEqual(text_to_sql.classify_module("top vendors by invoice amount"), "p2p")

    def test_classifier_routes_to_o2c(self) -> None:
        with patch.object(
            text_to_sql, "_llm_tool_call",
            return_value={"module": "o2c", "confidence": 0.9, "reason": "customer receivables"},
        ):
            self.assertEqual(
                text_to_sql.classify_module("which customers have overdue receivables"), "o2c"
            )

    def test_classifier_defaults_to_p2p_on_failure(self) -> None:
        with patch.object(text_to_sql, "_llm_tool_call", return_value=None):
            self.assertEqual(text_to_sql.classify_module("anything"), "p2p")

    def test_classifier_defaults_to_p2p_on_empty_message(self) -> None:
        # No LLM call needed for an empty message.
        with patch.object(text_to_sql, "_llm_tool_call", side_effect=AssertionError("should not call")):
            self.assertEqual(text_to_sql.classify_module("   "), "p2p")

    def test_explicit_request_module_overrides_classifier(self) -> None:
        # An explicit request module must not trigger the semantic classifier.
        with patch.object(text_to_sql, "classify_module", side_effect=AssertionError("should not classify")):
            self.assertEqual(text_to_sql.resolve_effective_module("t&e", "vendor invoices?"), "te")
            self.assertEqual(text_to_sql.resolve_effective_module("p2p", "expense reports?"), "p2p")
            self.assertEqual(text_to_sql.resolve_effective_module("o2c", "vendor invoices?"), "o2c")
            self.assertEqual(
                text_to_sql.resolve_effective_module("order-to-cash", "expense reports?"), "o2c"
            )

    def test_unknown_request_module_falls_back_to_classifier(self) -> None:
        with patch.object(text_to_sql, "classify_module", return_value="te") as m:
            self.assertEqual(text_to_sql.resolve_effective_module("nonsense", "q"), "te")
            m.assert_called_once()


class PlanQueryScopingTests(unittest.TestCase):
    def _planner_returning(self, tables, patterns):
        import json
        return json.dumps({"tables": tables, "patterns": patterns})

    def test_plan_query_te_rejects_cross_module_tables(self) -> None:
        # Planner (mocked) tries to return a P2P table for a T&E-routed query;
        # it must be rejected and fall back to the T&E table set.
        with patch.object(text_to_sql, "_llm_call", return_value=self._planner_returning(["Invoices"], [])):
            plan = text_to_sql.plan_query("q", CAT, SCH, module="te")
        self.assertNotIn("Invoices", plan["tables"])
        self.assertEqual(set(plan["tables"]), set(schema_te.TABLE_SHORT_NAMES))  # fallback = all te tables

    def test_plan_query_te_accepts_expenses(self) -> None:
        with patch.object(text_to_sql, "_llm_call", return_value=self._planner_returning(["ConcurExpenses"], [])):
            plan = text_to_sql.plan_query("q", CAT, SCH, module="te")
        self.assertEqual(plan["tables"], ["ConcurExpenses"])

    def test_plan_query_p2p_accepts_p2p_tables(self) -> None:
        with patch.object(
            text_to_sql, "_llm_call",
            return_value=self._planner_returning(["Invoices", "PurchaseOrders"], []),
        ):
            plan = text_to_sql.plan_query("q", CAT, SCH, module="p2p")
        self.assertEqual(set(plan["tables"]), {"Invoices", "PurchaseOrders"})

    def test_plan_query_o2c_rejects_cross_module_tables(self) -> None:
        with patch.object(
            text_to_sql, "_llm_call", return_value=self._planner_returning(["Invoices"], [])
        ):
            plan = text_to_sql.plan_query("q", CAT, SCH, module="o2c")
        self.assertNotIn("Invoices", plan["tables"])
        self.assertEqual(set(plan["tables"]), set(schema_o2c.TABLE_SHORT_NAMES))

    def test_plan_query_o2c_accepts_o2c_tables(self) -> None:
        with patch.object(
            text_to_sql, "_llm_call",
            return_value=self._planner_returning(["O2COrderManagement", "O2CCustomerAnalysis"], []),
        ):
            plan = text_to_sql.plan_query("q", CAT, SCH, module="o2c")
        self.assertEqual(set(plan["tables"]), {"O2COrderManagement", "O2CCustomerAnalysis"})

    @unittest.skipUnless(
        schema_te.PATTERN_LOOKUP and schema_o2c.PATTERN_LOOKUP,
        "analytics pattern catalog (data/patterns-export.csv) not bundled",
    )
    def test_resolve_patterns_scoped_to_module(self) -> None:
        te_pid = next(iter(schema_te.PATTERN_LOOKUP))
        # The T&E pattern id resolves under the te module...
        self.assertTrue(text_to_sql.resolve_patterns([te_pid], module="te"))
        # ...but not under p2p or o2c (different lookup), and unknown ids are dropped.
        self.assertEqual(text_to_sql.resolve_patterns([te_pid], module="p2p"), [])
        self.assertEqual(text_to_sql.resolve_patterns([te_pid], module="o2c"), [])
        # An O2C pattern id resolves under o2c but not the others.
        o2c_pid = next(iter(schema_o2c.PATTERN_LOOKUP))
        self.assertTrue(text_to_sql.resolve_patterns([o2c_pid], module="o2c"))
        self.assertEqual(text_to_sql.resolve_patterns([o2c_pid], module="p2p"), [])


class PerModuleValidationLockTests(unittest.TestCase):
    """Hard lock: a module-scoped query may only touch that module's tables/columns."""

    P2P_SQL = "SELECT i.VendorNumber FROM [ProjectDB].[Analytics].[Invoices] i"
    TE_SQL = "SELECT e.TransactionAmount FROM [ProjectDB].[Analytics].[ConcurExpenses] e"

    def test_te_module_rejects_p2p_table(self) -> None:
        ok, err = validate_sql_allowlist(self.P2P_SQL, CAT, SCH, module="te")
        self.assertFalse(ok)
        self.assertIn("Invoices", err)
        self.assertIn("module 'te'", err)

    def test_te_module_accepts_concur_expenses(self) -> None:
        ok, err = validate_sql_allowlist(self.TE_SQL, CAT, SCH, module="te")
        self.assertTrue(ok, err)

    def test_p2p_module_rejects_concur_expenses_table(self) -> None:
        ok, err = validate_sql_allowlist(self.TE_SQL, CAT, SCH, module="p2p")
        self.assertFalse(ok)
        self.assertIn("ConcurExpenses", err)
        self.assertIn("module 'p2p'", err)

    def test_p2p_module_accepts_p2p_join(self) -> None:
        sql = (
            "SELECT i.VendorNumber, po.PONumber "
            "FROM [ProjectDB].[Analytics].[Invoices] i "
            "JOIN [ProjectDB].[Analytics].[PurchaseOrders] po ON i.PONumber = po.PONumber"
        )
        ok, err = validate_sql_allowlist(sql, CAT, SCH, module="p2p")
        self.assertTrue(ok, err)

    def test_te_module_rejects_p2p_only_column(self) -> None:
        # A P2P-only column on the (allowed) ConcurExpenses table is still rejected under te.
        sql = "SELECT e.PONumber FROM [ProjectDB].[Analytics].[ConcurExpenses] e"
        ok, err = validate_sql_allowlist(sql, CAT, SCH, module="te")
        self.assertFalse(ok)
        self.assertIn("PONumber", err)

    O2C_SQL = "SELECT o.SalesOrderNumber FROM [ProjectDB].[Analytics].[O2COrderManagement] o"

    def test_o2c_module_accepts_o2c_table(self) -> None:
        ok, err = validate_sql_allowlist(self.O2C_SQL, CAT, SCH, module="o2c")
        self.assertTrue(ok, err)

    def test_o2c_module_rejects_p2p_table(self) -> None:
        ok, err = validate_sql_allowlist(self.P2P_SQL, CAT, SCH, module="o2c")
        self.assertFalse(ok)
        self.assertIn("Invoices", err)
        self.assertIn("module 'o2c'", err)

    def test_o2c_module_rejects_te_table(self) -> None:
        ok, err = validate_sql_allowlist(self.TE_SQL, CAT, SCH, module="o2c")
        self.assertFalse(ok)
        self.assertIn("ConcurExpenses", err)
        self.assertIn("module 'o2c'", err)

    def test_p2p_and_te_modules_reject_o2c_table(self) -> None:
        for mod in ("p2p", "te"):
            ok, err = validate_sql_allowlist(self.O2C_SQL, CAT, SCH, module=mod)
            self.assertFalse(ok, f"{mod} should reject O2C table")
            self.assertIn("O2COrderManagement", err)
            self.assertIn(f"module '{mod}'", err)

    def test_o2c_module_accepts_real_flag_column_rejects_legacy(self) -> None:
        # The real, deployed flag column family (O2CFM..) is auto-allowed...
        real = (
            "SELECT o.SalesOrderNumber, o.O2CFMOM215 "
            "FROM [ProjectDB].[Analytics].[O2COrderManagement] o"
        )
        self.assertTrue(validate_sql_allowlist(real, CAT, SCH, module="o2c")[0])
        # ...but the legacy FMO2C### flag column (which does not exist) is rejected.
        legacy = (
            "SELECT o.SalesOrderNumber, o.FMO2C001 "
            "FROM [ProjectDB].[Analytics].[O2COrderManagement] o"
        )
        ok, err = validate_sql_allowlist(legacy, CAT, SCH, module="o2c")
        self.assertFalse(ok)
        self.assertIn("FMO2C001", err)

    def test_o2c_module_accepts_verified_join(self) -> None:
        sql = (
            "SELECT om.SalesOrderNumber, ofs.DeliveryNumber "
            "FROM [ProjectDB].[Analytics].[O2COrderManagement] om "
            "JOIN [ProjectDB].[Analytics].[O2COrderFulfillment] ofs "
            "ON om.SalesOrderNumber = ofs.SalesOrderNumber"
        )
        ok, err = validate_sql_allowlist(sql, CAT, SCH, module="o2c")
        self.assertTrue(ok, err)

    def test_no_module_keeps_merged_backcompat(self) -> None:
        # Default (module=None) accepts all modules' tables — legacy behavior.
        self.assertTrue(validate_sql_allowlist(self.P2P_SQL, CAT, SCH)[0])
        self.assertTrue(validate_sql_allowlist(self.TE_SQL, CAT, SCH)[0])
        self.assertTrue(validate_sql_allowlist(self.O2C_SQL, CAT, SCH)[0])

    def test_dangerous_keyword_still_blocked_under_module(self) -> None:
        ok, err = validate_sql_allowlist(
            "DROP TABLE [ProjectDB].[Analytics].[ConcurExpenses]", CAT, SCH, module="te"
        )
        self.assertFalse(ok)
        self.assertIn("Dangerous keyword", err)


if __name__ == "__main__":
    unittest.main()
