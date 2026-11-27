"""Unified, regime-aware signal engine.

Combines mean reversion, MACD, volume and multi-timeframe sub-signals into a
single confidence score. Market regime (ADX) modulates how much each
sub-signal is trusted instead of requiring blanket agreement.

The engine is built around precomputed, price-aligned indicator series so the
same logic runs live (evaluate on the last bar) and offline in the backtest
(evaluate on every historical bar) with identical results.
"""

from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Optional

import config
import indicators as ind
from data import get_ohlc
from risk import compute_stop_target


WARMUP_BARS = config.MR_SMA_PERIOD + config.MR_RSI_PERIOD + config.MACD_WARMUP_BARS


@dataclass
class Signal:
    action: str              # BUY, SELL, HOLD
    confidence: float        # 0-100 magnitude of the composite score
    price: float = 0.0
    stop: Optional[float] = None
    target: Optional[float] = None
    reason: str = "No signal"
    regime: str = "unknown"
    pair: str = config.DEFAULT_PAIR
    components: dict = field(default_factory=dict)
    candle_timestamp: Optional[int] = None
    entry_ok: bool = False
    exit_ok: bool = False

    def is_actionable(self):
        return self.action in ("BUY", "SELL")


@dataclass
class Params:
    """Overridable thresholds (used for walk-forward optimization)."""
    buy_threshold: float = config.BUY_TRACK_THRESHOLD
    sell_threshold: float = config.SELL_TRACK_THRESHOLD
    mr_rsi_buy_below: int = config.MR_RSI_BUY_BELOW
    mr_rsi_exit_above: int = config.MR_RSI_EXIT_ABOVE
    atr_stop_multiplier: float = config.ATR_STOP_MULTIPLIER
    atr_target_multiplier: float = config.ATR_TARGET_MULTIPLIER

    @classmethod
    def default(cls):
        return cls()


class IndicatorSeries:
    """Precomputed, price-aligned indicator series for a pair's data window."""

    def __init__(self, base, trend):
        self.opens = base.opens
        self.closes = base.closes
        self.highs = base.highs
        self.lows = base.lows
        self.volumes = base.volumes
        self.timestamps = base.timestamps
        self.base_interval = base.interval
        self.trend_closes = trend.closes
        self.trend_timestamps = trend.timestamps
        self.trend_interval = trend.interval
        self.trend_close_timestamps = [
            timestamp + trend.interval * 60 for timestamp in trend.timestamps
        ]

        self.macd = ind.calculate_macd_full(self.closes, config.MACD_FAST, config.MACD_SLOW)
        self.signal_line = ind.calculate_signal_line_full(self.macd, config.MACD_SIGNAL)
        self.rsi = ind.calculate_rsi_series(self.closes, config.MR_RSI_PERIOD)
        self.sma = ind.calculate_sma_series(self.closes, config.MR_SMA_PERIOD)
        self.vol_sma = ind.calculate_sma_series(self.volumes, config.VOLUME_SMA_PERIOD)
        self.obv = ind.calculate_obv(self.closes, self.volumes)
        self.atr = ind.pad_left(
            ind.calculate_atr(self.highs, self.lows, self.closes, config.ATR_PERIOD),
            len(self.closes)
        )
        self.adx = ind.pad_left(
            ind.calculate_adx(self.highs, self.lows, self.closes, config.ADX_PERIOD),
            len(self.closes)
        )
        self.trend_sma = ind.calculate_sma_series(self.trend_closes, config.MTF_SMA_PERIOD)

    def _trend_sma_at(self, i):
        """Most recent fully closed higher-timeframe SMA as of base bar i."""
        base_close_time = self.timestamps[i] + self.base_interval * 60
        j = bisect_right(self.trend_close_timestamps, base_close_time) - 1
        if j < 0:
            return None
        return self.trend_sma[j]


def _clamp(value, low=-1.0, high=1.0):
    return max(low, min(high, value))


def _mean_reversion_score_at(series, i, params):
    """Score in [-1, 1] with a neutral band centered between buy and exit RSI.

    Positive when oversold in an uptrend (RSI below the neutral level with
    price above the SMA) - RSI at or below the buy level scores full +1, so
    classic RSI 25-30 pullback setups count as strong signals.
    Negative when overbought in a downtrend, or when RSI exceeds the
    overbought level in an uptrend (exit warning).
    """
    price = series.closes[i]
    sma = series.sma[i]
    rsi = series.rsi[i]
    if sma is None or rsi is None:
        return 0.0
    buy_below = float(params.mr_rsi_buy_below)
    overbought = float(params.mr_rsi_exit_above)
    neutral = (buy_below + overbought) / 2.0
    if price > sma:
        if rsi < neutral:
            return _clamp((neutral - rsi) / (neutral - buy_below))
        if rsi > overbought:
            return _clamp(-(rsi - overbought) / (100 - overbought))
        return 0.0
    if price < sma:
        if rsi > overbought:
            return _clamp(-(rsi - overbought) / (100 - overbought))
        if rsi < buy_below:
            return _clamp(-(buy_below - rsi) / (buy_below))
        return 0.0
    return 0.0


def _macd_score_at(series, i):
    macd, signal = series.macd[i], series.signal_line[i]
    if macd is None or signal is None:
        return 0.0
    hist = macd - signal
    atr = series.atr[i]
    scale = max(0.5 * atr, 1e-9) if atr else max(0.01 * series.closes[i], 1e-9)
    score = _clamp(hist / scale)

    prev_macd, prev_signal = series.macd[i - 1], series.signal_line[i - 1]
    if i > 0 and prev_macd is not None and prev_signal is not None:
        prev_hist = prev_macd - prev_signal
        if prev_hist <= 0 < hist:
            score += 0.3   # fresh bullish crossover
        elif prev_hist >= 0 > hist:
            score -= 0.3   # fresh bearish crossover
    return _clamp(score)


def _volume_score_at(series, i):
    lookback = 5
    if i < lookback or series.vol_sma[i] is None:
        return 0.0
    obv_slope = series.obv[i] - series.obv[i - lookback]
    vol_boost = 1.0 if series.volumes[i] > series.vol_sma[i] else 0.5
    price_slope = series.closes[i] - series.closes[i - lookback]
    if obv_slope > 0 and price_slope > 0:
        return 0.5 * vol_boost + 0.5
    if obv_slope < 0 and price_slope < 0:
        return -0.5 * vol_boost - 0.5
    return 0.0


def _mtf_score_at(series, i):
    price = series.closes[i]
    sma = series._trend_sma_at(i)
    if sma is None:
        return 0.0
    if price > sma:
        return 1.0
    if price < sma:
        return -1.0
    return 0.0


def _regime(adx_value):
    if adx_value is None:
        return "unknown"
    if adx_value >= config.ADX_TREND_THRESHOLD:
        return "trend"
    if adx_value <= config.ADX_RANGE_THRESHOLD:
        return "range"
    return "transition"


class SignalEngine:
    def __init__(self, pair=config.DEFAULT_PAIR, base_interval=config.BASE_INTERVAL,
                 trend_interval=config.TREND_INTERVAL):
        self.pair = pair
        self.base_interval = base_interval
        self.trend_interval = trend_interval

    def build_series(self):
        base = get_ohlc(self.pair, self.base_interval, limit=config.FETCH_LIMIT)
        trend = get_ohlc(self.pair, self.trend_interval, limit=config.FETCH_LIMIT)
        return IndicatorSeries(base, trend)

    def evaluate_at(self, series, i, params=None, in_position=False):
        """Evaluate one closed base bar, optionally using current long state."""
        params = params or Params.default()
        closes = series.closes
        if i < 0 or i >= len(closes) or i + 1 < WARMUP_BARS:
            return Signal("HOLD", 0.0, pair=self.pair, reason="Insufficient data")

        price = closes[i]
        atr = series.atr[i]
        regime = _regime(series.adx[i])

        mr_score = _mean_reversion_score_at(series, i, params)
        macd_score = _macd_score_at(series, i)
        volume_score = _volume_score_at(series, i)
        mtf_score = _mtf_score_at(series, i)
        mtf_available = series._trend_sma_at(i) is not None

        # Two tracks: mean reversion and momentum. Each starts from its own
        # score and gains confirmation bonuses (no penalties for disagreement -
        # a pullback naturally has negative momentum, and momentum entries
        # naturally happen at high RSI, so penalizing them vetoes everything).
        mr_track = mr_score
        macd_track = macd_score
        if mtf_score > 0:
            mr_track += 0.15
            macd_track += 0.15
        elif mtf_score < 0:
            mr_track -= 0.10
            macd_track -= 0.10
        if volume_score > 0.3:
            mr_track += 0.10
            macd_track += 0.10
        elif volume_score < -0.3:
            mr_track -= 0.10
            macd_track -= 0.10
        if mr_score > 0.3 and macd_score > 0.2:
            mr_track += 0.10   # momentum turning back up during the pullback
            macd_track += 0.10

        # Hard filter: never buy against the higher-timeframe trend (long-only
        # discipline - the old strategy's edge was going flat below its SMA).
        if mtf_score < 0:
            if mr_track > 0:
                mr_track = 0.0
            if macd_track > 0:
                macd_track = 0.0

        # Regime- and track-specific thresholds. The regime's preferred
        # strategy gets a lower bar; the other strategy must be much stronger
        # to fire (e.g. MACD needs a big move to buy in a range market).
        base_buy = params.buy_threshold
        base_sell = params.sell_threshold
        if regime == "trend":
            mr_buy, macd_buy = base_buy + 0.10, base_buy - 0.03
            mr_sell, macd_sell = base_sell + 0.05, base_sell - 0.03
        elif regime == "range":
            mr_buy, macd_buy = base_buy - 0.03, base_buy + 0.15
            mr_sell, macd_sell = base_sell + 0.10, base_sell + 0.05
        else:
            mr_buy = macd_buy = base_buy + 0.05
            mr_sell = macd_sell = base_sell + 0.05

        rsi = series.rsi[i]
        mr_buy_ok = mr_track >= mr_buy
        macd_buy_ok = config.MACD_BUY_ENABLED and (
            macd_track >= macd_buy and (rsi is None or rsi < config.MACD_ENTRY_MAX_RSI)
        )
        mr_sell_ok = mr_track <= -mr_sell
        macd_sell_ok = macd_track <= -macd_sell
        # Trend data fails closed for entries instead of silently bypassing the filter.
        buy_ok = mtf_available and (mr_buy_ok or macd_buy_ok)
        sell_ok = mr_sell_ok or macd_sell_ok
        buy_strengths = (
            ([mr_track] if mr_buy_ok else [])
            + ([macd_track] if macd_buy_ok else [])
        )
        sell_strengths = (
            ([-mr_track] if mr_sell_ok else [])
            + ([-macd_track] if macd_sell_ok else [])
        )

        components = {
            "regime": regime,
            "adx": round(series.adx[i], 2) if series.adx[i] is not None else None,
            "mr_score": round(mr_score, 3),
            "macd_score": round(macd_score, 3),
            "volume_score": round(volume_score, 3),
            "mtf_score": round(mtf_score, 3),
            "mtf_available": mtf_available,
            "atr": round(atr, 2) if atr is not None else None,
            "mr_track": round(mr_track, 3),
            "macd_track": round(macd_track, 3),
        }

        # One coherent decision table. A condition strong enough to exit a
        # position also blocks opening a new one on that same bar; otherwise a
        # flat account would buy and the next poll would immediately sell the
        # very same setup.
        if in_position:
            if sell_ok:
                action = "SELL"
                reason = ("Bearish exit prioritized in position" if buy_ok
                          else "Bearish track")
                confidence = max(sell_strengths)
            else:
                action = "HOLD"
                reason = "Position retained; no exit track above threshold"
                confidence = max(abs(mr_track), abs(macd_track))
        elif buy_ok and sell_ok:
            action = "HOLD"
            reason = "Conflicting entry and exit conditions while flat"
            confidence = max(max(buy_strengths), max(sell_strengths))
        elif buy_ok:
            action = "BUY"
            reason = "Bullish track"
            confidence = max(buy_strengths)
        else:
            action = "HOLD"
            if not mtf_available and (mr_buy_ok or macd_buy_ok):
                reason = "Higher-timeframe trend unavailable"
            else:
                reason = "No entry track above threshold"
            confidence = max(abs(mr_track), abs(macd_track))

        confidence = _clamp(confidence, 0.0, 1.0)
        stop, target = compute_stop_target(
            price, atr, action,
            stop_multiplier=params.atr_stop_multiplier,
            target_multiplier=params.atr_target_multiplier,
        )

        return Signal(
            action=action,
            confidence=round(confidence * 100, 1),
            price=price,
            stop=stop,
            target=target,
            reason=f"{reason} (regime={regime}, ADX={components['adx']})",
            regime=regime,
            pair=self.pair,
            components=components,
            candle_timestamp=series.timestamps[i],
            entry_ok=buy_ok,
            exit_ok=sell_ok,
        )

    def evaluate(self, params=None, in_position=False):
        """Evaluate the latest fully closed bars (live mode)."""
        series = self.build_series()
        return self.evaluate_at(series, len(series.closes) - 1, params, in_position)


def get_trading_signal(pair=config.DEFAULT_PAIR):
    """Convenience wrapper compatible with the legacy entry point."""
    return SignalEngine(pair).evaluate()