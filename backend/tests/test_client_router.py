import unittest
from unittest.mock import patch

from app.client_router import ClientRoute, classify_client
from app.tenant_db import ClientInfo

CLIENTS = [
    ClientInfo(row_id="11111111-1111-1111-1111-111111111111", name="ProjectDB", description="A"),
    ClientInfo(row_id="22222222-2222-2222-2222-222222222222", name="ProjectDB_1", description="B"),
]


class ClassifyClientTests(unittest.TestCase):
    def test_empty_clients_is_ambiguous(self):
        route = classify_client("anything", [])
        self.assertTrue(route.ambiguous)
        self.assertIsNone(route.row_id)

    def test_empty_message_is_ambiguous(self):
        route = classify_client("   ", CLIENTS)
        self.assertTrue(route.ambiguous)
        self.assertIsNone(route.row_id)

    @patch("app.client_router._llm_tool_call")
    def test_picks_client_by_index(self, mock_tool):
        mock_tool.return_value = {
            "client_index": 1, "ambiguous": False, "confidence": 0.95, "reason": "named ProjectDB_1",
        }
        route = classify_client("show me ProjectDB_1 spend", CLIENTS)
        self.assertFalse(route.ambiguous)
        self.assertEqual(route.row_id, "22222222-2222-2222-2222-222222222222")
        self.assertEqual(route.name, "ProjectDB_1")

    @patch("app.client_router._llm_tool_call")
    def test_llm_ambiguous_flag_respected(self, mock_tool):
        mock_tool.return_value = {
            "client_index": -1, "ambiguous": True, "confidence": 0.2, "reason": "no client named",
        }
        route = classify_client("total spend by vendor", CLIENTS)
        self.assertTrue(route.ambiguous)
        self.assertIsNone(route.row_id)

    @patch("app.client_router._llm_tool_call")
    def test_out_of_range_index_is_ambiguous(self, mock_tool):
        mock_tool.return_value = {
            "client_index": 7, "ambiguous": False, "confidence": 0.9, "reason": "bad index",
        }
        route = classify_client("something", CLIENTS)
        self.assertTrue(route.ambiguous)
        self.assertIsNone(route.row_id)

    @patch("app.client_router._llm_tool_call")
    def test_classifier_unavailable_is_ambiguous(self, mock_tool):
        mock_tool.return_value = None
        route = classify_client("show ProjectDB", CLIENTS)
        self.assertTrue(route.ambiguous)
        self.assertIsNone(route.row_id)


if __name__ == "__main__":
    unittest.main()
