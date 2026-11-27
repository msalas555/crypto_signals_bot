"""Accumulating OHLC history and Kraken pagination for research backtests.

Kraken's public OHLC endpoint returns at most 720 candles per request. This
module pages forward with ``since`` and persists every candle in a separate
archive so repeated research runs do not depend on the short-lived live cache.
"""

import argparse
import datetime
import os
import sqlite3
import sys
import time

import requests

import config
from data import OHLCData, VALID_INTERVALS

DEFAULT_HISTORY_DB = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "ohlc_history.db"
)


class OHLCArchive:
    """SQLite archive keyed by pair, interval and candle opening time."""

    def __init__(self, db_path: str = None):
        self.db_path = db_path or DEFAULT_HISTORY_DB
        self._init()

    def _connect(self):
        return sqlite3.connect(self.db_path)

    def _init(self):
        conn = self._connect()
        conn.execute("""
            CREATE TABLE IF NOT EXISTS candles (
                pair TEXT NOT NULL,
                interval INTEGER NOT NULL,
                timestamp INTEGER NOT NULL,
                open REAL NOT NULL,
                high REAL NOT NULL,
                low REAL NOT NULL,
                close REAL NOT NULL,
                vwap REAL,
                volume REAL NOT NULL,
                trades INTEGER,
                fetched_at REAL NOT NULL,
                PRIMARY KEY (pair, interval, timestamp)
            )
        """)
        conn.commit()
        conn.close()

    def upsert(self, pair: str, interval: int, rows) -> int:
        if interval not in VALID_INTERVALS:
            raise ValueError(f"Invalid Kraken OHLC interval {interval}")
        now = time.time()
        values = [
            (pair, interval, int(row[0]), float(row[1]), float(row[2]),
             float(row[3]), float(row[4]), float(row[5]), float(row[6]),
             int(row[7]) if len(row) > 7 else None, now)
            for row in rows
            if row
        ]
        if not values:
            return 0
        conn = self._connect()
        conn.executemany(
            "INSERT OR REPLACE INTO candles "
            "(pair, interval, timestamp, open, high, low, close, vwap, volume, "
            "trades, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        conn.commit()
        conn.close()
        return len(values)

    def load(self, pair: str, interval: int, start: int = None,
             end: int = None, limit: int = None) -> OHLCData:
        clauses = ["pair = ?", "interval = ?"]
        params = [pair, interval]
        if start is not None:
            clauses.append("timestamp >= ?")
            params.append(int(start))
        if end is not None:
            clauses.append("timestamp < ?")
            params.append(int(end))
        where = " AND ".join(clauses)

        conn = self._connect()
        if limit is not None:
            rows = conn.execute(
                f"SELECT timestamp, open, high, low, close, vwap, volume, trades "
                f"FROM candles WHERE {where} ORDER BY timestamp DESC LIMIT ?",
                (*params, int(limit)),
            ).fetchall()[::-1]
        else:
            rows = conn.execute(
                "SELECT timestamp, open, high, low, close, vwap, volume, trades "
                f"FROM candles WHERE {where} ORDER BY timestamp ASC",
                params,
            ).fetchall()
        conn.close()

        return OHLCData(
            pair, interval,
            closes=[float(r[4]) for r in rows],
            highs=[float(r[2]) for r in rows],
            lows=[float(r[3]) for r in rows],
            volumes=[float(r[6]) for r in rows],
            timestamps=[int(r[0]) for r in rows],
            opens=[float(r[1]) for r in rows],
        )

    def coverage(self, pair: str, interval: int):
        conn = self._connect()
        row = conn.execute(
            "SELECT COUNT(*), MIN(timestamp), MAX(timestamp) FROM candles "
            "WHERE pair = ? AND interval = ?",
            (pair, interval),
        ).fetchone()
        conn.close()
        return {"count": row[0], "first": row[1], "last": row[2]}


def fetch_history(pair: str, interval: int, start: int, end: int = None,
                  api_url: str = None, timeout: int = None,
                  max_pages: int = 500, page_delay: float = 2.0):
    """Page Kraken OHLC history from ``start`` up to ``end`` (exclusive).

    Returns raw Kraken rows. Pagination stops when a page adds no new candles.
    """
    if interval not in VALID_INTERVALS:
        raise ValueError(f"Invalid Kraken OHLC interval {interval}")
    if start is None:
        raise ValueError("A start timestamp is required")
    if end is not None and end <= start:
        return []

    api_url = (api_url or config.KRAKEN_API_URL).rstrip("/")
    timeout = timeout or config.REQUEST_TIMEOUT
    cursor = int(start)
    collected = []
    seen = set()

    for page in range(max_pages):
        params = {"pair": pair, "interval": interval, "since": cursor}
        if page > 0 and page_delay:
            time.sleep(page_delay)
        response = requests.get(api_url + "/OHLC", params=params, timeout=timeout)
        response.raise_for_status()
        payload = response.json()
        if payload.get("error"):
            raise RuntimeError(f"Kraken API error: {payload['error']}")

        result = payload["result"]
        rows = result.get(pair) or []
        fresh = []
        for row in rows:
            timestamp = int(row[0])
            if timestamp in seen:
                continue
            if timestamp < start or (end is not None and timestamp >= end):
                continue
            seen.add(timestamp)
            fresh.append(row)
            collected.append(row)

        if not fresh:
            break
        next_cursor = max(int(row[0]) for row in rows) + interval * 60
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        if end is not None and cursor >= end:
            break

    collected.sort(key=lambda row: int(row[0]))
    return collected


def sync_archive(archive: OHLCArchive, pair: str, interval: int,
                 start: int, end: int = None, **fetch_kwargs) -> dict:
    rows = fetch_history(pair, interval, start, end, **fetch_kwargs)
    inserted = archive.upsert(pair, interval, rows)
    return {"fetched": len(rows), "stored": inserted,
            "coverage": archive.coverage(pair, interval)}


def parse_timestamp(value: str) -> int:
    """Parse an ISO date/datetime or a Unix timestamp."""
    value = value.strip()
    if value.isdigit():
        return int(value)
    parsed = datetime.datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=datetime.timezone.utc)
    return int(parsed.timestamp())


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Download and store Kraken OHLC history for backtests."
    )
    parser.add_argument("pair", nargs="?", default=config.DEFAULT_PAIR)
    parser.add_argument("interval", nargs="?", type=int,
                        default=config.BASE_INTERVAL)
    parser.add_argument("start", help="ISO date/datetime or Unix timestamp")
    parser.add_argument("end", nargs="?", default=None,
                        help="ISO date/datetime or Unix timestamp (exclusive)")
    parser.add_argument("--db", default=DEFAULT_HISTORY_DB)
    args = parser.parse_args(argv)

    archive = OHLCArchive(args.db)
    result = sync_archive(
        archive, args.pair, args.interval,
        parse_timestamp(args.start),
        parse_timestamp(args.end) if args.end else None,
    )
    print(result)
    return 0


if __name__ == "__main__":
    sys.exit(main())
