"""SQLite connection management and schema initialization."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from collections.abc import Iterator


_SCHEMA_VERSION = 1
_SCHEMA_PATH = Path(__file__).with_name("schema.sql")


class DatabaseConnection:
    """Open configured SQLite connections and apply schema migrations."""

    def __init__(self, database_path: str | Path | None = None) -> None:
        self.database_path = (
            Path(database_path)
            if database_path is not None
            else Path.home() / ".nifty_quant_engine" / "nifty_quant_engine.sqlite3"
        )

    def connect(self) -> sqlite3.Connection:
        """Create a connection with foreign-key enforcement enabled."""
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.database_path)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        return connection

    def initialize(self) -> None:
        """Create the schema or apply a migration for an older schema version."""
        connection = self.connect()
        try:
            version = int(
                connection.execute("PRAGMA user_version").fetchone()[0]
            )
            if version > _SCHEMA_VERSION:
                raise RuntimeError(
                    f"Database schema version {version} is newer than "
                    f"supported version {_SCHEMA_VERSION}."
                )
            if version == _SCHEMA_VERSION:
                return

            schema = _SCHEMA_PATH.read_text(encoding="utf-8")
            try:
                connection.executescript(
                    "BEGIN IMMEDIATE;\n"
                    f"{schema}\n"
                    f"PRAGMA user_version = {_SCHEMA_VERSION};\n"
                    "COMMIT;"
                )
            except sqlite3.Error:
                if connection.in_transaction:
                    connection.rollback()
                raise
        finally:
            connection.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield an initialized connection and commit or roll back atomically."""
        self.initialize()
        connection = self.connect()
        try:
            yield connection
            connection.commit()
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()
