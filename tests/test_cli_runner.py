"""Tests for the Kite CLI subprocess runner."""

import subprocess
import unittest
from pathlib import Path
from unittest.mock import patch

from nifty_quant_engine.broker.kite_cli.cli_runner import KiteCLIRunner


class KiteCLIRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.executable = Path("C:/kite/kite.exe")
        self.runner = KiteCLIRunner(self.executable, timeout=4.5)

    @patch("nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.run")
    def test_json_mode_passes_argument_list_and_separates_output(
        self, run_process
    ) -> None:
        run_process.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout='{"ok": true}\n',
            stderr="",
        )

        result = self.runner.run(
            "market",
            ["market", "ltp", "NSE:INFY"],
            json_mode=True,
            timeout=8,
        )

        self.assertEqual(
            run_process.call_args.args[0],
            [
                str(self.executable),
                "--json",
                "market",
                "ltp",
                "NSE:INFY",
            ],
        )
        self.assertFalse(run_process.call_args.kwargs["shell"])
        self.assertEqual(run_process.call_args.kwargs["timeout"], 8.0)
        self.assertTrue(run_process.call_args.kwargs["capture_output"])
        self.assertEqual(result.command_category, "market")
        self.assertEqual(result.returncode, 0)
        self.assertEqual(result.stdout, '{"ok": true}\n')
        self.assertEqual(result.stderr, "")
        self.assertGreaterEqual(result.execution_duration, 0)
        self.assertFalse(result.timed_out)
        self.assertTrue(result.success)

    @patch("nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.run")
    def test_non_json_mode_preserves_nonzero_exit(self, run_process) -> None:
        run_process.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=2,
            stdout="",
            stderr="CLI reported an error",
        )

        result = self.runner.run("market", ["market", "search", "INFY"])

        self.assertEqual(
            run_process.call_args.args[0],
            [str(self.executable), "market", "search", "INFY"],
        )
        self.assertEqual(run_process.call_args.kwargs["timeout"], 4.5)
        self.assertEqual(result.returncode, 2)
        self.assertEqual(result.stderr, "CLI reported an error")
        self.assertFalse(result.timed_out)
        self.assertFalse(result.success)

    @patch("nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.run")
    def test_timeout_captures_partial_output(self, run_process) -> None:
        run_process.side_effect = subprocess.TimeoutExpired(
            cmd="kite",
            timeout=4.5,
            output=b"partial stdout",
            stderr=b"partial stderr",
        )

        result = self.runner.run("doctor", ["doctor", "--no-live"])

        self.assertIsNone(result.returncode)
        self.assertEqual(result.stdout, "partial stdout")
        self.assertEqual(result.stderr, "partial stderr")
        self.assertTrue(result.timed_out)
        self.assertFalse(result.success)

    @patch("nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.run")
    def test_missing_executable_returns_structured_failure(self, run_process) -> None:
        run_process.side_effect = FileNotFoundError

        result = self.runner.run("doctor", ["doctor", "--no-live"])

        self.assertIsNone(result.returncode)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "Kite CLI executable was not found.")
        self.assertFalse(result.timed_out)
        self.assertFalse(result.success)

    @patch("nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.run")
    def test_unexpected_process_failure_returns_structured_failure(
        self, run_process
    ) -> None:
        run_process.side_effect = PermissionError

        result = self.runner.run("doctor", ["doctor", "--no-live"])

        self.assertIsNone(result.returncode)
        self.assertEqual(result.stdout, "")
        self.assertEqual(result.stderr, "Kite CLI process could not be started.")
        self.assertFalse(result.timed_out)
        self.assertFalse(result.success)

    @patch("nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.run")
    def test_rejects_shell_command_string(self, run_process) -> None:
        with self.assertRaises(TypeError):
            self.runner.run("misc", "kite auth login")  # type: ignore[arg-type]

        run_process.assert_not_called()

    def test_rejects_invalid_timeout(self) -> None:
        with self.assertRaises(ValueError):
            KiteCLIRunner(self.executable, timeout=0)

    @patch("nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.run")
    def test_policy_rejects_command_before_subprocess(self, run_process) -> None:
        for arguments in (
            ["orders", "place", "NSE:INFY", "BUY", "1"],
            ["orders", "cancel", "1234"],
            ["gtt", "create", "NSE:INFY"],
            ["request", "get", "user.margins"],
            ["market", "ltp", "NSE:INFY", "--confirm"],
            ["market", "ltp", "NSE:INFY;orders", "place"],
            ["unknown", "command"],
            ["doctor"],
        ):
            with self.subTest(arguments=arguments):
                with self.assertRaises(ValueError):
                    self.runner.run("market", arguments)

        run_process.assert_not_called()


if __name__ == "__main__":
    unittest.main()
