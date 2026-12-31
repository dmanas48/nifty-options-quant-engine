"""Subprocess runner for the installed Kite CLI."""

from __future__ import annotations

import ctypes
import os
import signal
import subprocess
import threading
from collections.abc import Sequence
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from time import perf_counter
from typing import BinaryIO

from .command_policy import KiteCLICommandPolicy
from .json_parser import (
    redact_sensitive_json,
    redact_sensitive_text,
)


DEFAULT_TIMEOUT = 30.0
MAX_TIMEOUT = 300.0
MAX_STDOUT_BYTES = 1024 * 1024
MAX_STDERR_BYTES = 1024 * 1024
MAX_COMBINED_OUTPUT_BYTES = 2 * 1024 * 1024
_READ_CHUNK_BYTES = 64 * 1024
_READER_JOIN_SECONDS = 0.5
_READER_POLL_SECONDS = 0.01
_IS_WINDOWS = os.name == "nt"
_MAX_TEXT_DIAGNOSTIC_CHARS = 4096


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
    output_limited: bool = False


class _ProcessTree:
    """Best-effort process-tree termination for one isolated subprocess."""

    def __init__(self, process: subprocess.Popen[bytes]) -> None:
        self.process = process
        self._job_handle: int | None = None
        self.resumed = True
        if _IS_WINDOWS:
            self._job_handle = self._assign_windows_job(process)
            self.resumed = (
                self._job_handle is not None
                and self._resume_windows_process(process.pid)
            )

    @staticmethod
    def _resume_windows_process(process_id: int) -> bool:
        class ThreadEntry32(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.c_ulong),
                ("cntUsage", ctypes.c_ulong),
                ("th32ThreadID", ctypes.c_ulong),
                ("th32OwnerProcessID", ctypes.c_ulong),
                ("tpBasePri", ctypes.c_long),
                ("tpDeltaPri", ctypes.c_long),
                ("dwFlags", ctypes.c_ulong),
            ]

        snapshot = None
        thread_handle = None
        kernel32 = None
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateToolhelp32Snapshot.argtypes = [
                ctypes.c_ulong,
                ctypes.c_ulong,
            ]
            kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
            kernel32.Thread32First.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ThreadEntry32),
            ]
            kernel32.Thread32First.restype = ctypes.c_int
            kernel32.Thread32Next.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ThreadEntry32),
            ]
            kernel32.Thread32Next.restype = ctypes.c_int
            kernel32.OpenThread.argtypes = [
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_ulong,
            ]
            kernel32.OpenThread.restype = ctypes.c_void_p
            kernel32.ResumeThread.argtypes = [ctypes.c_void_p]
            kernel32.ResumeThread.restype = ctypes.c_ulong
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int

            snapshot = kernel32.CreateToolhelp32Snapshot(0x00000004, 0)
            if not snapshot or snapshot == ctypes.c_void_p(-1).value:
                return False
            entry = ThreadEntry32()
            entry.dwSize = ctypes.sizeof(entry)
            found = kernel32.Thread32First(snapshot, ctypes.byref(entry))
            while found:
                if entry.th32OwnerProcessID == process_id:
                    thread_handle = kernel32.OpenThread(
                        0x0002,
                        False,
                        entry.th32ThreadID,
                    )
                    if not thread_handle:
                        return False
                    return kernel32.ResumeThread(thread_handle) != 0xFFFFFFFF
                found = kernel32.Thread32Next(snapshot, ctypes.byref(entry))
            return False
        except (AttributeError, OSError, TypeError, ValueError):
            return False
        finally:
            try:
                if kernel32 is not None:
                    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                    kernel32.CloseHandle.restype = ctypes.c_int
                    if thread_handle:
                        kernel32.CloseHandle(thread_handle)
                    if snapshot and snapshot != ctypes.c_void_p(-1).value:
                        kernel32.CloseHandle(snapshot)
            except (AttributeError, OSError, TypeError, ValueError):
                pass

    @staticmethod
    def _assign_windows_job(
        process: subprocess.Popen[bytes],
    ) -> int | None:
        if not _IS_WINDOWS:
            return None

        class BasicLimitInformation(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", ctypes.c_ulong),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_ulong),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_ulong),
                ("SchedulingClass", ctypes.c_ulong),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [
                ("ReadOperationCount", ctypes.c_ulonglong),
                ("WriteOperationCount", ctypes.c_ulonglong),
                ("OtherOperationCount", ctypes.c_ulonglong),
                ("ReadTransferCount", ctypes.c_ulonglong),
                ("WriteTransferCount", ctypes.c_ulonglong),
                ("OtherTransferCount", ctypes.c_ulonglong),
            ]

        class ExtendedLimitInformation(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimitInformation),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
            kernel32.CreateJobObjectW.restype = ctypes.c_void_p
            kernel32.SetInformationJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_void_p,
                ctypes.c_ulong,
            ]
            kernel32.SetInformationJobObject.restype = ctypes.c_int
            kernel32.OpenProcess.argtypes = [
                ctypes.c_ulong,
                ctypes.c_int,
                ctypes.c_ulong,
            ]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.AssignProcessToJobObject.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            kernel32.AssignProcessToJobObject.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int

            job = kernel32.CreateJobObjectW(None, None)
            if not job:
                return None
            limits = ExtendedLimitInformation()
            limits.BasicLimitInformation.LimitFlags = 0x2000
            if not kernel32.SetInformationJobObject(
                job,
                9,
                ctypes.byref(limits),
                ctypes.sizeof(limits),
            ):
                kernel32.CloseHandle(job)
                return None

            child = kernel32.OpenProcess(
                0x0100 | 0x0001,
                False,
                process.pid,
            )
            if not child:
                kernel32.CloseHandle(job)
                return None
            assigned = kernel32.AssignProcessToJobObject(job, child)
            kernel32.CloseHandle(child)
            if not assigned:
                kernel32.CloseHandle(job)
                return None
            return int(job)
        except (AttributeError, OSError, TypeError, ValueError):
            return None

    def terminate(self) -> None:
        if self._job_handle is not None:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.TerminateJobObject.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_uint,
                ]
                kernel32.TerminateJobObject.restype = ctypes.c_int
                if kernel32.TerminateJobObject(
                    ctypes.c_void_p(self._job_handle),
                    1,
                ):
                    return
            except (AttributeError, OSError, TypeError, ValueError):
                pass
        if not _IS_WINDOWS:
            try:
                kill_process_group = getattr(os, "killpg", None)
                if kill_process_group is not None:
                    kill_process_group(self.process.pid, signal.SIGKILL)
                    return
            except (OSError, ProcessLookupError):
                pass
        if self.process.poll() is None:
            try:
                self.process.kill()
            except ProcessLookupError:
                pass

    def close(self) -> None:
        if self._job_handle is not None:
            try:
                kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
                kernel32.CloseHandle.restype = ctypes.c_int
                kernel32.CloseHandle(ctypes.c_void_p(self._job_handle))
            except (AttributeError, OSError, TypeError, ValueError):
                pass
            self._job_handle = None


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
        if (
            not self.executable_path.is_absolute()
            or self.executable_path.name.casefold() != "kite.exe"
        ):
            raise ValueError(
                "executable_path must be an absolute path ending in kite.exe"
            )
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
            process = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                shell=False,
                start_new_session=not _IS_WINDOWS,
                creationflags=0x00000004 if _IS_WINDOWS else 0,
            )
        except FileNotFoundError:
            return self._failure(
                command_category,
                "Kite CLI executable was not found.",
                started,
            )
        except (OSError, subprocess.SubprocessError):
            return self._failure(
                command_category,
                "Kite CLI process could not be started.",
                started,
            )

        process_tree = _ProcessTree(process)
        if not process_tree.resumed:
            self._kill_and_reap(process, process_tree)
            process_tree.close()
            return self._failure(
                command_category,
                "Kite CLI process could not be resumed.",
                started,
            )
        stdout_buffer = bytearray()
        stderr_buffer = bytearray()
        if process.stdout is None or process.stderr is None:
            self._kill_and_reap(process, process_tree)
            process_tree.close()
            return self._failure(
                command_category,
                "Kite CLI output pipes could not be opened.",
                started,
            )
        capture_lock = threading.Lock()
        output_limit_reached = threading.Event()
        capture_failed = threading.Event()
        stop_readers = threading.Event()
        combined_bytes = [0]
        readers = (
            threading.Thread(
                target=self._capture_stream,
                args=(
                    process.stdout,
                    stdout_buffer,
                    MAX_STDOUT_BYTES,
                    combined_bytes,
                    capture_lock,
                    output_limit_reached,
                    capture_failed,
                    stop_readers,
                ),
                name="kite-cli-stdout-reader",
                daemon=True,
            ),
            threading.Thread(
                target=self._capture_stream,
                args=(
                    process.stderr,
                    stderr_buffer,
                    MAX_STDERR_BYTES,
                    combined_bytes,
                    capture_lock,
                    output_limit_reached,
                    capture_failed,
                    stop_readers,
                ),
                name="kite-cli-stderr-reader",
                daemon=True,
            ),
        )
        started_readers: list[threading.Thread] = []
        timed_out = False
        returncode: int | None = None

        try:
            for reader in readers:
                reader.start()
                started_readers.append(reader)

            deadline = started + effective_timeout
            while True:
                if output_limit_reached.is_set() or capture_failed.is_set():
                    returncode = self._kill_and_reap(process, process_tree)
                    stop_readers.set()
                    break

                remaining = deadline - perf_counter()
                if remaining <= 0:
                    timed_out = True
                    returncode = self._kill_and_reap(process, process_tree)
                    stop_readers.set()
                    break

                try:
                    returncode = process.wait(timeout=min(remaining, 0.05))
                    break
                except subprocess.TimeoutExpired:
                    continue
        except (OSError, subprocess.SubprocessError, RuntimeError):
            capture_failed.set()
            returncode = self._kill_and_reap(process, process_tree)
            stop_readers.set()
        finally:
            if process.poll() is None:
                returncode = self._kill_and_reap(process, process_tree)
                stop_readers.set()
            for reader in started_readers:
                reader.join(_READER_JOIN_SECONDS)
            if any(reader.is_alive() for reader in started_readers):
                process_tree.terminate()
                stop_readers.set()
                self._close_pipe(process.stdout)
                self._close_pipe(process.stderr)
                for reader in started_readers:
                    reader.join(_READER_JOIN_SECONDS)
                if any(reader.is_alive() for reader in started_readers):
                    capture_failed.set()
            self._close_pipe(process.stdout)
            self._close_pipe(process.stderr)
            process_tree.close()

        stdout, stdout_redaction_limited = self._sanitize_output(
            stdout_buffer.decode(errors="replace"),
            MAX_STDOUT_BYTES,
        )
        stderr, stderr_redaction_limited = self._sanitize_output(
            stderr_buffer.decode(errors="replace"),
            MAX_STDERR_BYTES,
        )
        output_limited = (
            output_limit_reached.is_set()
            or stdout_redaction_limited
            or stderr_redaction_limited
        )
        if capture_failed.is_set() and not output_limited:
            stderr = "Kite CLI output could not be captured."

        return KiteCLIResult(
            command_category=command_category,
            returncode=returncode,
            stdout=stdout,
            stderr=stderr,
            execution_duration=perf_counter() - started,
            timed_out=timed_out,
            success=(
                returncode == 0
                and not timed_out
                and not output_limited
                and not capture_failed.is_set()
            ),
            output_limited=output_limited,
        )

    @staticmethod
    def _capture_stream(
        stream: BinaryIO,
        buffer: bytearray,
        stream_limit: int,
        combined_bytes: list[int],
        capture_lock: threading.Lock,
        output_limit_reached: threading.Event,
        capture_failed: threading.Event,
        stop_readers: threading.Event,
    ) -> None:
        try:
            descriptor = stream.fileno()
            if not _IS_WINDOWS:
                os.set_blocking(descriptor, False)
            while True:
                if stop_readers.is_set():
                    return
                if _IS_WINDOWS:
                    available = KiteCLIRunner._peek_pipe(descriptor)
                    if available is None:
                        return
                    if available == 0:
                        stop_readers.wait(_READER_POLL_SECONDS)
                        continue
                    chunk = os.read(descriptor, min(available, _READ_CHUNK_BYTES))
                else:
                    try:
                        chunk = os.read(descriptor, _READ_CHUNK_BYTES)
                    except BlockingIOError:
                        stop_readers.wait(_READER_POLL_SECONDS)
                        continue
                if not chunk:
                    return

                with capture_lock:
                    allowed = min(
                        len(chunk),
                        stream_limit - len(buffer),
                        MAX_COMBINED_OUTPUT_BYTES - combined_bytes[0],
                    )
                    if allowed > 0:
                        buffer.extend(chunk[:allowed])
                        combined_bytes[0] += allowed
                    if len(chunk) > allowed:
                        output_limit_reached.set()
        except (OSError, ValueError):
            capture_failed.set()

    @staticmethod
    def _peek_pipe(descriptor: int) -> int | None:
        import msvcrt

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.PeekNamedPipe.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_ulong,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_ulong),
            ctypes.c_void_p,
        ]
        kernel32.PeekNamedPipe.restype = ctypes.c_int
        available = ctypes.c_ulong()
        handle = msvcrt.get_osfhandle(descriptor)
        success = kernel32.PeekNamedPipe(
            ctypes.c_void_p(handle),
            None,
            0,
            None,
            ctypes.byref(available),
            None,
        )
        if not success:
            return None
        return available.value

    @staticmethod
    def _close_pipe(stream: BinaryIO) -> None:
        try:
            stream.close()
        except OSError:
            pass

    @staticmethod
    def _kill_and_reap(
        process: subprocess.Popen[bytes],
        process_tree: _ProcessTree,
    ) -> int | None:
        if process.poll() is None:
            process_tree.terminate()
        return process.wait()

    @staticmethod
    def _failure(
        command_category: str,
        message: str,
        started: float,
    ) -> KiteCLIResult:
        return KiteCLIResult(
            command_category=command_category,
            returncode=None,
            stdout="",
            stderr=message,
            execution_duration=perf_counter() - started,
            timed_out=False,
            success=False,
        )

    @staticmethod
    def _validate_timeout(timeout: float) -> float:
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
            raise TypeError("timeout must be a positive finite number")
        try:
            validated = float(timeout)
        except OverflowError as error:
            raise ValueError(
                "timeout must be greater than 0 and no more than 300 seconds"
            ) from error
        if not isfinite(validated) or validated <= 0:
            raise ValueError("timeout must be a positive finite number")
        if validated > MAX_TIMEOUT:
            raise ValueError("timeout must not exceed 300 seconds")
        return validated

    @staticmethod
    def _sanitize_output(output: str, byte_limit: int) -> tuple[str, bool]:
        if not output:
            return "", False
        try:
            sanitized = redact_sensitive_json(output)
        except (ValueError, RecursionError):
            sanitized_lines: list[str] = []
            json_lines = 0
            all_lines_json = True
            for line in output.splitlines(keepends=True):
                content = line.rstrip("\r\n")
                ending = line[len(content) :]
                if not content.strip():
                    sanitized_lines.append(line)
                    continue
                try:
                    sanitized_lines.append(
                        redact_sensitive_json(content) + ending
                    )
                    json_lines += 1
                except (ValueError, RecursionError):
                    all_lines_json = False
                    break
            if all_lines_json and json_lines >= 2:
                sanitized = "".join(sanitized_lines)
            else:
                return KiteCLIRunner._sanitize_text_diagnostic(
                    output,
                    byte_limit,
                )
        if len(sanitized.encode("utf-8")) > byte_limit:
            return "", True
        return sanitized, False

    @staticmethod
    def _sanitize_text_diagnostic(
        output: str,
        byte_limit: int,
    ) -> tuple[str, bool]:
        sanitized = redact_sensitive_text(output)
        if len(sanitized) > _MAX_TEXT_DIAGNOSTIC_CHARS:
            sanitized = sanitized[:_MAX_TEXT_DIAGNOSTIC_CHARS]
        if len(sanitized.encode("utf-8")) > byte_limit:
            return "", True
        return sanitized, False
