"""Tests for sanitized CLI process and structured errors."""

import subprocess
import unittest
from pathlib import Path

from nifty_quant_engine.broker.kite_cli.cli_runner import (
    KiteCLIResult,
)
from nifty_quant_engine.broker.kite_cli.error_handler import (
    KiteCLIErrorHandler,
    StructuredCLIError,
)


FIXTURES = Path(__file__).parent / "fixtures"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def synthetic_error_parser(data: object) -> StructuredCLIError | None:
    """Parse only the synthetic fixture shape; not a claimed Kite schema."""
    if not isinstance(data, dict):
        return None
    error = data.get("error")
    if not isinstance(error, dict):
        return None
    category = error.get("category")
    message = error.get("message")
    if isinstance(category, str) and isinstance(message, str):
        return StructuredCLIError(category=category, message=message)
    return None


def successful_result(
    stdout: str = "{}",
    command_category: str = "market",
) -> KiteCLIResult:
    return KiteCLIResult(
        command_category=command_category,
        returncode=0,
        stdout=stdout,
        stderr="",
        execution_duration=0.01,
        timed_out=False,
        success=True,
    )


class KiteCLIErrorHandlerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.handler = KiteCLIErrorHandler(
            {"market": synthetic_error_parser}
        )

    def _mocked_run(self, process_effect: object) -> KiteCLIResult:
        if isinstance(process_effect, subprocess.CompletedProcess):
            return KiteCLIResult(
                command_category="market",
                returncode=process_effect.returncode,
                stdout=process_effect.stdout or "",
                stderr=process_effect.stderr or "",
                execution_duration=0.01,
                timed_out=False,
                success=process_effect.returncode == 0,
            )
        if isinstance(process_effect, subprocess.TimeoutExpired):
            output = process_effect.output or ""
            if isinstance(output, bytes):
                output = output.decode(errors="replace")
            stderr = process_effect.stderr or ""
            if isinstance(stderr, bytes):
                stderr = stderr.decode(errors="replace")
            return KiteCLIResult(
                command_category="market",
                returncode=None,
                stdout=output,
                stderr=stderr,
                execution_duration=0.01,
                timed_out=True,
                success=False,
            )
        raise TypeError("expected a mocked subprocess result")

    def test_handles_nonzero_exit_and_redacts_secret_text(self) -> None:
        result = self._mocked_run(
            subprocess.CompletedProcess(
                args=[],
                returncode=7,
                stdout="",
                stderr=(
                    "Synthetic failure: Authorization: Bearer secret-token-value; "
                    "KITE_ACCESS_TOKEN=another-secret-value"
                ),
            )
        )

        error = self.handler.handle(result)

        self.assertEqual(error.category, "process_exit")
        self.assertEqual(error.returncode, 7)
        self.assertIn("Synthetic failure", error.message)
        self.assertIn("Authorization: [REDACTED]", error.message)
        self.assertNotIn("secret-token-value", error.message)
        self.assertNotIn("another-secret-value", error.message)

    def test_handles_timeout_and_redacts_secret_assignment(self) -> None:
        result = self._mocked_run(
            subprocess.TimeoutExpired(
                cmd="kite",
                timeout=2,
                stderr="Synthetic timeout access_token=timeout-secret-value",
            )
        )

        error = self.handler.handle(result)

        self.assertEqual(error.category, "timeout")
        self.assertTrue(error.timed_out)
        self.assertIn("Synthetic timeout", error.message)
        self.assertNotIn("timeout-secret-value", error.message)

    def test_preserves_safe_structured_category_and_message(self) -> None:
        result = self._mocked_run(
            subprocess.CompletedProcess(
                args=[],
                returncode=1,
                stdout=fixture_text("structured_error.json"),
                stderr="",
            )
        )

        error = self.handler.handle(result)

        self.assertEqual(error.category, "SYNTHETIC_VALIDATION")
        self.assertEqual(
            error.message,
            "Synthetic input was rejected; access_token=[REDACTED]",
        )
        self.assertNotIn("synthetic-secret", error.message)

    def test_detects_structured_error_even_with_zero_exit(self) -> None:
        result = successful_result(fixture_text("structured_error.json"))

        error = self.handler.handle(result)

        self.assertEqual(error.category, "SYNTHETIC_VALIDATION")
        self.assertEqual(result.returncode, 0)

    def test_unregistered_json_error_fallback_redacts_secret_fields(self) -> None:
        result = KiteCLIResult(
            command_category="unregistered",
            returncode=9,
            stdout=fixture_text("unregistered_json_error.json"),
            stderr="",
            execution_duration=0.01,
            timed_out=False,
            success=False,
        )

        error = KiteCLIErrorHandler().handle(result)

        self.assertIn('"error":"failed"', error.message)
        self.assertIn('"access_token":"[REDACTED]"', error.message)
        self.assertNotIn("unregistered-secret-value", error.message)

    def test_structured_parser_message_redacts_quoted_json_secret(self) -> None:
        def synthetic_message_parser(data: object) -> StructuredCLIError:
            return StructuredCLIError(
                category="SYNTHETIC",
                message=(
                    'Synthetic body: {"access_token":'
                    '"quoted-parser-secret","error":"failed"}'
                ),
            )

        result = successful_result(fixture_text("structured_error.json"))
        handler = KiteCLIErrorHandler(
            {"market": synthetic_message_parser}
        )

        error = handler.handle(result)

        self.assertIn('"access_token":"[REDACTED]"', error.message)
        self.assertIn('"error":"failed"', error.message)
        self.assertNotIn("quoted-parser-secret", error.message)

    def test_success_without_structured_error_returns_none(self) -> None:
        self.assertIsNone(self.handler.handle(successful_result()))

    def test_process_start_failure_uses_safe_fallback(self) -> None:
        result = KiteCLIResult(
            command_category="market",
            returncode=None,
            stdout="",
            stderr="",
            execution_duration=0.0,
            timed_out=False,
            success=False,
        )

        error = self.handler.handle(result)

        self.assertEqual(error.category, "process_error")
        self.assertEqual(error.message, "Kite CLI process could not be started.")

    def test_output_limit_uses_safe_failure_message(self) -> None:
        result = KiteCLIResult(
            command_category="market",
            returncode=-9,
            stdout="",
            stderr="",
            execution_duration=0.01,
            timed_out=False,
            success=False,
            output_limited=True,
        )

        error = KiteCLIErrorHandler().handle(result)

        self.assertEqual(error.category, "output_limit")
        self.assertEqual(
            error.message,
            "Kite CLI output exceeded its configured size limit.",
        )


if __name__ == "__main__":
    unittest.main()
