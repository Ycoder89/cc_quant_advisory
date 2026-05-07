"""
advisory/market_pulse/analyzer.py — 大盘预警系统 Market Pulse

三层分析框架：
  趋势层 (Trend)    : SPY / QQQ vs SMA50 / SMA200
  波动层 (Volatility): SPY ATR%、30日历史波动率
  恐慌层 (Fear)     : VIX 绝对值、VIX vs 20日均线

输出三档信号：
  🟢 GREEN  : 市场正常，Advisory / N2M3 按计划运行
  🟡 YELLOW : 出现压力信号，缩减规模、提高准入
  🔴 RED    : 熊市 / 崩盘状态，暂停新开仓

触发规则：
  RED（任一）:
    - SPY 收盘 < SMA200（确认熊市结构）
    - VIX > 30（市场极度恐慌）
    - SPY 5日收益 < -8%（闪崩检测）

  YELLOW（任一，且无 RED）:
    - SPY 收盘 < SMA50（趋势减弱）
    - VIX 在 [20, 30] 区间（恐慌升温）
    - VIX > 20日均值 × 1.5（VIX 急涨）
    - SPY 30日历史波动率（年化）> 25%（高波动环境）
    - SPY 5日收益 < -5%（短期急跌）

  GREEN：以上均无

数据来源（优先级）：
  SPY  : 调用方传入 spy_bars → advisory.db daily_prices → horse.db → yfinance
  QQQ  : advisory.db market_index_prices（自动增量更新）→ horse.db → yfinance
  VIX  : advisory.db market_index_prices（自动增量更新）→ horse.db → yfinance

  每次 analyze() 调用时，若 advisory.db 中 QQQ/VIX 数据不够新，
  会自动通过 yfinance 增量下载并持久化，避免每次都走网络。
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

HORSE_DB    = Path("D:/Python_Projects/cc_quant_horse/data/db/stocks_data.db")
ADVISORY_DB = Path("D:/Python_Projects/cc_quant_advisory/data/db/advisory.db")

# advisory.db 中存放大盘指数的专用表（与 daily_prices 结构相同）
INDEX_TABLE = "market_index_prices"

# 每种指数的 yfinance ticker 映射
_YF_TICKER = {
    "QQQ": "QQQ",
    "VIX": "^VIX",
    "SPY": "SPY",
}


# ─── 数据类 ──────────────────────────────────────────────────────────────────

@dataclass
class MarketPulseResult:
    """Market Pulse 分析结果"""
    as_of_date: str
    signal: str               # "GREEN" / "YELLOW" / "RED"

    # ── 趋势层 ─────────────────────────────────────────────────────────────
    spy_close: float = 0.0
    spy_sma50: float = 0.0
    spy_sma200: float = 0.0
    spy_vs_sma50_pct: float = 0.0    # (spy - sma50) / sma50，正=在均线上方
    spy_vs_sma200_pct: float = 0.0
    spy_5d_return: float = 0.0       # SPY 5日收益率

    qqq_close: float = 0.0
    qqq_sma50: float = 0.0
    qqq_sma200: float = 0.0
    qqq_vs_sma50_pct: float = 0.0
    qqq_vs_sma200_pct: float = 0.0
    qqq_5d_return: float = 0.0

    # ── 波动层 ─────────────────────────────────────────────────────────────
    spy_atr_pct: float = 0.0         # ATR(14) / close
    spy_hv30: float = 0.0            # 30日历史波动率（年化）

    # ── 恐慌层 ─────────────────────────────────────────────────────────────
    vix_close: float = 0.0
    vix_sma20: float = 0.0
    vix_vs_sma20_pct: float = 0.0    # (vix - sma20) / sma20

    # ── 触发清单 ────────────────────────────────────────────────────────────
    red_triggers: list[str] = field(default_factory=list)
    yellow_triggers: list[str] = field(default_factory=list)

    # ── 建议文本 ────────────────────────────────────────────────────────────
    advisory_text: str = ""

    @property
    def signal_emoji(self) -> str:
        return {"GREEN": "🟢", "YELLOW": "🟡", "RED": "🔴"}.get(self.signal, "⚪")

    @property
    def signal_cn(self) -> str:
        return {"GREEN": "正常", "YELLOW": "警示", "RED": "危险"}.get(self.signal, "未知")

    # 深色 header 背景色（白字可读）
    @property
    def signal_header_bg(self) -> str:
        return {"GREEN": "#196f3d", "YELLOW": "#9a6e09", "RED": "#922b21"}.get(self.signal, "#444")

    # 浅色 body 背景色
    @property
    def signal_body_bg(self) -> str:
        return {"GREEN": "#eafaf1", "YELLOW": "#fef9e7", "RED": "#fdedec"}.get(self.signal, "#f5f5f5")

    # 边框色
    @property
    def signal_border(self) -> str:
        return {"GREEN": "#1e8449", "YELLOW": "#b7770d", "RED": "#a93226"}.get(self.signal, "#888")


# ─── 本地缓存（advisory.db market_index_prices）───────────────────────────────

def _ensure_index_table():
    """确保 advisory.db 中存在 market_index_prices 表"""
    if not ADVISORY_DB.exists():
        return
    try:
        conn = sqlite3.connect(str(ADVISORY_DB))
        conn.execute("""
            CREATE TABLE IF NOT EXISTS market_index_prices (
                symbol TEXT NOT NULL,
                date   TEXT NOT NULL,
                open   REAL DEFAULT 0,
                high   REAL DEFAULT 0,
                low    REAL DEFAULT 0,
                close  REAL NOT NULL,
                volume REAL DEFAULT 0,
                PRIMARY KEY (symbol, date)
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_mip_symbol_date ON market_index_prices(symbol, date)")
        conn.commit()
        conn.close()
    except Exception as e:
        logger.debug(f"[MarketPulse] 创建 index 表失败: {e}")


def _get_latest_index_date(symbol: str) -> str | None:
    """从 advisory.db 查询 symbol 的最新日期"""
    if not ADVISORY_DB.exists():
        return None
    try:
        conn = sqlite3.connect(str(ADVISORY_DB))
        cur = conn.execute(
            f"SELECT MAX(date) FROM {INDEX_TABLE} WHERE symbol=?", (symbol,)
        )
        row = cur.fetchone()
        conn.close()
        return row[0] if row and row[0] else None
    except Exception:
        return None


def _save_index_bars(symbol: str, df: pd.DataFrame):
    """将 DataFrame 写入 advisory.db market_index_prices（upsert）"""
    if df.empty or not ADVISORY_DB.exists():
        return
    _ensure_index_table()
    rows = []
    for idx, row in df.iterrows():
        date_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
        try:
            import math
            c = float(row.get("Close", row.get("close", 0)))
            if math.isnan(c) or c <= 0:
                continue
            rows.append((
                symbol, date_str,
                float(row.get("Open",   row.get("open",   0)) or 0),
                float(row.get("High",   row.get("high",   0)) or 0),
                float(row.get("Low",    row.get("low",    0)) or 0),
                c,
                float(row.get("Volume", row.get("volume", 0)) or 0),
            ))
        except (ValueError, TypeError):
            continue
    if not rows:
        return
    try:
        conn = sqlite3.connect(str(ADVISORY_DB))
        conn.executemany(
            f"INSERT OR REPLACE INTO {INDEX_TABLE} "
            f"(symbol,date,open,high,low,close,volume) VALUES (?,?,?,?,?,?,?)",
            rows,
        )
        conn.commit()
        conn.close()
        logger.info(f"[MarketPulse] {symbol}: 保存 {len(rows)} 条到 {INDEX_TABLE}")
    except Exception as e:
        logger.warning(f"[MarketPulse] 保存 {symbol} 失败: {e}")


def _load_from_index_cache(symbol: str, as_of_date: str, lookback: int = 300) -> pd.DataFrame | None:
    """从 advisory.db market_index_prices 读取"""
    if not ADVISORY_DB.exists():
        return None
    try:
        from_date = (pd.Timestamp(as_of_date) - pd.Timedelta(days=lookback)).strftime("%Y-%m-%d")
        conn = sqlite3.connect(str(ADVISORY_DB))
        df = pd.read_sql_query(
            f"SELECT date, open, high, low, close, volume FROM {INDEX_TABLE} "
            f"WHERE symbol=? AND date>=? AND date<=? ORDER BY date",
            conn, params=(symbol, from_date, as_of_date),
        )
        conn.close()
        if df.empty:
            return None
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        return df
    except Exception as e:
        logger.debug(f"[MarketPulse] 读取缓存 {symbol} 失败: {e}")
        return None


def ensure_index_data(symbol: str, as_of_date: str, lookback_days: int = 400):
    """
    确保 advisory.db 中 symbol 的数据已更新到 as_of_date。
    若缺失或过期，自动通过 yfinance 增量下载并持久化。

    symbol:     存储键，如 "QQQ" / "VIX"
    as_of_date: 要求数据覆盖到的日期
    """
    _ensure_index_table()

    latest = _get_latest_index_date(symbol)
    target = pd.Timestamp(as_of_date)

    # 判断是否需要下载：若最新日期距 as_of_date 超过 3 个自然日，认为过期
    # （允许周末/美国节假日的空档）
    needs_update = True
    if latest:
        gap = (target - pd.Timestamp(latest)).days
        needs_update = gap > 3

    if not needs_update:
        return

    yf_ticker = _YF_TICKER.get(symbol, symbol)
    if latest:
        # 增量下载：从最新日期往后
        dl_start = latest
        logger.info(f"[MarketPulse] {symbol} 增量下载 {dl_start} → {as_of_date} (yf={yf_ticker})")
    else:
        # 全量下载
        dl_start = (target - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        logger.info(f"[MarketPulse] {symbol} 全量下载 {dl_start} → {as_of_date} (yf={yf_ticker})")

    try:
        import yfinance as yf
        end_str = (target + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        raw = yf.download(yf_ticker, start=dl_start, end=end_str,
                          progress=False, auto_adjust=True)
        if raw.empty:
            logger.warning(f"[MarketPulse] yfinance {yf_ticker} 返回空数据")
            return
        if isinstance(raw.columns, pd.MultiIndex):
            raw.columns = raw.columns.get_level_values(0)
        raw.index = pd.to_datetime(raw.index)
        if raw.index.tz is not None:
            raw.index = raw.index.tz_localize(None)
        _save_index_bars(symbol, raw)
    except Exception as e:
        logger.warning(f"[MarketPulse] 下载 {yf_ticker} 失败: {e}")


# ─── 辅助数据加载 ─────────────────────────────────────────────────────────────

def _load_from_horse_db(table: str, as_of_date: str, lookback: int = 300) -> pd.DataFrame | None:
    """从 cc_quant_horse 数据库读取日线数据（次级数据源）"""
    if not HORSE_DB.exists():
        return None
    try:
        from_date = (pd.Timestamp(as_of_date) - pd.Timedelta(days=lookback)).strftime("%Y-%m-%d")
        conn = sqlite3.connect(str(HORSE_DB))
        df = pd.read_sql_query(
            f'SELECT date, open, high, low, close, volume FROM "{table}" '
            f'WHERE date >= "{from_date}" AND date <= "{as_of_date} 23:59:59" '
            f'ORDER BY date',
            conn,
        )
        conn.close()
        if df.empty:
            return None
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        if df.index.tz is not None:
            df.index = df.index.tz_localize(None)
        # 检查数据是否够新（最后日期距 as_of_date <= 5 个自然日才认为有效）
        latest_ts = df.index[-1]
        gap = (pd.Timestamp(as_of_date) - latest_ts).days
        if gap > 5:
            logger.debug(f"[MarketPulse] horse.db {table} 最新={latest_ts.date()}, "
                         f"距{as_of_date}差{gap}天，数据过旧，跳过")
            return None
        return df
    except Exception as e:
        logger.debug(f"[MarketPulse] 读取 horse.db {table} 失败: {e}")
        return None


def _load_yfinance(ticker: str, as_of_date: str, lookback: int = 300) -> pd.DataFrame | None:
    """实时 yfinance 兜底（仅当本地缓存完全不可用时）"""
    try:
        import yfinance as yf
        from_date = (pd.Timestamp(as_of_date) - pd.Timedelta(days=lookback)).strftime("%Y-%m-%d")
        end_date = (pd.Timestamp(as_of_date) + pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        raw = yf.download(ticker, start=from_date, end=end_date,
                          progress=False, auto_adjust=True)
        if raw.empty:
            return None
        if isinstance(raw.columns, pd.MultiIndex):
            raw.columns = raw.columns.get_level_values(0)
        raw.columns = [c.lower() for c in raw.columns]
        raw.index = pd.to_datetime(raw.index)
        if raw.index.tz is not None:
            raw.index = raw.index.tz_localize(None)
        return raw.sort_index()
    except Exception as e:
        logger.debug(f"[MarketPulse] yfinance 实时 {ticker} 失败: {e}")
        return None


def _atr(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = bars["high"], bars["low"], bars["close"]
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def _hv(close: pd.Series, window: int = 30) -> float:
    """年化历史波动率（对数收益率标准差 × √252）"""
    log_ret = np.log(close / close.shift(1)).dropna()
    if len(log_ret) < window:
        return 0.0
    return float(log_ret.iloc[-window:].std() * np.sqrt(252))


# ─── 主分析器 ────────────────────────────────────────────────────────────────

class MarketPulseAnalyzer:
    """
    大盘预警分析器。

    用法（日报集成）：
        analyzer = MarketPulseAnalyzer()
        pulse = analyzer.analyze(run_date, spy_bars=all_bars.get("SPY"))
        # pulse.signal 是 "GREEN" / "YELLOW" / "RED"
    """

    # ── 信号阈值 ──────────────────────────────────────────────────────────
    RED_VIX          = 30.0
    RED_SPY_5D       = -0.08
    YELLOW_VIX_LOW   = 20.0
    YELLOW_VIX_HIGH  = 30.0
    YELLOW_VIX_SPIKE = 1.5
    YELLOW_HV30      = 0.25
    YELLOW_SPY_5D    = -0.05

    def __init__(self, thresholds: dict | None = None):
        if thresholds:
            for k, v in thresholds.items():
                if hasattr(self, k):
                    setattr(self, k, v)

    def analyze(
        self,
        as_of_date: str,
        spy_bars: pd.DataFrame | None = None,
    ) -> MarketPulseResult:
        """
        运行 Market Pulse 分析。

        Args:
            as_of_date: 分析日期（YYYY-MM-DD）
            spy_bars:   可选，已加载的 SPY 日线 DataFrame
                        若为 None 则自动从本地数据库加载

        Returns:
            MarketPulseResult
        """
        ts = pd.Timestamp(as_of_date)

        # ── 确保 QQQ / VIX 本地缓存是最新的 ──────────────────────────────
        try:
            ensure_index_data("QQQ", as_of_date)
        except Exception as e:
            logger.warning(f"[MarketPulse] QQQ 数据更新失败: {e}")
        try:
            ensure_index_data("VIX", as_of_date)
        except Exception as e:
            logger.warning(f"[MarketPulse] VIX 数据更新失败: {e}")

        # ── 加载 SPY ──────────────────────────────────────────────────────
        if spy_bars is None or spy_bars.empty:
            spy_bars = _load_from_horse_db("SPY_1_day", as_of_date)
            if spy_bars is None:
                spy_bars = _load_yfinance("SPY", as_of_date)
        else:
            spy_bars = spy_bars[spy_bars.index <= ts].copy()

        # ── 加载 QQQ：advisory.db 缓存 → horse.db → yfinance ──────────────
        qqq_bars = _load_from_index_cache("QQQ", as_of_date)
        if qqq_bars is None:
            qqq_bars = _load_from_horse_db("QQQ_1_day", as_of_date)
        if qqq_bars is None:
            qqq_bars = _load_yfinance("QQQ", as_of_date)

        # ── 加载 VIX：advisory.db 缓存 → horse.db → yfinance ──────────────
        vix_bars = _load_from_index_cache("VIX", as_of_date)
        if vix_bars is None:
            vix_bars = _load_from_horse_db("VIX_1_day", as_of_date)
        if vix_bars is None:
            vix_bars = _load_yfinance("^VIX", as_of_date)

        result = MarketPulseResult(as_of_date=as_of_date, signal="GREEN")

        # ── 趋势层：SPY ───────────────────────────────────────────────────
        if spy_bars is not None and len(spy_bars) >= 200:
            close = spy_bars["close"]
            result.spy_close     = float(close.iloc[-1])
            result.spy_sma50     = float(close.iloc[-50:].mean())
            result.spy_sma200    = float(close.iloc[-200:].mean())
            result.spy_vs_sma50_pct  = (result.spy_close - result.spy_sma50)  / result.spy_sma50
            result.spy_vs_sma200_pct = (result.spy_close - result.spy_sma200) / result.spy_sma200
            if len(close) >= 6:
                result.spy_5d_return = float(close.iloc[-1] / close.iloc[-6] - 1)
            if all(c in spy_bars.columns for c in ["high", "low"]):
                atr_series = _atr(spy_bars)
                result.spy_atr_pct = float(atr_series.iloc[-1] / result.spy_close)
            result.spy_hv30 = _hv(close, 30)

        # ── 趋势层：QQQ ───────────────────────────────────────────────────
        if qqq_bars is not None and len(qqq_bars) >= 50:
            qclose = qqq_bars["close"]
            result.qqq_close        = float(qclose.iloc[-1])
            result.qqq_sma50        = float(qclose.iloc[-50:].mean())
            result.qqq_vs_sma50_pct = (result.qqq_close - result.qqq_sma50) / result.qqq_sma50
            if len(qclose) >= 200:
                result.qqq_sma200        = float(qclose.iloc[-200:].mean())
                result.qqq_vs_sma200_pct = (result.qqq_close - result.qqq_sma200) / result.qqq_sma200
            if len(qclose) >= 6:
                result.qqq_5d_return = float(qclose.iloc[-1] / qclose.iloc[-6] - 1)

        # ── 恐慌层：VIX ───────────────────────────────────────────────────
        if vix_bars is not None and len(vix_bars) >= 20:
            vclose = vix_bars["close"]
            result.vix_close        = float(vclose.iloc[-1])
            result.vix_sma20        = float(vclose.iloc[-20:].mean())
            result.vix_vs_sma20_pct = (result.vix_close - result.vix_sma20) / result.vix_sma20

        # ── 信号判定 ──────────────────────────────────────────────────────
        red_triggers    = []
        yellow_triggers = []

        if result.spy_sma200 > 0 and result.spy_close < result.spy_sma200:
            red_triggers.append(
                f"SPY({result.spy_close:.1f}) < SMA200({result.spy_sma200:.1f}) — 确认熊市结构"
            )
        if result.vix_close > 0 and result.vix_close > self.RED_VIX:
            red_triggers.append(
                f"VIX({result.vix_close:.1f}) > {self.RED_VIX:.0f} — 市场极度恐慌"
            )
        if result.spy_5d_return < self.RED_SPY_5D:
            red_triggers.append(
                f"SPY 5日跌幅 {result.spy_5d_return:.1%} < {self.RED_SPY_5D:.0%} — 闪崩信号"
            )

        if not red_triggers:
            if result.spy_sma50 > 0 and result.spy_close < result.spy_sma50:
                yellow_triggers.append(
                    f"SPY({result.spy_close:.1f}) < SMA50({result.spy_sma50:.1f}) — 短期趋势减弱"
                )
            if (result.vix_close > 0
                    and self.YELLOW_VIX_LOW <= result.vix_close < self.YELLOW_VIX_HIGH):
                yellow_triggers.append(
                    f"VIX({result.vix_close:.1f}) 在 [{self.YELLOW_VIX_LOW:.0f},{self.YELLOW_VIX_HIGH:.0f}] — 恐慌升温"
                )
            if (result.vix_close > 0 and result.vix_sma20 > 0
                    and result.vix_close > result.vix_sma20 * self.YELLOW_VIX_SPIKE):
                yellow_triggers.append(
                    f"VIX({result.vix_close:.1f}) > SMA20({result.vix_sma20:.1f})×{self.YELLOW_VIX_SPIKE} — VIX 急涨"
                )
            if result.spy_hv30 > self.YELLOW_HV30:
                yellow_triggers.append(
                    f"SPY 30日波动率 {result.spy_hv30:.1%}(年化) > {self.YELLOW_HV30:.0%} — 高波动环境"
                )
            if (result.spy_5d_return != 0
                    and self.YELLOW_SPY_5D <= result.spy_5d_return < self.RED_SPY_5D):
                yellow_triggers.append(
                    f"SPY 5日跌幅 {result.spy_5d_return:.1%} < {self.YELLOW_SPY_5D:.0%} — 短期急跌"
                )

        result.red_triggers    = red_triggers
        result.yellow_triggers = yellow_triggers

        if red_triggers:
            result.signal = "RED"
        elif yellow_triggers:
            result.signal = "YELLOW"
        else:
            result.signal = "GREEN"

        result.advisory_text = _make_advisory(result)

        logger.info(
            f"[MarketPulse] {as_of_date} → {result.signal_emoji} {result.signal}  "
            f"SPY={result.spy_close:.1f}(+{result.spy_vs_sma50_pct:+.1%}SMA50 "
            f"{result.spy_vs_sma200_pct:+.1%}SMA200)  "
            f"VIX={result.vix_close:.1f}  HV30={result.spy_hv30:.1%}  "
            f"触发: {red_triggers + yellow_triggers or ['无']}"
        )
        return result


def _make_advisory(r: MarketPulseResult) -> str:
    if r.signal == "RED":
        return (
            "市场进入熊市 / 崩盘状态。"
            "建议：暂停所有 Advisory 新开仓 & N2M3 信号执行；"
            "对现有持仓收紧止损至 1×ATR 以内；"
            "等待 SPY 重返 SMA200 且 VIX 回落至 25 以下再恢复操作。"
        )
    if r.signal == "YELLOW":
        return (
            "市场出现压力信号，需谨慎。"
            "建议：将每笔风险仓位缩减至正常的 50%；"
            "提高 Advisory 综合分准入门槛（建议 ≥75 分）；"
            "N2M3 信号可执行但仓位减半；"
            "每日关注 VIX 走向，若再触发 RED 条件立即停仓。"
        )
    return (
        "市场状态正常，可按既定策略执行。"
        "Advisory 推荐和 N2M3 信号均可正常参考；"
        "保持常规仓位管理（每笔 1.5% 风险）。"
    )
