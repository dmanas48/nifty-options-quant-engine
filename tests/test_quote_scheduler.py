"""Mocked scheduler tests backed by the local instrument repository."""

import tempfile
import unittest
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import Mock

from nifty_quant_engine.broker.kite_cli.quote_collector import (
    KiteQuoteCollector,
    QuoteCollectionResult,
    QuoteInstrument,
)
from nifty_quant_engine.data.quote_scheduler import QuoteScheduler
from nifty_quant_engine.database.connection import DatabaseConnection
from nifty_quant_engine.database.repository import InstrumentRepository


def instrument(
    token: int,
    *,
    underlying: str = "NIFTY",
    exchange: str = "NFO",
    expiry: date = date(2025, 1, 30),
    option_type: str = "CE",
) -> dict[str, object]:
    return {
        "instrument_token": token,
        "trading_symbol": f"{underlying}25JAN{token}{option_type}",
        "exchange": exchange,
        "underlying": underlying,
        "expiry": expiry,
        "strike": Decimal("22000"),
        "option_type": option_type,
        "tick_size": Decimal("0.05"),
        "lot_size": 25,
    }


class QuoteSchedulerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        database_path = Path(self.temporary_directory.name) / "quotes.sqlite3"
        self.database = DatabaseConnection(database_path)
        self.database.initialize()
        self.repository = InstrumentRepository(self.database)
        self.collector = Mock(spec=KiteQuoteCollector)
        self.expected_result = QuoteCollectionResult(
            started_at=datetime(2025, 1, 1),
            ended_at=datetime(2025, 1, 1),
            batches=(),
        )
        self.collector.collect.return_value = self.expected_result

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_collects_complete_unexpired_nifty_option_universe(self) -> None:
        self.repository.bulk_import_instruments(
            (
                instrument(1, option_type="CE"),
                instrument(2, option_type="PE"),
                instrument(3, underlying="BANKNIFTY"),
                instrument(4, exchange="BFO"),
                instrument(5, expiry=date(2024, 12, 31)),
            )
        )
        scheduler = QuoteScheduler(self.repository, self.collector)

        result = scheduler.collect_nifty_options(as_of=date(2025, 1, 1))

        first = self.repository.get_instrument(1)
        second = self.repository.get_instrument(2)
        assert first is not None
        assert second is not None
        expected = (
            QuoteInstrument.from_record(first),
            QuoteInstrument.from_record(second),
        )
        self.assertIs(result, self.expected_result)
        self.collector.collect.assert_called_once_with(expected)
        with self.database.transaction() as connection:
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
            }
        self.assertNotIn("quote_snapshots", tables)


if __name__ == "__main__":
    unittest.main()
