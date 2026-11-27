"""Tests for notifier.py - Telegram alert integration."""

import unittest
from unittest import mock

import requests

import config
import market_watch
from notifier import TelegramNotifier
from signal_engine import Signal


def _response(status_code, payload=None):
    response = mock.Mock()
    response.status_code = status_code
    response.ok = 200 <= status_code < 300
    if payload is None:
        payload = {"ok": 200 <= status_code < 300}
    response.json.return_value = payload
    response.text = str(payload)
    return response


class TestTelegramNotifier(unittest.TestCase):
    def test_disabled_when_missing_credentials(self):
        notifier = TelegramNotifier(token="", chat_id="")
        self.assertFalse(notifier.enabled)
        self.assertFalse(notifier.send("test"))

    def test_disabled_when_partial_credentials(self):
        notifier = TelegramNotifier(token="token", chat_id="")
        self.assertFalse(notifier.enabled)

    @mock.patch("requests.post")
    def test_send_posts_to_bot_api(self, mock_post):
        mock_post.return_value.raise_for_status.return_value = None
        notifier = TelegramNotifier(token="abc123", chat_id="12345")
        self.assertTrue(notifier.send("hello"))

        mock_post.assert_called_once()
        args, kwargs = mock_post.call_args
        self.assertEqual(args[0], "https://api.telegram.org/botabc123/sendMessage")
        self.assertEqual(kwargs["json"]["chat_id"], "12345")
        self.assertEqual(kwargs["json"]["text"], "hello")

    @mock.patch("requests.post")
    def test_send_never_raises_on_failure(self, mock_post):
        mock_post.side_effect = Exception("network down")
        notifier = TelegramNotifier(token="abc123", chat_id="12345")
        self.assertFalse(notifier.send("hello"))

    @mock.patch("requests.post")
    @mock.patch("notifier.time.sleep")
    def test_send_redacts_token_in_error_log(self, mock_sleep, mock_post):
        error = requests.ConnectionError(
            "HTTPSConnectionPool: https://api.telegram.org/botabc123/sendMessage"
        )
        mock_post.side_effect = [error, error, error]
        with mock.patch.object(config, "TELEGRAM_BOT_TOKEN", "abc123"):
            notifier = TelegramNotifier(token="abc123", chat_id="12345")
            with self.assertLogs("notifier", level="ERROR") as captured:
                self.assertFalse(notifier.send("hello"))
        self.assertNotIn("abc123", " ".join(captured.output))
        self.assertIn("***", " ".join(captured.output))

    @mock.patch("requests.post")
    def test_send_logs_api_error_description(self, mock_post):
        mock_post.return_value = _response(
            400, {"ok": False, "description": "Bad Request: chat not found"}
        )
        notifier = TelegramNotifier(token="abc123", chat_id="12345")
        with self.assertLogs("notifier", level="ERROR") as captured:
            self.assertFalse(notifier.send("hello"))
        self.assertIn("chat not found", " ".join(captured.output))
        mock_post.assert_called_once()

    @mock.patch("requests.post")
    @mock.patch("notifier.time.sleep")
    def test_send_retries_on_5xx_then_succeeds(self, mock_sleep, mock_post):
        mock_post.side_effect = [
            _response(500, {"ok": False, "description": "Internal Server Error"}),
            _response(200),
        ]
        notifier = TelegramNotifier(token="abc123", chat_id="12345")
        self.assertTrue(notifier.send("hello"))
        self.assertEqual(mock_post.call_count, 2)

    @mock.patch("requests.post")
    @mock.patch("notifier.time.sleep")
    def test_send_retries_on_timeout_then_succeeds(self, mock_sleep, mock_post):
        mock_post.side_effect = [
            requests.Timeout("connection timed out"),
            _response(200),
        ]
        notifier = TelegramNotifier(token="abc123", chat_id="12345")
        self.assertTrue(notifier.send("hello"))
        self.assertEqual(mock_post.call_count, 2)

    @mock.patch("requests.post")
    def test_send_no_retry_on_4xx(self, mock_post):
        mock_post.return_value = _response(403, {"ok": False, "description": "Forbidden"})
        notifier = TelegramNotifier(token="abc123", chat_id="12345")
        self.assertFalse(notifier.send("hello"))
        mock_post.assert_called_once()

    @mock.patch("requests.post")
    @mock.patch("notifier.time.sleep")
    def test_send_honors_429_retry_after(self, mock_sleep, mock_post):
        mock_post.side_effect = [
            _response(
                429,
                {
                    "ok": False,
                    "description": "Too Many Requests",
                    "parameters": {"retry_after": 2},
                },
            ),
            _response(200),
        ]
        notifier = TelegramNotifier(token="abc123", chat_id="12345")
        self.assertTrue(notifier.send("hello"))
        mock_sleep.assert_called_once_with(2)

    def test_format_signal_message(self):
        signal = Signal(
            action="BUY",
            confidence=72.5,
            price=64250.0,
            stop=62800.0,
            target=66400.0,
            regime="trend",
            reason="Bullish track (regime=trend, ADX=27.5)",
            pair="XXBTZUSD",
        )
        message = market_watch.format_signal_message(signal)
        self.assertIn("XXBTZUSD BUY", message)
        self.assertIn("Price: 64250.00", message)
        self.assertIn("Conf: 72.5", message)
        self.assertIn("Regime: trend", message)
        self.assertIn("Bullish track", message)


if __name__ == "__main__":
    unittest.main()