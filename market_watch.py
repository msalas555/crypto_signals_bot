#!/usr/bin/env python3
"""Poll closed candles, queue next-open paper orders, and persist an audit trail.

Signals are evaluated once per closed base candle. A decision places an order
for the next candle open, which is also how the historical simulator fills.
Telegram delivery is decoupled from trade state so a failed alert can be
retried without duplicating or losing a position.
"""

import bisect
import logging
import os
import time

import config
from execution import PaperLedger, Position
from notifier import TelegramNotifier
from signal_engine import SignalEngine, WARMUP_BARS
from strategy import StrategyState

logger = logging.getLogger(__name__)

# Module-level singletons, created lazily so importing this module (e.g. from
# tests) does not touch trading_state.db / trading.log.
strategy_state = None
notifier = None


def _get_state():
    global strategy_state
    if strategy_state is None:
        strategy_state = StrategyState()
    return strategy_state


def _get_notifier():
    global notifier
    if notifier is None:
        notifier = TelegramNotifier()
    return notifier


def strategy_key(pair, base_interval, trend_interval):
    return (f"{pair}:{base_interval}m:{trend_interval}m:"
            f"v{config.STRATEGY_VERSION}")


def format_signal_message(signal) -> str:
    return (
        f"{signal.pair} {signal.action}\n"
        f"Price: {signal.price:.2f} | Conf: {signal.confidence}\n"
        f"Stop: {signal.stop} | Target: {signal.target}\n"
        f"Regime: {signal.regime}\n"
        f"{signal.reason}"
    )


def format_fill_message(position: Position) -> str:
    target = f"{position.target:.2f}" if position.target is not None else "none"
    return (
        f"{position.pair} BUY filled\n"
        f"Price: {position.entry_price:.2f} | Qty: {position.quantity:.8f}\n"
        f"Stop: {position.stop:.2f} | Target: {target}"
    )


def format_exit_message(trade) -> str:
    return (
        f"{trade.pair} SELL filled ({trade.exit_reason})\n"
        f"Price: {trade.exit_price:.2f} | Qty: {trade.quantity:.8f}\n"
        f"Net P&L: {trade.net_pnl:.2f} | R: {trade.r_multiple:.2f}"
    )


def _position_from_row(row) -> Position:
    return Position(
        strategy_key=row["strategy_key"],
        pair=row["pair"],
        entry_candle=row["entry_candle"],
        entry_timestamp=row["entry_timestamp"],
        entry_price=row["entry_price"],
        quantity=row["quantity"],
        stop=row["stop"],
        target=row["target"],
        entry_fee=row["entry_fee"],
        entry_cash_out=row["entry_cash_out"],
        initial_risk=row["initial_risk"],
        entry_equity=row["entry_equity"],
        signal_price=row["signal_price"],
        confidence=row["confidence"] or 0.0,
        reason=row["reason"] or "",
        regime=row["regime"] or "unknown",
    )


def _record_entry(state, key, ledger, position, pair):
    position_id = state.open_position(position)
    event_id = state.record_execution_event(
        key, position_id, "entry", position.entry_candle,
        position.entry_timestamp, position.entry_price, position.quantity,
        position.entry_fee, -position.entry_cash_out,
        reason=position.reason, message=format_fill_message(position),
    )
    state.record_history(
        "BUY", position.entry_price, pair=pair,
        confidence=position.confidence, stop=position.stop,
        target=position.target, reason=position.reason,
    )
    state.set_account_cash(key, ledger.cash)
    return position_id


def _record_exit(state, key, ledger, position_id, trade, pair):
    state.close_position(position_id, trade)
    event_id = state.record_execution_event(
        key, position_id, "exit", trade.exit_candle, trade.exit_timestamp,
        trade.exit_price, trade.quantity, trade.exit_fee,
        trade.quantity * trade.exit_price - trade.exit_fee,
        realized_pnl=trade.net_pnl, reason=trade.exit_reason,
        message=format_exit_message(trade),
    )
    state.record_history(
        "SELL", trade.exit_price, pair=pair,
        confidence=0.0, stop=None, target=None,
        reason=f"{trade.exit_reason}; net_pnl={trade.net_pnl:.2f} "
               f"r={trade.r_multiple:.2f}",
    )
    state.set_account_cash(key, ledger.cash)


def _deliver_pending(state, notifier):
    if not notifier.enabled:
        return
    for item in state.get_pending_notifications():
        if notifier.send(item["message"]):
            state.mark_notification_sent(item["id"])
        else:
            state.mark_notification_failed(item["id"], "send returned false")
            # Preserve chronological delivery; retry the rest next poll.
            break


def evaluate_and_record(pair=None, engine=None, state=None,
                        notifier=None, initial_capital=None):
    """Process all newly closed candles for one strategy and pair.

    Returns the list of signals evaluated during this call. Existing paper
    positions may exit during the call even when no new signal is emitted.
    """
    pair = pair or config.DEFAULT_PAIR
    engine = engine or SignalEngine(pair, config.BASE_INTERVAL, config.TREND_INTERVAL)
    state = state or _get_state()
    notifier = notifier or _get_notifier()
    capital = initial_capital or config.INITIAL_CAPITAL

    series = engine.build_series()
    n = len(series.closes)
    if n < WARMUP_BARS:
        logger.warning(f"Insufficient data for {pair}: {n} bars")
        _deliver_pending(state, notifier)
        return []

    key = strategy_key(pair, engine.base_interval, engine.trend_interval)
    runtime = state.get_runtime(key)
    account = state.ensure_account(key, capital)
    ledger = PaperLedger(cash=account["cash"])

    open_row = state.get_open_position(key)
    position_id = open_row["id"] if open_row else None
    if open_row:
        ledger.restore_position(_position_from_row(open_row), account["cash"])

    pending = state.get_pending_order(key)
    last_candle = runtime["last_processed_candle"]
    if last_candle is None:
        # First observation: do not emit years of historical alerts.
        start = n - 1
    else:
        start = bisect.bisect_right(series.timestamps, last_candle)
    start = max(start, WARMUP_BARS - 1)

    armed = runtime["armed"]
    last_action = runtime["last_action"]
    signals = []

    for i in range(start, n):
        candle = series.timestamps[i]
        candle_close = candle + engine.base_interval * 60

        # 1. Execute an order queued at a prior candle close.
        if pending is not None and candle >= pending["execute_at"]:
            if pending["action"] == "BUY" and not ledger.in_position:
                position = ledger.open_long(
                    market_price=series.opens[i],
                    stop_distance=pending["stop_distance"],
                    target_distance=pending["target_distance"],
                    entry_timestamp=candle,
                    entry_candle=candle,
                    strategy_key=key,
                    pair=pair,
                    signal_price=pending["signal_price"],
                    confidence=pending["confidence"],
                    reason=pending["reason"],
                    regime=pending["regime"],
                )
                if position is not None:
                    position_id = _record_entry(
                        state, key, ledger, position, pair,
                    )
                    armed = False
            elif pending["action"] == "SELL" and ledger.in_position:
                trade = ledger.close_position(
                    market_price=series.opens[i],
                    exit_timestamp=candle,
                    exit_candle=candle,
                    reason="signal",
                )
                if trade is not None:
                    _record_exit(state, key, ledger, position_id, trade, pair)
                    position_id = None
                    armed = False
            state.clear_pending_order(key)
            state.set_account_cash(key, ledger.cash)
            pending = None

        # 2. Apply stop/target rules on the completed bar after any fill.
        trade = ledger.manage_bar(
            series.opens[i], series.highs[i], series.lows[i],
            series.closes[i], candle, candle,
        )
        if trade is not None:
            _record_exit(state, key, ledger, position_id, trade, pair)
            position_id = None
            armed = False
            if pending is not None:
                state.clear_pending_order(key)
                pending = None

        # 3. Evaluate the completed candle and queue for the next open.
        signal = engine.evaluate_at(series, i, in_position=ledger.in_position)
        signals.append(signal)
        last_action = signal.action

        if not ledger.in_position:
            # A setup must reset after an exit before re-entry is allowed.
            if not signal.entry_ok:
                armed = True
            if signal.action == "BUY" and pending is None:
                if armed:
                    state.save_pending_order(
                        key, "BUY", candle_close, signal.price,
                        stop_distance=(signal.price - signal.stop
                                       if signal.stop is not None else None),
                        target_distance=(signal.target - signal.price
                                         if signal.target is not None else None),
                        confidence=signal.confidence, reason=signal.reason,
                        regime=signal.regime, decision_candle=candle,
                    )
                    pending = state.get_pending_order(key)
                    logger.info(
                        f"Queued BUY for next open after {signal.reason}"
                    )
                else:
                    logger.info("Entry setup ignored: awaiting a fresh setup "
                                "after the last exit")
        elif signal.action == "SELL" and pending is None:
            state.save_pending_order(
                key, "SELL", candle_close, signal.price,
                confidence=signal.confidence, reason=signal.reason,
                regime=signal.regime, decision_candle=candle,
            )
            pending = state.get_pending_order(key)
            logger.info(f"Queued SELL for next open after {signal.reason}")

    state.save_runtime(
        key,
        last_processed_candle=series.timestamps[n - 1],
        last_action=last_action,
        armed=armed,
    )
    _deliver_pending(state, notifier)
    return signals


def main():
    pair = os.environ.get("SIGNAL_PAIR", config.DEFAULT_PAIR)
    engine = SignalEngine(pair, config.BASE_INTERVAL, config.TREND_INTERVAL)
    try:
        signals = evaluate_and_record(pair, engine, _get_state(), _get_notifier())
    except Exception as e:
        logger.error(f"Error evaluating signals: {e}", exc_info=True)
        return

    if not signals:
        logger.info("No new closed candle to evaluate")
        return
    signal = signals[-1]
    logger.info(
        f"Engine signal: {signal.action} ({signal.confidence}/100) - "
        f"{signal.reason} | price={signal.price:.2f} stop={signal.stop} "
        f"target={signal.target} | regime={signal.regime}"
    )


def run_market_watch(interval_minutes: int = 10):
    """Run market watch loop with configurable interval."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s - %(levelname)s - %(message)s",
        handlers=[
            logging.FileHandler("trading.log"),
            logging.StreamHandler(),
        ],
    )
    # Warm up singletons here so the DB and notifier exist before the loop.
    _get_state()
    _get_notifier()
    interval_seconds = interval_minutes * 60
    logger.info(f"Starting market watch with {interval_minutes} minute interval")

    while True:
        start_time = time.time()
        main()
        elapsed = time.time() - start_time
        sleep_time = max(0, interval_seconds - elapsed)
        logger.info(f"Sleeping for {sleep_time:.1f} seconds until next check")
        time.sleep(sleep_time)


if __name__ == "__main__":
    interval = int(os.environ.get("MARKET_WATCH_INTERVAL_MINUTES", 10))
    run_market_watch(interval)
