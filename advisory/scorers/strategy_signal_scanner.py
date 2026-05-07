"""
advisory/scorers/strategy_signal_scanner.py — 策略信号检测器

轻量实时信号检测（非回测回放），用于每日盘后扫描。
  J2SignalDetector  : EMA8/21 金叉 → BUY
  N2M3SignalDetector: 回调突破结构高点 + 3R 出场 → BUY
  N5M3SignalDetector: N2M3 + trend_age≥4 + pct_from_52w<7.5% + rsi>55 → BUY（最终版）

两者均返回 SignalResult dataclass，不继承 BaseScorer。

最终版本条件（2026-04-19决策树分析确定）：
  N2M3-Final = N2M3 + VIX≤19 (在run_daily.py层面检查，scanner内计算attrs)
  N5M3-Final = N2M3 + trend_age_days≥4 + pct_from_52w_high<7.5% + rsi14>55
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from advisory.backtest.nd_signals import _atr, _ma, _detect_pullback, _entry_mode_b, ND_PARAMS
from advisory.scorers.indicators import rsi as _rsi

logger = logging.getLogger(__name__)


@dataclass
class SignalResult:
    signal: str          # "BUY" | "NEUTRAL"
    entry_price: float
    stop_loss: float
    take_profit: float   # J2 无固定TP时为 0.0
    reason: str
    rank_score: float = 0.0   # 排序分数（越高越优先展示）
    attrs: dict = field(default_factory=dict)  # 信号属性（trend_age, rsi14, pct_52w等）


class J2SignalDetector:
    """EMA8/21 金叉信号检测器（轻量版，与回测 signal_j2 参数一致）"""

    EMA_FAST = 8
    EMA_SLOW = 21
    MIN_BARS = 30

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
        if len(bars) < self.MIN_BARS:
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "数据不足")

        close = bars["close"]
        ema8 = close.ewm(span=self.EMA_FAST, adjust=False).mean()
        ema21 = close.ewm(span=self.EMA_SLOW, adjust=False).mean()

        # NaN 防御
        if (pd.isna(ema8.iloc[-1]) or pd.isna(ema21.iloc[-1])
                or pd.isna(ema8.iloc[-2]) or pd.isna(ema21.iloc[-2])
                or pd.isna(close.iloc[-1])):
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "EMA含NaN")

        # 金叉：今日 EMA8 > EMA21，昨日 EMA8 <= EMA21
        if not (ema8.iloc[-1] > ema21.iloc[-1] and ema8.iloc[-2] <= ema21.iloc[-2]):
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "无金叉")

        entry = float(close.iloc[-1])
        atr_series = _atr(bars, ND_PARAMS["atr_period"])
        atr_val = float(atr_series.iloc[-1]) if not pd.isna(atr_series.iloc[-1]) else entry * 0.02
        stop_loss = entry - 2.0 * atr_val

        # 量比：当日成交量 / 20日均量（量比越高，金叉可信度越高）
        vol = bars["volume"]
        avg_vol = vol.iloc[-20:].mean() if len(vol) >= 20 else vol.mean()
        vol_ratio = float(vol.iloc[-1] / avg_vol) if avg_vol > 0 else 1.0

        return SignalResult(
            signal="BUY",
            entry_price=round(entry, 2),
            stop_loss=round(stop_loss, 2),
            take_profit=0.0,
            reason=f"EMA{self.EMA_FAST}/{self.EMA_SLOW}金叉 量比{vol_ratio:.1f}x",
            rank_score=round(vol_ratio, 3),
        )


class N2M3SignalDetector:
    """N2M3：回调突破结构高点 + 固定3R出场（直接调用 nd_signals 函数）

    实时扫描模式与回测的区别：
      回测中 _entry_mode_b 要求 close[-2] <= structure_high（今天是第一天突破）
      实时扫描放宽为：突破发生在最近 BREAKOUT_WINDOW 天内即可，
      同时当前价格仍在结构高点上方、MA5>MA20。
      这样不会因为突破发生在2-3天前而漏报。
    """

    MIN_BARS = 40
    BREAKOUT_WINDOW = 5   # 允许突破发生在最近5日内

    def _scan_entry_b(self, bars: pd.DataFrame, pullback: dict) -> bool:
        """宽松版结构高点突破检查（仅用于实时扫描，不影响回测）"""
        p = ND_PARAMS
        if len(bars) < p["min_bars"]:
            return False

        close = bars["close"]
        ma5  = _ma(bars, p["ma_fast"])
        ma20 = _ma(bars, p["ma_slow"])

        if pd.isna(ma5.iloc[-1]) or pd.isna(ma20.iloc[-1]):
            return False

        # 计算结构高点（与 _entry_mode_b 相同逻辑）
        pb_idx = pullback["pullback_low_idx"]
        try:
            pb_pos = bars.index.get_loc(pb_idx)
        except KeyError:
            return False
        pre_start = max(pb_pos - 10, 0)
        if pre_start >= pb_pos:
            return False
        pre_window = bars.iloc[pre_start:pb_pos]
        if pre_window.empty:
            return False
        structure_high = pre_window["high"].max()

        # b1: 当前价格在结构高点上方
        b1 = bool(close.iloc[-1] > structure_high)
        # b2（宽松）: 最近 BREAKOUT_WINDOW 天内至少有一天在结构高点下方
        #   确保不是"久站在高点上方"的老信号，而是近期刚突破的
        lookback_w = min(self.BREAKOUT_WINDOW + 1, len(close))
        b2 = bool((close.iloc[-lookback_w:-1] <= structure_high).any())
        # b3: MA5 在 MA20 上方（趋势恢复）
        b3 = bool(ma5.iloc[-1] > ma20.iloc[-1])

        return b1 and b2 and b3

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
        if len(bars) < self.MIN_BARS:
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "数据不足")

        try:
            pullback = _detect_pullback(bars)
            if pullback is None:
                return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "无有效回调")

            if not self._scan_entry_b(bars, pullback):
                return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "回调存在但未突破结构高点")

            entry = float(bars["close"].iloc[-1])
            if pd.isna(entry):
                return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "收盘价NaN")

            atr_series = _atr(bars, ND_PARAMS["atr_period"])
            atr_val = float(atr_series.iloc[-1]) if not pd.isna(atr_series.iloc[-1]) else entry * 0.02

            sl_raw = (
                min(pullback["pullback_low"], pullback["ma20_at_low"])
                - ND_PARAMS["sl_buffer_atr"] * atr_val
            )
            sl = max(sl_raw, entry * 0.90)   # 10% 安全网
            tp = entry + ND_PARAMS["tp_r_multiple"] * (entry - sl)

            # 量比：突破日成交量 / 20日均量（越高突破越有效）
            vol = bars["volume"]
            avg_vol = vol.iloc[-20:].mean() if len(vol) >= 20 else vol.mean()
            vol_ratio = float(vol.iloc[-1] / avg_vol) if avg_vol > 0 else 1.0

            # RSI：反映突破时的动能状态（50-70 为健康区间）
            rsi_series = _rsi(bars["close"], period=14)
            rsi_val = float(rsi_series.iloc[-1]) if not pd.isna(rsi_series.iloc[-1]) else 50.0

            # 趋势龄：当前 MA5 连续在 MA20 上方的 bar 数
            ma5_s = _ma(bars, ND_PARAMS["ma_fast"])
            ma20_s = _ma(bars, ND_PARAMS["ma_slow"])
            above = (ma5_s > ma20_s).values
            trend_age = 0
            for v in above[::-1]:
                if v:
                    trend_age += 1
                else:
                    break

            # 距52周高点
            n52 = min(252, len(bars))
            high_52w = bars["high"].iloc[-n52:].max()
            pct_52w = float((high_52w - entry) / high_52w) if high_52w > 0 else 0.0

            attrs = {
                "trend_age": trend_age,
                "rsi14": round(rsi_val, 1),
                "pct_52w": round(pct_52w * 100, 1),   # 百分比，如 5.2 表示 -5.2%
                "vol_ratio": round(vol_ratio, 2),
            }

            return SignalResult(
                signal="BUY",
                entry_price=round(entry, 2),
                stop_loss=round(sl, 2),
                take_profit=round(tp, 2),
                reason=(
                    f"N2回调突破结构高点(近{self.BREAKOUT_WINDOW}日内) "
                    f"量比{vol_ratio:.1f}x RSI={rsi_val:.0f} 趋势龄{trend_age}d 52W-{pct_52w*100:.1f}%"
                ),
                rank_score=round(vol_ratio, 3),
                attrs=attrs,
            )
        except Exception as e:
            logger.warning(f"[N2M3] {symbol} 检测异常: {e}")
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, f"异常: {e}")


class N5M3SignalDetector(N2M3SignalDetector):
    """N5M3-Final：N2M3 基础上加三个过滤条件（2026-04-19决策树分析确定）

    过滤条件（基于扩展池273只，6015信号决策树分析）：
      1. trend_age_days ≥ 4   : MA5连续在MA20上方≥4根（趋势有持续性）
      2. pct_from_52w_high < 7.5%: 收盘价距52周高点不超7.5%（动量充足）
      3. rsi14 > 55            : RSI>55 确认上涨动量（+2.96pp额外提升）

    回测验证（扩展池273只）：
      N5M3（条件1+2）: Sharpe 0.85, MDD 13.52% vs N2M3基线 0.80/16.72%
      N5M3-Final（条件1+2+3）: 信号分析胜率 44.02% vs 基线 38.59%
    """

    MIN_TREND_AGE = 4
    MAX_PCT_FROM_52W = 0.075
    MIN_RSI = 55.0

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
        # 先调用父类检测基础 N2M3 信号
        base = super().detect(symbol, bars)
        if base.signal != "BUY":
            return base

        # 从 attrs 读取已计算的值
        trend_age = base.attrs.get("trend_age", 0)
        pct_52w = base.attrs.get("pct_52w", 99.0)   # 百分比形式
        rsi_val = base.attrs.get("rsi14", 0.0)

        # 条件1: trend_age ≥ 4
        if trend_age < self.MIN_TREND_AGE:
            return SignalResult(
                "NEUTRAL", base.entry_price, base.stop_loss, base.take_profit,
                f"N5M3过滤: 趋势龄{trend_age}d < {self.MIN_TREND_AGE}d",
            )

        # 条件2: pct_from_52w < 7.5%
        if pct_52w >= self.MAX_PCT_FROM_52W * 100:
            return SignalResult(
                "NEUTRAL", base.entry_price, base.stop_loss, base.take_profit,
                f"N5M3过滤: 距52W高点{pct_52w:.1f}% ≥ {self.MAX_PCT_FROM_52W*100:.0f}%",
            )

        # 条件3: rsi > 55
        if rsi_val <= self.MIN_RSI:
            return SignalResult(
                "NEUTRAL", base.entry_price, base.stop_loss, base.take_profit,
                f"N5M3过滤: RSI={rsi_val:.0f} ≤ {self.MIN_RSI}",
            )

        # 所有条件通过，返回增强信号
        return SignalResult(
            signal="BUY",
            entry_price=base.entry_price,
            stop_loss=base.stop_loss,
            take_profit=base.take_profit,
            reason=(
                f"N5M3-Final 趋势龄{trend_age}d 52W-{pct_52w:.1f}% RSI={rsi_val:.0f} "
                f"量比{base.attrs.get('vol_ratio', 0):.1f}x"
            ),
            rank_score=base.rank_score,
            attrs=base.attrs,
        )
