"""Shared spot execution, position management and performance accounting.

The same rules are used by the historical simulator and the live paper tracker.
Only long spot positions are supported. A signal is generated at a candle close
and, in historical mode, fills at the next candle open.
"""

from dataclasses import dataclass
from typing import List, Optional

import config
from risk import position_size


@dataclass
class Position:
    strategy_key: str
    pair: str
    entry_candle: int
    entry_timestamp: int
    entry_price: float
    quantity: float
    stop: float
    target: Optional[float]
    entry_fee: float
    entry_cash_out: float
    initial_risk: float
    entry_equity: float
    signal_price: float
    confidence: float = 0.0
    reason: str = ""
    regime: str = "unknown"


@dataclass
class Trade:
    strategy_key: str
    pair: str
    entry_candle: int
    entry_timestamp: int
    exit_candle: int
    exit_timestamp: int
    entry_price: float
    exit_price: float
    quantity: float
    entry_fee: float
    exit_fee: float
    net_pnl: float
    net_return: float
    r_multiple: float
    exit_reason: str


@dataclass
class ExitEvent:
    trade: Trade
    action: str = "SELL"


class PaperLedger:
    """Cash, one optional spot position, and realized trade results."""

    def __init__(self, cash: float = None, fee_rate: float = None,
                 slippage_rate: float = None, risk_per_trade: float = None):
        self.initial_capital = float(cash if cash is not None else config.INITIAL_CAPITAL)
        self.cash = self.initial_capital
        self.fee_rate = float(fee_rate if fee_rate is not None else config.FEE_RATE)
        self.slippage_rate = float(
            slippage_rate if slippage_rate is not None else config.SLIPPAGE_RATE
        )
        self.risk_per_trade = float(
            risk_per_trade if risk_per_trade is not None else config.RISK_PER_TRADE
        )
        self.position: Optional[Position] = None
        self.trades: List[Trade] = []
        self.total_fees = 0.0
        self.bars_in_market = 0

    @property
    def in_position(self) -> bool:
        return self.position is not None

    def restore_position(self, position: Position, cash: float):
        """Attach an already-open position loaded from persistent state."""
        self.cash = float(cash)
        self.position = position

    def equity(self, mark_price: Optional[float] = None) -> float:
        if self.position is None:
            return self.cash
        price = self.position.entry_price if mark_price is None else mark_price
        return self.cash + self.position.quantity * price

    def open_long(self, market_price: float, stop_distance: float,
                  target_distance: Optional[float], entry_timestamp: int,
                  entry_candle: int, strategy_key: str, pair: str,
                  signal_price: float, confidence: float = 0.0,
                  reason: str = "", regime: str = "unknown"):
        """Buy at the supplied market price with slippage and fees.

        ``stop_distance`` and ``target_distance`` are measured from the actual
        fill, so brackets are not shifted by the gap between signal and fill.
        """
        if self.position is not None or market_price <= 0:
            return None
        if stop_distance is None or stop_distance <= 0:
            return None

        entry_price = market_price * (1 + self.slippage_rate)
        stop = entry_price - stop_distance
        if stop <= 0:
            return None

        quantity = position_size(
            self.cash, entry_price, stop,
            risk_per_trade=self.risk_per_trade,
            fee_rate=self.fee_rate,
        )
        if quantity <= 0:
            return None

        gross = quantity * entry_price
        entry_fee = gross * self.fee_rate
        if gross + entry_fee > self.cash + 1e-9:
            return None

        target = (entry_price + target_distance
                  if target_distance is not None and target_distance > 0 else None)
        per_unit_risk = ((entry_price - stop)
                         + entry_price * self.fee_rate
                         + stop * self.fee_rate)
        self.cash -= gross + entry_fee
        self.total_fees += entry_fee
        self.position = Position(
            strategy_key=strategy_key,
            pair=pair,
            entry_candle=entry_candle,
            entry_timestamp=entry_timestamp,
            entry_price=entry_price,
            quantity=quantity,
            stop=stop,
            target=target,
            entry_fee=entry_fee,
            entry_cash_out=gross + entry_fee,
            initial_risk=quantity * per_unit_risk,
            entry_equity=self.cash + gross,
            signal_price=signal_price,
            confidence=confidence,
            reason=reason,
            regime=regime,
        )
        return self.position

    def close_position(self, market_price: float, exit_timestamp: int,
                       exit_candle: int, reason: str):
        """Sell the current position at ``market_price`` with slippage and fees."""
        if self.position is None or market_price <= 0:
            return None

        position = self.position
        exit_price = market_price * (1 - self.slippage_rate)
        gross = position.quantity * exit_price
        exit_fee = gross * self.fee_rate
        proceeds = gross - exit_fee
        self.cash += proceeds
        self.total_fees += exit_fee

        net_pnl = proceeds - position.entry_cash_out
        entry_cost = position.entry_cash_out
        net_return = net_pnl / entry_cost if entry_cost else 0.0
        r_multiple = (net_pnl / position.initial_risk
                      if position.initial_risk > 0 else 0.0)
        trade = Trade(
            strategy_key=position.strategy_key,
            pair=position.pair,
            entry_candle=position.entry_candle,
            entry_timestamp=position.entry_timestamp,
            exit_candle=exit_candle,
            exit_timestamp=exit_timestamp,
            entry_price=position.entry_price,
            exit_price=exit_price,
            quantity=position.quantity,
            entry_fee=position.entry_fee,
            exit_fee=exit_fee,
            net_pnl=net_pnl,
            net_return=net_return,
            r_multiple=r_multiple,
            exit_reason=reason,
        )
        self.trades.append(trade)
        self.position = None
        return trade

    def manage_bar(self, open_price: float, high: float, low: float,
                   close: float, timestamp: int, candle: int):
        """Apply gap, stop and target rules for one completed bar.

        A gap through a bracket fills at the bar open. If both brackets are
        touched and the path is ambiguous, the stop wins (conservative).
        """
        if self.position is None:
            return None
        position = self.position
        if position.stop is not None and open_price <= position.stop:
            return self.close_position(open_price, timestamp, candle, "stop_gap")
        if position.target is not None and open_price >= position.target:
            return self.close_position(open_price, timestamp, candle, "target_gap")
        if position.stop is not None and low <= position.stop:
            return self.close_position(position.stop, timestamp, candle, "stop")
        if position.target is not None and high >= position.target:
            return self.close_position(position.target, timestamp, candle, "target")
        return None

    def liquidate(self, close: float, timestamp: int, candle: int):
        """Close any remaining position at the end of a test."""
        if self.position is None:
            return None
        return self.close_position(close, timestamp, candle, "end")


def summarize_trades(trades: List[Trade]) -> dict:
    """Aggregate closed-trade statistics using net currency P&L."""
    wins = [t for t in trades if t.net_pnl > 0]
    losses = [t for t in trades if t.net_pnl <= 0]
    gross_profit = sum(t.net_pnl for t in wins)
    gross_loss = abs(sum(t.net_pnl for t in losses))
    total_pnl = sum(t.net_pnl for t in trades)
    avg_return = (sum(t.net_return for t in trades) / len(trades)
                  if trades else 0.0)
    return {
        "Trades": len(trades),
        "Win Rate %": round(len(wins) / len(trades) * 100, 2) if trades else 0.0,
        "Profit Factor": round(gross_profit / gross_loss, 2)
        if gross_loss > 0 else (float("inf") if gross_profit > 0 else 0.0),
        "Expectancy %": round(avg_return * 100, 2),
        "Net P&L": round(total_pnl, 2),
    }
