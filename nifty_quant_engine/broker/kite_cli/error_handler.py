"""Safe error handling for Kite CLI process results."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from .cli_runner import KiteCLIResult
from .json_parser import KiteCLIJSONParser, redact_sensitive_text


MAX_ERROR_MESSAGE_LENGTH = 4000


@dataclass(frozen=True, slots=True)
class StructuredCLIError:
    """A command-specific parser's normalized error category and message."""

    category: str
    message: str


StructuredErrorParser = Callable[[object], StructuredCLIError | None]


@dataclass(frozen=True, slots=True)
class KiteCLIError:
    """Sanitized process or structured CLI error."""

    category: str
    message: str
    returncode: int | None
    timed_out: bool


class KiteCLIErrorHandler:
    """Classify process failures and optionally parse command-specific errors.

    No universal Kite response schema is assumed. Register structured error
    parsers by command category when that command's response format is known.
    """

    def __init__(
        self,
        structured_error_parsers: Mapping[
            str, StructuredErrorParser
        ] | None = None,
    ) -> None:
        self._structured_error_parsers = dict(structured_error_parsers or {})
        self._json_parser = KiteCLIJSONParser()

    def handle(self, result: KiteCLIResult) -> KiteCLIError | None:
        if result.output_limited:
            return self._error(
                "output_limit",
                "Kite CLI output exceeded its configured size limit.",
                result,
            )

        structured_parser = self._structured_error_parsers.get(
            result.command_category
        )
        if structured_parser is not None:
            for output in (result.stdout, result.stderr):
                parsed = self._json_parser.parse(output)
                if parsed.is_empty or parsed.malformed:
                    continue
                structured = structured_parser(parsed.data)
                if structured is not None:
                    if not isinstance(structured, StructuredCLIError):
                        raise TypeError(
                            "structured error parsers must return "
                            "StructuredCLIError or None"
                        )
                    return self._from_structured(result, structured)

        if result.timed_out:
            return self._error(
                "timeout",
                result.stderr or "Kite CLI command timed out.",
                result,
            )
        if result.returncode is None:
            return self._error(
                "process_error",
                result.stderr or "Kite CLI process could not be started.",
                result,
            )
        if result.returncode != 0:
            message = result.stderr or result.stdout
            if not message.strip():
                message = (
                    "Kite CLI exited with status "
                    f"{result.returncode}."
                )
            return self._error("process_exit", message, result)
        return None

    def _from_structured(
        self,
        result: KiteCLIResult,
        structured: StructuredCLIError,
    ) -> KiteCLIError:
        return KiteCLIError(
            category=self._safe_text(structured.category, "cli_error"),
            message=self._safe_text(
                structured.message,
                "Kite CLI returned a structured error.",
            ),
            returncode=result.returncode,
            timed_out=result.timed_out,
        )

    def _error(
        self,
        category: str,
        message: str,
        result: KiteCLIResult,
    ) -> KiteCLIError:
        return KiteCLIError(
            category=category,
            message=self._safe_text(message, "Kite CLI operation failed."),
            returncode=result.returncode,
            timed_out=result.timed_out,
        )

    def _safe_text(self, text: str, fallback: str) -> str:
        if not text.strip():
            return fallback

        parsed = self._json_parser.parse(text)
        if parsed.is_empty or parsed.malformed:
            safe = redact_sensitive_text(text)
        elif parsed.format == "jsonl" and isinstance(parsed.data, list):
            safe = "\n".join(
                json.dumps(item, ensure_ascii=False, separators=(",", ":"))
                for item in parsed.data
            )
        else:
            safe = json.dumps(
                parsed.data,
                ensure_ascii=False,
                separators=(",", ":"),
            )

        safe = re.sub(r"\s+", " ", safe).strip()
        if not safe:
            return fallback
        return safe[:MAX_ERROR_MESSAGE_LENGTH]
