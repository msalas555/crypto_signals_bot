"""Tests for committed-candle handling in data.py."""

import unittest

from data import _closed_rows


class TestClosedRows(unittest.TestCase):
    def test_excludes_current_candle_and_includes_exact_close_boundary(self):
        rows = [
            [0, 0, 0, 0, 100, 0, 10],
            [3600, 0, 0, 0, 101, 0, 11],
            [7200, 0, 0, 0, 102, 0, 12],
        ]

        self.assertEqual(_closed_rows(rows, 60, as_of=7199), rows[:1])
        self.assertEqual(_closed_rows(rows, 60, as_of=7200), rows[:2])
        self.assertEqual(_closed_rows(rows, 60, as_of=10800), rows)


if __name__ == "__main__":
    unittest.main()
