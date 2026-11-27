"""Walk-forward backtest for the combined, regime-aware signal engine.

The simulator replays the same SignalEngine used live with:
  - next-candle-open fills (signals are decided only after a candle closes)
  - taker fees and slippage on every fill
  - cash-constrained, fee-inclusive risk sizing
  - gap-aware ATR stop-loss / take-profit exits
  - walk-forward validation with an explicit insufficient-trade guard
  - Sharpe, Sortino, profit factor, expectancy, exposure and drawdown
"""

import datetime
import math
import sys

import config
from data import get_ohlc
from execution import PaperLedger, summarize_trades
from signal_engine import IndicatorSeries, Params, SignalEngine, WARMUP_BARS


class KrakenBacktest:
    def __init__(self, initial_capital=None, pair=config.DEFAULT_PAIR,
                 base_interval=None, trend_interval=None, data_loader=None):
        self.initial_capital = initial_capital or config.INITIAL_CAPITAL
        self.pair = pair
        self.base_interval = base_interval or config.BASE_INTERVAL
        self.trend_interval = trend_interval or config.TREND_INTERVAL
        self.data_loader = data_loader or get_ohlc

    def _bars_per_year(self):
        minutes_per_year = 365 * 24 * 60
        return minutes_per_year / self.base_interval

    def _simulate(self, series, params, start_idx, end_idx, capital):
        """Run the engine over bars [start_idx, end_idx) and return results."""
        engine = SignalEngine(self.pair, self.base_interval, self.trend_interval)
        ledger = PaperLedger(cash=capital)
        pending = None
        equity = [ledger.initial_capital]
        exposure_bars = 0

        for i in range(start_idx, end_idx):
            # 1. A decision from the prior close fills at this bar's open.
            if pending is not None:
                if (pending["action"] == "BUY" and not ledger.in_position
                        and i + 1 < end_idx):
                    ledger.open_long(
                        market_price=series.opens[i],
                        stop_distance=pending["stop_distance"],
                        target_distance=pending["target_distance"],
                        entry_timestamp=series.timestamps[i],
                        entry_candle=series.timestamps[i],
                        strategy_key=f"{self.pair}:{self.base_interval}m",
                        pair=self.pair,
                        signal_price=pending["signal"].price,
                        confidence=pending["signal"].confidence,
                        reason=pending["signal"].reason,
                        regime=pending["signal"].regime,
                    )
                elif pending["action"] == "SELL" and ledger.in_position:
                    ledger.close_position(
                        series.opens[i], series.timestamps[i],
                        series.timestamps[i], "signal",
                    )
                pending = None

            # 2. Apply brackets during this bar (including the entry bar).
            ledger.manage_bar(
                series.opens[i], series.highs[i], series.lows[i],
                series.closes[i], series.timestamps[i], series.timestamps[i],
            )

            # 3. Decide at the close for the next open.
            signal = engine.evaluate_at(
                series, i, params, in_position=ledger.in_position,
            )
            if i + 1 < end_idx:
                if (signal.action == "BUY" and not ledger.in_position
                        and signal.stop is not None and signal.target is not None):
                    pending = {
                        "action": "BUY",
                        "signal": signal,
                        "stop_distance": signal.price - signal.stop,
                        "target_distance": signal.target - signal.price,
                    }
                elif signal.action == "SELL" and ledger.in_position:
                    pending = {"action": "SELL", "signal": signal}

            if ledger.in_position:
                exposure_bars += 1
            equity.append(ledger.equity(series.closes[i]))

        # 4. A final position is liquidated at the last close, costs included.
        if ledger.position is not None and end_idx > start_idx:
            ledger.liquidate(
                series.closes[end_idx - 1], series.timestamps[end_idx - 1],
                series.timestamps[end_idx - 1],
            )
            equity[-1] = ledger.cash

        return {
            "equity": equity,
            "trades": ledger.trades,
            "final_capital": ledger.equity(),
            "exposure_bars": exposure_bars,
            "bars": end_idx - start_idx,
            "total_fees": ledger.total_fees,
        }

    @staticmethod
    def _metrics(equity, trades, bars_per_year, initial_capital,
                 exposure_bars=0, bars=0, total_fees=0.0):
        base = {
            "Total Return %": 0.0,
            "Max Drawdown %": 0.0,
            "Trades": len(trades),
            "Win Rate %": 0.0,
            "Profit Factor": 0.0,
            "Expectancy %": 0.0,
            "Net P&L": 0.0,
            "Sharpe": 0.0,
            "Sortino": 0.0,
            "Exposure %": 0.0,
            "Fees Paid": round(total_fees, 2),
        }
        if len(equity) < 2:
            return base

        returns = [equity[t] / equity[t - 1] - 1 for t in range(1, len(equity))]

        peak = equity[0]
        max_dd = 0.0
        for value in equity:
            peak = max(peak, value)
            dd = (peak - value) / peak if peak > 0 else 0.0
            max_dd = max(max_dd, dd)

        mean_r = sum(returns) / len(returns)
        var = sum((r - mean_r) ** 2 for r in returns) / len(returns)
        std = math.sqrt(var) if var > 0 else 0.0
        downside = [r for r in returns if r < 0]
        downside_std = (math.sqrt(sum(r ** 2 for r in downside) / len(returns))
                        if downside else 0.0)

        trade_stats = summarize_trades(trades)
        total_return = (equity[-1] / initial_capital - 1) * 100
        ann_factor = math.sqrt(bars_per_year)
        sharpe = (mean_r / std * ann_factor) if std > 0 else 0.0
        sortino = (mean_r / downside_std * ann_factor) if downside_std > 0 else 0.0

        base.update({
            "Total Return %": round(total_return, 2),
            "Max Drawdown %": round(max_dd * 100, 2),
            "Trades": trade_stats["Trades"],
            "Win Rate %": trade_stats["Win Rate %"],
            "Profit Factor": trade_stats["Profit Factor"],
            "Expectancy %": trade_stats["Expectancy %"],
            "Net P&L": trade_stats["Net P&L"],
            "Sharpe": round(sharpe, 2),
            "Sortino": round(sortino, 2),
            "Exposure %": round(exposure_bars / bars * 100, 2) if bars else 0.0,
        })
        return base

    @staticmethod
    def _buy_and_hold_return(series, start_idx, end_idx):
        """Net return from buying the first open and selling the last close."""
        if end_idx - start_idx < 2:
            return 0.0
        entry = series.opens[start_idx] * (1 + config.SLIPPAGE_RATE)
        exit_price = series.closes[end_idx - 1] * (1 - config.SLIPPAGE_RATE)
        gross = exit_price / entry
        net = gross * (1 - config.FEE_RATE) / (1 + config.FEE_RATE)
        return round((net - 1) * 100, 2)

    def _param_grid(self):
        buy_thresholds = [0.35, 0.45]
        exit_aboves = [60, 70]
        stop_targets = [(1.5, 1.5), (1.5, 2.5), (2.0, 3.0)]
        grid = []
        for buy_thresh in buy_thresholds:
            for exit_above in exit_aboves:
                for stop_mult, target_mult in stop_targets:
                    grid.append(Params(
                        buy_threshold=buy_thresh,
                        sell_threshold=buy_thresh,
                        mr_rsi_exit_above=exit_above,
                        atr_stop_multiplier=stop_mult,
                        atr_target_multiplier=target_mult,
                    ))
        return grid

    def _load_series(self):
        base = self.data_loader(self.pair, self.base_interval, limit=None)
        trend = self.data_loader(self.pair, self.trend_interval, limit=None)
        series = IndicatorSeries(base, trend)
        n = len(series.closes)
        if n < WARMUP_BARS + 50:
            raise ValueError(
                f"Not enough data: {n} bars (need >= {WARMUP_BARS + 50}). "
                f"Try a larger base_interval."
            )
        return series

    def _select_params(self, series, start_idx, end_idx):
        """Return the best eligible parameter set, or defaults with a reason."""
        best = None
        best_sharpe = -float("inf")
        evaluated = 0
        eligible = 0
        for params in self._param_grid():
            result = self._simulate(series, params, start_idx, end_idx,
                                    self.initial_capital)
            metrics = self._metrics(
                result["equity"], result["trades"], self._bars_per_year(),
                self.initial_capital, result["exposure_bars"], result["bars"],
                result["total_fees"],
            )
            evaluated += 1
            if metrics["Trades"] < config.MIN_TRAIN_TRADES:
                continue
            eligible += 1
            if metrics["Sharpe"] > best_sharpe:
                best_sharpe = metrics["Sharpe"]
                best = params

        if best is None:
            return Params.default(), (
                f"insufficient evidence: 0 of {evaluated} candidates reached "
                f"{config.MIN_TRAIN_TRADES} training trades; using defaults"
            )
        return best, f"{eligible} of {evaluated} candidates eligible"

    def run_walk_forward(self, show_trades=False):
        series = self._load_series()
        n = len(series.closes)

        split = int(n * config.WALK_FORWARD_SPLIT)
        split = max(split, WARMUP_BARS + 10)
        is_start = WARMUP_BARS - 1
        is_end = split
        oos_start = split
        selected, selection = self._select_params(series, is_start, is_end)

        default_is = self._simulate(series, Params.default(), is_start, is_end,
                                    self.initial_capital)
        default_metrics = self._metrics(
            default_is["equity"], default_is["trades"], self._bars_per_year(),
            self.initial_capital, default_is["exposure_bars"],
            default_is["bars"], default_is["total_fees"],
        )
        oos_result = self._simulate(series, selected, oos_start, n,
                                    self.initial_capital)
        oos_metrics = self._metrics(
            oos_result["equity"], oos_result["trades"],
            self._bars_per_year(), self.initial_capital,
            oos_result["exposure_bars"], oos_result["bars"],
            oos_result["total_fees"],
        )
        oos_metrics["Buy & Hold %"] = self._buy_and_hold_return(
            series, oos_start, n,
        )
        is_result = self._simulate(series, selected, is_start, is_end,
                                   self.initial_capital)
        is_metrics = self._metrics(
            is_result["equity"], is_result["trades"], self._bars_per_year(),
            self.initial_capital, is_result["exposure_bars"],
            is_result["bars"], is_result["total_fees"],
        )

        if oos_metrics["Trades"] < config.MIN_EVIDENCE_TRADES:
            verdict = (
                f"insufficient evidence: {oos_metrics['Trades']} out-of-sample "
                f"trades (need {config.MIN_EVIDENCE_TRADES})"
            )
        elif oos_metrics["Total Return %"] > 0:
            verdict = "positive out-of-sample return; confirm on more folds"
        else:
            verdict = "negative out-of-sample return"

        results = {
            "Data": f"{self.pair} @ {self.base_interval}m bars ({n} bars)",
            "Window": f"in-sample 0-{is_end}, out-of-sample {oos_start}-{n}",
            "Selection": selection,
            "Verdict": verdict,
            "Best Params": {
                "buy_threshold": selected.buy_threshold,
                "mr_rsi_exit_above": selected.mr_rsi_exit_above,
                "atr_stop_multiplier": selected.atr_stop_multiplier,
                "atr_target_multiplier": selected.atr_target_multiplier,
            },
            "In-Sample (selected params)": is_metrics,
            "Out-of-Sample (selected params)": oos_metrics,
            "In-Sample (default params)": default_metrics,
        }

        if show_trades:
            results["OOS Trades"] = [
                {
                    "entry": round(t.entry_price, 2),
                    "exit": round(t.exit_price, 2),
                    "reason": t.exit_reason,
                    "net_pnl": round(t.net_pnl, 2),
                    "net_return": round(t.net_return * 100, 2),
                    "r_multiple": round(t.r_multiple, 2),
                }
                for t in oos_result["trades"]
            ]
        return results

    def run_rolling(self, window_bars=None, step_bars=None,
                    train_fraction=None, show_trades=False):
        """Rolling chronological walk-forward evaluation.

        Parameters are selected only from each fold's training window and then
        tested on the following unseen window. The window advances by
        ``step_bars`` until the end of the available history.
        """
        series = self._load_series()
        n = len(series.closes)
        usable_start = WARMUP_BARS - 1
        usable = n - usable_start
        if usable < 80:
            raise ValueError(
                f"Only {usable} usable bars after warm-up; rolling validation "
                "needs at least 80. Download more history."
            )

        train_fraction = (train_fraction if train_fraction is not None
                          else config.WALK_FORWARD_SPLIT)
        window = window_bars or max(120, usable // 3)
        window = min(window, usable)
        step = step_bars or max(40, window // 3)

        folds = []
        all_trades = []
        start = usable_start
        while start + window <= n:
            train_end = start + int(window * train_fraction)
            test_start = train_end
            test_end = min(start + window, n)
            if test_start >= test_end:
                break

            selected, selection = self._select_params(series, start, train_end)
            result = self._simulate(series, selected, test_start, test_end,
                                    self.initial_capital)
            metrics = self._metrics(
                result["equity"], result["trades"], self._bars_per_year(),
                self.initial_capital, result["exposure_bars"],
                result["bars"], result["total_fees"],
            )
            metrics["Buy & Hold %"] = self._buy_and_hold_return(
                series, test_start, test_end,
            )
            fold = {
                "Train": f"{_utc(series.timestamps[start])} -> "
                         f"{_utc(series.timestamps[train_end - 1])}",
                "Test": f"{_utc(series.timestamps[test_start])} -> "
                        f"{_utc(series.timestamps[test_end - 1])}",
                "Selection": selection,
                "Out-of-Sample": metrics,
            }
            if show_trades:
                fold["Trades"] = [
                    {
                        "entry": round(t.entry_price, 2),
                        "exit": round(t.exit_price, 2),
                        "reason": t.exit_reason,
                        "net_pnl": round(t.net_pnl, 2),
                        "r_multiple": round(t.r_multiple, 2),
                    }
                    for t in result["trades"]
                ]
            folds.append(fold)
            all_trades.extend(result["trades"])
            if test_end >= n:
                break
            start += step

        if not folds:
            raise ValueError("No complete rolling folds could be evaluated.")

        compounded = 1.0
        for fold in folds:
            compounded *= 1 + fold["Out-of-Sample"]["Total Return %"] / 100

        summary = summarize_trades(all_trades)
        positive = sum(
            1 for fold in folds
            if fold["Out-of-Sample"]["Total Return %"] > 0
            and fold["Out-of-Sample"]["Trades"] > 0
        )
        total_trades = sum(f["Out-of-Sample"]["Trades"] for f in folds)
        summary.update({
            "Folds": len(folds),
            "Positive Folds": positive,
            "Compounded Return %": round((compounded - 1) * 100, 2),
            "Total Trades": total_trades,
            "Insufficient-Evidence Folds": sum(
                1 for fold in folds
                if fold["Out-of-Sample"]["Trades"] < config.MIN_EVIDENCE_TRADES
            ),
        })
        if total_trades < config.MIN_EVIDENCE_TRADES:
            verdict = (
                f"insufficient evidence: {total_trades} total out-of-sample "
                f"trades across {len(folds)} folds"
            )
        elif positive > len(folds) / 2 and compounded > 1:
            verdict = "positive across most folds; still confirm on a holdout"
        else:
            verdict = "rolling out-of-sample evidence does not support an edge"

        return {
            "Data": f"{self.pair} @ {self.base_interval}m bars ({n} bars)",
            "Window Bars": window,
            "Step Bars": step,
            "Verdict": verdict,
            "Summary": summary,
            "Folds": folds,
        }


def _utc(timestamp):
    return datetime.datetime.fromtimestamp(
        timestamp, datetime.timezone.utc
    ).strftime("%Y-%m-%d %H:%M")


def _print_results(results, indent=""):
    for key, value in results.items():
        if isinstance(value, dict):
            print(f"{indent}{key}:")
            _print_results(value, indent + "  ")
        elif isinstance(value, list):
            print(f"{indent}{key}:")
            for item in value:
                print(f"{indent}  {item}")
        else:
            print(f"{indent}{key}: {value}")


if __name__ == "__main__":
    import os

    pair = sys.argv[1] if len(sys.argv) > 1 else config.DEFAULT_PAIR
    base_interval = int(sys.argv[2]) if len(sys.argv) > 2 else 240
    trend_interval = int(sys.argv[3]) if len(sys.argv) > 3 else 1440
    capital = float(sys.argv[4]) if len(sys.argv) > 4 else config.INITIAL_CAPITAL

    loader = None
    history_db = os.environ.get("BACKTEST_HISTORY_DB")
    if history_db:
        from history import OHLCArchive
        archive = OHLCArchive(history_db)
        loader = archive.load

    backtest = KrakenBacktest(initial_capital=capital, pair=pair,
                              base_interval=base_interval,
                              trend_interval=trend_interval,
                              data_loader=loader)
    if os.environ.get("BACKTEST_ROLLING"):
        results = backtest.run_rolling(show_trades=True)
        title = "Rolling Walk-Forward Results"
    else:
        results = backtest.run_walk_forward(show_trades=True)
        title = "Walk-Forward Backtest Results"

    print(f"\n=== {title} ===")
    _print_results(results)
