"""Tests for the Kite CLI subprocess runner."""

import io
import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from nifty_quant_engine.broker.kite_cli.cli_runner import (
    DEFAULT_TIMEOUT,
    MAX_COMBINED_OUTPUT_BYTES,
    MAX_STDERR_BYTES,
    MAX_STDOUT_BYTES,
    MAX_TIMEOUT,
    KiteCLIRunner,
    redact_sensitive_text,
)


class _PipeTracker:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._closed = 0
        self.all_closed = threading.Event()

    def closed(self) -> None:
        with self._lock:
            self._closed += 1
            if self._closed == 2:
                self.all_closed.set()


class _MockPipe:
    def __init__(self, value: bytes, tracker: _PipeTracker) -> None:
        self._buffer = io.BytesIO(value)
        self._tracker = tracker
        self._closed = False

    def fileno(self) -> int:
        return id(self)

    def read(self, size: int) -> bytes:
        chunk = self._buffer.read(size)
        if not chunk and not self._closed:
            self._closed = True
            self._tracker.closed()
        return chunk

    def close(self) -> None:
        self._buffer.close()


class _MockProcess:
    def __init__(
        self,
        stdout: bytes = b"",
        stderr: bytes = b"",
        *,
        exit_on_eof: bool = True,
    ) -> None:
        self.tracker = _PipeTracker()
        self.stdout = _MockPipe(stdout, self.tracker)
        self.stderr = _MockPipe(stderr, self.tracker)
        self.exit_on_eof = exit_on_eof
        self.returncode: int | None = None
        self.killed = False
        self.wait_calls = 0
        self._killed = threading.Event()
        self.pid = 987654321

    def poll(self) -> int | None:
        return self.returncode

    def kill(self) -> None:
        self.killed = True
        self.returncode = -9
        self._killed.set()

    def wait(self, timeout: float | None = None) -> int:
        self.wait_calls += 1
        if self.returncode is not None:
            return self.returncode
        if self.exit_on_eof and self.tracker.all_closed.wait(timeout):
            self.returncode = 0
            return self.returncode
        if timeout is None:
            self._killed.wait()
            return self.returncode or -9
        if self._killed.wait(timeout):
            return self.returncode or -9
        raise subprocess.TimeoutExpired("kite", timeout)


class KiteCLIRunnerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.executable = Path("C:/kite/kite.exe")
        self.runner = KiteCLIRunner(self.executable, timeout=4.5)

    def _run_with_process(
        self,
        process: _MockProcess,
        *,
        arguments: list[str] | None = None,
        json_mode: bool = False,
        timeout: float | None = None,
    ):
        with patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.Popen",
            return_value=process,
        ) as popen, patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.os.read",
            side_effect=lambda descriptor, size: {
                process.stdout.fileno(): process.stdout,
                process.stderr.fileno(): process.stderr,
            }[descriptor].read(size),
        ), patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.os.set_blocking"
        ), patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner._IS_WINDOWS",
            False,
        ):
            result = self.runner.run(
                "market",
                arguments or ["market", "ltp", "NSE:INFY"],
                json_mode=json_mode,
                timeout=timeout,
            )
        return result, popen

    def test_popen_uses_argument_list_no_shell_and_disconnected_stdin(self) -> None:
        result, popen = self._run_with_process(
            _MockProcess(b'{"ok": true}\n'),
            json_mode=True,
        )

        args, kwargs = popen.call_args
        self.assertEqual(
            args[0],
            [
                str(self.executable),
                "--json",
                "market",
                "ltp",
                "NSE:INFY",
            ],
        )
        self.assertIs(kwargs["stdin"], subprocess.DEVNULL)
        self.assertIs(kwargs["stdout"], subprocess.PIPE)
        self.assertIs(kwargs["stderr"], subprocess.PIPE)
        self.assertFalse(kwargs["shell"])
        self.assertEqual(result.stdout, '{"ok": true}\n')
        self.assertTrue(result.success)

    def test_timeout_defaults_and_maximum_are_enforced(self) -> None:
        self.assertEqual(KiteCLIRunner(self.executable).timeout, DEFAULT_TIMEOUT)
        self.assertEqual(
            KiteCLIRunner(self.executable, timeout=MAX_TIMEOUT).timeout,
            MAX_TIMEOUT,
        )
        for value in (0, -1, float("inf"), float("nan"), MAX_TIMEOUT + 0.1):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    KiteCLIRunner(self.executable, timeout=value)
        for value in (MAX_TIMEOUT + 1,):
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.runner.run(
                        "market",
                        ["market", "ltp", "NSE:INFY"],
                        timeout=value,
                    )

    def test_invalid_timeout_type_is_rejected(self) -> None:
        for value in (True, "30"):
            with self.subTest(value=value):
                with self.assertRaises(TypeError):
                    KiteCLIRunner(self.executable, timeout=value)

    def test_timeout_kills_and_reaps_process(self) -> None:
        process = _MockProcess(exit_on_eof=False)

        result, _ = self._run_with_process(process, timeout=0.01)

        self.assertTrue(result.timed_out)
        self.assertFalse(result.success)
        self.assertTrue(process.killed)
        self.assertGreaterEqual(process.wait_calls, 1)

    def _run_local_python(self, source: str, *, timeout: float = 3):
        real_popen = subprocess.Popen

        def launch(_command, **kwargs):
            return real_popen(
                [sys.executable, "-c", source],
                **kwargs,
            )

        with patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.Popen",
            side_effect=launch,
        ):
            return self.runner.run(
                "market",
                ["market", "ltp", "NSE:INFY"],
                timeout=timeout,
            )

    @staticmethod
    def _process_is_running(pid: int) -> bool:
        if os.name == "nt":
            import ctypes

            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_ulong,
            ]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.GetExitCodeProcess.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_ulong),
            ]
            kernel32.GetExitCodeProcess.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            handle = kernel32.OpenProcess(0x1000, False, pid)
            if not handle:
                return False
            exit_code = ctypes.c_ulong()
            running = bool(
                kernel32.GetExitCodeProcess(
                    handle,
                    ctypes.byref(exit_code),
                )
                and exit_code.value == 259
            )
            kernel32.CloseHandle(handle)
            return running

        try:
            os.kill(pid, 0)
            return True
        except ProcessLookupError:
            return False

    def test_descendant_inheriting_output_handles_is_terminated(self) -> None:
        result = self._run_local_python(
            "import subprocess, sys, time; "
            "time.sleep(0.2); "
            "descendant=subprocess.Popen([sys.executable, '-c', "
            "'import time; time.sleep(20)']); "
            "print('parent-exited descendant-pid='+str(descendant.pid), "
            "flush=True)",
            timeout=3,
        )

        self.assertIn("parent-exited", result.stdout)
        self.assertIsNotNone(result.returncode)
        self.assertFalse(result.timed_out)
        self.assertLess(result.execution_duration, 3)
        pid = int(result.stdout.split("descendant-pid=", 1)[1])
        deadline = time.monotonic() + 2
        while self._process_is_running(pid) and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertFalse(self._process_is_running(pid))
        self.assertFalse(
            any(
                thread.is_alive()
                for thread in threading.enumerate()
                if thread.name.startswith("kite-cli-")
            )
        )

    def test_reader_threads_exit_after_timeout(self) -> None:
        started = time.monotonic()
        result = self._run_local_python(
            "import time; time.sleep(20)",
            timeout=0.1,
        )

        self.assertTrue(result.timed_out)
        self.assertLess(time.monotonic() - started, 3)
        self.assertFalse(
            any(
                thread.is_alive()
                for thread in threading.enumerate()
                if thread.name.startswith("kite-cli-")
            )
        )

    def test_simultaneous_stdout_stderr_overflow_is_bounded(self) -> None:
        result = self._run_local_python(
            "import sys, threading; "
            "defwrite=lambda stream, byte: "
            "stream.write(byte * (1024 * 1024 + 128)); "
            "threads=[threading.Thread(target=defwrite, "
            "args=(sys.stdout.buffer,b'o')), "
            "threading.Thread(target=defwrite, "
            "args=(sys.stderr.buffer,b'e'))]; "
            "[t.start() for t in threads]; "
            "[t.join() for t in threads]",
            timeout=4,
        )

        self.assertTrue(result.output_limited)
        self.assertFalse(result.success)
        self.assertLessEqual(len(result.stdout.encode()), MAX_STDOUT_BYTES)
        self.assertLessEqual(len(result.stderr.encode()), MAX_STDERR_BYTES)
        self.assertLessEqual(
            len(result.stdout.encode()) + len(result.stderr.encode()),
            MAX_COMBINED_OUTPUT_BYTES,
        )

    def test_stdout_limit_kills_child_and_bounds_capture(self) -> None:
        process = _MockProcess(
            b"x" * (MAX_STDOUT_BYTES + 37),
            exit_on_eof=False,
        )

        result, _ = self._run_with_process(process)

        self.assertTrue(result.output_limited)
        self.assertFalse(result.success)
        self.assertTrue(process.killed)
        self.assertLessEqual(len(result.stdout.encode()), MAX_STDOUT_BYTES)

    def test_stderr_limit_kills_child_and_bounds_capture(self) -> None:
        process = _MockProcess(
            stderr=b"e" * (MAX_STDERR_BYTES + 1),
            exit_on_eof=False,
        )

        result, _ = self._run_with_process(process)

        self.assertTrue(result.output_limited)
        self.assertTrue(process.killed)
        self.assertLessEqual(len(result.stderr.encode()), MAX_STDERR_BYTES)

    def test_combined_capture_never_exceeds_two_mib(self) -> None:
        process = _MockProcess(
            b"o" * (MAX_STDOUT_BYTES + 1),
            b"e" * (MAX_STDERR_BYTES + 1),
            exit_on_eof=False,
        )

        result, _ = self._run_with_process(process)

        captured_bytes = len(result.stdout.encode()) + len(result.stderr.encode())
        self.assertTrue(result.output_limited)
        self.assertTrue(process.killed)
        self.assertLessEqual(captured_bytes, MAX_COMBINED_OUTPUT_BYTES)

    def test_exact_stream_limits_are_not_treated_as_overflow(self) -> None:
        process = _MockProcess(
            b"o" * MAX_STDOUT_BYTES,
            b"e" * MAX_STDERR_BYTES,
        )

        result, _ = self._run_with_process(process)

        self.assertFalse(result.output_limited)
        self.assertTrue(result.success)
        self.assertLessEqual(len(result.stdout.encode()), MAX_STDOUT_BYTES)
        self.assertLessEqual(len(result.stderr.encode()), MAX_STDERR_BYTES)

    def test_json_and_text_outputs_are_redacted_before_return(self) -> None:
        process = _MockProcess(
            b'{"access_token":"stdout-secret","ok":true}',
            b"Authorization: Bearer stderr-secret",
        )

        result, _ = self._run_with_process(process, json_mode=True)

        self.assertIn('"access_token":"[REDACTED]"', result.stdout)
        self.assertNotIn("stdout-secret", result.stdout)
        self.assertIn("Authorization: [REDACTED]", result.stderr)
        self.assertNotIn("stderr-secret", result.stderr)

    def test_text_diagnostic_redacts_full_bearer_token_before_truncating(self) -> None:
        token = "boundary-secret-" * 8
        diagnostic = (
            "x" * 4070
            + " "
            + "Authorization: Bearer "
            + token
            + "\nAdditional diagnostic text"
        )

        with patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.redact_sensitive_text",
            wraps=redact_sensitive_text,
        ) as redact:
            sanitized, limited = KiteCLIRunner._sanitize_text_diagnostic(
                diagnostic,
                MAX_STDERR_BYTES,
            )

        self.assertFalse(limited)
        self.assertEqual(len(sanitized), 4096)
        self.assertEqual(redact.call_args.args[0], diagnostic)
        self.assertNotIn(token, sanitized)
        self.assertNotIn(token[:16], sanitized)
        self.assertIn("Authorization: [REDACTED]", sanitized)

    def test_json_lines_remain_parseable_after_redaction(self) -> None:
        process = _MockProcess(
            b'{"access_token":"line-secret"}\r\n{"ok":true}\n'
        )

        result, _ = self._run_with_process(process)

        self.assertEqual(
            result.stdout,
            '{"access_token":"[REDACTED]"}\r\n{"ok":true}\n',
        )
        self.assertEqual(
            json.loads(result.stdout.split("\r\n", 1)[0]),
            {"access_token": "[REDACTED]"},
        )
        self.assertEqual(
            json.loads(result.stdout.split("\r\n", 1)[1]),
            {"ok": True},
        )

    def test_pretty_printed_json_format_is_preserved(self) -> None:
        pretty_json = (
            '{\n'
            '  "access_token": "pretty-secret",\n'
            '  "message": "Authorization: Bearer embedded-secret",\n'
            '  "nested": {\n'
            '    "value": 1\n'
            '  }\n'
            '}\n'
        )

        result, _ = self._run_with_process(_MockProcess(pretty_json.encode()))

        self.assertEqual(
            result.stdout,
            pretty_json.replace(
                "pretty-secret",
                "[REDACTED]",
            ).replace(
                "Authorization: Bearer embedded-secret",
                "Authorization: [REDACTED]",
            ),
        )
        self.assertNotIn("embedded-secret", result.stdout)

    def test_redaction_expansion_cannot_exceed_returned_output_cap(self) -> None:
        output = ("[" + ",".join(['{"token":"x"}'] * 50_000) + "]").encode()
        self.assertLessEqual(len(output), MAX_STDOUT_BYTES)

        result, _ = self._run_with_process(_MockProcess(output))

        self.assertTrue(result.output_limited)
        self.assertFalse(result.success)
        self.assertEqual(result.stdout, "")

    def test_invalid_utf8_is_decoded_with_replacement(self) -> None:
        result, _ = self._run_with_process(_MockProcess(b"bad:\xff"))

        self.assertIn("\ufffd", result.stdout)

    def test_configured_executable_path_is_validated(self) -> None:
        for path in (Path("kite.exe"), Path("C:/kite"), Path("C:/kite/other.exe")):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    KiteCLIRunner(path)

    def test_missing_executable_returns_safe_failure(self) -> None:
        with patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.Popen",
            side_effect=FileNotFoundError,
        ):
            result = self.runner.run(
                "market",
                ["market", "search", "INFY"],
            )

        self.assertIsNone(result.returncode)
        self.assertEqual(result.stderr, "Kite CLI executable was not found.")
        self.assertFalse(result.success)

    def test_process_start_failure_does_not_expose_exception_details(self) -> None:
        with patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.Popen",
            side_effect=PermissionError("access_token=untrusted-secret"),
        ):
            result = self.runner.run(
                "market",
                ["market", "search", "INFY"],
            )

        self.assertEqual(
            result.stderr,
            "Kite CLI process could not be started.",
        )
        self.assertNotIn("untrusted-secret", result.stderr)

    def test_rejects_shell_command_string_before_process_creation(self) -> None:
        with patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.Popen"
        ) as popen:
            with self.assertRaises(TypeError):
                self.runner.run("misc", "kite auth login")  # type: ignore[arg-type]

        popen.assert_not_called()

    def test_policy_rejects_unsafe_commands_before_process_creation(self) -> None:
        rejected = (
            ["orders", "place", "NSE:INFY", "BUY", "1"],
            ["orders", "cancel", "1234"],
            ["gtt", "create", "NSE:INFY"],
            ["request", "get", "user.margins"],
            ["market", "ltp", "NSE:INFY", "--confirm"],
            ["market", "ltp", "NSE:INFY;orders", "place"],
            ["unknown", "command"],
            ["doctor"],
            ["doctor", "--no-live"],
        )
        with patch(
            "nifty_quant_engine.broker.kite_cli.cli_runner.subprocess.Popen"
        ) as popen:
            for arguments in rejected:
                with self.subTest(arguments=arguments):
                    with self.assertRaises(ValueError):
                        self.runner.run("market", arguments)
        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
