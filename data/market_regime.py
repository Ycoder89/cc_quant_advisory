"""
data/market_regime.py — 市场状态分类器（Market Regime Classifier）

每个交易日收盘后计算次日的市场状态，供策略在 on_session_start() 查询。

状态定义（MarketRegime）：
  TRENDING_UP    SPY > SMA20 且 ADX >= adx_trend_threshold → 上升趋势
                 适用：ORB做多✅，TrendMomentum✅；均值回归❌
  TRENDING_DOWN  SPY < SMA20 且 ADX >= adx_trend_threshold → 下降趋势
                 适用：ORB减半或跳过；均值回归❌；止损放宽
  RANGING        ADX < adx_range_threshold，VIX < vix_high_threshold → 震荡
                 适用：VWAP均值回归✅，SwingRevert✅；ORB信号弱❌
  HIGH_VOL       VIX >= vix_high_threshold（默认25）→ 高波动期
                 适用：收紧仓位；均值回归谨慎；VIX恐慌回归待命
  PANIC          VIX >= vix_panic_threshold（默认35）且日涨幅 >= panic_vix_jump_pct → 恐慌
                 适用：停止所有开仓；仅 VIX恐慌回归策略启动

用法：
    from data.market_regime import MarketRegimeClassifier, MarketRegime

    clf = MarketRegimeClassifier(
        stocks_db_path="data/db/stocks_data.db",
        futures_db_path="data/db/futures_data.db",
    )
    # 计算每日状态，返回 {date_str: regime_str}
    regimes = clf.compute(start="2025-01-01", end="2026-03-01")

    # 获取"当日 → 前日状态"映射（供策略 on_session_start 使用）
    prev_map = clf.prev_day_map(regimes)
    # prev_map["2025-03-15"] → "RANGING"（前日的市场状态）

    # 分布统计
    clf.print_summary(regimes)

架构规则：
  - 本模块只做数据处理，不含任何策略逻辑
  - 不依赖 ib_insync
  - 所有阈值参数可通过构造函数自定义，也可从 YAML 读取
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# MarketRegime 常量（字符串枚举，兼容 YAML 配置）
# ---------------------------------------------------------------------------

class MarketRegime:
    """市场状态常量（不用 Enum，方便 YAML 直接写字符串）"""
    TRENDING_UP   = "TRENDING_UP"
    TRENDING_DOWN = "TRENDING_DOWN"
    RANGING       = "RANGING"
    HIGH_VOL      = "HIGH_VOL"
    PANIC         = "PANIC"
    UNKNOWN       = "UNKNOWN"   # 数据不足时

    # 策略适配建议（供外部查询）
    STRATEGY_FIT: dict[str, dict[str, str]] = {
        TRENDING_UP: {
            "orb":         "full",      # 全力做多
            "vwap_revert": "skip",      # 趋势日均值回归失效
            "swing_revert":"skip",      # 同上
            "trend_momentum": "full",   # 顺势
            "high_52w":    "full",      # 顺势
            "vix_reversion":"skip",     # 非恐慌日
        },
        TRENDING_DOWN: {
            "orb":         "skip",      # long_only模式无做空，跳过
            "vwap_revert": "skip",
            "swing_revert":"skip",      # 不接下跌刀
            "trend_momentum": "skip",   # 平仓等待
            "high_52w":    "skip",      # 不追高位
            "vix_reversion":"watch",    # 关注VIX是否触发
        },
        RANGING: {
            "orb":         "skip",      # 震荡日假突破多
            "vwap_revert": "full",      # 最佳均值回归环境
            "swing_revert":"full",      # 最佳均值回归环境
            "trend_momentum": "skip",   # 无趋势
            "high_52w":    "skip",      # 无动量
            "vix_reversion":"skip",
        },
        HIGH_VOL: {
            "orb":         "half",      # 仓位减半，止损放宽
            "vwap_revert": "half",      # 减半，VIX过滤已处理大部分
            "swing_revert":"skip",      # 高波动均值回归失效
            "trend_momentum": "half",
            "high_52w":    "half",
            "vix_reversion":"watch",    # VIX高位，关注恐慌信号
        },
        PANIC: {
            "orb":         "skip",
            "vwap_revert": "skip",
            "swing_revert":"skip",
            "trend_momentum": "skip",
            "high_52w":    "skip",
            "vix_reversion":"full",     # 唯一推荐运行的策略
        },
    }

    @classmethod
    def get_fit(cls, regime: str, strategy_type: str) -> str:
        """查询特定市场状态下策略的适配建议（full/half/skip/watch）"""
        return cls.STRATEGY_FIT.get(regime, {}).get(strategy_type, "unknown")


# ---------------------------------------------------------------------------
# 分类器
# ---------------------------------------------------------------------------

@dataclass
class MarketRegimeClassifier:
    """
    市场状态分类器。

    使用 SPY 日线（价格 + ADX）+ VIX 日线（收盘价 + 日变化幅度）
    分类每个交易日的市场状态。

    参数（全部有合理默认值，可从外部覆盖）：
        stocks_db_path:       stocks_data.db 路径
        futures_db_path:      futures_data.db 路径（暂未使用，预留扩展）
        sma_period:           SPY SMA 周期（默认20日）
        adx_period:           ADX 计算周期（默认14日）
        adx_trend_threshold:  ADX 趋势阈值（默认25）
        adx_range_threshold:  ADX 震荡阈值（默认20）
        vix_high_threshold:   VIX 高波动阈值（默认25）
        vix_panic_threshold:  VIX 恐慌阈值（默认35）
        panic_vix_jump_pct:   VIX 恐慌日最小单日涨幅%（默认15%）
        spy_table:            SPY 日线表名（默认 SPY_1_day）
        vix_table:            VIX 日线表名（默认 VIX_1_day）
    """
    stocks_db_path:       str   = "data/db/stocks_data.db"
    futures_db_path:      str   = "data/db/futures_data.db"
    sma_period:           int   = 20
    adx_period:           int   = 14
    adx_trend_threshold:  float = 25.0
    adx_range_threshold:  float = 20.0
    vix_high_threshold:   float = 25.0
    vix_panic_threshold:  float = 35.0
    panic_vix_jump_pct:   float = 15.0
    spy_table:            str   = "SPY_1_day"
    vix_table:            str   = "VIX_1_day"

    def compute(
        self,
        start: str,
        end: Optional[str] = None,
    ) -> dict[str, str]:
        """
        计算指定区间每个交易日的市场状态。

        Returns:
            dict[str, str] — 键为 "YYYY-MM-DD"，值为 MarketRegime 常量字符串
            注意：每条记录表示"该日的市场状态"（基于前日数据计算）
        """
        spy_rows = self._load_spy(start, end)
        vix_map  = self._load_vix(start, end)

        if len(spy_rows) < self.sma_period + self.adx_period * 2 + 2:
            logger.warning(
                "[MarketRegime] SPY 数据不足（%d行），建议提前扩大 start 日期",
                len(spy_rows),
            )

        # 计算 SPY 的 SMA 和 ADX 序列
        dates  = [r[0][:10] for r in spy_rows]
        closes = [float(r[4]) for r in spy_rows]    # OHLCV → close=r[4]
        highs  = [float(r[2]) for r in spy_rows]
        lows   = [float(r[3]) for r in spy_rows]

        sma_series = self._calc_sma(closes, self.sma_period)
        adx_series = self._calc_adx(highs, lows, closes, self.adx_period)

        regimes: dict[str, str] = {}

        for i, date_str in enumerate(dates):
            # 过滤 start 之前的预热数据
            if date_str < start[:10]:
                continue
            if end and date_str > end[:10]:
                break

            spy_close = closes[i]
            sma       = sma_series[i]
            adx       = adx_series[i]
            # VIX：当日收盘（用于判断状态，与 VWAP 的"前日VIX"含义不同）
            vix_today = vix_map.get(date_str)

            regimes[date_str] = self._classify(
                date_str, spy_close, sma, adx, vix_today, vix_map, i, dates
            )

        logger.info(
            "[MarketRegime] 计算完成：%d 天（%s ~ %s）",
            len(regimes),
            min(regimes.keys()) if regimes else "N/A",
            max(regimes.keys()) if regimes else "N/A",
        )
        return regimes

    def compute_from_dataframes(
        self,
        spy_df,
        vix_df,
        start: str,
        end: Optional[str] = None,
    ) -> dict[str, str]:
        """
        从内存中的 DataFrame 计算每个交易日的市场状态（供 advisory 回测使用）。

        参数:
            spy_df:  SPY 日线 DataFrame，index 为日期，列含 open/high/low/close/volume
            vix_df:  VIX 日线 DataFrame，index 为日期，列含 close（或 Close）
            start:   计算起始日期（含）"YYYY-MM-DD"
            end:     计算结束日期（含）"YYYY-MM-DD"，None 表示不限

        Returns:
            dict[str, str] — 键为 "YYYY-MM-DD"，值为 MarketRegime 常量字符串
        """
        import datetime as _dt
        import pandas as _pd

        # 将 spy_df 转换为与 _load_spy() 相同格式的行列表
        # 格式：(date_str, open, high, low, close, volume)
        spy_rows = []
        for idx, row in spy_df.iterrows():
            # 支持 DatetimeIndex 和字符串 Index
            date_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
            try:
                open_  = float(row.get("open",  row.get("Open",  0)))
                high   = float(row.get("high",  row.get("High",  0)))
                low    = float(row.get("low",   row.get("Low",   0)))
                close  = float(row.get("close", row.get("Close", 0)))
                volume = float(row.get("volume", row.get("Volume", 0)))
                spy_rows.append((date_str, open_, high, low, close, volume))
            except (TypeError, ValueError):
                continue

        # 按日期排序（含预热数据）
        spy_rows.sort(key=lambda r: r[0])

        # 构建 vix_map: {date_str: vix_close}（含预热数据）
        vix_map: dict[str, float] = {}
        for idx, row in vix_df.iterrows():
            date_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
            try:
                close_val = row.get("close", row.get("Close", None))
                if close_val is not None:
                    vix_map[date_str] = float(close_val)
            except (TypeError, ValueError):
                continue

        if len(spy_rows) < self.sma_period + self.adx_period * 2 + 2:
            logger.warning(
                "[MarketRegime] compute_from_dataframes: SPY 数据不足（%d行），"
                "建议提前扩大起始日期",
                len(spy_rows),
            )

        # 计算 SMA 和 ADX 序列
        dates  = [r[0][:10] for r in spy_rows]
        closes = [float(r[4]) for r in spy_rows]
        highs  = [float(r[2]) for r in spy_rows]
        lows   = [float(r[3]) for r in spy_rows]

        sma_series = self._calc_sma(closes, self.sma_period)
        adx_series = self._calc_adx(highs, lows, closes, self.adx_period)

        regimes: dict[str, str] = {}
        start_str = start[:10]
        end_str   = end[:10] if end else None

        for i, date_str in enumerate(dates):
            if date_str < start_str:
                continue
            if end_str and date_str > end_str:
                break

            spy_close = closes[i]
            sma       = sma_series[i]
            adx       = adx_series[i]
            vix_today = vix_map.get(date_str)

            regimes[date_str] = self._classify(
                date_str, spy_close, sma, adx, vix_today, vix_map, i, dates
            )

        logger.info(
            "[MarketRegime] compute_from_dataframes 完成：%d 天（%s ~ %s）",
            len(regimes),
            min(regimes.keys()) if regimes else "N/A",
            max(regimes.keys()) if regimes else "N/A",
        )
        return regimes

    def prev_day_map(self, regimes: dict[str, str]) -> dict[str, str]:
        """
        将 {date: regime} 转换为 {today: prev_day_regime}，
        供策略在 on_session_start(date_str) 中查询前一日的市场状态。

        示例：
            regimes = {"2025-03-13": "RANGING", "2025-03-14": "HIGH_VOL"}
            prev_map["2025-03-14"] → "RANGING"（前日是震荡）
        """
        sorted_dates = sorted(regimes.keys())
        result: dict[str, str] = {}
        for i in range(1, len(sorted_dates)):
            today = sorted_dates[i]
            prev  = sorted_dates[i - 1]
            result[today] = regimes[prev]
        return result

    def print_summary(self, regimes: dict[str, str]) -> None:
        """打印市场状态分布统计"""
        from collections import Counter
        counts = Counter(regimes.values())
        total  = len(regimes)
        print("\n=== 市场状态分布 ===")
        for regime in [
            MarketRegime.TRENDING_UP, MarketRegime.TRENDING_DOWN,
            MarketRegime.RANGING, MarketRegime.HIGH_VOL, MarketRegime.PANIC,
            MarketRegime.UNKNOWN
        ]:
            cnt = counts.get(regime, 0)
            pct = cnt / total * 100 if total > 0 else 0
            bar = "█" * int(pct / 2)
            print(f"  {regime:<15} {cnt:4d}天  {pct:5.1f}%  {bar}")
        print(f"  {'合计':<15} {total:4d}天")

    # ------------------------------------------------------------------
    # 内部方法
    # ------------------------------------------------------------------

    def _classify(
        self,
        date_str: str,
        spy_close: float,
        sma: Optional[float],
        adx: Optional[float],
        vix_today: Optional[float],
        vix_map: dict[str, float],
        idx: int,
        dates: list[str],
    ) -> str:
        """核心分类逻辑（单日）"""

        # --- 1. 数据不足：无法分类 ---
        if sma is None or adx is None:
            return MarketRegime.UNKNOWN

        # --- 2. VIX 恐慌检测（优先级最高）---
        if vix_today is not None and vix_today >= self.vix_panic_threshold:
            # 检查当日 VIX 涨幅（与前日比较）
            if idx > 0:
                prev_date = dates[idx - 1]
                vix_prev  = vix_map.get(prev_date)
                if vix_prev and vix_prev > 0:
                    vix_jump_pct = (vix_today - vix_prev) / vix_prev * 100
                    if vix_jump_pct >= self.panic_vix_jump_pct:
                        return MarketRegime.PANIC

        # --- 3. 高波动（VIX >= high_threshold）---
        if vix_today is not None and vix_today >= self.vix_high_threshold:
            return MarketRegime.HIGH_VOL

        # --- 4. 强趋势（ADX >= trend_threshold）---
        if adx >= self.adx_trend_threshold:
            if spy_close > sma:
                return MarketRegime.TRENDING_UP
            else:
                return MarketRegime.TRENDING_DOWN

        # --- 5. 震荡（ADX < range_threshold）---
        if adx < self.adx_range_threshold:
            return MarketRegime.RANGING

        # --- 6. 中间状态：ADX 在 [range, trend) 之间，用 SPY vs SMA 决定 ---
        if spy_close > sma:
            return MarketRegime.TRENDING_UP
        else:
            return MarketRegime.TRENDING_DOWN

    # ------------------------------------------------------------------
    # 数据加载
    # ------------------------------------------------------------------

    def _load_spy(self, start: str, end: Optional[str]) -> list:
        """加载 SPY 日线（带预热窗口，确保 SMA/ADX 有足够数据）"""
        # 向前多取 60 个交易日用于预热（约3个月）
        import datetime
        start_dt  = datetime.date.fromisoformat(start[:10])
        warmup_dt = start_dt - datetime.timedelta(days=90)
        warmup_str = warmup_dt.isoformat()

        conn = sqlite3.connect(self.stocks_db_path)
        cur  = conn.cursor()
        try:
            query = (
                f'SELECT date, open, high, low, close, volume '
                f'FROM "{self.spy_table}" '
                f'WHERE date >= ? '
            )
            params = [warmup_str]
            if end:
                query += "AND date <= ? "
                params.append(end)
            query += "ORDER BY date ASC"
            cur.execute(query, params)
            rows = cur.fetchall()
        finally:
            conn.close()

        logger.info(
            "[MarketRegime] SPY 日线加载：%d 行（含预热）", len(rows)
        )
        return rows

    def _load_vix(self, start: str, end: Optional[str]) -> dict[str, float]:
        """
        加载 VIX 日线，返回 {date_str: vix_close}。
        包含预热窗口数据，便于前后日比较。
        """
        import datetime
        start_dt  = datetime.date.fromisoformat(start[:10])
        warmup_dt = start_dt - datetime.timedelta(days=90)
        warmup_str = warmup_dt.isoformat()

        conn = sqlite3.connect(self.stocks_db_path)
        cur  = conn.cursor()
        try:
            query = (
                f'SELECT date, close FROM "{self.vix_table}" '
                f'WHERE date >= ? '
            )
            params = [warmup_str]
            if end:
                query += "AND date <= ? "
                params.append(end)
            query += "ORDER BY date ASC"
            cur.execute(query, params)
            rows = cur.fetchall()
        finally:
            conn.close()

        result = {r[0][:10]: float(r[1]) for r in rows}
        logger.info("[MarketRegime] VIX 日线加载：%d 行", len(result))
        return result

    # ------------------------------------------------------------------
    # 技术指标（纯 Python，无外部依赖）
    # ------------------------------------------------------------------

    @staticmethod
    def _calc_sma(values: list[float], period: int) -> list[Optional[float]]:
        """简单移动平均，前 period-1 个值为 None"""
        result: list[Optional[float]] = []
        for i in range(len(values)):
            if i < period - 1:
                result.append(None)
            else:
                result.append(sum(values[i - period + 1: i + 1]) / period)
        return result

    @staticmethod
    def _calc_adx(
        highs: list[float],
        lows: list[float],
        closes: list[float],
        period: int = 14,
    ) -> list[Optional[float]]:
        """
        Wilder ADX（与 run_vwap_optimize.py 中的 _calc_adx 逻辑一致）。
        前 2*period 个值为 None。
        """
        n = len(closes)
        if n < 2:
            return [None] * n

        tr_list, plus_dm, minus_dm = [], [], []
        for i in range(1, n):
            h, l, pc = highs[i], lows[i], closes[i - 1]
            tr = max(h - l, abs(h - pc), abs(l - pc))
            tr_list.append(tr)
            up   = highs[i] - highs[i - 1]
            down = lows[i - 1] - lows[i]
            plus_dm.append(up   if up > down and up > 0   else 0.0)
            minus_dm.append(down if down > up and down > 0 else 0.0)

        def wilder_smooth(data: list[float], p: int) -> list[Optional[float]]:
            result_s: list[Optional[float]] = [None] * p
            s = sum(data[:p])
            result_s.append(s)
            for v in data[p:]:
                s = s - s / p + v
                result_s.append(s)
            return result_s

        atr_s  = wilder_smooth(tr_list,  period)
        pdi_s  = wilder_smooth(plus_dm,  period)
        mdi_s  = wilder_smooth(minus_dm, period)

        dx_list: list[Optional[float]] = []
        for a, p_, m in zip(atr_s, pdi_s, mdi_s):
            if a is None or a == 0:
                dx_list.append(None)
            else:
                pdi = 100 * p_ / a
                mdi = 100 * m  / a
                s   = pdi + mdi
                dx_list.append(100 * abs(pdi - mdi) / s if s > 0 else 0.0)

        valid_dx = [v for v in dx_list if v is not None]
        if len(valid_dx) < period:
            return [None] * n

        # DX → ADX：使用标准 Wilder EMA（取值在 [0,100]）。
        # 注意：wilder_smooth() 的公式是 s = s - s/p + v（累积和版本），
        #       适用于 TR/+DM/-DM（因为比值 pdi=pdm/atr 中 p 因子相消）。
        # 但 DX 是已归一化的 [0,100] 值，必须用标准 EMA 公式：
        #       s = s - s/p + v/p （即 s = s * (p-1)/p + v/p）
        # 初始值为前 period 个 DX 的均值。
        adx_result: list[Optional[float]] = [None] * period
        s_adx = sum(valid_dx[:period]) / period   # 初始 ADX = 前 period 个 DX 的均值
        adx_result.append(s_adx)
        for v in valid_dx[period:]:
            s_adx = s_adx - s_adx / period + v / period   # 标准 Wilder EMA
            adx_result.append(s_adx)

        # 补齐前缀 None，使输出与原始数据等长
        prefix_none_count = n - len(adx_result)
        return [None] * prefix_none_count + adx_result


# ---------------------------------------------------------------------------
# 便捷函数（供脚本直接调用）
# ---------------------------------------------------------------------------

def load_regime_prev_day_map(
    stocks_db_path: str,
    start: str,
    end: Optional[str] = None,
    **kwargs,
) -> dict[str, str]:
    """
    一行代码获取"当日 → 前日市场状态"映射，供策略 on_session_start() 使用。

    用法：
        regime_map = load_regime_prev_day_map(
            "data/db/stocks_data.db", "2025-01-01", "2026-01-01"
        )
        # on_session_start(date_str) 中：
        regime = regime_map.get(date_str, MarketRegime.UNKNOWN)
    """
    clf = MarketRegimeClassifier(stocks_db_path=stocks_db_path, **kwargs)
    regimes = clf.compute(start=start, end=end)
    return clf.prev_day_map(regimes)
