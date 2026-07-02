import unittest

from app.text_to_sql import _explicit_bar_chart_requested


class ExplicitBarPhraseTests(unittest.TestCase):
    def test_bar_graph_format_phrase(self) -> None:
        self.assertTrue(
            _explicit_bar_chart_requested(
                "show me top 10 risky vendors in USA in bar graph format",
            ),
        )

    def test_negative_sidebar(self) -> None:
        self.assertFalse(_explicit_bar_chart_requested("open the vendor sidebar"))

    def test_column_chart_phrase(self) -> None:
        self.assertTrue(_explicit_bar_chart_requested("show totals as a column chart"))


if __name__ == "__main__":
    unittest.main()
