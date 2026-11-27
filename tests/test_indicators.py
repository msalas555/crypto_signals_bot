"""Tests for indicators.py."""

import math
import unittest

import indicators as ind


def _make_prices(n, start=100.0, step=1.0, noise=0.0):
    prices = [start]
    for i in range(1, n):
        prices.append(prices[-1] + step + (i % 3) * noise)
    return prices


class TestIndicators(unittest.TestCase):
    def test_rsi_bounds_and_extremes(self):
        rising = _make_prices(50, step=1.0)
        self.assertAlmostEqual(ind.calculate_rsi(rising, 14), 100.0)

        falling = _make_prices(50, step=-1.0)
        self.assertAlmostEqual(ind.calculate_rsi(falling, 14), 0.0)

        rsi = ind.calculate_rsi(_make_prices(50, noise=0.5), 14)
        self.assertGreaterEqual(rsi, 0.0)
        self.assertLessEqual(rsi, 100.0)

    def test_rsi_insufficient_data(self):
        self.assertEqual(ind.calculate_rsi([1.0, 2.0, 3.0], 14), 0.0)

    def test_rsi_series_matches_full_history_wilder_rsi(self):
        prices = [100 + i * 0.05 + math.sin(i / 3) * 5 for i in range(80)]
        period = 14
        series = ind.calculate_rsi_series(prices, period)

        self.assertEqual(len(series), len(prices))
        self.assertTrue(all(value is None for value in series[:period]))
        for i in range(period, len(prices)):
            self.assertAlmostEqual(series[i], ind.calculate_rsi(prices[:i + 1], period))

    def test_sma(self):
        prices = list(range(1, 11))
        self.assertAlmostEqual(ind.calculate_sma(prices, 5), 8.0)  # 6+7+8+9+10 / 5
        self.assertEqual(ind.calculate_sma(prices, 20), 0.0)

    def test_sma_series_alignment(self):
        prices = _make_prices(30, step=1.0)
        series = ind.calculate_sma_series(prices, 10)
        self.assertEqual(len(series), 30)
        self.assertTrue(all(v is None for v in series[:9]))
        expected = sum(prices[10:20]) / 10
        self.assertAlmostEqual(series[19], expected)

    def test_sma_series_short_input_stays_aligned(self):
        series = ind.calculate_sma_series([1.0, 2.0, 3.0], 10)
        self.assertEqual(series, [None, None, None])

    def test_ema_full_alignment(self):
        prices = _make_prices(50, step=1.0)
        ema = ind.calculate_ema_full(prices, 12)
        self.assertEqual(len(ema), 50)
        self.assertTrue(all(v is None for v in ema[:11]))
        self.assertIsNotNone(ema[-1])

    def test_macd_full_alignment(self):
        prices = _make_prices(100, step=1.0)
        macd = ind.calculate_macd_full(prices, 12, 26)
        signal = ind.calculate_signal_line_full(macd, 9)
        self.assertEqual(len(macd), 100)
        self.assertEqual(len(signal), 100)
        self.assertTrue(all(v is None for v in macd[:25]))
        self.assertIsNotNone(macd[-1])
        self.assertTrue(all(v is None for v in signal[:33]))
        self.assertIsNotNone(signal[-1])

    def test_bollinger_bands_order(self):
        prices = _make_prices(60, noise=0.3)
        upper, middle, lower = ind.calculate_bollinger_bands(prices, 20, 2.0)
        self.assertEqual(len(upper), 41)
        self.assertTrue(all(u > m > l for u, m, l in zip(upper, middle, lower)))

    def test_atr_positive(self):
        closes = _make_prices(60, step=0.5)
        highs = [c + 1.0 for c in closes]
        lows = [c - 1.0 for c in closes]
        atr = ind.calculate_atr(highs, lows, closes, 14)
        self.assertTrue(len(atr) > 0)
        self.assertTrue(all(a > 0 for a in atr))

    def test_adx_range(self):
        closes = _make_prices(120, step=0.5, noise=0.2)
        highs = [c + 0.5 for c in closes]
        lows = [c - 0.5 for c in closes]
        adx = ind.calculate_adx(highs, lows, closes, 14)
        self.assertTrue(len(adx) > 0)
        self.assertTrue(all(0.0 <= a <= 100.0 for a in adx))

    def test_obv_direction(self):
        rising = _make_prices(20, step=1.0)
        volumes = [100.0] * 20
        obv = ind.calculate_obv(rising, volumes)
        self.assertEqual(obv[0], 0.0)
        self.assertGreater(obv[-1], 0.0)

    def test_pad_left(self):
        self.assertEqual(ind.pad_left([1, 2], 5), [None, None, None, 1, 2])
        self.assertEqual(ind.pad_left([1, 2, 3], 2), [1, 2, 3])

    def test_macd_bullish_in_uptrend(self):
        rising = [100.0 * (1.005 ** i) for i in range(150)]
        macd = ind.calculate_macd_full(rising, 12, 26)
        signal = ind.calculate_signal_line_full(macd, 9)
        self.assertGreater(macd[-1], signal[-1])

    def test_standalone_macd_matches_full_series(self):
        rising = [100.0 + i for i in range(150)]
        standalone = ind.get_macd_line(rising)
        aligned = [value for value in ind.calculate_macd_full(rising, 12, 26)
                   if value is not None]
        self.assertAlmostEqual(standalone[-1], aligned[-1])
        self.assertGreater(standalone[-1], 0.0)


if __name__ == "__main__":
    unittest.main()