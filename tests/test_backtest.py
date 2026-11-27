"""Regression tests for backtest structure and validation guards."""

import unittest

import config
from backtest import KrakenBacktest
from data import OHLCData
from signal_engine import Params


def _uptrend(n, interval):
    closes = [100.0 * (1.002 ** i) for i in range(n)]
    timestamps = [i * interval * 60 for i in range(n)]
    return OHLCData(
        "XXBTZUSD", interval, closes,
        [c * 1.01 for c in closes], [c * 0.99 for c in closes],
        [1000.0] * n, timestamps, opens=closes,
    )


class TestBacktestValidation(unittest.TestCase):
    def test_rolling_returns_chronological_folds(self):
        base = _uptrend(700, 60)
        trend = _uptrend(700, 240)

        def loader(pair, interval, limit=None):
            return base if interval == 60 else trend

        backtest = KrakenBacktest(
            pair="XXBTZUSD", base_interval=60, trend_interval=240,
            data_loader=loader,
        )
        result = backtest.run_rolling(window_bars=120, step_bars=60)
        self.assertGreaterEqual(len(result["Folds"]), 2)
        self.assertIn("Compounded Return %", result["Summary"])
        self.assertIn("Verdict", result)
        for fold in result["Folds"]:
            self.assertIn("Train", fold)
            self.assertIn("Test", fold)
            self.assertIn("Out-of-Sample", fold)

    def test_insufficient_training_trades_falls_back_to_defaults(self):
        base = _uptrend(700, 60)
        trend = _uptrend(700, 240)

        def loader(pair, interval, limit=None):
            return base if interval == 60 else trend

        backtest = KrakenBacktest(
            pair="XXBTZUSD", base_interval=60, trend_interval=240,
            data_loader=loader,
        )
        backtest._select_params = lambda *args: (
            Params.default(), "insufficient evidence",
        )
        result = backtest.run_walk_forward()
        self.assertIn("Selection", result)
        self.assertEqual(
            result["Best Params"]["atr_stop_multiplier"],
            config.ATR_STOP_MULTIPLIER,
        )


if __name__ == "__main__":
    unittest.main()
