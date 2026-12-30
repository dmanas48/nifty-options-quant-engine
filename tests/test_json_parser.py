"""Tests for generic JSON parsing with explicitly synthetic fixtures."""

import unittest
from pathlib import Path

from nifty_quant_engine.broker.kite_cli.json_parser import KiteCLIJSONParser


FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


class KiteCLIJSONParserTests(unittest.TestCase):
    def setUp(self) -> None:
        self.parser = KiteCLIJSONParser()

    def test_parses_json_object_and_redacts_secret_fields(self) -> None:
        result = self.parser.parse(fixture_text("success_object.json"))

        self.assertEqual(result.format, "json")
        self.assertFalse(result.is_empty)
        self.assertFalse(result.malformed)
        self.assertIsInstance(result.data, dict)
        self.assertEqual(result.data["status"], "ok")
        self.assertEqual(result.data["access_token"], "[REDACTED]")
        self.assertEqual(result.data["kite_access_token"], "[REDACTED]")
        self.assertEqual(result.data["instrument_token"], 123456)

    def test_parses_json_array(self) -> None:
        result = self.parser.parse(fixture_text("success_array.json"))

        self.assertEqual(result.format, "json")
        self.assertIsInstance(result.data, list)
        self.assertEqual(len(result.data), 2)

    def test_parses_multiple_json_lines(self) -> None:
        result = self.parser.parse(fixture_text("multiple_json_lines.jsonl"))

        self.assertEqual(result.format, "jsonl")
        self.assertIsInstance(result.data, list)
        self.assertEqual(
            [row["sequence"] for row in result.data],
            [1, 2],
        )

    def test_detects_whitespace_only_output_as_empty(self) -> None:
        result = self.parser.parse(fixture_text("empty_output.txt"))

        self.assertTrue(result.is_empty)
        self.assertFalse(result.malformed)
        self.assertIsNone(result.data)
        self.assertIsNone(result.format)

    def test_detects_malformed_json_without_echoing_input(self) -> None:
        text = fixture_text("malformed_json.txt")
        result = self.parser.parse(text)

        self.assertFalse(result.is_empty)
        self.assertTrue(result.malformed)
        self.assertEqual(result.error, "Malformed JSON output.")
        self.assertNotIn(text.strip(), result.error)

    def test_applies_command_specific_parser_to_generic_json(self) -> None:
        result = self.parser.parse(
            fixture_text("success_object.json"),
            command_parser=lambda data: data["data"],
        )

        self.assertEqual(
            result.data,
            {"symbol": "SYNTHETIC_A", "value": 42},
        )


if __name__ == "__main__":
    unittest.main()
