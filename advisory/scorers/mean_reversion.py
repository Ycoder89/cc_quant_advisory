"""
advisory/scorers/mean_reversion.py — 策略C：均值回归评分

逻辑：RSI 超卖 + 布林带下轨 + SMA200 向上（不抄底下跌趋势）
"""
from __future__ import annotations

import pandas as pd

from advisory.scorers.base_scorer import BaseScorer, ScorerResult
from advisory.scorers import indicators as ind


class MeanReversionScorer(BaseScorer):

    @property
    def name(self) -> str:
        return "mean_reversion"

    def score(
        self, symbol: str, daily_bars: pd.DataFrame,
        fundamentals: dict | None = None,
        market_regime: str | None = None,
    ) -> ScorerResult:
        p = self.params
        min_bars = 210

        if len(daily_bars) < min_bars:
            return self._neutral_result(symbol, f"数据不足: {len(daily_bars)}<{min_bars}")

        close = daily_bars["close"]
        volume = daily_bars["volume"]

        last_close = close.iloc[-1]
        rsi_val = ind.rsi(close, p.get("rsi_period", 14))
        last_rsi = rsi_val.iloc[-1]
        bb_mid, bb_upper, bb_lower = ind.bollinger_bands(
            close, p.get("bb_period", 20), p.get("bb_std", 2.0)
        )
        sma200 = ind.sma(close, 200)
        atr_val = ind.atr(daily_bars, p.get("atr_period", 14))
        last_atr = atr_val.iloc[-1]

        score = 0
        reasons = []

        # 检查持仓出场信号
        # RSI 回升至 50 以上
        rsi_exit = p.get("rsi_exit", 50)
        if last_rsi >= rsi_exit and rsi_val.iloc[-2] < rsi_exit:
            return ScorerResult(
                symbol=symbol, strategy=self.name, score=0,
                signal="SELL", entry_price=None, stop_loss=None,
                take_profit=None, confidence=0.7,
                reason=f"RSI回升至{last_rsi:.1f}≥{rsi_exit} → 获利出场",
            )
        # 价格回到布林带中轨
        if last_close >= bb_mid.iloc[-1] and close.iloc[-2] < bb_mid.iloc[-2]:
            return ScorerResult(
                symbol=symbol, strategy=self.name, score=0,
                signal="SELL", entry_price=None, stop_loss=None,
                take_profit=None, confidence=0.6,
                reason="价格回到布林带中轨 → 获利出场",
            )

        # RSI 超卖
        rsi_oversold = p.get("rsi_oversold", 30)
        rsi_extreme = p.get("rsi_extreme", 20)
        if last_rsi <= rsi_oversold:
            score += p.get("rsi_oversold_score", 25)
            reasons.append(f"RSI={last_rsi:.1f}≤{rsi_oversold}")
        if last_rsi <= rsi_extreme:
            score += 10
            reasons.append("极度超卖")

        # RSI(2) 极端超卖
        rsi2_period = p.get("rsi2_period", 2)
        rsi2_extreme = p.get("rsi2_extreme", 10)
        rsi2_bonus = p.get("rsi2_bonus", 10)
        rsi2_val = ind.rsi(close, rsi2_period)
        if rsi2_val.iloc[-1] <= rsi2_extreme:
            score += rsi2_bonus
            reasons.append(f"RSI(2)={rsi2_val.iloc[-1]:.1f}≤{rsi2_extreme}")

        # 价格 ≤ 布林带下轨
        if last_close <= bb_lower.iloc[-1]:
            score += 25
            reasons.append("触及布林下轨")

        # 200日均线向上
        last_sma200 = sma200.iloc[-1]
        prev_sma200 = sma200.iloc[-5]
        if last_sma200 > prev_sma200:
            score += 15
            reasons.append("SMA200向上")
        elif last_close > last_sma200:
            # SMA200 向下但价格仍在其上方 → 半分
            half_score = p.get("sma200_above_half_score", 7)
            score += half_score
            reasons.append(f"SMA200向下但价格在上方(+{half_score})")
        else:
            reasons.append("SMA200向下(不抄底)")

        # 当日量 > 2×均量（恐慌抛售特征）
        avg_vol = volume.iloc[-20:].mean()
        vol_mult = p.get("vol_panic_mult", 2.0)
        if avg_vol > 0 and volume.iloc[-1] > avg_vol * vol_mult:
            score += 10
            vol_ratio = volume.iloc[-1] / avg_vol
            reasons.append(f"恐慌量({vol_ratio:.1f}×)")

        # 距200日均线 ≤ 10%
        if last_sma200 > 0:
            dist_sma200 = (last_sma200 - last_close) / last_sma200
            if 0 <= dist_sma200 <= 0.10:
                score += 10
                reasons.append(f"距SMA200 {dist_sma200:.1%}")

        # 市场状态非 CRISIS
        if market_regime and market_regime.upper() in ("PANIC", "CRISIS"):
            reasons.append("市场恐慌(不加分)")
        elif market_regime and market_regime.upper() == "TRENDING_UP":
            trending_bonus = p.get("regime_trending_up_bonus", 5)
            total_regime = 5 + trending_bonus  # 基础5分 + 上升趋势额外bonus
            score += total_regime
            reasons.append(f"市场上升趋势(+{total_regime})")
        else:
            score += 5
            reasons.append("市场状态正常")

        # 确定信号
        signal = "NEUTRAL"
        entry_price = None
        stop_loss = None
        take_profit = None

        buy_threshold = p.get("buy_threshold", 60)
        trigger_price = None
        if score >= buy_threshold:
            signal = "BUY"
            entry_price = last_close              # 收盘价（实际买入价）
            trigger_price = bb_lower.iloc[-1]     # 触发价（布林下轨）
            stop_loss = entry_price - p.get("sl_atr_mult", 2.0) * last_atr
            take_profit = bb_mid.iloc[-1]         # 布林中轨
        elif score >= 40:
            signal = "HOLD"

        return ScorerResult(
            symbol=symbol, strategy=self.name, score=score,
            signal=signal, entry_price=entry_price,
            stop_loss=stop_loss, take_profit=take_profit,
            confidence=min(score / 100, 1.0),
            reason=" | ".join(reasons) if reasons else "无信号",
            trigger_price=trigger_price,
        )
