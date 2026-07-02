"""
Integration tests for run_text_to_sql with a mocked LLM + DB.

The LLM-bound steps (rewrite, plan, generate, answer, viz, query-state) and the
DB execution are patched so the test is deterministic and offline, but the REAL
validator and the REAL module routing run — so these exercise the full control
flow: routing, validation, retry-on-DB-error, grounding, and the result payload.
"""
import contextlib
import unittest
from unittest.mock import patch

from app import text_to_sql
from app.tenant_db import TenantSqlContext

TENANT = TenantSqlContext(connection_string="Driver=x;Server=y;", catalog="ProjectDB", schema="Analytics")

P2P_SQL = "SELECT [VendorName] FROM [ProjectDB].[Analytics].[VendorMaster]"
TE_SQL = "SELECT [EmployeeName], [TransactionAmount] FROM [ProjectDB].[Analytics].[ConcurExpenses]"
O2C_SQL = "SELECT [CustomerNumber], [SalesOrderNumber] FROM [ProjectDB].[Analytics].[O2COrderManagement]"
CROSS_SQL = "SELECT [TransactionAmount] FROM [ProjectDB].[Analytics].[ConcurExpenses]"  # te table

ROWS = [{"VendorName": "Acme", "total": 1234567.0}]
O2C_ROWS: list[dict] = []  # O2C tables are currently empty by design


@contextlib.contextmanager
def _patched_pipeline(*, gen_returns, exec_side_effect, plan_tables, answer="ok"):
    """Patch the LLM/DB boundary while letting routing + validation run for real."""
    with contextlib.ExitStack() as es:
        es.enter_context(patch.object(text_to_sql, "rewrite_followup", side_effect=lambda m, h: m))
        es.enter_context(patch.object(text_to_sql, "plan_query",
                                      return_value={"tables": plan_tables, "patterns": []}))
        es.enter_context(patch.object(text_to_sql, "resolve_patterns", return_value=[]))
        es.enter_context(patch.object(text_to_sql, "build_generator_prompt", return_value="PROMPT"))
        es.enter_context(patch.object(text_to_sql, "generate_sql", side_effect=gen_returns))
        es.enter_context(patch.object(text_to_sql, "execute_read_only", side_effect=exec_side_effect))
        es.enter_context(patch.object(text_to_sql, "format_answer_conversational", return_value=answer))
        es.enter_context(patch.object(text_to_sql, "_resolve_viz_policy", return_value=("none", "auto", "x", 0.0)))
        es.enter_context(patch.object(text_to_sql, "build_presentation",
                                      return_value={"version": 1, "blocks": []}))
        es.enter_context(patch.object(text_to_sql, "_derive_viz_decision_reason", return_value="reason"))
        es.enter_context(patch.object(text_to_sql, "_build_export_metadata", return_value=None))
        es.enter_context(patch.object(text_to_sql, "infer_query_state", return_value={"version": 1}))
        yield


class PipelineSuccessTests(unittest.TestCase):
    def test_success_path_p2p(self):
        with _patched_pipeline(
            gen_returns=[(P2P_SQL, "s", None, "")],
            exec_side_effect=[ROWS],
            plan_tables=["VendorMaster"],
            answer="There are 1,234,567 in total.",
        ):
            res = text_to_sql.run_text_to_sql("how many vendors", tenant=TENANT, module="p2p")
        self.assertIsNone(res["error"])
        self.assertEqual(res["module"], "p2p")
        self.assertEqual(res["data"], ROWS)
        self.assertTrue(res["answer_grounded"])
        self.assertIn("total_ms", res["timings"])

    def test_module_routing_honored_te(self):
        with _patched_pipeline(
            gen_returns=[(TE_SQL, "s", None, "")],
            exec_side_effect=[ROWS],
            plan_tables=["ConcurExpenses"],
        ):
            res = text_to_sql.run_text_to_sql("expenses by employee", tenant=TENANT, module="te")
        self.assertIsNone(res["error"])
        self.assertEqual(res["module"], "te")

    def test_success_path_o2c_empty_rows(self):
        # O2C tables are empty: the pipeline must still route, validate, execute,
        # and return cleanly with zero rows (no fabricated figures).
        with _patched_pipeline(
            gen_returns=[(O2C_SQL, "s", None, "")],
            exec_side_effect=[O2C_ROWS],
            plan_tables=["O2COrderManagement"],
            answer="No sales orders were found for that request.",
        ):
            res = text_to_sql.run_text_to_sql("top customers by order amount", tenant=TENANT, module="o2c")
        self.assertIsNone(res["error"])
        self.assertEqual(res["module"], "o2c")
        self.assertEqual(res["data"], O2C_ROWS)
        self.assertIn("total_ms", res["timings"])


class PipelineValidationTests(unittest.TestCase):
    def test_cross_module_sql_is_rejected_by_validator(self):
        # p2p-routed but the model emits a T&E table → real validator must reject.
        with _patched_pipeline(
            gen_returns=[(CROSS_SQL, "s", None, "")],
            exec_side_effect=[ROWS],
            plan_tables=["VendorMaster"],
        ):
            res = text_to_sql.run_text_to_sql("q", tenant=TENANT, module="p2p")
        self.assertEqual(res["error_code"], "SQL_VALIDATION_FAILED")
        self.assertIn("ConcurExpenses", res["error"])

    def test_o2c_routed_query_rejects_p2p_table(self):
        # o2c-routed but the model emits a P2P table → real validator must reject.
        with _patched_pipeline(
            gen_returns=[(P2P_SQL, "s", None, "")],
            exec_side_effect=[ROWS],
            plan_tables=["O2COrderManagement"],
        ):
            res = text_to_sql.run_text_to_sql("q", tenant=TENANT, module="o2c")
        self.assertEqual(res["error_code"], "SQL_VALIDATION_FAILED")
        self.assertIn("VendorMaster", res["error"])

    def test_generation_failure_non_parse(self):
        with _patched_pipeline(
            gen_returns=[(None, None, "model exploded", "")],
            exec_side_effect=[ROWS],
            plan_tables=["VendorMaster"],
        ):
            res = text_to_sql.run_text_to_sql("q", tenant=TENANT, module="p2p")
        self.assertEqual(res["error_code"], "SQL_GENERATION_FAILED")


class PipelineRetryTests(unittest.TestCase):
    def test_retry_on_db_error_then_success(self):
        # First execute raises; pipeline regenerates and the second execute succeeds.
        with _patched_pipeline(
            gen_returns=[(P2P_SQL, "s", None, ""), (P2P_SQL, "s2", None, "")],
            exec_side_effect=[Exception("deadlock"), ROWS],
            plan_tables=["VendorMaster"],
            answer="Found 1,234,567.",
        ):
            res = text_to_sql.run_text_to_sql("q", tenant=TENANT, module="p2p")
        self.assertIsNone(res["error"])
        self.assertEqual(res["data"], ROWS)
        self.assertIn("total_ms", res["timings"])


class PipelineGroundingTests(unittest.TestCase):
    def test_hallucinated_number_is_flagged_but_not_blocked(self):
        with _patched_pipeline(
            gen_returns=[(P2P_SQL, "s", None, "")],
            exec_side_effect=[ROWS],
            plan_tables=["VendorMaster"],
            answer="The grand total is 9,999,999 dollars.",  # not present in ROWS
        ):
            res = text_to_sql.run_text_to_sql("q", tenant=TENANT, module="p2p")
        self.assertIsNone(res["error"])  # soft signal: answer still returned
        self.assertFalse(res["answer_grounded"])
        self.assertIn("9,999,999", res["grounding_unverified_numbers"])

    def test_grounded_answer_passes(self):
        with _patched_pipeline(
            gen_returns=[(P2P_SQL, "s", None, "")],
            exec_side_effect=[ROWS],
            plan_tables=["VendorMaster"],
            answer="The total is 1,234,567 across all vendors in 2024.",
        ):
            res = text_to_sql.run_text_to_sql("q", tenant=TENANT, module="p2p")
        self.assertTrue(res["answer_grounded"])
        self.assertEqual(res["grounding_unverified_numbers"], [])


class GroundingUnitTests(unittest.TestCase):
    def test_year_and_small_numbers_ignored(self):
        rows = [{"amt": 5000000.0}]
        grounded, unv = text_to_sql.check_answer_grounding(
            "In 2024 the top 5 vendors spent 5,000,000.", rows
        )
        self.assertTrue(grounded, unv)

    def test_detects_fabricated_value(self):
        rows = [{"amt": 5000000.0}]
        grounded, unv = text_to_sql.check_answer_grounding("It was 8,888,888.", rows)
        self.assertFalse(grounded)
        self.assertIn("8,888,888", unv)


if __name__ == "__main__":
    unittest.main()
