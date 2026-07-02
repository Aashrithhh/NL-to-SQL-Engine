import unittest
from unittest.mock import patch

from app.hybrid_chat import choose_final_result


class HybridChatSelectionTests(unittest.TestCase):
    def test_rag_failure_preserves_sql_result(self) -> None:
        sql_result = {
            "answer": "SQL answer",
            "presentation": {"version": 1, "blocks": [{"type": "narrative", "text": "SQL answer"}]},
            "sql": "SELECT 1",
            "error": None,
        }
        rag_result = {"answer": None, "thread_id": None, "error": "rag_call_failed"}

        result = choose_final_result(
            user_message="What changed?",
            sql_result=sql_result,
            rag_result=rag_result,
        )

        self.assertEqual(result["answer"], "SQL answer")
        self.assertEqual(result["answer_source"], "sql")
        self.assertEqual(result["selection_reason"], "rag_unavailable_sql_preserved")

    def test_sql_failure_uses_rag_when_rag_succeeds(self) -> None:
        sql_result = {"answer": None, "error": "SQL failed"}
        rag_result = {"answer": "RAG answer", "thread_id": "thread-1", "error": None}

        result = choose_final_result(
            user_message="Explain the policy",
            sql_result=sql_result,
            rag_result=rag_result,
        )

        self.assertEqual(result["answer"], "RAG answer")
        self.assertEqual(result["answer_source"], "rag")
        self.assertEqual(result["rag_thread_id"], "thread-1")
        self.assertIsNone(result["error"])

    def test_arbiter_failure_preserves_existing_sql_behavior_without_keyword_fallback(self) -> None:
        sql_result = {
            "answer": "SQL answer",
            "presentation": {"version": 1, "blocks": [{"type": "narrative", "text": "SQL answer"}]},
            "sql": "SELECT 1",
            "error": None,
        }
        rag_result = {"answer": "RAG answer", "thread_id": "thread-1", "error": None}

        with patch("app.hybrid_chat.judge_answer_source", return_value=None):
            result = choose_final_result(
                user_message="Use any phrasing at all",
                sql_result=sql_result,
                rag_result=rag_result,
            )

        self.assertEqual(result["answer"], "SQL answer")
        self.assertEqual(result["answer_source"], "sql")
        self.assertEqual(result["rag_thread_id"], "thread-1")
        self.assertEqual(result["selection_reason"], "arbiter_failed_preserved_existing_sql_behavior")


if __name__ == "__main__":
    unittest.main()
