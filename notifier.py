"""Telegram notification for trading signals.

Optional: if TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID are not configured, the
notifier silently disables itself so the trading loop is unaffected.
"""

import logging
import time

import requests

import config

logger = logging.getLogger(__name__)

MAX_ATTEMPTS = 3
BACKOFF_BASE = 1.0
MAX_RETRY_AFTER = 10


class TelegramNotifier:
    def __init__(self, token: str = None, chat_id: str = None):
        self.token = token if token is not None else config.TELEGRAM_BOT_TOKEN
        self.chat_id = chat_id if chat_id is not None else config.TELEGRAM_CHAT_ID
        self.enabled = bool(self.token and self.chat_id)
        if not self.enabled:
            logger.warning(
                "Telegram notifier disabled - set TELEGRAM_BOT_TOKEN and "
                "TELEGRAM_CHAT_ID in .env to enable"
            )

    def _redact(self, text: str) -> str:
        """Strip this notifier's bot token from text before it ends up in logs."""
        return text.replace(self.token, "***") if self.token else text

    def send(self, message: str) -> bool:
        """Send a text message to the configured chat. Never raises."""
        if not self.enabled:
            return False
        url = f"{config.TELEGRAM_API_URL}/bot{self.token}/sendMessage"
        payload = {"chat_id": self.chat_id, "text": message}
        for attempt in range(1, MAX_ATTEMPTS + 1):
            try:
                response = requests.post(
                    url,
                    json=payload,
                    timeout=config.REQUEST_TIMEOUT,
                )
                if response.ok:
                    logger.info("Telegram alert sent")
                    return True
                description = self._error_description(response)
                if response.status_code == 429:
                    retry_after = self._retry_after(response)
                    if attempt < MAX_ATTEMPTS:
                        logger.warning(
                            f"Telegram rate limited: {description} - retrying in {retry_after}s"
                        )
                        time.sleep(retry_after)
                        continue
                if 500 <= response.status_code < 600 and attempt < MAX_ATTEMPTS:
                    backoff = BACKOFF_BASE * (2 ** (attempt - 1))
                    logger.warning(
                        f"Telegram API error {response.status_code}: {description} "
                        f"- retrying in {backoff}s"
                    )
                    time.sleep(backoff)
                    continue
                logger.error(
                    f"Telegram API error {response.status_code}: {description}"
                )
                return False
            except (requests.Timeout, requests.ConnectionError) as e:
                if attempt < MAX_ATTEMPTS:
                    backoff = BACKOFF_BASE * (2 ** (attempt - 1))
                    logger.warning(
                        f"Telegram network error: {self._redact(str(e))} - retrying in {backoff}s"
                    )
                    time.sleep(backoff)
                    continue
                logger.error(f"Telegram network error: {self._redact(str(e))}")
                return False
            except Exception as e:
                logger.error(f"Telegram alert failed: {self._redact(str(e))}")
                return False
        return False

    @staticmethod
    def _error_description(response) -> str:
        try:
            data = response.json()
            return str(data.get("description", response.text))
        except ValueError:
            return response.text

    @staticmethod
    def _retry_after(response) -> int:
        try:
            retry_after = response.json().get("parameters", {}).get("retry_after", 0)
        except ValueError:
            retry_after = 0
        if not isinstance(retry_after, (int, float)) or retry_after <= 0:
            return BACKOFF_BASE
        return min(int(retry_after), MAX_RETRY_AFTER)