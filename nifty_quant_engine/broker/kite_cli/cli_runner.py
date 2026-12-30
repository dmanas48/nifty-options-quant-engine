"""Subprocess runner for the installed Kite CLI."""

from __future__ import annotations

import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from time import perf_counter

from .command_policy import KiteCLICommandPolicy


DEFAULT_TIMEOUT = 30.0


@dataclass(frozen=True, slots=True)
class KiteCLIResult:
    """Outcome of one Kite CLI process invocation."""

    command_category: str
    returncode: int | None
    stdout: str
    stderr: str
    execution_duration: float
    timed_out: bool
    success: bool


class KiteCLIRunner:
    """Run the configured Kite executable without invoking a shell."""

    def __init__(
        self,
        executable_path: str | Path | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        if executable_path is None:
            executable_path = (
                Path.home()
                / "AppData"
                / "Local"
                / "Programs"
                / "kite"
                / "kite.exe"
            )
        self.executable_path = Path(executable_path)
        self.timeout = self._validate_timeout(timeout)
        self.command_policy = KiteCLICommandPolicy()

    def run(
        self,
        command_category: str,
        arguments: Sequence[str] = (),
        *,
        json_mode: bool = False,
        timeout: float | None = None,
    ) -> KiteCLIResult:
        """Run arguments as Kite CLI arguments, never as a shell command."""
        if isinstance(arguments, (str, bytes)) or not isinstance(
            arguments, Sequence
        ):
            raise TypeError("arguments must be a sequence of strings")
        if any(not isinstance(argument, str) for argument in arguments):
            raise TypeError("each CLI argument must be a string")
        self.command_policy.validate(arguments)

        effective_timeout = (
            self.timeout if timeout is None else self._validate_timeout(timeout)
        )
        command = [str(self.executable_path)]
        if json_mode:
            command.append("--json")
        command.extend(arguments)

        started = perf_counter()
        try:
            completed = subprocess.run(
                command,
                capture_output=True,
                check=False,
                shell=False,
                text=True,
                timeout=effective_timeout,
            )
        except subprocess.TimeoutExpired as error:
            return KiteCLIResult(
                command_category=command_category,
                returncode=None,
                stdout=self._as_text(error.stdout),
                stderr=self._as_text(error.stderr),
                execution_duration=perf_counter() - started,
                timed_out=True,
                success=False,
            )
        except FileNotFoundError:
            return KiteCLIResult(
                command_category=command_category,
                returncode=None,
                stdout="",
                stderr="Kite CLI executable was not found.",
                execution_duration=perf_counter() - started,
                timed_out=False,
                success=False,
            )
        except (OSError, subprocess.SubprocessError):
            return KiteCLIResult(
                command_category=command_category,
                returncode=None,
                stdout="",
                stderr="Kite CLI process could not be started.",
                execution_duration=perf_counter() - started,
                timed_out=False,
                success=False,
            )

        return KiteCLIResult(
            command_category=command_category,
            returncode=completed.returncode,
            stdout=self._as_text(completed.stdout),
            stderr=self._as_text(completed.stderr),
            execution_duration=perf_counter() - started,
            timed_out=False,
            success=completed.returncode == 0,
        )

    @staticmethod
    def _validate_timeout(timeout: float) -> float:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("timeout must be a positive finite number")
        if not isfinite(timeout) or timeout <= 0:
            raise ValueError("timeout must be a positive finite number")
        return float(timeout)

    @staticmethod
    def _as_text(output: str | bytes | None) -> str:
        if output is None:
            return ""
        if isinstance(output, bytes):
            return output.decode(errors="replace")
        return output
