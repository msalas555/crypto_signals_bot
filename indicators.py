def calculate_rsi(prices: list, period: int = 14) -> float:
    """Calculate Relative Strength Index for a list of prices."""
    if len(prices) < period + 1:
        return 0.0
    
    deltas = [prices[i] - prices[i-1] for i in range(1, len(prices))]
    gains = [x if x > 0 else 0 for x in deltas]
    losses = [-x if x < 0 else 0 for x in deltas]
    
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    
    for i in range(period, len(gains)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    
    if avg_loss == 0:
        return 100.0
    
    rs = avg_gain / avg_loss
    return 100 - (100 / (1 + rs))


def calculate_sma(prices: list, period: int = 200) -> float:
    """Calculate Simple Moving Average for a list of prices."""
    if len(prices) < period:
        return 0.0
    return sum(prices[-period:]) / period


def calculate_ema(prices: list, period: int) -> list:
    """Calculate Exponential Moving Average for a list of prices."""
    if len(prices) < period:
        return []
    
    ema = [sum(prices[:period]) / period]
    multiplier = 2 / (period + 1)
    
    for price in prices[period:]:
        ema_value = (price - ema[-1]) * multiplier + ema[-1]
        ema.append(ema_value)
    
    return ema


def get_macd_line(closes: list) -> list:
    """Calculate a price-aligned MACD series (EMA12 - EMA26).

    The fast and slow EMAs are computed over the same full history. Slicing
    the shorter slow EMA against a longer fast EMA shifts the two series by
    their warm-up difference and can invert the sign of the result.
    """
    ema_fast = calculate_ema_full(closes, 12)
    ema_slow = calculate_ema_full(closes, 26)
    return [fast - slow for fast, slow in zip(ema_fast, ema_slow)
            if fast is not None and slow is not None]


def get_signal_line(macd: list, period: int = 9) -> list:
    """Calculate signal line (EMA of MACD)."""
    return calculate_ema(macd, period)


def calculate_stddev(prices: list, period: int = 20) -> list:
    """Rolling standard deviation over a sliding window."""
    if len(prices) < period:
        return []
    result = []
    for i in range(period - 1, len(prices)):
        window = prices[i - period + 1: i + 1]
        mean = sum(window) / period
        variance = sum((p - mean) ** 2 for p in window) / period
        result.append(variance ** 0.5)
    return result


def calculate_bollinger_bands(prices: list, period: int = 20, num_std: float = 2.0):
    """Return (upper, middle, lower) band lists aligned to the end of prices."""
    if len(prices) < period:
        return [], [], []
    middle = [sum(prices[i - period + 1: i + 1]) / period for i in range(period - 1, len(prices))]
    stddev = calculate_stddev(prices, period)
    upper = [m + num_std * s for m, s in zip(middle, stddev)]
    lower = [m - num_std * s for m, s in zip(middle, stddev)]
    return upper, middle, lower


def calculate_atr(highs: list, lows: list, closes: list, period: int = 14) -> list:
    """Average True Range as a list aligned with closes."""
    if len(highs) < period + 1:
        return []
    true_ranges = []
    for i in range(1, len(closes)):
        tr = max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1])
        )
        true_ranges.append(tr)
    atr = [sum(true_ranges[:period]) / period]
    for tr in true_ranges[period:]:
        atr.append((atr[-1] * (period - 1) + tr) / period)
    return atr


def _smooth_directional_index(plus_dm, minus_dm, true_range, period=14):
    """Wilder-smoothed +DI / -DI given raw directional movement series."""
    smoothed_tr = [sum(true_range[:period])]
    smoothed_plus = [sum(plus_dm[:period])]
    smoothed_minus = [sum(minus_dm[:period])]
    for i in range(period, len(true_range)):
        smoothed_tr.append(smoothed_tr[-1] - smoothed_tr[-1] / period + true_range[i])
        smoothed_plus.append(smoothed_plus[-1] - smoothed_plus[-1] / period + plus_dm[i])
        smoothed_minus.append(smoothed_minus[-1] - smoothed_minus[-1] / period + minus_dm[i])
    return smoothed_tr, smoothed_plus, smoothed_minus


def calculate_adx(highs: list, lows: list, closes: list, period: int = 14) -> list:
    """Average Directional Index as a list aligned with closes (first value None-safe)."""
    if len(highs) < 2 * period + 1:
        return []
    plus_dm, minus_dm, true_range = [], [], []
    for i in range(1, len(closes)):
        up = highs[i] - highs[i - 1]
        down = lows[i - 1] - lows[i]
        plus_dm.append(up if up > down and up > 0 else 0.0)
        minus_dm.append(down if down > up and down > 0 else 0.0)
        true_range.append(max(
            highs[i] - lows[i],
            abs(highs[i] - closes[i - 1]),
            abs(lows[i] - closes[i - 1])
        ))

    smoothed_tr, smoothed_plus, smoothed_minus = _smooth_directional_index(
        plus_dm, minus_dm, true_range, period
    )
    dx_values = []
    for tr, plus, minus in zip(smoothed_tr, smoothed_plus, smoothed_minus):
        if tr <= 0:
            continue
        plus_di = 100.0 * plus / tr
        minus_di = 100.0 * minus / tr
        total = plus_di + minus_di
        dx = 0.0 if total == 0 else 100.0 * abs(plus_di - minus_di) / total
        dx_values.append(dx)

    if len(dx_values) < period:
        return []
    adx = [sum(dx_values[:period]) / period]
    for dx in dx_values[period:]:
        adx.append((adx[-1] * (period - 1) + dx) / period)
    return adx


def calculate_obv(closes: list, volumes: list) -> list:
    """On-Balance Volume, one value per close (first entry 0)."""
    if not closes or len(closes) != len(volumes):
        return []
    obv = [0.0]
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            obv.append(obv[-1] + volumes[i])
        elif closes[i] < closes[i - 1]:
            obv.append(obv[-1] - volumes[i])
        else:
            obv.append(obv[-1])
    return obv


def calculate_sma_series(prices: list, period: int = 20) -> list:
    """Rolling SMA as a list aligned with prices (None padded before warmup)."""
    result = [None] * len(prices)
    if len(prices) < period:
        return result

    running = sum(prices[:period - 1])
    for i in range(period - 1, len(prices)):
        running += prices[i]
        if i >= period:
            running -= prices[i - period]
        result[i] = running / period
    return result


def calculate_ema_full(prices: list, period: int) -> list:
    """EMA series aligned with prices; None before warmup."""
    result = [None] * len(prices)
    if len(prices) < period:
        return result
    multiplier = 2 / (period + 1)
    ema = sum(prices[:period]) / period
    result[period - 1] = ema
    for i in range(period, len(prices)):
        ema = (prices[i] - ema) * multiplier + ema
        result[i] = ema
    return result


def calculate_macd_full(closes: list, fast: int = 12, slow: int = 26) -> list:
    """MACD series aligned with closes; None before the slow EMA warms up."""
    ema_fast = calculate_ema_full(closes, fast)
    ema_slow = calculate_ema_full(closes, slow)
    return [f - s if (f is not None and s is not None) else None
            for f, s in zip(ema_fast, ema_slow)]


def calculate_signal_line_full(macd: list, period: int = 9) -> list:
    """EMA of a None-padded series, aligned with the input; None before warmup."""
    values = [v for v in macd if v is not None]
    if not values:
        return [None] * len(macd)
    ema_series = calculate_ema_full(values, period)
    result = [None] * len(macd)
    idx = 0
    for i, v in enumerate(macd):
        if v is not None:
            result[i] = ema_series[idx]
            idx += 1
    return result


def calculate_rsi_series(closes: list, period: int = 14) -> list:
    """Wilder RSI series aligned with closes; None before warmup."""
    result = [None] * len(closes)
    if len(closes) < period + 1:
        return result

    deltas = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    avg_gain = sum(max(delta, 0.0) for delta in deltas[:period]) / period
    avg_loss = sum(max(-delta, 0.0) for delta in deltas[:period]) / period

    for i in range(period, len(closes)):
        if i > period:
            delta = deltas[i - 1]
            avg_gain = (avg_gain * (period - 1) + max(delta, 0.0)) / period
            avg_loss = (avg_loss * (period - 1) + max(-delta, 0.0)) / period
        if avg_loss == 0:
            result[i] = 100.0
        else:
            rs = avg_gain / avg_loss
            result[i] = 100 - (100 / (1 + rs))
    return result


def pad_left(series: list, length: int) -> list:
    """Pad a short (end-aligned) series with None at the front to given length."""
    if len(series) >= length:
        return series
    return [None] * (length - len(series)) + series
