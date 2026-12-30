"""Build and collect the active NIFTY option universe from SQLite."""

from __future__ import annotations

from datetime import date, datetime
from typing import Protocol

from nifty_quant_engine.broker.kite_cli.quote_collector import (
    KiteQuoteCollector,
    QuoteCollectionResult,
    QuoteInstrument,
)


class InstrumentQueryRepository(Protocol):
    def query_instruments(self) -> list[dict[str, object]]:
        """Return all stored instruments without pagination."""


class QuoteScheduler:
    """Select all unexpired NIFTY options in SQLite and collect them."""

    def __init__(
        self,
        repository: InstrumentQueryRepository,
        collector: KiteQuoteCollector,
    ) -> None:
        self.repository = repository
        self.collector = collector

    def collect_nifty_options(
        self, *, as_of: date | None = None
    ) -> QuoteCollectionResult:
        cutoff = as_of if as_of is not None else date.today()
        if not isinstance(cutoff, date) or isinstance(cutoff, datetime):
            raise TypeError("as_of must be a date.")

        contracts = []
        for record in self.repository.query_instruments():
            if (
                str(record.get("exchange", "")).upper() != "NFO"
                or str(record.get("underlying", "")).upper() != "NIFTY"
                or str(record.get("option_type", "")).upper() not in {"CE", "PE"}
            ):
                continue
            instrument = QuoteInstrument.from_record(record)
            if instrument.expiry >= cutoff:
                contracts.append(instrument)
        return self.collector.collect(tuple(contracts))
