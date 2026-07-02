"""
unittest wrapper around the eval harness.

Runs as part of the normal test suite:
    ../env/Scripts/python.exe -m unittest tests.eval.test_eval_routing -v

Two test cases:
  1. test_dataset_shape  — dataset has >= 8 cases and covers every known module.
  2. test_eval_zero_failures — eval_runner.run_eval() reports zero failures.
"""

import unittest

from app.schema import KNOWN_MODULES
from tests.eval.eval_runner import load_cases, load_isolation_negatives, run_eval


class TestDatasetShape(unittest.TestCase):
    """Sanity checks on the seed dataset itself."""

    def setUp(self) -> None:
        self.cases = load_cases()

    def test_minimum_case_count(self) -> None:
        """Dataset must have at least 8 labelled cases."""
        self.assertGreaterEqual(
            len(self.cases),
            8,
            f"Expected >= 8 cases, found {len(self.cases)}",
        )

    def test_all_modules_covered(self) -> None:
        """Dataset must include at least one case for EVERY known module."""
        modules_seen = {c["expected_module"] for c in self.cases}
        missing = set(KNOWN_MODULES) - modules_seen
        self.assertEqual(
            missing,
            set(),
            f"Dataset missing cases for module(s) {sorted(missing)} "
            f"(modules present: {sorted(modules_seen)})",
        )

    def test_at_least_five_single_module_questions_per_module(self) -> None:
        """Every module must have >= 5 strictly-single-module questions (auto/forced/ambiguous)."""
        from collections import Counter
        counts = Counter(c["expected_module"] for c in self.cases)
        for module in KNOWN_MODULES:
            self.assertGreaterEqual(
                counts.get(module, 0),
                5,
                f"Module {module!r} has only {counts.get(module, 0)} questions; need >= 5.",
            )

    def test_has_ambiguous_and_forced_and_auto(self) -> None:
        """The matrix must exercise auto routing, forced routing, and ambiguous fallback."""
        kinds = {c.get("kind") for c in self.cases}
        for required in ("module", "forced", "ambiguous"):
            self.assertIn(required, kinds, f"Matrix missing any {required!r} cases.")
        # Forced routing must be present for every module.
        forced_modules = {c["expected_module"] for c in self.cases if c.get("kind") == "forced"}
        self.assertEqual(
            set(KNOWN_MODULES) - forced_modules,
            set(),
            f"Forced-routing cases missing for module(s): {sorted(set(KNOWN_MODULES) - forced_modules)}",
        )

    def test_ambiguous_cases_fall_back_to_documented_default(self) -> None:
        """Ambiguous questions must be labelled with the documented fallback module (P2P)."""
        for c in self.cases:
            if c.get("kind") == "ambiguous":
                self.assertEqual(
                    c["expected_module"], "p2p",
                    f"Ambiguous case {c['id']} should fall back to 'p2p'.",
                )

    def test_has_explicit_isolation_negatives(self) -> None:
        """There must be explicit negative cross-module isolation cases."""
        self.assertGreaterEqual(len(load_isolation_negatives()), 5)


class TestEvalZeroFailures(unittest.TestCase):
    """Run the full eval harness and assert every check passes."""

    def test_all_cases_pass(self) -> None:
        cases = load_cases()
        negatives = load_isolation_negatives()
        summary = run_eval(cases, negatives)

        if summary["failed"] > 0:
            # Produce a readable failure message listing every broken check.
            lines = [
                f"\nEval harness reported {summary['failed']} failure(s) "
                f"out of {summary['total']} case(s):\n"
            ]
            for f in summary["failures"]:
                lines.append(
                    f"  case={f['id']}  check={f['check']}\n"
                    f"    expected : {f['expected']}\n"
                    f"    actual   : {f['actual']}\n"
                    f"    detail   : {f['detail']}\n"
                )
            self.fail("".join(lines))


if __name__ == "__main__":
    unittest.main()
