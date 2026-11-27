"""Tests for signal_engine.py using synthetic, deterministic market data."""

import unittest
from unittest import mock

import config
import signal_engine as se
from data import OHLCData
from signal_engine import IndicatorSeries, Params, SignalEngine


def _make_ohlc(closes, interval=60):
    n = len(closes)
    highs = [c * 1.01 for c in closes]
    lows = [c * 0.99 for c in closes]
    volumes = [1000.0] * n
    timestamps = [i * interval * 60 for i in range(n)]
    return OHLCData("XXBTZUSD", interval, closes, highs, lows, volumes, timestamps)


def _uptrend_with_pullback(n_rise=500, n_dip=8):
    """Strong uptrend followed by a sharp pullback (price stays above SMA200)."""
    closes = []
    price = 100.0
    for _ in range(n_rise):
        price *= 1.005
        closes.append(price)
    for _ in range(n_dip):
        price *= 0.975
        closes.append(price)
    return closes


def _plain_uptrend(n=500):
    closes = []
    price = 100.0
    for _ in range(n):
        price *= 1.005
        closes.append(price)
    return closes


class TestSignalEngine(unittest.TestCase):
    def setUp(self):
        self.engine = SignalEngine("XXBTZUSD", 60, 240)

    def _series(self, closes):
        base = _make_ohlc(closes)
        trend = _make_ohlc(closes, interval=240)
        return IndicatorSeries(base, trend)

    def _evaluate_with_scores(self, series, i, mr, macd, volume, mtf,
                              regime="trend", in_position=False):
        with mock.patch.multiple(
            se,
            _mean_reversion_score_at=mock.Mock(return_value=mr),
            _macd_score_at=mock.Mock(return_value=macd),
            _volume_score_at=mock.Mock(return_value=volume),
            _mtf_score_at=mock.Mock(return_value=mtf),
            _regime=mock.Mock(return_value=regime),
        ):
            return self.engine.evaluate_at(series, i, in_position=in_position)

    def test_series_alignment(self):
        series = self._series(_plain_uptrend())
        n = len(series.closes)
        self.assertEqual(len(series.macd), n)
        self.assertEqual(len(series.signal_line), n)
        self.assertEqual(len(series.sma), n)
        self.assertEqual(len(series.atr), n)
        self.assertEqual(len(series.adx), n)
        self.assertEqual(len(series.obv), n)

    def test_mean_reversion_score_positive_on_pullback(self):
        series = self._series(_uptrend_with_pullback())
        i = len(series.closes) - 1
        score = se._mean_reversion_score_at(series, i, Params.default())
        self.assertGreater(score, 0.0)

    def test_macd_score_positive_in_uptrend(self):
        series = self._series(_plain_uptrend())
        i = len(series.closes) - 1
        score = se._macd_score_at(series, i)
        self.assertGreater(score, 0.0)

    def test_no_sell_in_plain_uptrend(self):
        series = self._series(_plain_uptrend())
        for i in range(se.WARMUP_BARS - 1, len(series.closes)):
            signal = self.engine.evaluate_at(series, i)
            self.assertNotEqual(signal.action, "SELL", f"SELL at bar {i}")

    def test_signal_invariants(self):
        series = self._series(_uptrend_with_pullback())
        for i in range(se.WARMUP_BARS - 1, len(series.closes)):
            signal = self.engine.evaluate_at(series, i)
            self.assertGreaterEqual(signal.confidence, 0.0)
            self.assertLessEqual(signal.confidence, 100.0)
            self.assertIn(signal.regime, ("trend", "range", "transition", "unknown"))
            if signal.action == "BUY":
                self.assertLess(signal.stop, signal.price)
                self.assertGreater(signal.target, signal.price)
            elif signal.action == "SELL":
                self.assertIsNone(signal.stop)
                self.assertIsNone(signal.target)

    def test_higher_timeframe_sma_uses_only_closed_candles(self):
        series = object.__new__(IndicatorSeries)
        series.base_interval = 60
        series.trend_interval = 240
        series.timestamps = [0, 7200, 10800, 14400, 25200]
        series.trend_timestamps = [0, 14400]
        series.trend_close_timestamps = [14400, 28800]
        series.trend_sma = [101.0, 102.0]

        self.assertIsNone(series._trend_sma_at(0))
        self.assertIsNone(series._trend_sma_at(1))
        self.assertEqual(series._trend_sma_at(2), 101.0)
        self.assertEqual(series._trend_sma_at(3), 101.0)
        self.assertEqual(series._trend_sma_at(4), 102.0)

    def test_warmup_applies_to_evaluated_bar(self):
        series = self._series(_plain_uptrend(500))
        signal = self.engine.evaluate_at(series, se.WARMUP_BARS - 2)
        self.assertEqual(signal.action, "HOLD")
        self.assertEqual(signal.reason, "Insufficient data")

    def test_confidence_is_capped_at_100(self):
        series = self._series(_plain_uptrend(500))
        signal = self._evaluate_with_scores(series, 499, mr=1.0, macd=1.0,
                                            volume=1.0, mtf=1.0)
        self.assertEqual(signal.action, "BUY")
        self.assertEqual(signal.confidence, 100.0)

    def test_confidence_ignores_disabled_macd_entry(self):
        series = self._series(_plain_uptrend(500))
        signal = self._evaluate_with_scores(series, 499, mr=0.2, macd=1.0,
                                            volume=0.0, mtf=1.0, regime="range")
        self.assertEqual(signal.action, "BUY")
        self.assertEqual(signal.confidence, 35.0)

    def test_bearish_exit_wins_conflict_only_when_in_position(self):
        series = self._series(_plain_uptrend(500))
        flat = self._evaluate_with_scores(series, 499, mr=1.0, macd=-1.0,
                                          volume=0.0, mtf=1.0)
        positioned = self._evaluate_with_scores(
            series, 499, mr=1.0, macd=-1.0, volume=0.0, mtf=1.0,
            in_position=True,
        )

        # The same qualifying condition must not both open and close a trade.
        self.assertEqual(flat.action, "HOLD")
        self.assertTrue(flat.entry_ok)
        self.assertTrue(flat.exit_ok)
        self.assertEqual(positioned.action, "SELL")
        self.assertIsNone(positioned.stop)
        self.assertIsNone(positioned.target)

    def test_buy_requires_higher_timeframe_data(self):
        series = self._series(_plain_uptrend(500))
        series.trend_sma = [None] * len(series.trend_sma)
        signal = self._evaluate_with_scores(series, 499, mr=1.0, macd=1.0,
                                            volume=1.0, mtf=1.0)
        self.assertEqual(signal.action, "HOLD")

    def test_deterministic(self):
        series = self._series(_uptrend_with_pullback())
        i = len(series.closes) - 1
        first = self.engine.evaluate_at(series, i)
        second = self.engine.evaluate_at(series, i)
        self.assertEqual(first.action, second.action)
        self.assertEqual(first.confidence, second.confidence)
        self.assertEqual(first.reason, second.reason)

    def test_lower_threshold_adds_signals(self):
        series = self._series(_plain_uptrend(500))
        params_low = Params(buy_threshold=0.30, sell_threshold=0.30)
        params_high = Params(buy_threshold=0.60, sell_threshold=0.60)
        with mock.patch.multiple(
            se,
            _mean_reversion_score_at=mock.Mock(return_value=0.40),
            _macd_score_at=mock.Mock(return_value=0.0),
            _volume_score_at=mock.Mock(return_value=0.0),
            _mtf_score_at=mock.Mock(return_value=1.0),
            _regime=mock.Mock(return_value="transition"),
        ):
            low = self.engine.evaluate_at(series, 499, params_low)
            high = self.engine.evaluate_at(series, 499, params_high)
        self.assertEqual(low.action, "BUY")
        self.assertEqual(high.action, "HOLD")

    def test_regime_classification(self):
        self.assertEqual(se._regime(10.0), "range")
        self.assertEqual(se._regime(30.0), "trend")
        self.assertEqual(se._regime(22.0), "transition")
        self.assertEqual(se._regime(None), "unknown")


if __name__ == "__main__":
    unittest.main()