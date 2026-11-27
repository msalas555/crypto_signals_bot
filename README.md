# Kraken Trading System

A cryptocurrency trading system that generates combined, regime-aware technical signals for BTC/USD on the Kraken exchange, with next-open paper tracking and walk-forward backtesting.

## To-Do

- [x] Implement signals to external alerts (email or text,etc.)
- [ ] Add more trading strategies 
- [ ] Add options for live trading

## Overview

This system analyzes market data, generates trading signals, and evaluates them with a realistic walk-forward backtest. Instead of requiring two strategies to blindly agree, the engine classifies the market regime with ADX and adapts its behavior:

- **Trend regime** (ADX high): higher buy bar for mean reversion (pullbacks are less reliable), lower sell bar.
- **Range regime** (ADX low): mean reversion favored, exits need stronger bearish evidence.
- **Transition**: balanced thresholds.

Initial experiments motivated mean-reversion entries (RSI pullbacks in uptrends) and suggested avoiding raw MACD momentum entries, so MACD is used for exits only (see `MACD_BUY_ENABLED`). After correcting candle alignment and look-ahead, the current parameters do not yet have a validated out-of-sample edge; use the backtest to reassess them rather than relying on earlier results.

Signals now follow one coherent decision table. A qualifying exit blocks a flat account from opening that same setup, so repeated polling of one candle cannot alternate BUY/SELL. An open paper position must close before a fresh setup can re-enter.

## Components

### config.py

Central configuration: pairs, timeframes, indicator parameters, risk settings, fees/slippage, confidence thresholds.

### data.py

OHLC fetching with an SQLite cache (60s TTL) and a rate-limit guard, so the loop never hammers the Kraken API. Validates Kraken intervals and pair names. Excludes Kraken's current, not-yet-committed candle; cached candles are filtered as of fetch time so a partial candle cannot later become a stale "closed" close.

### history.py

Accumulating research history, separate from the 60-second live cache. Kraken returns at most 720 OHLC candles per request, so this module pages forward with `since` and stores every candle in `ohlc_history.db`.

```bash
# pair, interval, start, end (UTC; end is exclusive)
python history.py XXBTZUSD 60 2022-01-01 2026-11-01
python history.py XXBTZUSD 240 2022-01-01 2026-11-01  # trend timeframe

# Use the archive for a walk-forward or rolling run
BACKTEST_HISTORY_DB=ohlc_history.db python backtest.py XXBTZUSD 240 1440 10000
BACKTEST_HISTORY_DB=ohlc_history.db BACKTEST_ROLLING=1 python backtest.py XXBTZUSD 240 1440 10000
```

### indicators.py

Technical indicator library:

- Wilder RSI, SMA, EMA, MACD
- ATR (volatility and stop/target placement)
- ADX (market regime classification)
- Bollinger Bands
- OBV + volume SMA (volume confirmation)
- Full-series variants (price-aligned, `None`-padded) so the live engine and the backtest use identical math

### signal_engine.py

The unified signal generator. Precomputes price-aligned indicator series and builds two tracks:

| Track | Score | Role |
|-------|-------|------|
| Mean reversion (RSI vs SMA) | RSI neutral-zone score (full +1 at RSI<=30 pullbacks in uptrends) | Primary BUY source |
| MACD momentum | ATR-normalized histogram + crossover bonus | Exits/SELL only by default |

Both tracks gain confirmation bonuses (higher-timeframe trend, volume) and lose a hard filter: **never buy without higher-timeframe data or against the higher-timeframe trend**. Higher-timeframe values are aligned by candle close time to prevent look-ahead. Regime adjusts each track's threshold.

When entry and exit conditions conflict, a flat account stays in HOLD and an existing long exits. Output is a `Signal` with action (BUY/SELL/HOLD), signal strength capped to 0-100, ATR-based entry stop/target, the source candle timestamp, and separate `entry_ok`/`exit_ok` flags. SELL exits do not create short-position stops or targets.

```python
from signal_engine import SignalEngine
signal = SignalEngine().evaluate()
print(signal.action, signal.confidence, signal.stop, signal.target, signal.reason)
```

### strategy.py

Legacy `KrakenMeanReversion` strategy (kept for reference and standalone use) and `StrategyState`, which persists the alert journal plus per-strategy candle cursors, paper accounts, positions, execution events, pending next-open orders, and retryable notifications in SQLite.

### execution.py

Shared long-only spot execution rules used by both the live paper tracker and the backtest:

- cash-constrained sizing that includes entry/exit fees
- next-open fills
- stop-first handling when both brackets are touched
- gap fills through stops/targets
- net trade P&L and R-multiples
- terminal liquidation

`risk.py` now includes fees in the risk budget and caps quantity to affordable cash.

### signal.py / signal_macd.py

Standalone entry points for the individual sub-strategies (diagnostics only; the live path is `signal_engine`).

### market_watch.py

Runs continuously, checking for newly closed candles every N minutes (default 10). Each closed base candle is processed once. A BUY or SELL decision queues a paper order for the next candle open, matching the backtest.

The watcher:

- keeps state per pair/timeframe/strategy version
- fills queued orders at the next available open
- applies gap-aware stops and targets
- blocks immediate re-entry until the entry setup resets
- records entries, exits, fees, realized P&L and R-multiples
- stores undelivered Telegram alerts for retry

```python
python market_watch.py          # interval via MARKET_WATCH_INTERVAL_MINUTES
```

The paper tracker is not connected to exchange order execution.

### notifier.py

Sends Telegram alerts when market watch records a new actionable signal (BUY/SELL state change). Uses plain-text messages via the Bot API; disabled automatically when credentials are missing.

Setup:

1. Create a bot with @BotFather and copy its token.
2. Message @userinfobot to get your chat id.
3. Copy the template and fill it in:

```bash
cp .env.example .env
# edit .env: TELEGRAM_BOT_TOKEN=... and TELEGRAM_CHAT_ID=...
```

The bot alerts only on state changes (e.g. HOLD -> BUY), not on every evaluation. Without a `.env` file the notifier logs a warning once and is otherwise a no-op.

### backtest.py

Walk-forward backtest of the exact engine logic used live:

- Replays the same `SignalEngine` over every historical bar (no simplified proxy)
- Evaluates at candle close and fills at the next candle open
- In-sample parameter search over a small grid (track threshold, RSI exit level, ATR stop/target multipliers)
- Rejects parameter searches with fewer than `MIN_TRAIN_TRADES`; insufficient evidence falls back to defaults
- Out-of-sample evaluation with an explicit evidence verdict
- Taker fees (0.26%) + slippage (0.05%) on every fill
- Cash-constrained sizing with fees included in the risk budget
- Gap-aware ATR stop-loss and take-profit exits, 2% equity risk per trade
- Terminal liquidation with costs
- Metrics: total return, max drawdown, Sharpe, Sortino, win rate, profit factor, net P&L, expectancy, exposure, fees paid and a buy-and-hold benchmark

```python
python backtest.py XXBTZUSD 1440 1440 10000

# Rolling chronological folds (parameters selected only on each train window)
BACKTEST_ROLLING=1 python backtest.py XXBTZUSD 240 1440 10000
```

Earlier performance examples were removed after fixing higher-timeframe look-ahead and unfinished-candle handling; run the backtest locally for current results. The available cached history produces too few trades to validate an edge, and the traded samples remain negative. Treat the current parameters as unvalidated.

The Kraken public OHLC endpoint returns at most 720 candles, which leaves only about 90 usable training bars after warm-up on hourly or 4-hour data. Multi-year data is required before the walk-forward results become statistically meaningful.

Note: Kraken's public API returns at most 720 OHLC candles per request, so choose intervals to cover meaningful history (e.g., 1440m daily bars cover ~2 years). Valid Kraken intervals: 1, 5, 15, 30, 60, 240, 1440, 10080, 21600 minutes.

## Requirements

- Python 3.10+ (see `.python-version`)
- Required packages:
  - `requests`
  - `python-dotenv`

Install with pip (`pip install -r requirements.txt`) or uv (`uv sync`).

## Tests

```python
python -m unittest discover tests
```

## Disclaimer

This trading system is for educational purposes only. Always perform your own research before trading cryptocurrencies, as they are highly volatile assets.