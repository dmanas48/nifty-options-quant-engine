"""Load the complete instrument master through the Kite CLI."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from .cli_runner import KiteCLIRunner
from .error_handler import KiteCLIErrorHandler
from .json_parser import KiteCLIJSONParser


DEFAULT_INSTRUMENT_TIMEOUT = 120.0


class InstrumentMasterLoadError(RuntimeError):
    """Raised when the Kite CLI cannot provide a complete instrument master."""


@dataclass(frozen=True, slots=True)
class InstrumentMaster:
    """Instrument-master envelope and unmodified records from Kite CLI JSON."""

    envelope: Mapping[str, object]
    records: tuple[object, ...]


class KiteInstrumentMasterLoader:
    """Fetch all instruments via the read-only, JSON-mode Kite CLI command."""

    def __init__(
        self,
        runner: KiteCLIRunner | None = None,
        timeout: float = DEFAULT_INSTRUMENT_TIMEOUT,
    ) -> None:
        self.runner = runner if runner is not None else KiteCLIRunner()
        self.timeout = timeout
        self.json_parser = KiteCLIJSONParser()
        self.error_handler = KiteCLIErrorHandler()

    def load(self) -> InstrumentMaster:
        result = self.runner.run(
            "market",
            ["market", "instruments", "--limit", "0"],
            json_mode=True,
            timeout=self.timeout,
        )
        if result.timed_out or result.returncode != 0 or not result.success:
            error = self.error_handler.handle(result)
            if error is None:
                raise InstrumentMasterLoadError(
                    "Kite CLI instrument-master request did not succeed."
                )
            raise InstrumentMasterLoadError(
                f"{error.category}: {error.message}"
            )

        parsed = self.json_parser.parse(result.stdout)
        if parsed.is_empty:
            raise InstrumentMasterLoadError(
                "Kite CLI returned empty instrument-master output."
            )
        if parsed.malformed:
            raise InstrumentMasterLoadError(
                "Kite CLI returned malformed instrument-master JSON."
            )
        if not isinstance(parsed.data, Mapping):
            raise InstrumentMasterLoadError(
                "Kite CLI instrument-master response must be a JSON object."
            )

        envelope = dict(parsed.data)
        records = envelope.get("records")
        if not isinstance(records, list):
            raise InstrumentMasterLoadError(
                "Kite CLI instrument-master response has no records array."
            )
        limit = envelope.get("limit")
        if isinstance(limit, bool) or limit != 0:
            raise InstrumentMasterLoadError(
                "Kite CLI instrument-master response is not the full master."
            )
        if envelope.get("truncated") is not False:
            raise InstrumentMasterLoadError(
                "Kite CLI returned a truncated or unverified instrument master."
            )

        return InstrumentMaster(
            envelope=envelope,
            records=tuple(records),
        )
