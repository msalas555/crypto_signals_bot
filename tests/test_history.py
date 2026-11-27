"""Tests for the accumulating OHLC history archive and pagination."""

import os
import tempfile
import unittest
from unittest import mock

import history


def _row(timestamp, price=100.0):
    return [timestamp, price, price + 1, price - 1, price + 0.5,
            price, 10.0, 3]


class TestOHLCArchive(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.archive = history.OHLCArchive(
            os.path.join(self.tempdir.name, "history.db")
        )

    def tearDown(self):
        self.tempdir.cleanup()

    def test_upsert_deduplicates_and_preserves_order(self):
        self.archive.upsert("XXBTZUSD", 60, [_row(0), _row(3600)])
        self.archive.upsert("XXBTZUSD", 60, [_row(3600, 101.0), _row(7200)])
        data = self.archive.load("XXBTZUSD", 60)
        self.assertEqual(data.timestamps, [0, 3600, 7200])
        self.assertEqual(data.closes[1], 101.5)
        self.assertEqual(self.archive.coverage("XXBTZUSD", 60)["count"], 3)

    def test_load_range_and_limit(self):
        rows = [_row(i * 3600, 100.0 + i) for i in range(5)]
        self.archive.upsert("XXBTZUSD", 60, rows)
        data = self.archive.load("XXBTZUSD", 60, start=3600, end=4 * 3600)
        self.assertEqual(data.timestamps, [3600, 7200, 10800])
        limited = self.archive.load("XXBTZUSD", 60, limit=2)
        self.assertEqual(limited.timestamps, [3 * 3600, 4 * 3600])

    def test_pagination_advances_and_deduplicates(self):
        pages = [
            {"result": {"XXBTZUSD": [_row(0), _row(3600)], "last": 3600}},
            {"result": {"XXBTZUSD": [_row(7200), _row(10800)], "last": 10800}},
            {"result": {"XXBTZUSD": [], "last": 10800}},
        ]
        with mock.patch("history.requests.get", side_effect=[
            mock.Mock(raise_for_status=mock.Mock(), json=mock.Mock(return_value=p))
            for p in pages
        ]):
            rows = history.fetch_history(
                "XXBTZUSD", 60, start=0, end=5 * 3600, page_delay=0,
            )
        self.assertEqual([int(r[0]) for r in rows], [0, 3600, 7200, 10800])

    def test_invalid_interval_rejected(self):
        with self.assertRaises(ValueError):
            self.archive.upsert("XXBTZUSD", 2, [_row(0)])


if __name__ == "__main__":
    unittest.main()
