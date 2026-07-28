"""
Lightweight SQLite persistence layer.

Responsibilities:
  - Store a daily OHLC candle (built from bhavcopy / option chain
    underlying value) so the SMC engine has a genuine price history to
    detect swings, BOS/CHoCH, order blocks, FVGs, etc.
  - Store the computed analysis snapshot and final report per day so
    Telegram commands (e.g. /report) can serve the latest result
    instantly without recomputation.

SQLite is used (not an external DB) to keep the Render deployment
dependency-free; DB_PATH lives on the same persistent disk as DATA_DIR.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date

from app.config import settings
from app.logger import get_logger

logger = get_logger(__name__)

_lock = threading.RLock()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.db_path, check_same_thread=False)
    conn.execute("PRAGMA journal_mode=WAL;")
    return conn


@contextmanager
def _cursor():
    with _lock:
        conn = _connect()
        try:
            cur = conn.cursor()
            yield cur
            conn.commit()
        finally:
            conn.close()


def init_db() -> None:
    with _cursor() as cur:
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS daily_candles (
                trade_date TEXT PRIMARY KEY,
                symbol TEXT NOT NULL,
                open REAL, high REAL, low REAL, close REAL,
                volume REAL
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS analysis_snapshots (
                trade_date TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        cur.execute(
            """
            CREATE TABLE IF NOT EXISTS reports (
                trade_date TEXT PRIMARY KEY,
                payload TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
    logger.info("SQLite store initialized at %s", settings.db_path)


# ---------------------------------------------------------------------
# Daily candles
# ---------------------------------------------------------------------
def upsert_daily_candle(
    trade_date: date, symbol: str, o: float, h: float, l: float, c: float, v: float
) -> None:
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO daily_candles (trade_date, symbol, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(trade_date) DO UPDATE SET
                symbol=excluded.symbol, open=excluded.open, high=excluded.high,
                low=excluded.low, close=excluded.close, volume=excluded.volume
            """,
            (trade_date.isoformat(), symbol, o, h, l, c, v),
        )


def get_recent_candles(limit: int = 120) -> list[dict]:
    with _cursor() as cur:
        cur.execute(
            "SELECT trade_date, symbol, open, high, low, close, volume "
            "FROM daily_candles ORDER BY trade_date DESC LIMIT ?",
            (limit,),
        )
        rows = cur.fetchall()
    cols = ["trade_date", "symbol", "open", "high", "low", "close", "volume"]
    candles = [dict(zip(cols, row)) for row in rows]
    candles.reverse()  # chronological order for analysis
    return candles


# ---------------------------------------------------------------------
# Analysis snapshots / reports
# ---------------------------------------------------------------------
def save_analysis_snapshot(trade_date: date, payload: dict) -> None:
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO analysis_snapshots (trade_date, payload)
            VALUES (?, ?)
            ON CONFLICT(trade_date) DO UPDATE SET payload=excluded.payload
            """,
            (trade_date.isoformat(), json.dumps(payload, default=str)),
        )


def get_analysis_snapshot(trade_date: date) -> dict | None:
    with _cursor() as cur:
        cur.execute(
            "SELECT payload FROM analysis_snapshots WHERE trade_date=?",
            (trade_date.isoformat(),),
        )
        row = cur.fetchone()
    return json.loads(row[0]) if row else None


def save_report(trade_date: date, payload: dict) -> None:
    with _cursor() as cur:
        cur.execute(
            """
            INSERT INTO reports (trade_date, payload)
            VALUES (?, ?)
            ON CONFLICT(trade_date) DO UPDATE SET payload=excluded.payload
            """,
            (trade_date.isoformat(), json.dumps(payload, default=str)),
        )


def get_latest_report() -> dict | None:
    with _cursor() as cur:
        cur.execute("SELECT payload FROM reports ORDER BY trade_date DESC LIMIT 1")
        row = cur.fetchone()
    return json.loads(row[0]) if row else None


def get_report(trade_date: date) -> dict | None:
    with _cursor() as cur:
        cur.execute("SELECT payload FROM reports WHERE trade_date=?", (trade_date.isoformat(),))
        row = cur.fetchone()
    return json.loads(row[0]) if row else None
