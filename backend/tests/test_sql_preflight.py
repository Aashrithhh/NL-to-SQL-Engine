import unittest

from app.text_to_sql import _sql_preflight_check


class SqlPreflightTests(unittest.TestCase):
    def test_accepts_simple_select(self) -> None:
        ok, err = _sql_preflight_check("SELECT TOP (10) * FROM [db].[schema].[table];")
        self.assertTrue(ok)
        self.assertIsNone(err)

    def test_rejects_non_select(self) -> None:
        ok, err = _sql_preflight_check("DELETE FROM [db].[schema].[table]")
        self.assertFalse(ok)
        self.assertEqual(err, "Only SELECT statements are allowed.")

    def test_rejects_multiple_statements(self) -> None:
        ok, err = _sql_preflight_check("SELECT 1; SELECT 2;")
        self.assertFalse(ok)
        self.assertEqual(err, "Multiple SQL statements are not allowed.")


if __name__ == "__main__":
    unittest.main()
