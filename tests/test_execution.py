"""Tests for shared spot execution, sizing and accounting."""

import unittest
from types import SimpleNamespace

import config
from execution import PaperLedger
from risk import position_size


class TestPositionSizing(unittest.TestCase):
    def test_cash_cap_is_respected(self):
        quantity = position_size(
            capital=10000.0, price=100.0, stop=1.0,
            risk_per_trade=0.02, fee_rate=0.0026,
        )
        self.assertGreater(quantity, 0.0)
        self.assertLessEqual(quantity * 100.0 * (1 + 0.0026), 10000.0 + 1e-9)

    def test_fees_are_included_in_risk_budget(self):
        no_fee = position_size(10000, 100, 95, 0.02, fee_rate=0.0)
        with_fee = position_size(10000, 100, 95, 0.02, fee_rate=0.01)
        self.assertLess(with_fee, no_fee)

    def test_invalid_stop_returns_zero(self):
        self.assertEqual(position_size(10000, 100, 100), 0.0)
        self.assertEqual(position_size(10000, 100, 101), 0.0)
        self.assertEqual(position_size(0, 100, 95), 0.0)


class TestPaperLedger(unittest.TestCase):
    def _ledger(self):
        return PaperLedger(
            cash=10000.0, fee_rate=config.FEE_RATE,
            slippage_rate=config.SLIPPAGE_RATE, risk_per_trade=0.02,
        )

    def _open(self, ledger, price=100.0):
        return ledger.open_long(
            market_price=price, stop_distance=10.0, target_distance=10.0,
            entry_timestamp=0, entry_candle=0, strategy_key="test",
            pair="XXBTZUSD", signal_price=price,
        )

    def test_flat_round_trip_loses_only_costs(self):
        ledger = self._ledger()
        self._open(ledger)
        trade = ledger.close_position(100.0, 60, 1, "end")

        self.assertIsNotNone(trade)
        self.assertLess(trade.net_pnl, 0.0)
        self.assertAlmostEqual(ledger.cash, ledger.initial_capital + trade.net_pnl)
        self.assertGreater(trade.entry_fee, 0.0)
        self.assertGreater(trade.exit_fee, 0.0)
        self.assertEqual(ledger.position, None)

    def test_cash_never_negative(self):
        ledger = self._ledger()
        self._open(ledger, price=100.0)
        self.assertGreaterEqual(ledger.cash, 0.0)

    def test_gap_through_stop_fills_worse_than_stop(self):
        ledger = self._ledger()
        position = self._open(ledger)
        trade = ledger.manage_bar(
            open_price=position.stop - 5.0, high=position.stop - 4.0,
            low=position.stop - 6.0, close=position.stop - 5.0,
            timestamp=60, candle=1,
        )
        self.assertEqual(trade.exit_reason, "stop_gap")
        self.assertLess(trade.exit_price, position.stop)

    def test_stop_wins_when_both_brackets_touched(self):
        ledger = self._ledger()
        position = self._open(ledger)
        trade = ledger.manage_bar(
            open_price=100.0, high=position.target + 1,
            low=position.stop - 1, close=100.0,
            timestamp=60, candle=1,
        )
        self.assertEqual(trade.exit_reason, "stop")

    def test_target_fills_at_target(self):
        ledger = self._ledger()
        position = self._open(ledger)
        trade = ledger.manage_bar(
            open_price=100.0, high=position.target + 1,
            low=99.0, close=position.target,
            timestamp=60, candle=1,
        )
        self.assertEqual(trade.exit_reason, "target")
        self.assertAlmostEqual(
            trade.exit_price, position.target * (1 - config.SLIPPAGE_RATE)
        )


class TestBacktestExecution(unittest.TestCase):
    def _series(self):
        return SimpleNamespace(
            opens=[100.0, 101.0, 102.0],
            closes=[100.0, 101.0, 102.0],
            highs=[101.0, 102.5, 103.5],
            lows=[99.5, 100.5, 101.5],
            timestamps=[0, 3600, 7200],
        )

    def test_entry_fills_at_next_open_and_exits_at_target(self):
        from signal_engine import Signal
        from backtest import KrakenBacktest
        from unittest import mock

        buy = Signal("BUY", 80.0, price=100.0, stop=99.0, target=102.0,
                     pair="XXBTZUSD", entry_ok=True)
        hold = Signal("HOLD", 0.0, price=101.0, pair="XXBTZUSD")
        bt = KrakenBacktest()
        with mock.patch(
            "backtest.SignalEngine.evaluate_at", side_effect=[buy, hold, hold]
        ):
            result = bt._simulate(self._series(), None, 0, 3, 10000.0)

        self.assertEqual(len(result["trades"]), 1)
        trade = result["trades"][0]
        self.assertAlmostEqual(
            trade.entry_price, 101.0 * (1 + config.SLIPPAGE_RATE)
        )
        self.assertEqual(trade.exit_reason, "target")
        self.assertGreater(trade.net_pnl, 0.0)

    def test_final_bar_signal_does_not_open(self):
        from signal_engine import Signal
        from backtest import KrakenBacktest
        from unittest import mock

        buy = Signal("BUY", 80.0, price=100.0, stop=99.0, target=103.0,
                     pair="XXBTZUSD", entry_ok=True)
        bt = KrakenBacktest()
        with mock.patch("backtest.SignalEngine.evaluate_at", return_value=buy):
            result = bt._simulate(self._series(), None, 0, 1, 10000.0)
        self.assertEqual(result["trades"], [])
        self.assertAlmostEqual(result["final_capital"], 10000.0)


if __name__ == "__main__":
    unittest.main()
