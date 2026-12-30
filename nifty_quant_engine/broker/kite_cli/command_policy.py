"""Fail-closed allowlist for read-only Kite CLI command patterns."""

from __future__ import annotations

import re
from collections.abc import Collection, Sequence
from datetime import datetime


_EXCHANGES = frozenset({"NSE", "BSE", "NFO", "BFO", "CDS", "BCD", "MCX", "NCO"})
_HISTORICAL_INTERVALS = frozenset(
    {
        "minute",
        "3minute",
        "5minute",
        "10minute",
        "15minute",
        "30minute",
        "60minute",
        "day",
    }
)
_SHELL_OPERATORS = re.compile(r"[;&|<>`$()\r\n\x00]")
_SYMBOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,39}")
_INSTRUMENT = re.compile(r"([A-Za-z]+):([A-Za-z0-9][A-Za-z0-9._-]{0,39})")
_SEARCH_TEXT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,79}")


class CommandPolicyError(ValueError):
    """Raised when a command is outside the read-only allowlist."""


class KiteCLICommandPolicy:
    """Validate exact, bounded subsets of the verified Kite CLI syntax."""

    def validate(self, arguments: Sequence[str]) -> None:
        if not arguments:
            self._reject()
        if any(not isinstance(argument, str) for argument in arguments):
            self._reject()
        if any(_SHELL_OPERATORS.search(argument) for argument in arguments):
            self._reject()
        if any(
            "--confirm" in argument.casefold()
            for argument in arguments
        ):
            self._reject()

        if arguments[0] == "doctor":
            self._validate_doctor(arguments[1:])
            return

        command = tuple(arguments[:2])
        tail = list(arguments[2:])

        if command == ("market", "instruments"):
            self._validate_instruments(tail)
        elif command == ("market", "search"):
            self._validate_market_lookup(tail, query=True)
        elif command == ("market", "resolve"):
            self._validate_market_lookup(tail, query=False)
        elif command in {
            ("market", "quote"),
            ("market", "ohlc"),
            ("market", "ltp"),
        }:
            maximum = 500 if command == ("market", "quote") else 1000
            self._validate_instruments_list(tail, maximum)
        elif command == ("historical", "candles"):
            self._validate_historical(tail)
        elif command == ("options", "chain"):
            self._validate_options_chain(tail)
        elif command == ("stream", "ticks"):
            self._validate_stream_ticks(tail)
        else:
            self._reject()

    def _validate_doctor(self, arguments: Sequence[str]) -> None:
        # Without --no-live, doctor makes a live /user/margins request.
        if list(arguments) != ["--no-live"]:
            self._reject()

    def _validate_instruments(self, arguments: list[str]) -> None:
        positional, values, _ = self._parse_options(
            arguments, value_options={"--limit"}
        )
        if positional:
            self._reject()
        if "--limit" in values:
            self._bounded_integer(values["--limit"], 0, 1000)

    def _validate_market_lookup(
        self, arguments: list[str], *, query: bool
    ) -> None:
        positional, values, _ = self._parse_options(
            arguments, value_options={"--exchange", "--limit"}
        )
        if len(positional) != 1:
            self._reject()
        value = positional[0]
        if query:
            if not self._valid_query(value):
                self._reject()
        elif not self._valid_symbol(value):
            self._reject()

        if (
            "--exchange" in values
            and values["--exchange"].upper() not in _EXCHANGES
        ):
            self._reject()
        if "--limit" in values:
            self._bounded_integer(values["--limit"], 1, 100)

    def _validate_instruments_list(
        self, arguments: list[str], maximum: int
    ) -> None:
        if not 1 <= len(arguments) <= maximum:
            self._reject()
        if any(not self._valid_instrument(argument) for argument in arguments):
            self._reject()

    def _validate_historical(self, arguments: list[str]) -> None:
        positional, values, _ = self._parse_options(
            arguments,
            value_options={
                "--instrument-token",
                "--interval",
                "--from",
                "--to",
            },
            flag_options={"--continuous", "--oi"},
        )
        required = {"--instrument-token", "--interval", "--from", "--to"}
        if positional or not required.issubset(values):
            self._reject()
        token = values["--instrument-token"]
        if re.fullmatch(r"[0-9]{1,16}", token) is None or int(token) <= 0:
            self._reject()
        if values["--interval"] not in _HISTORICAL_INTERVALS:
            self._reject()
        start = self._parse_timestamp(values["--from"])
        end = self._parse_timestamp(values["--to"])
        if start is None or end is None or start > end:
            self._reject()

    def _validate_options_chain(self, arguments: list[str]) -> None:
        positional, values, _ = self._parse_options(
            arguments, value_options={"--expiry", "--strikes"}
        )
        if len(positional) != 1 or not _SYMBOL.fullmatch(positional[0]):
            self._reject()
        if "--expiry" in values and self._parse_date(values["--expiry"]) is None:
            self._reject()
        if "--strikes" in values:
            self._bounded_integer(values["--strikes"], 0, 25)

    def _validate_stream_ticks(self, arguments: list[str]) -> None:
        positional, values, _ = self._parse_options(
            arguments,
            value_options={"--mode", "--limit", "--timeout-seconds"},
        )
        if not 1 <= len(positional) <= 100:
            self._reject()
        if any(not self._valid_instrument(symbol) for symbol in positional):
            self._reject()
        if "--mode" in values and values["--mode"] not in {
            "ltp",
            "quote",
            "full",
        }:
            self._reject()
        if "--limit" in values:
            self._bounded_integer(values["--limit"], 1, 1000)
        if "--timeout-seconds" in values:
            self._bounded_integer(values["--timeout-seconds"], 1, 300)

    @staticmethod
    def _parse_options(
        arguments: Sequence[str],
        *,
        value_options: set[str],
        flag_options: Collection[str] = (),
    ) -> tuple[list[str], dict[str, str], set[str]]:
        positional: list[str] = []
        values: dict[str, str] = {}
        flags: set[str] = set()
        index = 0
        while index < len(arguments):
            argument = arguments[index]
            if argument in flag_options:
                if argument in flags:
                    KiteCLICommandPolicy._reject()
                flags.add(argument)
            elif argument in value_options:
                if argument in values or index + 1 >= len(arguments):
                    KiteCLICommandPolicy._reject()
                value = arguments[index + 1]
                if value.startswith("-"):
                    KiteCLICommandPolicy._reject()
                values[argument] = value
                index += 1
            elif argument.startswith("-"):
                KiteCLICommandPolicy._reject()
            else:
                positional.append(argument)
            index += 1
        return positional, values, flags

    @staticmethod
    def _valid_instrument(value: str) -> bool:
        match = _INSTRUMENT.fullmatch(value)
        return match is not None and match.group(1).upper() in _EXCHANGES

    @classmethod
    def _valid_symbol(cls, value: str) -> bool:
        if _SYMBOL.fullmatch(value):
            return True
        return cls._valid_instrument(value)

    @classmethod
    def _valid_query(cls, value: str) -> bool:
        if _SEARCH_TEXT.fullmatch(value):
            return True
        if ":" not in value:
            return False
        exchange, query = value.split(":", 1)
        return (
            exchange.upper() in _EXCHANGES
            and _SEARCH_TEXT.fullmatch(query) is not None
        )

    @staticmethod
    def _bounded_integer(value: str, minimum: int, maximum: int) -> int:
        if re.fullmatch(r"[0-9]{1,20}", value) is None:
            KiteCLICommandPolicy._reject()
        number = int(value)
        if not minimum <= number <= maximum:
            KiteCLICommandPolicy._reject()
        return number

    @staticmethod
    def _parse_timestamp(value: str) -> datetime | None:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}", value) is None:
            return None
        try:
            return datetime.strptime(value, "%Y-%m-%d %H:%M:%S")
        except ValueError:
            return None

    @staticmethod
    def _parse_date(value: str) -> datetime | None:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) is None:
            return None
        try:
            return datetime.strptime(value, "%Y-%m-%d")
        except ValueError:
            return None

    @staticmethod
    def _reject() -> None:
        raise CommandPolicyError(
            "Command is not permitted by the read-only Kite CLI policy."
        )
