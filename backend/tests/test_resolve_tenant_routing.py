import unittest
from unittest.mock import patch
from uuid import UUID

from app.client_router import ClientClarificationNeeded, ClientRoute
from app.routes.chat import _resolve_tenant
from app.tenant_db import ClientInfo, TenantSqlContext

LOCAL = TenantSqlContext(connection_string="local-cs", catalog="ProjectDB", schema="Analytics")
TENANT = TenantSqlContext(connection_string="tenant-cs", catalog="ProjectDB_1", schema="Analytics")
CLIENTS = [
    ClientInfo(row_id="11111111-1111-1111-1111-111111111111", name="ProjectDB", description="A"),
    ClientInfo(row_id="22222222-2222-2222-2222-222222222222", name="ProjectDB_1", description="B"),
]


class _Settings:
    def __init__(self, force_local: bool):
        self.force_local_db = force_local


class ResolveTenantTests(unittest.TestCase):
    @patch("app.routes.chat.get_settings")
    @patch("app.routes.chat.tenant_context_from_settings")
    def test_force_local_uses_settings(self, mock_from_settings, mock_settings):
        mock_settings.return_value = _Settings(True)
        mock_from_settings.return_value = LOCAL
        self.assertEqual(_resolve_tenant(None, "show ProjectDB_1"), LOCAL)
        mock_from_settings.assert_called_once()

    @patch("app.routes.chat.get_settings")
    @patch("app.routes.chat.tenant_context_for_row_id")
    def test_explicit_row_id_wins(self, mock_for_row, mock_settings):
        mock_settings.return_value = _Settings(False)
        mock_for_row.return_value = TENANT
        rid = UUID("22222222-2222-2222-2222-222222222222")
        # Even with a message that names the other client, row_id is authoritative.
        self.assertEqual(_resolve_tenant(rid, "show ProjectDB stuff"), TENANT)
        mock_for_row.assert_called_once_with(rid)

    @patch("app.routes.chat.get_settings")
    @patch("app.routes.chat.list_clients")
    @patch("app.routes.chat.classify_client")
    @patch("app.routes.chat.tenant_context_for_row_id")
    def test_no_row_id_question_routes(self, mock_for_row, mock_classify, mock_list, mock_settings):
        mock_settings.return_value = _Settings(False)
        mock_list.return_value = CLIENTS
        mock_classify.return_value = ClientRoute(
            row_id="22222222-2222-2222-2222-222222222222", name="ProjectDB_1",
            confidence=0.9, reason="named", ambiguous=False,
        )
        mock_for_row.return_value = TENANT
        self.assertEqual(_resolve_tenant(None, "show ProjectDB_1 spend"), TENANT)
        mock_for_row.assert_called_once_with(UUID("22222222-2222-2222-2222-222222222222"))

    @patch("app.routes.chat.get_settings")
    @patch("app.routes.chat.list_clients")
    @patch("app.routes.chat.classify_client")
    def test_no_row_id_ambiguous_raises_clarification(self, mock_classify, mock_list, mock_settings):
        mock_settings.return_value = _Settings(False)
        mock_list.return_value = CLIENTS
        mock_classify.return_value = ClientRoute(None, None, 0.1, "no client named", True)
        with self.assertRaises(ClientClarificationNeeded) as ctx:
            _resolve_tenant(None, "total spend by vendor")
        self.assertEqual(ctx.exception.available, ["ProjectDB", "ProjectDB_1"])

    @patch("app.routes.chat.get_settings")
    @patch("app.routes.chat.list_clients")
    @patch("app.routes.chat.tenant_context_from_settings")
    def test_no_clients_falls_back_to_settings(self, mock_from_settings, mock_list, mock_settings):
        mock_settings.return_value = _Settings(False)
        mock_list.return_value = []
        mock_from_settings.return_value = LOCAL
        self.assertEqual(_resolve_tenant(None, "anything"), LOCAL)
        mock_from_settings.assert_called_once()


if __name__ == "__main__":
    unittest.main()
