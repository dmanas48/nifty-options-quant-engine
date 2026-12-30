"""Read-only, rate-limited quote collection through the Kite CLI."""

from __future__ import annotations

import math
import random
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from enum import Enum

from .cli_runner import KiteCLIRunner, KiteCLIResult
from .error_handler import KiteCLIErrorHandler
from .json_parser import KiteCLIJSONParser


MAX_QUOTE_BATCH_SIZE = 500
DEFAULT_QUOTE_TIMEOUT = 30.0
_RATE_LIMIT_ERROR = re.compile(
    r"\brate[- ]limit(?:ed|ing)?\b|\btoo many requests\b|"
    r"\bHTTP(?:\s+status(?:\s+code)?)?\s*[:=]?\s*429\b|"
    r"\bstatus(?:[\s_]?code)?\s*[:=]?\s*429\b",
    re.IGNORECASE,
)


class QuoteBatchStatus(str, Enum):
    """Outcome of a quote batch without implying an unvalidated schema."""

    SUCCESS = "success"
    RESPONSE_SCHEMA_UNVALIDATED = "response_schema_unvalidated"
    INCOMPLETE_RESPONSE = "incomplete_response"
    INVALID_RESPONSE_SCHEMA = "invalid_response_schema"
    MALFORMED_JSON = "malformed_json"
    EMPTY_RESPONSE = "empty_response"
    TIMED_OUT = "timed_out"
    PROCESS_ERROR = "process_error"
    RATE_LIMITED = "rate_limited"


@dataclass(frozen=True, slots=True)
class QuoteInstrument:
    """Stable database identity used to request and attribute a quote."""

    instrument_token: int
    trading_symbol: str
    exchange: str
    underlying: str
    expiry: date
    strike: Decimal
    option_type: str

    @classmethod
    def from_record(cls, record: Mapping[str, object]) -> QuoteInstrument:
        token = record.get("instrument_token")
        if isinstance(token, bool) or not isinstance(token, int) or token <= 0:
            raise ValueError("instrument_token must be a positive integer.")

        text_fields = ("trading_symbol", "exchange", "underlying", "option_type")
        text_values: dict[str, str] = {}
        for field in text_fields:
            value = record.get(field)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{field} must be a non-empty string.")
            text_values[field] = value.strip()

        expiry_value = record.get("expiry")
        if isinstance(expiry_value, datetime):
            raise ValueError("expiry must be a date, not a datetime.")
        if isinstance(expiry_value, str):
            try:
                expiry_value = date.fromisoformat(expiry_value)
            except ValueError as error:
                raise ValueError("expiry must be an ISO-8601 date.") from error
        if not isinstance(expiry_value, date):
            raise ValueError("expiry must be a date or ISO-8601 date string.")

        strike_value = record.get("strike")
        if isinstance(strike_value, bool) or not isinstance(
            strike_value, (int, float, str, Decimal)
        ):
            raise ValueError("strike must be a finite decimal value.")
        try:
            strike = Decimal(str(strike_value))
        except InvalidOperation as error:
            raise ValueError("strike must be a finite decimal value.") from error
        if not strike.is_finite() or strike < 0:
            raise ValueError("strike must be a finite non-negative value.")

        return cls(
            instrument_token=token,
            trading_symbol=text_values["trading_symbol"],
            exchange=text_values["exchange"].upper(),
            underlying=text_values["underlying"].upper(),
            expiry=expiry_value,
            strike=strike,
            option_type=text_values["option_type"].upper(),
        )

    @property
    def cli_symbol(self) -> str:
        return f"{self.exchange}:{self.trading_symbol}"


@dataclass(frozen=True, slots=True)
class InstrumentQuote:
    """An opaque quote payload associated with its database contract."""

    instrument: QuoteInstrument
    payload: object


QuoteResponseParser = Callable[
    [object, tuple[QuoteInstrument, ...]], Mapping[int, object]
]


@dataclass(frozen=True, slots=True)
class QuoteBatchResult:
    """Ephemeral result and timing metadata for one requested batch."""

    batch_number: int
    started_at: datetime
    ended_at: datetime
    status: QuoteBatchStatus
    requested_instruments: tuple[QuoteInstrument, ...]
    quotes: tuple[InstrumentQuote, ...] = ()
    missing_instruments: tuple[QuoteInstrument, ...] = ()
    unexpected_instrument_tokens: tuple[int, ...] = ()
    attempts: int = 0
    response_schema_validated: bool = False
    response_payload: object | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class QuoteCollectionResult:
    """Ephemeral results for a complete instrument collection attempt."""

    started_at: datetime
    ended_at: datetime
    batches: tuple[QuoteBatchResult, ...]

    @property
    def quotes(self) -> tuple[InstrumentQuote, ...]:
        return tuple(quote for batch in self.batches for quote in batch.quotes)


class _ConfiguredRateLimiter:
    def __init__(
        self,
        requests_per_second: float | None,
        *,
        monotonic: Callable[[], float],
        sleep: Callable[[float], None],
    ) -> None:
        if (
            isinstance(requests_per_second, bool)
            or not isinstance(requests_per_second, (int, float))
            or not math.isfinite(requests_per_second)
            or requests_per_second <= 0
        ):
            raise ValueError(
                "An explicit positive requests_per_second rate is required."
            )
        self._interval = 1.0 / float(requests_per_second)
        self._monotonic = monotonic
        self._sleep = sleep
        self._next_request_at: float | None = None

    def wait(self) -> None:
        now = self._monotonic()
        if self._next_request_at is not None and now < self._next_request_at:
            self._sleep(self._next_request_at - now)
            now = self._monotonic()
        self._next_request_at = max(
            now,
            self._next_request_at if self._next_request_at is not None else now,
        ) + self._interval


class KiteQuoteCollector:
    """Collect bounded CLI batches without assuming quote response fields.

    A validated response parser must only be supplied after the actual CLI
    response schema has been documented or observed and validated.
    """

    def __init__(
        self,
        runner: KiteCLIRunner | None = None,
        *,
        requests_per_second: float | None = None,
        validated_response_parser: QuoteResponseParser | None = None,
        timeout: float = DEFAULT_QUOTE_TIMEOUT,
        max_retries: int = 2,
        base_backoff_seconds: float = 1.0,
        max_backoff_seconds: float = 30.0,
        monotonic: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        jitter_source: Callable[[], float] | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if isinstance(max_retries, bool) or not isinstance(max_retries, int):
            raise TypeError("max_retries must be a non-negative integer.")
        if max_retries < 0:
            raise ValueError("max_retries must be a non-negative integer.")
        self._validate_duration("timeout", timeout, allow_zero=False)
        self._validate_duration(
            "base_backoff_seconds", base_backoff_seconds, allow_zero=False
        )
        self._validate_duration(
            "max_backoff_seconds", max_backoff_seconds, allow_zero=False
        )
        if max_backoff_seconds < base_backoff_seconds:
            raise ValueError(
                "max_backoff_seconds must be at least base_backoff_seconds."
            )

        self.runner = runner if runner is not None else KiteCLIRunner()
        self.timeout = float(timeout)
        self.max_retries = max_retries
        self.base_backoff_seconds = float(base_backoff_seconds)
        self.max_backoff_seconds = float(max_backoff_seconds)
        self.validated_response_parser = validated_response_parser
        self._sleep = sleep
        self._jitter_source = jitter_source or random.random
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._rate_limiter = _ConfiguredRateLimiter(
            requests_per_second,
            monotonic=monotonic,
            sleep=sleep,
        )
        self._json_parser = KiteCLIJSONParser()
        self._error_handler = KiteCLIErrorHandler()

    def collect(
        self, instruments: Sequence[QuoteInstrument]
    ) -> QuoteCollectionResult:
        contracts = tuple(instruments)
        if any(not isinstance(item, QuoteInstrument) for item in contracts):
            raise TypeError("instruments must contain QuoteInstrument values.")
        tokens = [item.instrument_token for item in contracts]
        if len(tokens) != len(set(tokens)):
            raise ValueError("instrument_token values must be unique.")

        collection_started = self._clock()
        batches: list[QuoteBatchResult] = []
        for offset in range(0, len(contracts), MAX_QUOTE_BATCH_SIZE):
            requested = contracts[offset : offset + MAX_QUOTE_BATCH_SIZE]
            batches.append(
                self._collect_batch(
                    batch_number=len(batches) + 1,
                    instruments=requested,
                )
            )
        return QuoteCollectionResult(
            started_at=collection_started,
            ended_at=self._clock(),
            batches=tuple(batches),
        )

    def _collect_batch(
        self,
        *,
        batch_number: int,
        instruments: tuple[QuoteInstrument, ...],
    ) -> QuoteBatchResult:
        started_at = self._clock()
        attempts = 0
        while attempts <= self.max_retries:
            attempts += 1
            self._rate_limiter.wait()
            result = self.runner.run(
                "market",
                ["market", "quote", *(item.cli_symbol for item in instruments)],
                json_mode=True,
                timeout=self.timeout,
            )
            if self._is_rate_limited(result):
                if attempts <= self.max_retries:
                    self._sleep(self._backoff_delay(attempts))
                    continue
                return self._batch_result(
                    batch_number,
                    started_at,
                    QuoteBatchStatus.RATE_LIMITED,
                    instruments,
                    attempts=attempts,
                    error="Rate limit retries were exhausted.",
                )

            if result.timed_out:
                return self._batch_result(
                    batch_number,
                    started_at,
                    QuoteBatchStatus.TIMED_OUT,
                    instruments,
                    attempts=attempts,
                    error=self._cli_error_message(result),
                )
            if result.returncode != 0 or not result.success:
                return self._batch_result(
                    batch_number,
                    started_at,
                    QuoteBatchStatus.PROCESS_ERROR,
                    instruments,
                    attempts=attempts,
                    error=self._cli_error_message(result),
                )

            parsed = self._json_parser.parse(result.stdout)
            if parsed.is_empty:
                return self._batch_result(
                    batch_number,
                    started_at,
                    QuoteBatchStatus.EMPTY_RESPONSE,
                    instruments,
                    attempts=attempts,
                    error="Kite CLI returned empty quote output.",
                )
            if parsed.malformed:
                return self._batch_result(
                    batch_number,
                    started_at,
                    QuoteBatchStatus.MALFORMED_JSON,
                    instruments,
                    attempts=attempts,
                    error="Kite CLI returned malformed quote JSON.",
                )
            response_parser = self.validated_response_parser
            if response_parser is None:
                return self._batch_result(
                    batch_number,
                    started_at,
                    QuoteBatchStatus.RESPONSE_SCHEMA_UNVALIDATED,
                    instruments,
                    attempts=attempts,
                    response_payload=parsed.data,
                    error="Quote response schema has not been validated.",
                )
            return self._parse_validated_response(
                batch_number=batch_number,
                started_at=started_at,
                instruments=instruments,
                attempts=attempts,
                response_parser=response_parser,
                response_payload=parsed.data,
            )

        raise RuntimeError(
            "Quote collection exited without a result after bounded retries."
        )

    def _parse_validated_response(
        self,
        *,
        batch_number: int,
        started_at: datetime,
        instruments: tuple[QuoteInstrument, ...],
        attempts: int,
        response_parser: QuoteResponseParser,
        response_payload: object,
    ) -> QuoteBatchResult:
        try:
            decoded = response_parser(response_payload, instruments)
        except ValueError:
            return self._batch_result(
                batch_number,
                started_at,
                QuoteBatchStatus.INVALID_RESPONSE_SCHEMA,
                instruments,
                attempts=attempts,
                response_schema_validated=True,
                response_payload=response_payload,
                error="Configured quote response parser rejected the response.",
            )
        if not isinstance(decoded, Mapping):
            return self._batch_result(
                batch_number,
                started_at,
                QuoteBatchStatus.INVALID_RESPONSE_SCHEMA,
                instruments,
                attempts=attempts,
                response_schema_validated=True,
                response_payload=response_payload,
                error="Configured quote response parser returned an invalid mapping.",
            )

        by_token = {item.instrument_token: item for item in instruments}
        unexpected: list[int] = []
        quotes: list[InstrumentQuote] = []
        returned_tokens: set[int] = set()
        for token, payload in decoded.items():
            if isinstance(token, bool) or not isinstance(token, int) or token <= 0:
                return self._batch_result(
                    batch_number,
                    started_at,
                    QuoteBatchStatus.INVALID_RESPONSE_SCHEMA,
                    instruments,
                    attempts=attempts,
                    response_schema_validated=True,
                    response_payload=response_payload,
                    error="Configured quote response parser returned an invalid instrument token.",
                )
            if token not in by_token:
                unexpected.append(token)
                continue
            if payload is None:
                continue
            returned_tokens.add(token)
            quotes.append(InstrumentQuote(by_token[token], payload))

        missing = tuple(
            item for item in instruments if item.instrument_token not in returned_tokens
        )
        status = (
            QuoteBatchStatus.INVALID_RESPONSE_SCHEMA
            if unexpected
            else (
                QuoteBatchStatus.INCOMPLETE_RESPONSE
                if missing
                else QuoteBatchStatus.SUCCESS
            )
        )
        return self._batch_result(
            batch_number,
            started_at,
            status,
            instruments,
            attempts=attempts,
            quotes=tuple(quotes),
            missing_instruments=missing,
            unexpected_instrument_tokens=tuple(sorted(unexpected)),
            response_schema_validated=True,
            response_payload=response_payload,
            error=(
                "Quote response contained unrequested instrument tokens."
                if unexpected
                else (
                    "Quote response omitted one or more requested instruments."
                    if missing
                    else None
                )
            ),
        )

    def _backoff_delay(self, retry_number: int) -> float:
        ceiling = min(
            self.max_backoff_seconds,
            self.base_backoff_seconds * (2 ** (retry_number - 1)),
        )
        jitter = self._jitter_source()
        if isinstance(jitter, bool) or not isinstance(jitter, (int, float)):
            raise ValueError("jitter_source must return a value between 0 and 1.")
        if not 0 <= jitter <= 1:
            raise ValueError("jitter_source must return a value between 0 and 1.")
        return ceiling * float(jitter)

    @staticmethod
    def _is_rate_limited(result: KiteCLIResult) -> bool:
        return bool(
            _RATE_LIMIT_ERROR.search(result.stderr)
            or _RATE_LIMIT_ERROR.search(result.stdout)
        )

    def _cli_error_message(self, result: KiteCLIResult) -> str:
        error = self._error_handler.handle(result)
        if error is not None:
            return f"{error.category}: {error.message}"
        if result.timed_out:
            return "Kite CLI quote command timed out."
        return "Kite CLI quote command failed."

    def _batch_result(
        self,
        batch_number: int,
        started_at: datetime,
        status: QuoteBatchStatus,
        instruments: tuple[QuoteInstrument, ...],
        *,
        attempts: int,
        quotes: tuple[InstrumentQuote, ...] = (),
        missing_instruments: tuple[QuoteInstrument, ...] = (),
        unexpected_instrument_tokens: tuple[int, ...] = (),
        response_schema_validated: bool = False,
        response_payload: object | None = None,
        error: str | None = None,
    ) -> QuoteBatchResult:
        return QuoteBatchResult(
            batch_number=batch_number,
            started_at=started_at,
            ended_at=self._clock(),
            status=status,
            requested_instruments=instruments,
            quotes=quotes,
            missing_instruments=missing_instruments,
            unexpected_instrument_tokens=unexpected_instrument_tokens,
            attempts=attempts,
            response_schema_validated=response_schema_validated,
            response_payload=response_payload,
            error=error,
        )

    @staticmethod
    def _validate_duration(
        name: str, value: float, *, allow_zero: bool
    ) -> None:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise TypeError(f"{name} must be a positive finite number.")
        if not math.isfinite(value) or value < 0 or (not allow_zero and value == 0):
            raise ValueError(f"{name} must be a positive finite number.")
