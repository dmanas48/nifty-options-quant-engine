"""Tests for the SQLite instrument repository."""

import sqlite3
import tempfile
import unittest
from datetime import date
from decimal import Decimal
from pathlib import Path

from nifty_quant_engine.database.connection import DatabaseConnection
from nifty_quant_engine.database.repository import InstrumentRepository


def instrument(
    *,
    token: int = 70001,
    symbol: str = "NIFTY25JAN22000CE",
    strike: str = "22000.0",
    option_type: str = "CE",
) -> dict[str, object]:
    return {
        "instrument_token": token,
        "trading_symbol": symbol,
        "exchange": "NFO",
        "underlying": "NIFTY",
        "expiry": date(2025, 1, 30),
        "strike": Decimal(strike),
        "option_type": option_type,
        "tick_size": Decimal("0.05"),
        "lot_size": 25,
    }


class InstrumentRepositoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary_directory = tempfile.TemporaryDirectory()
        database_path = Path(self.temporary_directory.name) / "test.sqlite3"
        self.database = DatabaseConnection(database_path)
        self.repository = InstrumentRepository(self.database)

    def tearDown(self) -> None:
        self.temporary_directory.cleanup()

    def test_initializes_versioned_schema_and_enables_foreign_keys(self) -> None:
        self.database.initialize()

        with self.database.transaction() as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            tables = {
                row["name"]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table'"
                )
            }
            foreign_keys_enabled = connection.execute(
                "PRAGMA foreign_keys"
            ).fetchone()[0]

        self.assertEqual(version, 1)
        self.assertTrue(
            {
                "instruments",
                "expiry_calendar",
                "data_collection_runs",
                "data_quality_events",
            }.issubset(tables)
        )
        self.assertEqual(foreign_keys_enabled, 1)

    def test_inserts_and_retrieves_instrument(self) -> None:
        row_id = self.repository.insert_instrument(instrument())

        retrieved = self.repository.get_instrument(70001)

        self.assertIsNotNone(retrieved)
        assert retrieved is not None
        self.assertEqual(retrieved["id"], row_id)
        self.assertEqual(retrieved["trading_symbol"], "NIFTY25JAN22000CE")
        self.assertEqual(retrieved["expiry"], date(2025, 1, 30))
        self.assertEqual(retrieved["strike"], Decimal("22000"))
        self.assertEqual(retrieved["tick_size"], Decimal("0.05"))
        self.assertIsInstance(retrieved["created_at"], str)
        self.assertIsNone(self.repository.get_instrument(99999))

    def test_updates_instrument_fields(self) -> None:
        self.repository.insert_instrument(instrument())

        updated = self.repository.update_instrument(
            70001,
            {"trading_symbol": "NIFTY25JAN22100CE", "strike": "22100"},
        )
        retrieved = self.repository.get_instrument(70001)

        self.assertTrue(updated)
        assert retrieved is not None
        self.assertEqual(retrieved["trading_symbol"], "NIFTY25JAN22100CE")
        self.assertEqual(retrieved["strike"], Decimal("22100"))
        self.assertFalse(
            self.repository.update_instrument(99999, {"lot_size": 50})
        )

    def test_rejects_duplicate_tokens_and_contract_identities(self) -> None:
        self.repository.insert_instrument(instrument())

        with self.assertRaises(sqlite3.IntegrityError):
            self.repository.insert_instrument(
                instrument(symbol="ANOTHER-SYMBOL")
            )
        with self.assertRaises(sqlite3.IntegrityError):
            self.repository.insert_instrument(
                instrument(token=70002, symbol="ANOTHER-SYMBOL")
            )

        self.assertEqual(len(self.repository.query_instruments()), 1)

    def test_upsert_updates_by_token_without_creating_a_duplicate(self) -> None:
        original_id = self.repository.insert_instrument(instrument())

        upserted_id = self.repository.upsert_instrument(
            instrument(symbol="NIFTY25JAN22100CE", strike="22100")
        )

        retrieved = self.repository.get_instrument(70001)
        self.assertEqual(upserted_id, original_id)
        self.assertEqual(len(self.repository.query_instruments()), 1)
        assert retrieved is not None
        self.assertEqual(retrieved["trading_symbol"], "NIFTY25JAN22100CE")

    def test_bulk_import_rolls_back_every_insert_on_duplicate(self) -> None:
        with self.assertRaises(sqlite3.IntegrityError):
            self.repository.bulk_import_instruments(
                [
                    instrument(token=70001),
                    instrument(token=70002, symbol="NIFTY25JAN22100CE",
                               strike="22100"),
                    instrument(token=70003, symbol="NIFTY25JAN22100CE",
                               strike="22100"),
                ]
            )

        self.assertEqual(self.repository.query_instruments(), [])

    def test_queries_by_expiry_and_trading_symbol(self) -> None:
        self.repository.bulk_import_instruments(
            [
                instrument(),
                instrument(
                    token=70002,
                    symbol="NIFTY25JAN22100PE",
                    strike="22100",
                    option_type="PE",
                ),
            ]
        )

        by_expiry = self.repository.query_instruments(
            expiry=date(2025, 1, 30)
        )
        by_symbol = self.repository.query_instruments(
            trading_symbol="NIFTY25JAN22100PE"
        )

        self.assertEqual(len(by_expiry), 2)
        self.assertEqual(len(by_symbol), 1)
        self.assertEqual(by_symbol[0]["instrument_token"], 70002)


if __name__ == "__main__":
    unittest.main()
