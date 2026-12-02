from __future__ import annotations

import sqlite3
from pathlib import Path

import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    locale_rail TEXT NOT NULL DEFAULT 'stars',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS wallets (
    telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
    credits_balance INTEGER NOT NULL DEFAULT 0,
    daily_ask INTEGER NOT NULL DEFAULT 0,
    daily_summary INTEGER NOT NULL DEFAULT 0,
    daily_card INTEGER NOT NULL DEFAULT 0,
    daily_image INTEGER NOT NULL DEFAULT 0,
    daily_write INTEGER NOT NULL DEFAULT 0,
    daily_edit INTEGER NOT NULL DEFAULT 0,
    daily_date TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS subscriptions (
    telegram_id INTEGER PRIMARY KEY REFERENCES users(telegram_id),
    tier TEXT NOT NULL DEFAULT 'free',
    expires_at TEXT,
    source TEXT,
    external_id TEXT
);

CREATE TABLE IF NOT EXISTS orders (
    order_id TEXT PRIMARY KEY,
    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
    sku TEXT NOT NULL,
    amount REAL NOT NULL,
    currency TEXT NOT NULL,
    provider TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'created',
    created_at TEXT NOT NULL,
    paid_at TEXT
);

CREATE TABLE IF NOT EXISTS payments (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    provider TEXT NOT NULL,
    provider_payment_id TEXT NOT NULL,
    order_id TEXT NOT NULL REFERENCES orders(order_id),
    raw TEXT,
    created_at TEXT NOT NULL,
    UNIQUE(provider, provider_payment_id)
);

CREATE INDEX IF NOT EXISTS idx_orders_user ON orders(telegram_id);
CREATE INDEX IF NOT EXISTS idx_orders_status ON orders(status);

CREATE TABLE IF NOT EXISTS dialog_sessions (
    telegram_id INTEGER PRIMARY KEY,
    payload TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS usage_daily (
    telegram_id INTEGER NOT NULL,
    day TEXT NOT NULL,
    ask INTEGER NOT NULL DEFAULT 0,
    summary INTEGER NOT NULL DEFAULT 0,
    card INTEGER NOT NULL DEFAULT 0,
    image INTEGER NOT NULL DEFAULT 0,
    "write" INTEGER NOT NULL DEFAULT 0,
    edit INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (telegram_id, day)
);
CREATE INDEX IF NOT EXISTS idx_usage_daily_day ON usage_daily(day);
"""


def connect() -> sqlite3.Connection:
    path = Path(config.BILLING_DB_PATH)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db() -> None:
    with connect() as conn:
        conn.executescript(_SCHEMA)
        # Миграция для уже существующих БД
        cols = {row[1] for row in conn.execute("PRAGMA table_info(wallets)")}
        if "daily_write" not in cols:
            conn.execute(
                "ALTER TABLE wallets ADD COLUMN daily_write INTEGER NOT NULL DEFAULT 0"
            )
        if "daily_edit" not in cols:
            conn.execute(
                "ALTER TABLE wallets ADD COLUMN daily_edit INTEGER NOT NULL DEFAULT 0"
            )
        if "daily_image" not in cols:
            conn.execute(
                "ALTER TABLE wallets ADD COLUMN daily_image INTEGER NOT NULL DEFAULT 0"
            )
        usage_cols = {row[1] for row in conn.execute("PRAGMA table_info(usage_daily)")}
        if "image" not in usage_cols:
            conn.execute(
                "ALTER TABLE usage_daily ADD COLUMN image INTEGER NOT NULL DEFAULT 0"
            )
        conn.commit()
