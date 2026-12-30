"""Persistence operations for instrument contracts."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any

from nifty_quant_engine.database.connection import DatabaseConnection


_INSTRUMENT_FIELDS = (
    "instrument_token",
    "trading_symbol",
    "exchange",
    "underlying",
    "expiry",
    "strike",
    "option_type",
    "tick_size",
    "lot_size",
)
_MUTABLE_FIELDS = tuple(
    field for field in _INSTRUMENT_FIELDS if field != "instrument_token"
)


class InstrumentRepository:
    """Insert, update, retrieve, and upsert instrument contracts."""

    def __init__(self, database: DatabaseConnection) -> None:
        self.database = database

    def insert_instrument(self, instrument: Mapping[str, object]) -> int:
        """Insert one contract and return its database row id."""
        values = _normalize_instrument(instrument)
        with self.database.transaction() as connection:
            return _insert_instrument(connection, values)

    def update_instrument(
        self,
        instrument_token: int,
        updates: Mapping[str, object],
    ) -> bool:
        """Update supplied contract fields; return False when the token is absent."""
        if not updates:
            raise ValueError("At least one instrument field must be updated.")
        _positive_integer("instrument_token", instrument_token)
        unknown = set(updates) - set(_MUTABLE_FIELDS)
        if unknown:
            raise ValueError(
                "Unsupported instrument update fields: "
                + ", ".join(sorted(unknown))
            )

        with self.database.transaction() as connection:
            current = connection.execute(
                """
                SELECT instrument_token, trading_symbol, exchange, underlying,
                       expiry, strike, option_type, tick_size, lot_size
                FROM instruments
                WHERE instrument_token = ?
                """,
                (instrument_token,),
            ).fetchone()
            if current is None:
                return False

            merged = dict(current)
            merged.update(updates)
            values = _normalize_instrument(merged)
            assignments = ", ".join(
                f"{field} = ?" for field in _MUTABLE_FIELDS
            )
            connection.execute(
                f"""
                UPDATE instruments
                SET {assignments},
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                WHERE instrument_token = ?
                """,
                tuple(values[field] for field in _MUTABLE_FIELDS)
                + (instrument_token,),
            )
            return True

    def upsert_instrument(self, instrument: Mapping[str, object]) -> int:
        """Insert or update a contract identified by instrument token."""
        values = _normalize_instrument(instrument)
        columns = ", ".join(_INSTRUMENT_FIELDS)
        placeholders = ", ".join("?" for _ in _INSTRUMENT_FIELDS)
        updates = ", ".join(
            f"{field} = excluded.{field}" for field in _MUTABLE_FIELDS
        )
        with self.database.transaction() as connection:
            connection.execute(
                f"""
                INSERT INTO instruments ({columns})
                VALUES ({placeholders})
                ON CONFLICT (instrument_token) DO UPDATE SET
                    {updates},
                    updated_at = strftime('%Y-%m-%dT%H:%M:%fZ', 'now')
                """,
                tuple(values[field] for field in _INSTRUMENT_FIELDS),
            )
            row = connection.execute(
                "SELECT id FROM instruments WHERE instrument_token = ?",
                (values["instrument_token"],),
            ).fetchone()
            if row is None:
                raise RuntimeError("Instrument upsert did not persist a row.")
            return int(row["id"])

    def get_instrument(
        self, instrument_token: int
    ) -> dict[str, object] | None:
        """Retrieve one contract by token, or return None when it is absent."""
        with self.database.transaction() as connection:
            row = connection.execute(
                "SELECT * FROM instruments WHERE instrument_token = ?",
                (instrument_token,),
            ).fetchone()
        return _instrument_record(row) if row is not None else None

    def query_instruments(
        self,
        *,
        expiry: date | str | None = None,
        trading_symbol: str | None = None,
    ) -> list[dict[str, object]]:
        """Query contracts by exact expiry and/or trading symbol."""
        conditions = []
        parameters: list[object] = []
        if expiry is not None:
            conditions.append("expiry = ?")
            parameters.append(_normalize_date(expiry))
        if trading_symbol is not None:
            conditions.append("trading_symbol = ?")
            parameters.append(_required_text("trading_symbol", trading_symbol))
        where = f"WHERE {' AND '.join(conditions)}" if conditions else ""

        with self.database.transaction() as connection:
            rows = connection.execute(
                f"""
                SELECT * FROM instruments
                {where}
                ORDER BY expiry, trading_symbol, instrument_token
                """,
                parameters,
            ).fetchall()
        return [_instrument_record(row) for row in rows]

    def bulk_import_instruments(
        self, instruments: Iterable[Mapping[str, object]]
    ) -> int:
        """Insert contracts in one transaction, rolling back on any failure."""
        with self.database.transaction() as connection:
            inserted = 0
            for instrument in instruments:
                values = _normalize_instrument(instrument)
                _insert_instrument(connection, values)
                inserted += 1
            return inserted


def _insert_instrument(
    connection: sqlite3.Connection,
    values: Mapping[str, object],
) -> int:
    columns = ", ".join(_INSTRUMENT_FIELDS)
    placeholders = ", ".join("?" for _ in _INSTRUMENT_FIELDS)
    cursor = connection.execute(
        f"INSERT INTO instruments ({columns}) VALUES ({placeholders})",
        tuple(values[field] for field in _INSTRUMENT_FIELDS),
    )
    return int(cursor.lastrowid)


def _normalize_instrument(
    instrument: Mapping[str, object],
) -> dict[str, object]:
    missing = set(_INSTRUMENT_FIELDS) - set(instrument)
    if missing:
        raise ValueError(
            "Missing instrument fields: " + ", ".join(sorted(missing))
        )
    unknown = set(instrument) - set(_INSTRUMENT_FIELDS)
    if unknown:
        raise ValueError(
            "Unsupported instrument fields: " + ", ".join(sorted(unknown))
        )

    token = instrument["instrument_token"]
    if isinstance(token, bool) or not isinstance(token, int) or token <= 0:
        raise ValueError("instrument_token must be a positive integer.")

    option_type = _required_text("option_type", instrument["option_type"]).upper()
    if option_type not in {"CE", "PE"}:
        raise ValueError("option_type must be CE or PE.")

    return {
        "instrument_token": token,
        "trading_symbol": _required_text(
            "trading_symbol", instrument["trading_symbol"]
        ),
        "exchange": _required_text("exchange", instrument["exchange"]).upper(),
        "underlying": _required_text(
            "underlying", instrument["underlying"]
        ).upper(),
        "expiry": _normalize_date(instrument["expiry"]),
        "strike": _decimal_text("strike", instrument["strike"], allow_zero=True),
        "option_type": option_type,
        "tick_size": _decimal_text(
            "tick_size", instrument["tick_size"], allow_zero=False
        ),
        "lot_size": _positive_integer("lot_size", instrument["lot_size"]),
    }


def _normalize_date(value: object) -> str:
    if isinstance(value, datetime):
        raise ValueError("expiry must be a date, not a datetime.")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, str):
        try:
            return date.fromisoformat(value).isoformat()
        except ValueError as error:
            raise ValueError("expiry must be an ISO-8601 date.") from error
    raise ValueError("expiry must be a date or ISO-8601 date string.")


def _decimal_text(
    field: str, value: object, *, allow_zero: bool
) -> str:
    if isinstance(value, bool) or not isinstance(
        value, (int, float, str, Decimal)
    ):
        raise ValueError(f"{field} must be a finite decimal value.")
    try:
        decimal_value = Decimal(str(value))
    except InvalidOperation as error:
        raise ValueError(f"{field} must be a finite decimal value.") from error
    if not decimal_value.is_finite() or decimal_value < 0:
        raise ValueError(f"{field} must be a finite non-negative value.")
    if not allow_zero and decimal_value == 0:
        raise ValueError(f"{field} must be greater than zero.")
    if decimal_value == 0:
        decimal_value = Decimal(0)
    return format(decimal_value.normalize(), "f")


def _positive_integer(field: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError(f"{field} must be a positive integer.")
    return value


def _required_text(field: str, value: object) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be a non-empty string.")
    return value.strip()


def _instrument_record(row: sqlite3.Row) -> dict[str, Any]:
    record = dict(row)
    record["expiry"] = date.fromisoformat(record["expiry"])
    record["strike"] = Decimal(record["strike"])
    record["tick_size"] = Decimal(record["tick_size"])
    return record
