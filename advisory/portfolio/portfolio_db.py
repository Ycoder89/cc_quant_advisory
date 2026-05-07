"""
advisory/portfolio/portfolio_db.py — Advisory 系统 SQLite 数据库层

管理 9 张表：positions, daily_scores, daily_equity, trade_log, fundamentals_cache,
           daily_prices, discovery_log, retro_log, market_pulse_log, daily_candidates_log
所有 SQL 使用参数化查询防注入。
"""
from __future__ import annotations

import logging
import sqlite3
from datetime import datetime, timedelta

logger = logging.getLogger(__name__)


class PortfolioDB:
    """Advisory 系统的 SQLite 数据库管理"""

    def __init__(self, db_path: str):
        self.db_path = db_path
        self._conn = sqlite3.connect(db_path)
        self._conn.row_factory = sqlite3.Row
        self._create_tables()

    def _create_tables(self):
        cur = self._conn.cursor()
        cur.executescript("""
            CREATE TABLE IF NOT EXISTS positions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                symbol TEXT NOT NULL,
                strategy TEXT NOT NULL,
                entry_date TEXT NOT NULL,
                entry_price REAL NOT NULL,
                initial_shares INTEGER NOT NULL,
                shares INTEGER NOT NULL,
                stop_loss REAL NOT NULL,
                take_profit REAL NOT NULL,
                exit_date TEXT,
                exit_price REAL,
                realized_pnl REAL,
                status TEXT DEFAULT 'OPEN',
                notes TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS daily_scores (
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                strategy TEXT NOT NULL,
                score REAL,
                signal TEXT,
                entry_price REAL,
                stop_loss REAL,
                take_profit REAL,
                confidence REAL,
                reason TEXT,
                PRIMARY KEY (date, symbol, strategy)
            );

            CREATE TABLE IF NOT EXISTS daily_equity (
                date TEXT PRIMARY KEY,
                total_equity REAL,
                cash REAL,
                positions_value REAL,
                daily_pnl REAL,
                cumulative_pnl REAL
            );

            CREATE TABLE IF NOT EXISTS trade_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                action TEXT NOT NULL,
                price REAL NOT NULL,
                shares INTEGER NOT NULL,
                strategy TEXT,
                reason TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS fundamentals_cache (
                symbol TEXT PRIMARY KEY,
                market_cap REAL,
                pe_ratio REAL,
                ps_ratio REAL,
                roe REAL,
                revenue_growth REAL,
                profit_margin REAL,
                sector TEXT,
                industry TEXT,
                updated_at TEXT
            );

            CREATE TABLE IF NOT EXISTS daily_prices (
                symbol TEXT NOT NULL,
                date TEXT NOT NULL,
                open REAL,
                high REAL,
                low REAL,
                close REAL,
                volume REAL,
                PRIMARY KEY (symbol, date)
            );

            CREATE TABLE IF NOT EXISTS discovery_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                reason TEXT,
                source TEXT DEFAULT 'dynamic',
                details TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS retro_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                prior_date TEXT,
                status TEXT,
                verdict TEXT,
                price_change_pct REAL
            );

            CREATE TABLE IF NOT EXISTS market_pulse_log (
                date TEXT PRIMARY KEY,
                signal TEXT,
                spy_close REAL,
                vix_close REAL,
                red_count INTEGER DEFAULT 0,
                yellow_count INTEGER DEFAULT 0
            );

            CREATE TABLE IF NOT EXISTS daily_candidates_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                sector TEXT,
                composite_score REAL,
                label TEXT
            );

            CREATE TABLE IF NOT EXISTS hypo_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                entry_date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                sector TEXT,
                entry_price REAL NOT NULL,
                stop_loss REAL NOT NULL,
                take_profit REAL NOT NULL,
                composite_score REAL,
                label TEXT,
                exit_date TEXT,
                exit_price REAL,
                exit_reason TEXT,
                r_multiple REAL,
                status TEXT DEFAULT 'OPEN',
                UNIQUE(entry_date, symbol)
            );
        """)
        # 迁移：为 daily_candidates_log 补充 entry_price/stop_loss/take_profit 字段
        for col, col_type in [
            ("entry_price", "REAL"),
            ("stop_loss",   "REAL"),
            ("take_profit", "REAL"),
        ]:
            try:
                self._conn.execute(
                    f"ALTER TABLE daily_candidates_log ADD COLUMN {col} {col_type}"
                )
            except Exception:
                pass  # 列已存在
        self._conn.commit()

    def list_tables(self) -> list[str]:
        cur = self._conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        return [row[0] for row in cur.fetchall()]

    # ── positions ─────────────────────────────────────────────
    def insert_position(
        self, symbol: str, strategy: str, entry_date: str,
        entry_price: float, initial_shares: int, shares: int,
        stop_loss: float, take_profit: float, notes: str = ""
    ) -> int:
        cur = self._conn.execute(
            """INSERT INTO positions
               (symbol, strategy, entry_date, entry_price, initial_shares,
                shares, stop_loss, take_profit, notes)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (symbol, strategy, entry_date, entry_price, initial_shares,
             shares, stop_loss, take_profit, notes)
        )
        self._conn.commit()
        return cur.lastrowid

    def get_open_positions(self) -> list[dict]:
        cur = self._conn.execute(
            "SELECT * FROM positions WHERE status = 'OPEN' ORDER BY entry_date"
        )
        return [dict(row) for row in cur.fetchall()]

    def get_position(self, pos_id: int) -> dict | None:
        cur = self._conn.execute("SELECT * FROM positions WHERE id = ?", (pos_id,))
        row = cur.fetchone()
        return dict(row) if row else None

    def get_positions_by_status(self, status: str) -> list[dict]:
        cur = self._conn.execute(
            "SELECT * FROM positions WHERE status = ? ORDER BY entry_date",
            (status,)
        )
        return [dict(row) for row in cur.fetchall()]

    def update_position_shares(self, pos_id: int, new_shares: int):
        self._conn.execute(
            "UPDATE positions SET shares = ? WHERE id = ?",
            (new_shares, pos_id)
        )
        self._conn.commit()

    def update_position_status(self, pos_id: int, status: str):
        self._conn.execute(
            "UPDATE positions SET status = ? WHERE id = ?",
            (status, pos_id)
        )
        self._conn.commit()

    def update_position_stop_loss(self, pos_id: int, new_stop: float):
        self._conn.execute(
            "UPDATE positions SET stop_loss = ? WHERE id = ?",
            (new_stop, pos_id)
        )
        self._conn.commit()

    def close_position(
        self, pos_id: int, exit_date: str, exit_price: float, realized_pnl: float
    ):
        self._conn.execute(
            """UPDATE positions
               SET status='CLOSED', exit_date=?, exit_price=?, realized_pnl=?
               WHERE id=?""",
            (exit_date, exit_price, realized_pnl, pos_id)
        )
        self._conn.commit()

    # ── trade_log ─────────────────────────────────────────────
    def insert_trade_log(
        self, date: str, symbol: str, action: str,
        price: float, shares: int, strategy: str = "", reason: str = ""
    ):
        self._conn.execute(
            """INSERT INTO trade_log (date, symbol, action, price, shares, strategy, reason)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (date, symbol, action, price, shares, strategy, reason)
        )
        self._conn.commit()

    def get_trade_log(
        self, symbol: str | None = None,
        start_date: str | None = None, end_date: str | None = None
    ) -> list[dict]:
        query = "SELECT * FROM trade_log WHERE 1=1"
        params: list = []
        if symbol:
            query += " AND symbol = ?"
            params.append(symbol)
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date, id"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    # ── daily_equity ──────────────────────────────────────────
    def upsert_daily_equity(
        self, date: str, total_equity: float, cash: float,
        positions_value: float, daily_pnl: float, cumulative_pnl: float
    ):
        self._conn.execute(
            """INSERT INTO daily_equity (date, total_equity, cash, positions_value, daily_pnl, cumulative_pnl)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(date) DO UPDATE SET
                 total_equity=excluded.total_equity, cash=excluded.cash,
                 positions_value=excluded.positions_value,
                 daily_pnl=excluded.daily_pnl, cumulative_pnl=excluded.cumulative_pnl""",
            (date, total_equity, cash, positions_value, daily_pnl, cumulative_pnl)
        )
        self._conn.commit()

    def get_daily_equity(self, date: str) -> dict | None:
        cur = self._conn.execute("SELECT * FROM daily_equity WHERE date = ?", (date,))
        row = cur.fetchone()
        return dict(row) if row else None

    def get_equity_history(
        self, start_date: str | None = None, end_date: str | None = None
    ) -> list[dict]:
        query = "SELECT * FROM daily_equity WHERE 1=1"
        params: list = []
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    # ── daily_scores ──────────────────────────────────────────
    def upsert_daily_score(
        self, date: str, symbol: str, strategy: str,
        score: float, signal: str, entry_price: float | None,
        stop_loss: float | None, take_profit: float | None,
        confidence: float, reason: str
    ):
        self._conn.execute(
            """INSERT INTO daily_scores
               (date, symbol, strategy, score, signal, entry_price, stop_loss, take_profit, confidence, reason)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(date, symbol, strategy) DO UPDATE SET
                 score=excluded.score, signal=excluded.signal,
                 entry_price=excluded.entry_price, stop_loss=excluded.stop_loss,
                 take_profit=excluded.take_profit, confidence=excluded.confidence,
                 reason=excluded.reason""",
            (date, symbol, strategy, score, signal, entry_price, stop_loss, take_profit, confidence, reason)
        )
        self._conn.commit()

    def get_daily_scores(self, date: str, symbol: str | None = None) -> list[dict]:
        query = "SELECT * FROM daily_scores WHERE date = ?"
        params: list = [date]
        if symbol:
            query += " AND symbol = ?"
            params.append(symbol)
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    def get_scores_history(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        symbol: str | None = None,
        strategy: str | None = None,
        strategies: list[str] | None = None,
        signal: str | None = None,
    ) -> list[dict]:
        """跨日期查询评分历史，用于时间序列分析

        Args:
            strategies: 多策略过滤（IN 查询），与 strategy 互斥，优先级更高
            signal:     按信号过滤（如 "BUY"）
        """
        query = "SELECT * FROM daily_scores WHERE 1=1"
        params: list = []
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        if symbol:
            query += " AND symbol = ?"
            params.append(symbol)
        if strategies:
            placeholders = ",".join("?" * len(strategies))
            query += f" AND strategy IN ({placeholders})"
            params.extend(strategies)
        elif strategy:
            query += " AND strategy = ?"
            params.append(strategy)
        if signal:
            query += " AND signal = ?"
            params.append(signal)
        query += " ORDER BY date, symbol, strategy"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    def get_all_scores_for_date(self, date: str) -> list[dict]:
        """获取某日全部评分（宽表查询用）"""
        cur = self._conn.execute(
            "SELECT * FROM daily_scores WHERE date = ? ORDER BY symbol, strategy",
            (date,)
        )
        return [dict(row) for row in cur.fetchall()]

    def cleanup_old_scores(self, retention_days: int = 180):
        cutoff = (datetime.now() - timedelta(days=retention_days)).strftime("%Y-%m-%d")
        self._conn.execute("DELETE FROM daily_scores WHERE date < ?", (cutoff,))
        self._conn.commit()

    # ── fundamentals_cache ────────────────────────────────────
    def upsert_fundamentals(self, symbol: str, data: dict):
        self._conn.execute(
            """INSERT INTO fundamentals_cache
               (symbol, market_cap, pe_ratio, ps_ratio, roe, revenue_growth,
                profit_margin, sector, industry, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(symbol) DO UPDATE SET
                 market_cap=excluded.market_cap, pe_ratio=excluded.pe_ratio,
                 ps_ratio=excluded.ps_ratio, roe=excluded.roe,
                 revenue_growth=excluded.revenue_growth,
                 profit_margin=excluded.profit_margin,
                 sector=excluded.sector, industry=excluded.industry,
                 updated_at=excluded.updated_at""",
            (symbol, data.get("market_cap"), data.get("pe_ratio"),
             data.get("ps_ratio"), data.get("roe"), data.get("revenue_growth"),
             data.get("profit_margin"), data.get("sector"), data.get("industry"),
             datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        )
        self._conn.commit()

    def get_fundamentals(self, symbol: str) -> dict | None:
        cur = self._conn.execute(
            "SELECT * FROM fundamentals_cache WHERE symbol = ?", (symbol,)
        )
        row = cur.fetchone()
        return dict(row) if row else None

    def get_all_fundamentals(self) -> dict[str, dict]:
        cur = self._conn.execute("SELECT * FROM fundamentals_cache")
        return {row["symbol"]: dict(row) for row in cur.fetchall()}

    # ── daily_prices ──────────────────────────────────────────
    def upsert_daily_price(
        self, symbol: str, date: str, open_: float, high: float,
        low: float, close: float, volume: float
    ):
        self._conn.execute(
            """INSERT INTO daily_prices (symbol, date, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(symbol, date) DO UPDATE SET
                 open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume""",
            (symbol, date, open_, high, low, close, volume)
        )
        self._conn.commit()

    def upsert_daily_prices_batch(self, rows: list[tuple]):
        """批量写入价格数据。rows: [(symbol, date, open, high, low, close, volume), ...]"""
        self._conn.executemany(
            """INSERT INTO daily_prices (symbol, date, open, high, low, close, volume)
               VALUES (?, ?, ?, ?, ?, ?, ?)
               ON CONFLICT(symbol, date) DO UPDATE SET
                 open=excluded.open, high=excluded.high, low=excluded.low,
                 close=excluded.close, volume=excluded.volume""",
            rows
        )
        self._conn.commit()

    def get_daily_prices(
        self, symbol: str, start_date: str | None = None, end_date: str | None = None
    ) -> list[dict]:
        query = "SELECT * FROM daily_prices WHERE symbol = ?"
        params: list = [symbol]
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    def get_latest_price_date(self, symbol: str) -> str | None:
        cur = self._conn.execute(
            "SELECT MAX(date) as max_date FROM daily_prices WHERE symbol = ?",
            (symbol,)
        )
        row = cur.fetchone()
        return row["max_date"] if row else None

    # ── discovery_log ─────────────────────────────────────────
    def insert_discovery(self, date: str, symbol: str, reason: str, source: str = "dynamic"):
        """记录一次动态发现"""
        self._conn.execute(
            "INSERT INTO discovery_log (date, symbol, reason, source) VALUES (?, ?, ?, ?)",
            (date, symbol, reason, source),
        )
        self._conn.commit()

    def get_discovery_log(self, days: int = 90) -> list[dict]:
        """获取最近 N 天的发现记录"""
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        cur = self._conn.execute(
            "SELECT date, symbol, reason, source FROM discovery_log WHERE date >= ? ORDER BY date",
            (cutoff,),
        )
        return [dict(row) for row in cur.fetchall()]

    # ── retro_log ─────────────────────────────────────────────
    def insert_retro_log(self, date: str, items: list) -> None:
        """保存当日回顾反思结果。先删旧数据再批量插入（幂等）。"""
        self._conn.execute("DELETE FROM retro_log WHERE date = ?", (date,))
        rows = []
        for item in items:
            rows.append((
                date,
                getattr(item, "symbol", ""),
                getattr(item, "prior_date", None),
                getattr(item, "status", ""),
                getattr(item, "verdict", ""),
                getattr(item, "price_change_pct", 0.0),
            ))
        if rows:
            self._conn.executemany(
                "INSERT INTO retro_log (date, symbol, prior_date, status, verdict, price_change_pct) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )
        self._conn.commit()

    def get_retro_log(
        self, start_date: str | None = None, end_date: str | None = None
    ) -> list[dict]:
        """查询回顾反思记录"""
        query = "SELECT * FROM retro_log WHERE 1=1"
        params: list = []
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date, symbol"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    # ── market_pulse_log ──────────────────────────────────────
    def upsert_market_pulse_log(
        self, date: str, signal: str,
        spy_close: float, vix_close: float,
        red_count: int = 0, yellow_count: int = 0,
    ) -> None:
        self._conn.execute(
            """INSERT INTO market_pulse_log (date, signal, spy_close, vix_close, red_count, yellow_count)
               VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT(date) DO UPDATE SET
                 signal=excluded.signal, spy_close=excluded.spy_close,
                 vix_close=excluded.vix_close, red_count=excluded.red_count,
                 yellow_count=excluded.yellow_count""",
            (date, signal, spy_close, vix_close, red_count, yellow_count),
        )
        self._conn.commit()

    def get_market_pulse_log(
        self, start_date: str | None = None, end_date: str | None = None
    ) -> list[dict]:
        query = "SELECT * FROM market_pulse_log WHERE 1=1"
        params: list = []
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    # ── daily_candidates_log ──────────────────────────────────
    def insert_daily_candidates(self, date: str, candidates: list[dict]) -> None:
        """保存当日推荐候选列表（幂等）。"""
        self._conn.execute("DELETE FROM daily_candidates_log WHERE date = ?", (date,))
        rows = [
            (date, c.get("symbol", ""), c.get("sector", ""),
             c.get("composite_score", 0.0), c.get("label", ""),
             c.get("entry_price"), c.get("stop_loss"), c.get("take_profit"))
            for c in candidates
        ]
        if rows:
            self._conn.executemany(
                "INSERT INTO daily_candidates_log "
                "(date, symbol, sector, composite_score, label, entry_price, stop_loss, take_profit) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        self._conn.commit()

    def get_daily_candidates(
        self, start_date: str | None = None, end_date: str | None = None
    ) -> list[dict]:
        query = "SELECT * FROM daily_candidates_log WHERE 1=1"
        params: list = []
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        query += " ORDER BY date, composite_score DESC"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    # ── hypo_trades ───────────────────────────────────────────
    def create_hypo_trade(
        self, entry_date: str, symbol: str, sector: str,
        entry_price: float, stop_loss: float, take_profit: float,
        composite_score: float = 0.0, label: str = "",
    ) -> bool:
        """创建假设入场记录。若同日同股票已存在则忽略。返回是否新建。"""
        try:
            self._conn.execute(
                """INSERT OR IGNORE INTO hypo_trades
                   (entry_date, symbol, sector, entry_price, stop_loss, take_profit,
                    composite_score, label, status)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'OPEN')""",
                (entry_date, symbol, sector, entry_price, stop_loss, take_profit,
                 composite_score, label),
            )
            self._conn.commit()
            return self._conn.execute(
                "SELECT changes()"
            ).fetchone()[0] > 0
        except Exception:
            return False

    def close_hypo_trade(
        self, trade_id: int, exit_date: str, exit_price: float,
        exit_reason: str, r_multiple: float,
    ) -> None:
        status = "PROFIT_TAKEN" if exit_reason == "PROFIT" else (
            "STOPPED" if exit_reason == "STOP" else "EXPIRED"
        )
        self._conn.execute(
            """UPDATE hypo_trades
               SET exit_date=?, exit_price=?, exit_reason=?, r_multiple=?, status=?
               WHERE id=?""",
            (exit_date, exit_price, exit_reason, r_multiple, status, trade_id),
        )
        self._conn.commit()

    def get_hypo_trades(
        self,
        status: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[dict]:
        """查询假设交易记录。status=None 查全部，status='OPEN' 查开仓中。
        日期过滤基于 entry_date。
        """
        query = "SELECT * FROM hypo_trades WHERE 1=1"
        params: list = []
        if status:
            query += " AND status = ?"
            params.append(status)
        if start_date:
            query += " AND entry_date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND entry_date <= ?"
            params.append(end_date)
        query += " ORDER BY entry_date DESC, symbol"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    def supersede_hypo_trade(self, trade_id: int) -> None:
        """将 OPEN 持仓标记为 SUPERSEDED（被新信号取代，保留历史记录）。"""
        self._conn.execute(
            "UPDATE hypo_trades SET status='SUPERSEDED' WHERE id=?",
            (trade_id,),
        )
        self._conn.commit()

    def get_closed_hypo_trades(
        self, exit_start: str | None = None, exit_end: str | None = None
    ) -> list[dict]:
        """查询已平仓记录（按 exit_date 过滤）。SUPERSEDED 记录不计入绩效统计。"""
        query = "SELECT * FROM hypo_trades WHERE status NOT IN ('OPEN', 'SUPERSEDED')"
        params: list = []
        if exit_start:
            query += " AND exit_date >= ?"
            params.append(exit_start)
        if exit_end:
            query += " AND exit_date <= ?"
            params.append(exit_end)
        query += " ORDER BY exit_date DESC, symbol"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]

    # ── utilities ─────────────────────────────────────────────
    def close(self):
        self._conn.close()
