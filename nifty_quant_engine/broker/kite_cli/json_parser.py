"""Generic parsing for Kite CLI JSON output, without assuming one schema."""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass


_REDACTED = "[REDACTED]"
_SECRET_KEY_SUFFIXES = (
    "apikey",
    "accesstoken",
    "refreshtoken",
    "authenticationtoken",
    "authtoken",
    "idtoken",
    "token",
    "password",
    "passwd",
    "secret",
    "clientsecret",
    "privatekey",
    "consumerkey",
    "consumersecret",
    "signingkey",
    "authorization",
    "cookie",
    "credential",
    "credentials",
    "auth",
    "sessiontoken",
)
_ASSIGNMENT = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?P<key>[A-Za-z][A-Za-z0-9_-]*)"
    r"(?P<separator>\s*[:=]\s*)"
    r'(?P<value>Bearer\s+[A-Za-z0-9._~+/\-=]+|"[^"]*"|\'[^\']*\'|[^\s,;]+)'
)
_AUTHORIZATION_VALUE = re.compile(
    r"(?i)((?:[A-Za-z0-9]+[_-])*authorization\s*[:=]\s*)[^\r\n,;]+"
)
_JSON_STRING_FIELD = re.compile(
    r'(?P<key>"(?:\\.|[^"\\])*")(?P<separator>\s*:\s*)'
    r'(?P<value>"(?:\\.|[^"\\])*")'
)
_BEARER_SECRET = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/\-=]+")
_JWT = re.compile(
    r"\b[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"
)

CommandJSONParser = Callable[[object], object]


@dataclass(frozen=True, slots=True)
class JSONParseResult:
    """Parsed JSON data and the format/parse status of the CLI output."""

    data: object | None
    format: str | None
    is_empty: bool
    malformed: bool
    error: str | None = None


class KiteCLIJSONParser:
    """Parse JSON values or JSON Lines and redact credential-like data."""

    def parse(
        self,
        output: str,
        *,
        command_parser: CommandJSONParser | None = None,
    ) -> JSONParseResult:
        if not isinstance(output, str):
            raise TypeError("CLI output must be text")
        if not output.strip():
            return JSONParseResult(
                data=None,
                format=None,
                is_empty=True,
                malformed=False,
            )

        try:
            data = self._loads(output)
            output_format = "json"
        except (json.JSONDecodeError, ValueError):
            lines = [line for line in output.splitlines() if line.strip()]
            if len(lines) < 2:
                return self._malformed()
            try:
                data = [self._loads(line) for line in lines]
            except (json.JSONDecodeError, ValueError):
                return self._malformed()
            output_format = "jsonl"

        data = redact_sensitive_data(data)
        if command_parser is not None:
            data = redact_sensitive_data(command_parser(data))
        return JSONParseResult(
            data=data,
            format=output_format,
            is_empty=False,
            malformed=False,
        )

    @staticmethod
    def _loads(output: str) -> object:
        return json.loads(
            output,
            parse_constant=KiteCLIJSONParser._reject_constant,
        )

    @staticmethod
    def _reject_constant(value: str) -> None:
        raise ValueError(f"Invalid JSON constant: {value}")

    @staticmethod
    def _malformed() -> JSONParseResult:
        return JSONParseResult(
            data=None,
            format=None,
            is_empty=False,
            malformed=True,
            error="Malformed JSON output.",
        )


def redact_sensitive_text(text: str) -> str:
    """Redact labeled secrets, bearer credentials, and JWT-like values."""
    redacted = _JSON_STRING_FIELD.sub(_redact_json_field, text)
    redacted = _AUTHORIZATION_VALUE.sub(rf"\1{_REDACTED}", redacted)
    redacted = _ASSIGNMENT.sub(_redact_assignment, redacted)
    redacted = _BEARER_SECRET.sub(f"Bearer {_REDACTED}", redacted)
    return _JWT.sub(_REDACTED, redacted)


def _is_sensitive_key(key: str) -> bool:
    normalized = re.sub(r"[^a-z0-9]", "", key.casefold())
    return (
        normalized != "instrumenttoken"
        and any(normalized.endswith(suffix) for suffix in _SECRET_KEY_SUFFIXES)
    )


def _redact_json_field(match: re.Match[str]) -> str:
    try:
        key = json.loads(match.group("key"))
    except json.JSONDecodeError:
        return match.group(0)
    if not isinstance(key, str) or not _is_sensitive_key(key):
        return match.group(0)
    return f'{match.group("key")}{match.group("separator")}"{_REDACTED}"'


def _redact_assignment(match: re.Match[str]) -> str:
    key = match.group("key")
    if not _is_sensitive_key(key):
        return match.group(0)
    return f'{key}{match.group("separator")}{_REDACTED}'


def redact_sensitive_data(value: object) -> object:
    """Recursively redact credential-like JSON keys and sensitive text."""
    if isinstance(value, Mapping):
        redacted: dict[object, object] = {}
        for key, item in value.items():
            if isinstance(key, str) and _is_sensitive_key(key):
                redacted[key] = _REDACTED
            else:
                redacted[key] = redact_sensitive_data(item)
        return redacted
    if isinstance(value, list):
        return [redact_sensitive_data(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_sensitive_data(item) for item in value)
    if isinstance(value, str):
        return redact_sensitive_text(value)
    return value
