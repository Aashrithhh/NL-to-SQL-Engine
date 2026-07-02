import unittest

from app.presentation import build_presentation


class PresentationVisualizationTests(unittest.TestCase):
    def test_timeline_hint_emits_timeline_when_compatible(self) -> None:
        rows = [
            {"month": "2025-01-01", "total_spend": 100.0},
            {"month": "2025-02-01", "total_spend": 130.0},
        ]
        presentation = build_presentation("show trend", rows, viz_hint="timeline")
        blocks = presentation["blocks"]
        self.assertEqual(blocks[1]["type"], "timeline")

    def test_bar_hint_emits_bar_when_compatible(self) -> None:
        rows = [
            {"vendor": "A", "total_spend": 100.0},
            {"vendor": "B", "total_spend": 130.0},
        ]
        presentation = build_presentation("rank vendors", rows, viz_hint="bar")
        blocks = presentation["blocks"]
        self.assertEqual(blocks[1]["type"], "chart_bar")

    def test_bar_hint_ten_rows_emits_chart_bar_not_list(self) -> None:
        """Regression: small-result list shortcut must not replace an explicit bar chart request."""
        rows = [
            {
                "VendorNumber": f"{i:010d}",
                "VendorName": f"VendorName{i:05d}",
                "Total Risk Score": float(100_000 + i * 1000),
            }
            for i in range(10)
        ]
        presentation = build_presentation(
            "show me top 10 risky vendors in USA in bar graph format",
            rows,
            viz_hint="bar",
            force_mode="bar",
        )
        blocks = presentation["blocks"]
        self.assertEqual(blocks[1]["type"], "chart_bar")

    def test_bar_hint_when_chart_incompatible_falls_back_to_table_not_list(self) -> None:
        rows = [{"total_spend": float(i)} for i in range(10)]
        presentation = build_presentation("metric only", rows, viz_hint="bar", force_mode="bar")
        blocks = presentation["blocks"]
        self.assertEqual(blocks[1]["type"], "table")

    def test_incompatible_hint_falls_back_to_existing_logic(self) -> None:
        rows = [{"total_spend": 100.0}]
        presentation = build_presentation("one number", rows, viz_hint="timeline")
        blocks = presentation["blocks"]
        self.assertEqual(blocks[1]["type"], "kpi")

    def test_force_table_overrides_small_result_list(self) -> None:
        rows = [
            {"vendor_group": "A", "invoice_count": 100, "total_spend": 1000.0},
            {"vendor_group": "B", "invoice_count": 50, "total_spend": 500.0},
        ]
        presentation = build_presentation("show in table format", rows, viz_hint="none", force_mode="table")
        blocks = presentation["blocks"]
        self.assertEqual(blocks[1]["type"], "table")


if __name__ == "__main__":
    unittest.main()
