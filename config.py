"""Central configuration for the trading system."""

import os

from dotenv import load_dotenv

load_dotenv()

# API
KRAKEN_API_URL = "https://api.kraken.com/0/public"
REQUEST_TIMEOUT = 30

# Market
DEFAULT_PAIR = "XXBTZUSD"
SUPPORTED_PAIRS = ["XXBTZUSD", "XETHZUSD", "XXRPZUSD", "XLTCZUSD"]

# Timeframes
BASE_INTERVAL = 60          # minutes - signals computed on this timeframe
TREND_INTERVAL = 240        # minutes - higher timeframe trend filter
FETCH_LIMIT = 720           # Kraken returns up to 720 OHLC candles per request

# Mean reversion
MR_RSI_PERIOD = 10
MR_SMA_PERIOD = 200
MR_RSI_BUY_BELOW = 30
MR_RSI_EXIT_ABOVE = 70        # overbought RSI level that warns of an exit
MR_CONFIDENCE_WEIGHT = 25.0

# MACD
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
MACD_WARMUP_BARS = 200
MACD_CONFIDENCE_WEIGHT = 25.0
MACD_ENTRY_MAX_RSI = 70.0    # momentum entries only when not overbought
# Walk-forward testing showed MACD momentum entries lose money on BTC daily
# (they chase strength and get stopped); the MACD track remains active for
# exits. Enable if you want momentum entries on other pairs/timeframes.
MACD_BUY_ENABLED = False

# Regime (ADX)
ADX_PERIOD = 14
ADX_TREND_THRESHOLD = 25.0
ADX_RANGE_THRESHOLD = 20.0
TREND_CONFIDENCE_WEIGHT = 30.0

# Volume
VOLUME_SMA_PERIOD = 20
VOLUME_CONFIDENCE_WEIGHT = 10.0

# Multi-timeframe
MTF_CONFIDENCE_WEIGHT = 10.0
MTF_SMA_PERIOD = 100       # SMA period on the higher timeframe for trend alignment

# Risk
RISK_PER_TRADE = 0.02        # 2% of equity risked per trade
ATR_PERIOD = 14
ATR_STOP_MULTIPLIER = 2.0
ATR_TARGET_MULTIPLIER = 3.0
MAX_POSITIONS = 1
VOLATILITY_TARGET = 0.02     # 2% portfolio volatility target (unused, reserved)

# Backtest
INITIAL_CAPITAL = 10000.0
FEE_RATE = 0.0026            # Kraken taker fee (0.26%)
SLIPPAGE_RATE = 0.0005       # 0.05% per fill
WALK_FORWARD_SPLIT = 0.7     # fraction of data used for in-sample params
MIN_TRAIN_TRADES = 10        # reject an optimization run with too few trades
MIN_EVIDENCE_TRADES = 5      # minimum closed test trades for a verdict

# Strategy / journal versioning
STRATEGY_VERSION = "2"       # bump when signal semantics or thresholds change

# Engine (track scores in [-1, 1]; regime adjusts these per regime)
BUY_TRACK_THRESHOLD = 0.35
SELL_TRACK_THRESHOLD = 0.35

# Telegram alerts (optional - disabled unless both token and chat id are set)
TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
TELEGRAM_API_URL = "https://api.telegram.org"
TELEGRAM_ENABLED = bool(TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID)