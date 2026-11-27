"""Risk management: ATR-based stops/targets and position sizing."""

from typing import Optional

import config


def compute_stop_target(price: float, atr: Optional[float], action: str,
                        stop_multiplier: Optional[float] = None,
                        target_multiplier: Optional[float] = None):
    """Return long-entry stop/target levels; exits do not create new levels."""
    stop_multiplier = (stop_multiplier if stop_multiplier is not None
                       else config.ATR_STOP_MULTIPLIER)
    target_multiplier = (target_multiplier if target_multiplier is not None
                         else config.ATR_TARGET_MULTIPLIER)
    if action != "BUY" or atr is None or atr <= 0:
        return None, None
    stop_distance = stop_multiplier * atr
    target_distance = target_multiplier * atr
    return price - stop_distance, price + target_distance


def position_size(capital: float, price: float, stop: Optional[float],
                  risk_per_trade: Optional[float] = None,
                  fee_rate: Optional[float] = None) -> float:
    """Spot units affordable by both the risk budget and available cash.

    The risk budget includes entry and expected exit fees in addition to the
    stop distance. The cash cap includes the entry fee so cash cannot go
    negative on a modeled fill.
    """
    risk_per_trade = (risk_per_trade if risk_per_trade is not None
                      else config.RISK_PER_TRADE)
    fee_rate = fee_rate if fee_rate is not None else config.FEE_RATE
    if stop is None or price <= 0 or price <= stop or capital <= 0:
        return 0.0

    per_unit_risk = (price - stop) + price * fee_rate + stop * fee_rate
    if per_unit_risk <= 0:
        return 0.0
    risk_units = capital * risk_per_trade / per_unit_risk
    cash_units = capital / (price * (1 + fee_rate))
    return max(0.0, min(risk_units, cash_units))


def can_open_position(open_positions: int, max_positions: Optional[int] = None) -> bool:
    max_positions = max_positions if max_positions is not None else config.MAX_POSITIONS
    return open_positions < max_positions
