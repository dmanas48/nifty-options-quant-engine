CREATE TABLE IF NOT EXISTS instruments (
    id INTEGER PRIMARY KEY,
    instrument_token INTEGER NOT NULL UNIQUE,
    trading_symbol TEXT NOT NULL,
    exchange TEXT NOT NULL,
    underlying TEXT NOT NULL,
    expiry TEXT NOT NULL,
    strike TEXT NOT NULL,
    option_type TEXT NOT NULL CHECK (option_type IN ('CE', 'PE')),
    tick_size TEXT NOT NULL,
    lot_size INTEGER NOT NULL CHECK (lot_size > 0),
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    UNIQUE (exchange, underlying, expiry, strike, option_type)
);

CREATE INDEX IF NOT EXISTS idx_instruments_expiry
    ON instruments (expiry);
CREATE INDEX IF NOT EXISTS idx_instruments_trading_symbol
    ON instruments (trading_symbol);

CREATE TABLE IF NOT EXISTS expiry_calendar (
    expiry_date TEXT PRIMARY KEY,
    expiry_type TEXT NOT NULL,
    is_trading_day INTEGER NOT NULL DEFAULT 1
        CHECK (is_trading_day IN (0, 1)),
    notes TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS data_collection_runs (
    id INTEGER PRIMARY KEY,
    source TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    completed_at TEXT,
    records_count INTEGER NOT NULL DEFAULT 0 CHECK (records_count >= 0),
    error_message TEXT,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now')),
    updated_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE TABLE IF NOT EXISTS data_quality_events (
    id INTEGER PRIMARY KEY,
    instrument_id INTEGER REFERENCES instruments (id) ON DELETE SET NULL,
    run_id INTEGER REFERENCES data_collection_runs (id) ON DELETE SET NULL,
    severity TEXT NOT NULL,
    code TEXT NOT NULL,
    message TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ', 'now'))
);

CREATE INDEX IF NOT EXISTS idx_data_quality_events_instrument
    ON data_quality_events (instrument_id);
CREATE INDEX IF NOT EXISTS idx_data_quality_events_run
    ON data_quality_events (run_id);
