import unittest

from app.config import Settings
from app.routes.chat import ChatResponseBody


class ChatContractTests(unittest.TestCase):
    def test_chat_response_schema_excludes_raw_data(self) -> None:
        properties = ChatResponseBody.model_json_schema()["properties"]

        self.assertNotIn("data", properties)
        self.assertIn("presentation", properties)
        self.assertIn("sql", properties)

    def test_security_defaults_are_not_debug_open(self) -> None:
        self.assertEqual(Settings.model_fields["cors_allow_origins"].default, "")
        self.assertFalse(Settings.model_fields["expose_sql"].default)
        self.assertFalse(Settings.model_fields["log_sql"].default)


if __name__ == "__main__":
    unittest.main()
