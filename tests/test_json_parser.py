"""Tests for generic JSON parsing with explicitly synthetic fixtures."""

import time
import unittest
from pathlib import Path

from nifty_quant_engine.broker.kite_cli.json_parser import (
    KiteCLIJSONParser,
    redact_sensitive_text,
)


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

    def test_redacts_previous_authorization_header_formats(self) -> None:
        cases = (
            ("Authorization: Bearer header-secret", "Authorization: [REDACTED]"),
            (
                "KITE_AUTHORIZATION=legacy-secret",
                "KITE_AUTHORIZATION=[REDACTED]",
            ),
            (
                "X-KITE-AUTHORIZATION: legacy-secret",
                "X-KITE-AUTHORIZATION: [REDACTED]",
            ),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(redact_sensitive_text(text), expected)

    def test_redacts_authorization_with_prefix_longer_than_127_characters(self) -> None:
        header = "KITE_" * 40 + "AUTHORIZATION: long-prefix-secret"

        redacted = redact_sensitive_text(header)

        self.assertEqual(
            redacted,
            "KITE_" * 40 + "AUTHORIZATION: [REDACTED]",
        )
        self.assertNotIn("long-prefix-secret", redacted)

    def test_redacts_jwt_at_boundaries_and_next_to_punctuation(self) -> None:
        jwt = (
            "eyJhbGciOiJIUzI1NiJ9."
            "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "signature0123456789"
        )
        for text in (jwt, "(" + jwt + ").", "prefix=" + jwt + ",suffix"):
            with self.subTest(text=text):
                self.assertNotIn(jwt, redact_sensitive_text(text))

    def test_redacts_jwt_segments_starting_with_hyphen_or_underscore(self) -> None:
        cases = (
            ("_abcdefghij.-payload1234._signature1234", "[REDACTED]"),
            ("x-abcdefghij._payload1234.-signature1234", "[REDACTED]"),
            ("abcdefghij.-payload1234._signature1234", "[REDACTED]"),
            ("abcdefghij._payload1234.-signature1234", "[REDACTED]"),
        )
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(redact_sensitive_text(text), expected)

    def test_redacts_hyphen_leading_jwt_at_word_and_punctuation_boundaries(self) -> None:
        jwt = "-abcdefghij._payload1234.-signature1234"
        for text in ("x" + jwt, "prefix=" + jwt + ",suffix"):
            with self.subTest(text=text):
                self.assertNotIn(jwt, redact_sensitive_text(text))

    def test_does_not_redact_jwt_fragment_adjacent_to_identifier_characters(self) -> None:
        jwt = (
            "eyJhbGciOiJIUzI1NiJ9."
            "eyJzdWIiOiIxMjM0NTY3ODkwIn0."
            "signature0123456789"
        )

        for text in ("é" + jwt, jwt + "é"):
            with self.subTest(text=text):
                self.assertEqual(redact_sensitive_text(text), text)

    def test_long_adversarial_redaction_input_completes_in_bounded_time(self) -> None:
        near_jwt = ("a" * 256 + "." + "b" * 256 + ".") * 512
        long_prefix = ("KITE_" * 100 + "NOT_AUTHORIZED: harmless\n") * 512
        text = near_jwt + long_prefix

        started = time.perf_counter()
        redacted = redact_sensitive_text(text)

        self.assertLess(time.perf_counter() - started, 5)
        self.assertLessEqual(len(redacted), len(text))


if __name__ == "__main__":
    unittest.main()
