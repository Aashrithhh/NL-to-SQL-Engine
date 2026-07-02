import unittest

from app.schema import VALUE_HINTS, build_generator_prompt


class SchemaValueHintTests(unittest.TestCase):
    def test_vendor_country_hints_include_china_code_and_alias(self) -> None:
        values = VALUE_HINTS["VendorMaster"]["VendorCountry"]["values"]
        aliases = VALUE_HINTS["VendorMaster"]["VendorCountry"]["aliases"]

        self.assertIn("CN", values)
        self.assertEqual(aliases["China"], "CN")

    def test_generator_prompt_emits_country_alias_guidance(self) -> None:
        prompt = build_generator_prompt(["VendorMaster"], [], "CLN0002_PRJ1142", "Analytics")

        self.assertIn("'CN'", prompt)
        self.assertIn("China -> 'CN'", prompt)
        self.assertIn("translate user country names", prompt)


if __name__ == "__main__":
    unittest.main()
