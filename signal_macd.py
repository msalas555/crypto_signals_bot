"""MACD sub-signal strategy (kept as a standalone entry point).

The production signal path is signal_engine.SignalEngine; this module exists
for backward compatibility and per-strategy diagnostics.
"""

import config
from data import get_ohlc
from indicators import get_macd_line, get_signal_line


def get_trading_signal(pair=config.DEFAULT_PAIR, interval=config.BASE_INTERVAL):
    """Return (action, reason) from MACD crossover logic with warmup."""
    try:
        ohlc = get_ohlc(pair, interval, limit=config.FETCH_LIMIT)
        closes = ohlc.closes

        if len(closes) < config.MACD_WARMUP_BARS:
            return "HOLD", "Insufficient data"

        macd_line = get_macd_line(closes)
        signal_line = get_signal_line(macd_line, config.MACD_SIGNAL)

        if len(signal_line) < 2:
            return "HOLD", "Calculating indicators"

        prev_macd = macd_line[-2]
        curr_macd = macd_line[-1]
        prev_signal = signal_line[-2]
        curr_signal = signal_line[-1]

        if curr_macd > curr_signal and prev_macd <= prev_signal:
            return "BUY", "Bullish crossover detected"
        elif curr_macd < curr_signal and prev_macd >= prev_signal:
            return "SELL", "Bearish crossover detected"

        return "HOLD", "No clear signal"

    except Exception as e:
        return "HOLD", f"Error: {str(e)}"


if __name__ == "__main__":
    signal, reason = get_trading_signal()
    print(f"Signal: {signal}, Reason: {reason}")