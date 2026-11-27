import datetime
import sqlite3
import logging

logger = logging.getLogger(__name__)


def _now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


class StrategyState:
    """Persistent signal, paper-position and notification state.

    The legacy ``trade_history`` table remains the human-readable alert
    journal. New tables keep strategy cursors, open positions, execution
    events and undelivered alerts separate so restarts and delivery failures
    cannot silently duplicate or lose trading state.
    """

    def __init__(self, db_path: str = "trading_state.db"):
        self.db_path = db_path
        self._init_db()

    def _connect(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        """Initialize database with required tables."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS trade_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT NOT NULL,
                action TEXT NOT NULL,
                price REAL NOT NULL,
                pair TEXT DEFAULT 'XXBTZUSD',
                confidence REAL DEFAULT 0,
                stop REAL,
                target REAL,
                reason TEXT DEFAULT ''
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        """)
        cursor.execute("""
            INSERT OR IGNORE INTO state (key, value) VALUES (?, ?)
        """, ("last_action", ""))
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS strategy_runtime (
                strategy_key TEXT PRIMARY KEY,
                last_processed_candle INTEGER,
                last_action TEXT DEFAULT '',
                armed INTEGER NOT NULL DEFAULT 1,
                updated_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS paper_account (
                strategy_key TEXT PRIMARY KEY,
                cash REAL NOT NULL,
                initial_capital REAL NOT NULL,
                updated_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_key TEXT NOT NULL,
                pair TEXT NOT NULL,
                status TEXT NOT NULL,
                entry_candle INTEGER NOT NULL,
                entry_timestamp INTEGER NOT NULL,
                entry_price REAL NOT NULL,
                quantity REAL NOT NULL,
                stop REAL NOT NULL,
                target REAL,
                entry_fee REAL NOT NULL,
                entry_cash_out REAL NOT NULL,
                initial_risk REAL NOT NULL,
                entry_equity REAL NOT NULL,
                signal_price REAL NOT NULL,
                confidence REAL DEFAULT 0,
                reason TEXT DEFAULT '',
                regime TEXT DEFAULT 'unknown',
                exit_candle INTEGER,
                exit_timestamp INTEGER,
                exit_price REAL,
                exit_fee REAL,
                exit_reason TEXT,
                realized_pnl REAL,
                r_multiple REAL,
                opened_at TEXT NOT NULL,
                closed_at TEXT
            )
        """)
        cursor.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS idx_positions_one_open
            ON positions(strategy_key) WHERE status = 'open'
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pending_orders (
                strategy_key TEXT PRIMARY KEY,
                action TEXT NOT NULL,
                execute_at INTEGER NOT NULL,
                signal_price REAL NOT NULL,
                stop_distance REAL,
                target_distance REAL,
                confidence REAL DEFAULT 0,
                reason TEXT DEFAULT '',
                regime TEXT DEFAULT 'unknown',
                decision_candle INTEGER NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS execution_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                strategy_key TEXT NOT NULL,
                position_id INTEGER,
                event_type TEXT NOT NULL,
                candle_time INTEGER NOT NULL,
                event_time INTEGER NOT NULL,
                price REAL NOT NULL,
                quantity REAL NOT NULL,
                fee REAL NOT NULL,
                cash_flow REAL NOT NULL,
                realized_pnl REAL,
                reason TEXT DEFAULT '',
                created_at TEXT NOT NULL
            )
        """)
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS pending_notifications (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_id INTEGER NOT NULL UNIQUE,
                message TEXT NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                last_error TEXT DEFAULT '',
                sent_at TEXT,
                created_at TEXT NOT NULL
            )
        """)
        self._migrate(cursor)
        conn.commit()
        conn.close()

    @staticmethod
    def _migrate(cursor):
        """Add columns introduced after the original schema (no-op on fresh DBs)."""
        cursor.execute("PRAGMA table_info(trade_history)")
        existing = {row[1] for row in cursor.fetchall()}
        additions = {
            "pair": "TEXT DEFAULT 'XXBTZUSD'",
            "confidence": "REAL DEFAULT 0",
            "stop": "REAL",
            "target": "REAL",
            "reason": "TEXT DEFAULT ''",
        }
        for column, definition in additions.items():
            if column not in existing:
                cursor.execute(f"ALTER TABLE trade_history ADD COLUMN {column} {definition}")

    # ------------------------------------------------------------------
    # Legacy alert journal
    # ------------------------------------------------------------------
    def get_last_action(self) -> str:
        """Get the last trading action performed."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute("SELECT value FROM state WHERE key = ?", ("last_action",))
        row = cursor.fetchone()
        conn.close()
        return row[0] if row else ""

    def set_last_action(self, action: str, price: float, confidence: float = 0.0,
                        stop=None, target=None, reason: str = "", pair: str = "XXBTZUSD"):
        """Record a trading action with full reasoning."""
        conn = self._connect()
        cursor = conn.cursor()
        self.record_history(
            action, price, pair=pair, confidence=confidence, stop=stop,
            target=target, reason=reason, conn=conn,
        )
        cursor.execute(
            "UPDATE state SET value = ? WHERE key = ?",
            (action, "last_action")
        )
        conn.commit()
        conn.close()

    def record_history(self, action: str, price: float, confidence: float = 0.0,
                       stop=None, target=None, reason: str = "",
                       pair: str = "XXBTZUSD", conn=None):
        """Append to the legacy alert journal, optionally in a caller's txn."""
        owns_conn = conn is None
        conn = conn or self._connect()
        conn.execute(
            "INSERT INTO trade_history (timestamp, action, price, pair, confidence, stop, target, reason) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (_now(), action, price, pair, confidence, stop, target, reason)
        )
        if action in ("BUY", "SELL"):
            conn.execute("UPDATE state SET value = ? WHERE key = ?",
                         (action, "last_action"))
        if owns_conn:
            conn.commit()
            conn.close()

    def get_trade_history(self, limit: int = 100) -> list:
        """Get recent trade history."""
        conn = self._connect()
        cursor = conn.cursor()
        cursor.execute(
            "SELECT timestamp, action, price, pair, confidence, stop, target, reason "
            "FROM trade_history ORDER BY timestamp DESC LIMIT ?",
            (limit,)
        )
        rows = cursor.fetchall()
        conn.close()
        return [{
            "timestamp": r[0], "action": r[1], "price": r[2], "pair": r[3],
            "confidence": r[4], "stop": r[5], "target": r[6], "reason": r[7]
        } for r in rows]

    # ------------------------------------------------------------------
    # Strategy runtime cursor and armed state
    # ------------------------------------------------------------------
    def get_runtime(self, strategy_key: str) -> dict:
        conn = self._connect()
        conn.execute(
            "INSERT OR IGNORE INTO strategy_runtime "
            "(strategy_key, last_processed_candle, last_action, armed, updated_at) "
            "VALUES (?, NULL, '', 1, ?)",
            (strategy_key, _now()),
        )
        row = conn.execute(
            "SELECT * FROM strategy_runtime WHERE strategy_key = ?",
            (strategy_key,),
        ).fetchone()
        conn.commit()
        conn.close()
        result = dict(row)
        result["armed"] = bool(result["armed"])
        return result

    def save_runtime(self, strategy_key: str, last_processed_candle=None,
                     last_action: str = "", armed: bool = True):
        conn = self._connect()
        conn.execute(
            "UPDATE strategy_runtime SET last_processed_candle = ?, last_action = ?, "
            "armed = ?, updated_at = ? WHERE strategy_key = ?",
            (last_processed_candle, last_action, 1 if armed else 0,
             _now(), strategy_key),
        )
        conn.commit()
        conn.close()

    # ------------------------------------------------------------------
    # Paper account and positions
    # ------------------------------------------------------------------
    def ensure_account(self, strategy_key: str, initial_capital: float) -> dict:
        conn = self._connect()
        conn.execute(
            "INSERT OR IGNORE INTO paper_account "
            "(strategy_key, cash, initial_capital, updated_at) VALUES (?, ?, ?, ?)",
            (strategy_key, initial_capital, initial_capital, _now()),
        )
        row = conn.execute(
            "SELECT * FROM paper_account WHERE strategy_key = ?",
            (strategy_key,),
        ).fetchone()
        conn.commit()
        conn.close()
        return dict(row)

    def set_account_cash(self, strategy_key: str, cash: float):
        conn = self._connect()
        conn.execute(
            "UPDATE paper_account SET cash = ?, updated_at = ? WHERE strategy_key = ?",
            (cash, _now(), strategy_key),
        )
        conn.commit()
        conn.close()

    def get_open_position(self, strategy_key: str):
        conn = self._connect()
        row = conn.execute(
            "SELECT * FROM positions WHERE strategy_key = ? AND status = 'open'",
            (strategy_key,),
        ).fetchone()
        conn.close()
        return dict(row) if row else None

    def open_position(self, position, conn=None):
        """Persist a new open position and return its id."""
        owns_conn = conn is None
        conn = conn or self._connect()
        cursor = conn.execute(
            "INSERT INTO positions (strategy_key, pair, status, entry_candle, "
            "entry_timestamp, entry_price, quantity, stop, target, entry_fee, "
            "entry_cash_out, initial_risk, entry_equity, signal_price, confidence, "
            "reason, regime, opened_at) "
            "VALUES (?, ?, 'open', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (position.strategy_key, position.pair, position.entry_candle,
             position.entry_timestamp, position.entry_price, position.quantity,
             position.stop, position.target, position.entry_fee,
             position.entry_cash_out, position.initial_risk,
             position.entry_equity, position.signal_price, position.confidence,
             position.reason, position.regime, _now()),
        )
        position_id = cursor.lastrowid
        if owns_conn:
            conn.commit()
            conn.close()
        return position_id

    def close_position(self, position_id: int, trade, conn=None):
        owns_conn = conn is None
        conn = conn or self._connect()
        conn.execute(
            "UPDATE positions SET status = 'closed', exit_candle = ?, "
            "exit_timestamp = ?, exit_price = ?, exit_fee = ?, exit_reason = ?, "
            "realized_pnl = ?, r_multiple = ?, closed_at = ? WHERE id = ?",
            (trade.exit_candle, trade.exit_timestamp, trade.exit_price,
             trade.exit_fee, trade.exit_reason, trade.net_pnl,
             trade.r_multiple, _now(), position_id),
        )
        if owns_conn:
            conn.commit()
            conn.close()

    # ------------------------------------------------------------------
    # Pending next-open orders
    # ------------------------------------------------------------------
    def get_pending_order(self, strategy_key: str):
        conn = self._connect()
        row = conn.execute(
            "SELECT * FROM pending_orders WHERE strategy_key = ?",
            (strategy_key,),
        ).fetchone()
        conn.close()
        return dict(row) if row else None

    def save_pending_order(self, strategy_key: str, action: str,
                           execute_at: int, signal_price: float,
                           stop_distance=None, target_distance=None,
                           confidence: float = 0.0, reason: str = "",
                           regime: str = "unknown", decision_candle: int = 0):
        conn = self._connect()
        conn.execute(
            "INSERT OR REPLACE INTO pending_orders "
            "(strategy_key, action, execute_at, signal_price, stop_distance, "
            "target_distance, confidence, reason, regime, decision_candle, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (strategy_key, action, execute_at, signal_price, stop_distance,
             target_distance, confidence, reason, regime, decision_candle, _now()),
        )
        conn.commit()
        conn.close()

    def clear_pending_order(self, strategy_key: str):
        conn = self._connect()
        conn.execute("DELETE FROM pending_orders WHERE strategy_key = ?",
                     (strategy_key,))
        conn.commit()
        conn.close()

    # ------------------------------------------------------------------
    # Execution events and recoverable notifications
    # ------------------------------------------------------------------
    def record_execution_event(self, strategy_key: str, position_id,
                               event_type: str, candle_time: int, event_time: int,
                               price: float, quantity: float, fee: float,
                               cash_flow: float, realized_pnl=None,
                               reason: str = "", message: str = None) -> int:
        """Record an execution event and optionally its alert atomically."""
        conn = self._connect()
        cursor = conn.execute(
            "INSERT INTO execution_events (strategy_key, position_id, event_type, "
            "candle_time, event_time, price, quantity, fee, cash_flow, "
            "realized_pnl, reason, created_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (strategy_key, position_id, event_type, candle_time, event_time,
             price, quantity, fee, cash_flow, realized_pnl, reason, _now()),
        )
        event_id = cursor.lastrowid
        if message:
            conn.execute(
                "INSERT OR IGNORE INTO pending_notifications "
                "(event_id, message, created_at) VALUES (?, ?, ?)",
                (event_id, message, _now()),
            )
        conn.commit()
        conn.close()
        return event_id

    def queue_notification(self, event_id: int, message: str):
        conn = self._connect()
        conn.execute(
            "INSERT OR IGNORE INTO pending_notifications "
            "(event_id, message, created_at) VALUES (?, ?, ?)",
            (event_id, message, _now()),
        )
        conn.commit()
        conn.close()

    def get_pending_notifications(self, limit: int = 20) -> list:
        conn = self._connect()
        rows = conn.execute(
            "SELECT * FROM pending_notifications WHERE sent_at IS NULL "
            "ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
        return [dict(row) for row in rows]

    def mark_notification_sent(self, notification_id: int):
        conn = self._connect()
        conn.execute(
            "UPDATE pending_notifications SET sent_at = ?, last_error = '' WHERE id = ?",
            (_now(), notification_id),
        )
        conn.commit()
        conn.close()

    def mark_notification_failed(self, notification_id: int, error: str):
        conn = self._connect()
        conn.execute(
            "UPDATE pending_notifications SET attempts = attempts + 1, last_error = ? "
            "WHERE id = ?",
            (error[:500], notification_id),
        )
        conn.commit()
        conn.close()


class KrakenMeanReversion:
    def __init__(self, rsi_period: int = None, sma_period: int = None,
                 rsi_buy_below: int = None, rsi_exit_above: int = None,
                 interval: int = None):
        import config
        from indicators import calculate_rsi, calculate_sma

        self.rsi_period = rsi_period if rsi_period is not None else config.MR_RSI_PERIOD
        self.sma_period = sma_period if sma_period is not None else config.MR_SMA_PERIOD
        self.rsi_buy_below = rsi_buy_below if rsi_buy_below is not None else config.MR_RSI_BUY_BELOW
        self.rsi_exit_above = rsi_exit_above if rsi_exit_above is not None else config.MR_RSI_EXIT_ABOVE
        self.interval = interval if interval is not None else config.BASE_INTERVAL
        self._calculate_rsi = calculate_rsi
        self._calculate_sma = calculate_sma
        self.confidence = 0.0
        self.stop = None
        self.target = None

    def _get_ohlc_data(self, pair='XXBTZUSD', interval=None):
        from data import get_ohlc
        return get_ohlc(pair, interval or self.interval)

    def get_signal(self, pair='XXBTZUSD'):
        import config
        from risk import compute_stop_target

        ohlc = self._get_ohlc_data(pair)
        closes = ohlc.closes

        if len(closes) < self.sma_period + self.rsi_period:
            return "HOLD", 0.0, "Insufficient data"

        current_price = closes[-1]
        sma = self._calculate_sma(closes[-self.sma_period:], self.sma_period)
        rsi = self._calculate_rsi(closes, self.rsi_period)

        self.confidence = 0.0
        self.stop, self.target = compute_stop_target(
            current_price, None, "HOLD"
        )

        if current_price > sma:
            if rsi < self.rsi_buy_below:
                self.confidence = round(min(100.0, (self.rsi_buy_below - rsi) / self.rsi_buy_below * 100), 1)
                self.stop, self.target = compute_stop_target(current_price, self._atr(ohlc), "BUY")
                return "BUY", current_price, "RSI oversold in uptrend"
            elif rsi > self.rsi_exit_above:
                self.confidence = round(min(100.0, (rsi - self.rsi_exit_above) / (100 - self.rsi_exit_above) * 100), 1)
                self.stop, self.target = compute_stop_target(current_price, self._atr(ohlc), "SELL")
                return "TAKE PROFIT", current_price, "RSI overbought in uptrend"

        return "HOLD", current_price, "No signal"

    @staticmethod
    def _atr(ohlc):
        import config
        from indicators import calculate_atr
        atr = calculate_atr(ohlc.highs, ohlc.lows, ohlc.closes, config.ATR_PERIOD)
        return atr[-1] if atr else None
