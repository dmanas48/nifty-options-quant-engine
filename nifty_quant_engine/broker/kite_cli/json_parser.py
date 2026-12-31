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
    r"(?i)(?<![A-Za-z0-9_])(?P<key>[A-Za-z][A-Za-z0-9_-]*+)"
    r"(?P<separator>\s*[:=]\s*)"
    r'(?P<value>Bearer\s+[A-Za-z0-9._~+/\-=]+|"[^"]*"|\'[^\']*\'|[^\s,;]+)'
)
_AUTHORIZATION_VALUE = re.compile(
    r"(?i)((?:[A-Za-z0-9]++[_-])*+authorization\s*[:=]\s*)"
    r"[^\r\n,;]+"
)
_JSON_STRING_FIELD = re.compile(
    r'(?P<key>"(?:\\.|[^"\\])*")(?P<separator>\s*:\s*)'
    r'(?P<value>"(?:\\.|[^"\\])*")'
)
_BEARER_SECRET = re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/\-=]+")
_JWT = re.compile(
    r"\b[A-Za-z0-9_-]{10,}+"
    r"\.[A-Za-z0-9_-]{10,}+"
    r"\.[A-Za-z0-9_-]{10,}\b"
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
    if "authorization" in redacted.casefold():
        redacted = _AUTHORIZATION_VALUE.sub(rf"\1{_REDACTED}", redacted)
    redacted = _ASSIGNMENT.sub(_redact_assignment, redacted)
    redacted = _BEARER_SECRET.sub(f"Bearer {_REDACTED}", redacted)
    return _JWT.sub(_REDACTED, redacted)


def redact_sensitive_json(text: str) -> str:
    """Redact sensitive JSON values while preserving all other formatting."""
    json.loads(text, parse_constant=_reject_json_constant)
    decoder = json.JSONDecoder(parse_constant=_reject_json_constant)
    replacements: list[tuple[int, int, str]] = []

    def skip_space(index: int) -> int:
        while index < len(text) and text[index] in " \t\r\n":
            index += 1
        return index

    def walk_value(index: int) -> int:
        index = skip_space(index)
        if text[index] == "{":
            index = skip_space(index + 1)
            if text[index] == "}":
                return index + 1
            while True:
                key, key_end = decoder.raw_decode(text, index)
                if not isinstance(key, str):
                    raise ValueError("JSON object keys must be strings")
                colon = skip_space(key_end)
                if text[colon] != ":":
                    raise ValueError("Invalid JSON object")
                value_start = skip_space(colon + 1)
                if _is_sensitive_key(key):
                    value_end = decoder.raw_decode(text, value_start)[1]
                    replacements.append(
                        (value_start, value_end, json.dumps(_REDACTED))
                    )
                else:
                    value_end = walk_value(value_start)
                index = skip_space(value_end)
                if text[index] == "}":
                    return index + 1
                if text[index] != ",":
                    raise ValueError("Invalid JSON object")
                index = skip_space(index + 1)

        if text[index] == "[":
            index = skip_space(index + 1)
            if text[index] == "]":
                return index + 1
            while True:
                index = skip_space(walk_value(index))
                if text[index] == "]":
                    return index + 1
                if text[index] != ",":
                    raise ValueError("Invalid JSON array")
                index = skip_space(index + 1)

        value, value_end = decoder.raw_decode(text, index)
        if isinstance(value, str):
            sanitized = redact_sensitive_text(value)
            if sanitized != value:
                replacements.append(
                    (index, value_end, json.dumps(sanitized, ensure_ascii=False))
                )
        return value_end

    end = skip_space(walk_value(0))
    if end != len(text):
        raise ValueError("Unexpected content after JSON value")
    parts: list[str] = []
    cursor = 0
    for start, finish, replacement in sorted(replacements):
        parts.append(text[cursor:start])
        parts.append(replacement)
        cursor = finish
    parts.append(text[cursor:])
    return "".join(parts)


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Invalid JSON constant: {value}")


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
