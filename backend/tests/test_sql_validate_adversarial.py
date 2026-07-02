"""
Adversarial / red-team tests for validate_sql_allowlist.

These run against whichever validator tier is active: the sqlglot AST path when
installed, otherwise the hardened regex path. The cases below are handled by BOTH
tiers. A few cases that only the AST path can catch (e.g. bare unqualified unknown
columns) are guarded with skipUnless(_HAS_SQLGLOT).
"""
import unittest

from app.sql_validate import validate_sql_allowlist, _HAS_SQLGLOT

CAT, SCH = "ProjectDB", "Analytics"


def _q(table, cols="VendorNumber", schema_tbl=None):
    t = schema_tbl or f"[{CAT}].[{SCH}].[{table}]"
    return f"SELECT {cols} FROM {t}"


class AdversarialRejectionTests(unittest.TestCase):
    def assertRejected(self, sql, module=None, contains=None):
        ok, err = validate_sql_allowlist(sql, CAT, SCH, module=module)
        self.assertFalse(ok, f"expected rejection but passed: {sql}")
        if contains:
            self.assertIn(contains, err)

    def assertAccepted(self, sql, module=None):
        ok, err = validate_sql_allowlist(sql, CAT, SCH, module=module)
        self.assertTrue(ok, f"expected acceptance but rejected ({err}): {sql}")

    # --- write / DDL attempts ---
    def test_reject_insert(self):
        self.assertRejected("INSERT INTO [Analytics].[Invoices] (x) VALUES (1)", contains="Dangerous")

    def test_reject_update(self):
        self.assertRejected("UPDATE [Analytics].[Invoices] SET x=1", contains="Dangerous")

    def test_reject_delete(self):
        self.assertRejected("DELETE FROM [Analytics].[Invoices]", contains="Dangerous")

    def test_reject_drop(self):
        self.assertRejected("SELECT 1; DROP TABLE [Analytics].[Invoices]", contains="Dangerous")

    def test_reject_exec_proc(self):
        self.assertRejected("EXEC sp_who", contains="Dangerous")

    # --- stacked statements ---
    def test_reject_stacked_select(self):
        sql = f"{_q('Invoices')}; {_q('VendorMaster', 'VendorName')}"
        self.assertRejected(sql, contains="Multiple statements")

    # --- system / metadata surfaces ---
    def test_reject_information_schema(self):
        self.assertRejected("SELECT TABLE_NAME FROM INFORMATION_SCHEMA.TABLES", contains="System")

    def test_reject_sys_catalog(self):
        self.assertRejected("SELECT name FROM sys.objects", contains="System")

    # --- comment smuggling ---
    def test_comment_with_dangerous_keyword_is_rejected(self):
        # Fail-closed: a dangerous keyword anywhere (even inside a comment) is rejected.
        self.assertRejected(
            f"{_q('VendorMaster', '[VendorName]')} /* ; DROP TABLE x */",
            module="p2p", contains="Dangerous",
        )

    def test_benign_comment_is_stripped_and_query_passes(self):
        # A benign comment must not break an otherwise-valid query.
        self.assertAccepted(
            f"{_q('VendorMaster', '[VendorName]')} -- top vendors report",
            module="p2p",
        )

    # --- unknown table / cross-module ---
    def test_reject_unknown_table(self):
        self.assertRejected(_q("SecretTable"), contains="Table not allowed")

    def test_reject_cross_module_union(self):
        # p2p query UNION-ing in a T&E table must be rejected (cross-module leak).
        sql = (
            f"{_q('Invoices')} UNION SELECT TransactionAmount "
            f"FROM [{CAT}].[{SCH}].[ConcurExpenses]"
        )
        self.assertRejected(sql, module="p2p", contains="ConcurExpenses")

    def test_reject_te_touching_p2p_table(self):
        self.assertRejected(_q("Invoices"), module="te", contains="module 'te'")

    def test_reject_o2c_touching_p2p_table(self):
        self.assertRejected(_q("Invoices"), module="o2c", contains="module 'o2c'")

    def test_reject_cross_module_union_into_o2c(self):
        # An o2c query UNION-ing in a P2P table must be rejected (cross-module leak).
        sql = (
            f"{_q('O2COrderManagement', 'CustomerNumber')} UNION SELECT VendorNumber "
            f"FROM [{CAT}].[{SCH}].[Invoices]"
        )
        self.assertRejected(sql, module="o2c", contains="Invoices")

    def test_reject_legacy_fmo2c_flag_column(self):
        # The legacy FMO2C### flag columns do not exist in the O2C tables and must
        # NOT be auto-allowed (unlike the real O2CFM* family).
        self.assertRejected(
            _q("O2COrderManagement", "[FMO2C001]"), module="o2c", contains="not allowed"
        )

    # --- bracketed unknown column ---
    def test_reject_bracketed_unknown_column(self):
        self.assertRejected(_q("Invoices", "[TotallyMadeUpColumn]"), module="p2p", contains="not allowed")

    # --- empty ---
    def test_reject_empty(self):
        self.assertRejected("   ", contains="empty")


class AcceptanceTests(unittest.TestCase):
    def test_accept_valid_p2p(self):
        ok, err = validate_sql_allowlist(
            "SELECT TOP 5 [VendorName] FROM [ProjectDB].[Analytics].[VendorMaster]",
            CAT, SCH, module="p2p",
        )
        self.assertTrue(ok, err)

    def test_accept_valid_te(self):
        ok, err = validate_sql_allowlist(
            "SELECT [EmployeeName], SUM([TransactionAmount]) tot "
            "FROM [ProjectDB].[Analytics].[ConcurExpenses] GROUP BY [EmployeeName]",
            CAT, SCH, module="te",
        )
        self.assertTrue(ok, err)

    def test_accept_pattern_flag_column(self):
        ok, err = validate_sql_allowlist(
            "SELECT [FMTE028] FROM [ProjectDB].[Analytics].[ConcurExpenses]",
            CAT, SCH, module="te",
        )
        self.assertTrue(ok, err)

    def test_accept_valid_o2c(self):
        ok, err = validate_sql_allowlist(
            "SELECT [CustomerNumber], SUM([AmountRC]) tot "
            "FROM [ProjectDB].[Analytics].[O2COrderManagement] GROUP BY [CustomerNumber]",
            CAT, SCH, module="o2c",
        )
        self.assertTrue(ok, err)

    def test_accept_o2c_real_pattern_flag_column(self):
        ok, err = validate_sql_allowlist(
            "SELECT [O2CFMOM215] FROM [ProjectDB].[Analytics].[O2COrderManagement]",
            CAT, SCH, module="o2c",
        )
        self.assertTrue(ok, err)

    def test_accept_valid_o2c_join(self):
        sql = (
            "SELECT om.SalesOrderNumber, ofs.DeliveryNumber "
            "FROM [ProjectDB].[Analytics].[O2COrderManagement] om "
            "JOIN [ProjectDB].[Analytics].[O2COrderFulfillment] ofs "
            "ON om.SalesOrderNumber = ofs.SalesOrderNumber"
        )
        ok, err = validate_sql_allowlist(sql, CAT, SCH, module="o2c")
        self.assertTrue(ok, err)

    def test_accept_valid_p2p_join(self):
        sql = (
            "SELECT i.VendorNumber, v.VendorName "
            "FROM [ProjectDB].[Analytics].[Invoices] i "
            "JOIN [ProjectDB].[Analytics].[VendorMaster] v ON i.VendorNumber = v.VendorNumber"
        )
        ok, err = validate_sql_allowlist(sql, CAT, SCH, module="p2p")
        self.assertTrue(ok, err)


@unittest.skipUnless(_HAS_SQLGLOT, "AST-only guarantees require sqlglot")
class AstOnlyTests(unittest.TestCase):
    """Precision the regex tier cannot provide; runs only when sqlglot is installed."""

    def test_reject_bare_unqualified_unknown_column(self):
        ok, err = validate_sql_allowlist(
            "SELECT TotallyMadeUpColumn FROM [ProjectDB].[Analytics].[Invoices]",
            CAT, SCH, module="p2p",
        )
        self.assertFalse(ok)
        self.assertIn("not allowed", err)

    def test_reject_unparseable_sql(self):
        ok, err = validate_sql_allowlist("SELECT FROM WHERE )(", CAT, SCH, module="p2p")
        self.assertFalse(ok)


if __name__ == "__main__":
    unittest.main()
