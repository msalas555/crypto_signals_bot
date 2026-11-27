"""OHLC data fetching with caching and rate-limit awareness."""

import json
import logging
import os
import sqlite3
import time

import requests

import config

logger = logging.getLogger(__name__)

VALID_INTERVALS = (1, 5, 15, 30, 60, 240, 1440, 10080, 21600)

CACHE_DB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ohlc_cache.db")
CACHE_TTL_SECONDS = 60          # re-fetch server data at most every minute
MIN_FETCH_INTERVAL_SECONDS = 2  # Kraken public API rate-limit guard


def _closed_rows(rows, interval, as_of):
    """Keep only candles that had fully closed at the supplied timestamp."""
    interval_seconds = interval * 60
    return [
        row for row in rows
        if int(row[0]) + interval_seconds <= as_of
    ]


class OHLCData:
    """Container for OHLC candles with aligned open/close/high/low views."""

    def __init__(self, pair, interval, closes, highs, lows, volumes, timestamps,
                 opens=None):
        self.pair = pair
        self.interval = interval
        self.opens = list(opens) if opens is not None else list(closes)
        self.closes = closes
        self.highs = highs
        self.lows = lows
        self.volumes = volumes
        self.timestamps = timestamps

    def __len__(self):
        return len(self.closes)


class OHLCClient:
    """Fetches OHLC data from Kraken and caches it in SQLite."""

    def __init__(self, api_url=None, cache_path=None):
        self.api_url = api_url or config.KRAKEN_API_URL
        self.cache_path = cache_path or CACHE_DB
        self._last_fetch = 0.0
        self._init_cache()

    def _init_cache(self):
        conn = sqlite3.connect(self.cache_path)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS ohlc (
                pair TEXT, interval INTEGER, fetched_at REAL,
                data TEXT,
                PRIMARY KEY (pair, interval)
            )
        """)
        conn.commit()
        conn.close()

    def _read_cache(self, pair, interval):
        conn = sqlite3.connect(self.cache_path)
        row = conn.execute(
            "SELECT data, fetched_at FROM ohlc WHERE pair = ? AND interval = ?",
            (pair, interval)
        ).fetchone()
        conn.close()
        if row is None:
            return None
        data, fetched_at = row
        if time.time() - fetched_at > CACHE_TTL_SECONDS:
            return None
        # Filter as of the fetch time, not the read time: a candle that was
        # incomplete when cached must not later be mistaken for a final close.
        return _closed_rows(json.loads(data), interval, fetched_at)

    def _write_cache(self, pair, interval, rows):
        conn = sqlite3.connect(self.cache_path)
        conn.execute(
            "INSERT OR REPLACE INTO ohlc (pair, interval, fetched_at, data) VALUES (?, ?, ?, ?)",
            (pair, interval, time.time(), json.dumps(rows))
        )
        conn.commit()
        conn.close()

    def _fetch(self, pair, interval):
        if interval not in VALID_INTERVALS:
            raise ValueError(
                f"Invalid Kraken OHLC interval {interval}. "
                f"Valid intervals: {VALID_INTERVALS}"
            )
        elapsed = time.time() - self._last_fetch
        if elapsed < MIN_FETCH_INTERVAL_SECONDS:
            time.sleep(MIN_FETCH_INTERVAL_SECONDS - elapsed)
        params = {"pair": pair, "interval": interval}
        response = requests.get(self.api_url + "/OHLC", params=params, timeout=config.REQUEST_TIMEOUT)
        response.raise_for_status()
        self._last_fetch = time.time()
        payload = response.json()
        if payload.get("error"):
            raise RuntimeError(
                f"Kraken API error for {pair} (interval {interval}): {payload['error']}"
            )
        return payload["result"][pair]

    def get_ohlc(self, pair, interval, limit=None):
        """Return committed OHLCData for pair/interval, using fresh cache data."""
        cached = self._read_cache(pair, interval)
        if cached is not None:
            rows = cached
        else:
            rows = _closed_rows(self._fetch(pair, interval), interval, time.time())
            self._write_cache(pair, interval, rows)

        if limit is not None and len(rows) > limit:
            rows = rows[-limit:]

        opens = [float(r[1]) for r in rows]
        closes = [float(r[4]) for r in rows]
        highs = [float(r[2]) for r in rows]
        lows = [float(r[3]) for r in rows]
        volumes = [float(r[6]) for r in rows]
        timestamps = [int(r[0]) for r in rows]
        return OHLCData(pair, interval, closes, highs, lows, volumes, timestamps,
                        opens=opens)

    def get_closes(self, pair, interval, limit=None):
        return self.get_ohlc(pair, interval, limit).closes


_default_client = None


def get_ohlc(pair=config.DEFAULT_PAIR, interval=config.BASE_INTERVAL, limit=None):
    """Module-level convenience accessor backed by one shared client.

    Sharing matters: the rate-limit guard (_last_fetch) only protects the API
    if every caller goes through the same OHLCClient instance.
    """
    global _default_client
    if _default_client is None:
        _default_client = OHLCClient()
    return _default_client.get_ohlc(pair, interval, limit)