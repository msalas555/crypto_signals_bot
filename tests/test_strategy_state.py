"""Tests for strategy runtime, paper positions and notification persistence."""

import os
import tempfile
import unittest

from execution import PaperLedger
from strategy import StrategyState


class TestStrategyState(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tempdir.name, "state.db")
        self.state = StrategyState(self.db_path)
        self.key = "XXBTZUSD:60m:240m:v2"

    def tearDown(self):
        self.tempdir.cleanup()

    def test_runtime_is_scoped_by_strategy(self):
        first = self.state.get_runtime(self.key)
        self.assertEqual(first["last_processed_candle"], None)
        self.assertTrue(first["armed"])

        self.state.save_runtime(self.key, 12345, "BUY", False)
        other = self.state.get_runtime("XETHZUSD:60m:240m:v2")
        self.assertEqual(other["last_processed_candle"], None)
        saved = self.state.get_runtime(self.key)
        self.assertEqual(saved["last_processed_candle"], 12345)
        self.assertFalse(saved["armed"])

    def test_position_and_execution_event_are_auditable(self):
        self.state.ensure_account(self.key, 10000.0)
        ledger = PaperLedger(cash=10000.0)
        position = ledger.open_long(
            100.0, 5.0, 10.0, 3600, 3600, self.key, "XXBTZUSD", 100.0,
        )
        position_id = self.state.open_position(position)
        event_id = self.state.record_execution_event(
            self.key, position_id, "entry", 3600, 3600,
            position.entry_price, position.quantity, position.entry_fee,
            -position.entry_cash_out,
        )
        self.state.queue_notification(event_id, "filled")
        self.state.set_account_cash(self.key, ledger.cash)

        open_position = self.state.get_open_position(self.key)
        self.assertEqual(open_position["id"], position_id)
        self.assertEqual(self.state.ensure_account(self.key, 10000)["cash"],
                         ledger.cash)
        pending = self.state.get_pending_notifications()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["message"], "filled")

        trade = ledger.close_position(110.0, 7200, 7200, "target")
        self.state.close_position(position_id, trade)
        self.assertIsNone(self.state.get_open_position(self.key))

        self.state.mark_notification_sent(pending[0]["id"])
        self.assertEqual(self.state.get_pending_notifications(), [])

    def test_failed_notification_is_retained_with_attempt_count(self):
        event_id = self.state.record_execution_event(
            self.key, None, "exit", 3600, 3600, 100.0, 1.0, 0.1, 99.9,
        )
        self.state.queue_notification(event_id, "message")
        item = self.state.get_pending_notifications()[0]
        self.state.mark_notification_failed(item["id"], "network down")
        pending = self.state.get_pending_notifications()
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending[0]["attempts"], 1)
        self.assertIn("network", pending[0]["last_error"])

    def test_pending_order_replaces_old_order(self):
        self.state.save_pending_order(self.key, "BUY", 3600, 100.0,
                                      stop_distance=2.0, target_distance=3.0)
        self.state.save_pending_order(self.key, "BUY", 7200, 101.0,
                                      stop_distance=2.0, target_distance=3.0)
        order = self.state.get_pending_order(self.key)
        self.assertEqual(order["execute_at"], 7200)
        self.state.clear_pending_order(self.key)
        self.assertIsNone(self.state.get_pending_order(self.key))


if __name__ == "__main__":
    unittest.main()
