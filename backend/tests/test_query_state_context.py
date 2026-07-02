import unittest

from app.routes.chat import normalize_chat_history
from app.text_to_sql import _latest_query_state, _query_state_prompt_block


class QueryStateContextTests(unittest.TestCase):
    def test_normalize_preserves_assistant_query_state(self) -> None:
        state = {
            "intent": "top_n",
            "metric": "invoice_amount",
            "filters": [{"field": "VendorCountry", "operator": "=", "value": "IN"}],
        }

        history = normalize_chat_history(
            [
                {"role": "user", "content": "top 10 vendors in India"},
                {"role": "assistant", "content": "Here are the vendors.", "query_state": state, "sql": "SELECT 1"},
            ],
        )

        self.assertEqual(history[-1]["query_state"], state)
        self.assertEqual(history[-1]["sql"], "SELECT 1")

    def test_latest_query_state_uses_most_recent_assistant_state(self) -> None:
        older = {"intent": "count"}
        newer = {"intent": "top_n", "limit": 10}

        state = _latest_query_state(
            [
                {"role": "assistant", "content": "Older", "query_state": older},
                {"role": "user", "content": "make it top 10"},
                {"role": "assistant", "content": "Newer", "query_state": newer},
            ],
        )

        self.assertEqual(state, newer)

    def test_query_state_prompt_block_is_compact_json(self) -> None:
        block = _query_state_prompt_block(
            [
                {
                    "role": "assistant",
                    "content": "Result",
                    "query_state": {
                        "resolved_question": "top vendors by invoice amount",
                        "intent": "top_n",
                        "metric": "invoice_amount",
                        "filters": [],
                        "sql": "SELECT TOP (10) ...",
                        "result_shape": {"row_count": 10},
                    },
                }
            ],
        )

        self.assertIn('"intent": "top_n"', block)
        self.assertIn('"sql": "SELECT TOP (10) ..."', block)
        self.assertNotIn("result_shape", block)


if __name__ == "__main__":
    unittest.main()
