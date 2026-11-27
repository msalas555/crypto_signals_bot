"""Tests for the live watcher's candle cursor, next-open fills and ledger."""

import os
import tempfile
import unittest
from types import SimpleNamespace

import market_watch
from signal_engine import Signal, WARMUP_BARS
from strategy import StrategyState


class FakeNotifier:
    enabled = True

    def __init__(self):
        self.messages = []

    def send(self, message):
        self.messages.append(message)
        return True


class FakeEngine:
    base_interval = 60
    trend_interval = 240

    def __init__(self, series, buy_index):
        self.series = series
        self.buy_index = buy_index

    def build_series(self):
        return self.series

    def evaluate_at(self, series, i, params=None, in_position=False):
        price = series.closes[i]
        if i == self.buy_index and not in_position:
            return Signal(
                "BUY", 80.0, price=price, stop=price - 1.0,
                target=price + 2.0, reason="test entry", regime="trend",
                pair="XXBTZUSD", candle_timestamp=series.timestamps[i],
                entry_ok=True, exit_ok=False,
            )
        return Signal(
            "HOLD", 10.0, price=price, reason="test hold", regime="trend",
            pair="XXBTZUSD", candle_timestamp=series.timestamps[i],
            entry_ok=False, exit_ok=False,
        )


def make_series(n, stop_bar=None):
    timestamps = [i * 3600 for i in range(n)]
    opens = [100.0] * n
    closes = [100.0] * n
    highs = [101.0] * n
    lows = [99.5] * n
    if stop_bar is not None and stop_bar < n:
        lows[stop_bar] = 90.0
    return SimpleNamespace(
        timestamps=timestamps, opens=opens, closes=closes,
        highs=highs, lows=lows, volumes=[1000.0] * n,
    )


class TestMarketWatch(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.state = StrategyState(os.path.join(self.tempdir.name, "state.db"))
        self.notifier = FakeNotifier()
        self.key = market_watch.strategy_key("XXBTZUSD", 60, 240)

    def tearDown(self):
        self.tempdir.cleanup()

    def test_same_candle_is_processed_once(self):
        series = make_series(WARMUP_BARS + 5)
        engine = FakeEngine(series, buy_index=WARMUP_BARS + 4)

        first = market_watch.evaluate_and_record(
            "XXBTZUSD", engine, self.state, self.notifier,
        )
        second = market_watch.evaluate_and_record(
            "XXBTZUSD", engine, self.state, self.notifier,
        )

        self.assertEqual(len(first), 1)
        self.assertEqual(second, [])
        self.assertIsNotNone(self.state.get_pending_order(self.key))
        self.assertIsNone(self.state.get_open_position(self.key))

    def test_next_candle_fills_then_stop_closes_position(self):
        first_series = make_series(WARMUP_BARS + 5)
        market_watch.evaluate_and_record(
            "XXBTZUSD", FakeEngine(first_series, WARMUP_BARS + 4),
            self.state, self.notifier,
        )

        second_series = make_series(WARMUP_BARS + 6)
        market_watch.evaluate_and_record(
            "XXBTZUSD", FakeEngine(second_series, WARMUP_BARS + 4),
            self.state, self.notifier,
        )
        position = self.state.get_open_position(self.key)
        self.assertIsNotNone(position)
        self.assertIsNone(self.state.get_pending_order(self.key))
        self.assertEqual(len(self.notifier.messages), 1)

        third_series = make_series(WARMUP_BARS + 7, stop_bar=WARMUP_BARS + 6)
        # The stop bar also qualifies as a fresh BUY; it must not re-enter on
        # the same candle that closed the previous position.
        market_watch.evaluate_and_record(
            "XXBTZUSD", FakeEngine(third_series, WARMUP_BARS + 6),
            self.state, self.notifier,
        )
        self.assertIsNone(self.state.get_open_position(self.key))
        self.assertIsNone(self.state.get_pending_order(self.key))
        actions = [row["action"] for row in self.state.get_trade_history()]
        self.assertEqual(actions.count("BUY"), 1)
        self.assertEqual(actions.count("SELL"), 1)
        self.assertEqual(len(self.notifier.messages), 2)

    def test_restart_does_not_duplicate_fill(self):
        first_series = make_series(WARMUP_BARS + 5)
        market_watch.evaluate_and_record(
            "XXBTZUSD", FakeEngine(first_series, WARMUP_BARS + 4),
            self.state, self.notifier,
        )
        second_series = make_series(WARMUP_BARS + 6)
        market_watch.evaluate_and_record(
            "XXBTZUSD", FakeEngine(second_series, WARMUP_BARS + 4),
            self.state, self.notifier,
        )

        restarted = StrategyState(os.path.join(self.tempdir.name, "state.db"))
        market_watch.evaluate_and_record(
            "XXBTZUSD", FakeEngine(second_series, WARMUP_BARS + 4),
            restarted, self.notifier,
        )
        actions = [row["action"] for row in restarted.get_trade_history()]
        self.assertEqual(actions.count("BUY"), 1)
        self.assertEqual(len(self.notifier.messages), 1)


if __name__ == "__main__":
    unittest.main()
