"""
advisory/scorers/trend_momentum.py — 策略A：趋势动量评分

逻辑：EMA 多头排列 + ADX 趋势确认 + 回踩 EMA20 入场
"""
from __future__ import annotations

import pandas as pd

from advisory.scorers.base_scorer import BaseScorer, ScorerResult
from advisory.scorers import indicators as ind


class TrendMomentumScorer(BaseScorer):

    @property
    def name(self) -> str:
        return "trend_momentum"

    def score(
        self, symbol: str, daily_bars: pd.DataFrame,
        fundamentals: dict | None = None,
        market_regime: str | None = None,
    ) -> ScorerResult:
        p = self.params
        min_bars = max(p.get("ema_trend", 200), 200) + 10

        if len(daily_bars) < min_bars:
            return self._neutral_result(symbol, f"数据不足: {len(daily_bars)}<{min_bars}")

        close = daily_bars["close"]
        ema_fast = ind.ema(close, p.get("ema_fast", 20))
        ema_slow = ind.ema(close, p.get("ema_slow", 50))
        ema_trend = ind.ema(close, p.get("ema_trend", 200))
        adx_val = ind.adx(daily_bars, p.get("adx_period", 14))
        atr_val = ind.atr(daily_bars, p.get("atr_period", 14))

        plus_di_val, minus_di_val = ind.directional_index(daily_bars, p.get("adx_period", 14))

        last_close = close.iloc[-1]
        last_ema_fast = ema_fast.iloc[-1]
        last_ema_slow = ema_slow.iloc[-1]
        last_ema_trend = ema_trend.iloc[-1]
        last_adx = adx_val.iloc[-1]
        last_atr = atr_val.iloc[-1]
        last_plus_di  = plus_di_val.iloc[-1]
        last_minus_di = minus_di_val.iloc[-1]

        score = 0
        reasons = []

        # 检查是否持仓出场信号
        # EMA20 下穿 EMA50
        if ema_fast.iloc[-1] < ema_slow.iloc[-1] and ema_fast.iloc[-2] >= ema_slow.iloc[-2]:
            return ScorerResult(
                symbol=symbol, strategy=self.name, score=0,
                signal="SELL", entry_price=None, stop_loss=None,
                take_profit=None, confidence=0.8,
                reason="EMA20 下穿 EMA50 → 死叉",
            )

        # 价格跌破 EMA50 超过 2 日
        below_ema50_days = 0
        for i in range(-1, max(-4, -len(close)), -1):
            if close.iloc[i] < ema_slow.iloc[i]:
                below_ema50_days += 1
        if below_ema50_days >= 2 and last_close < last_ema_slow:
            return ScorerResult(
                symbol=symbol, strategy=self.name, score=0,
                signal="SELL", entry_price=None, stop_loss=None,
                take_profit=None, confidence=0.7,
                reason=f"价格跌破 EMA50 超过 {below_ema50_days} 日",
            )

        # EMA 多头排列: EMA20 > EMA50 > EMA200
        if last_ema_fast > last_ema_slow > last_ema_trend:
            score += 30
            reasons.append("EMA多头排列")

        # ADX — 只有 +DI > -DI（上涨趋势确认）时才加分
        # 若 -DI > +DI，说明 ADX 反映的是下跌趋势强度，不适合作为买入依据
        adx_min = p.get("adx_min", 20)
        adx_strong = p.get("adx_strong", 30)
        uptrend_confirmed = (
            not pd.isna(last_plus_di)
            and not pd.isna(last_minus_di)
            and last_plus_di > last_minus_di
        )
        if last_adx >= adx_min and uptrend_confirmed:
            score += 20
            reasons.append(f"ADX={last_adx:.1f}(↑{last_plus_di:.0f}/↓{last_minus_di:.0f})")
        if last_adx >= adx_strong and uptrend_confirmed:
            score += 10
            reasons.append("强趋势")

        # 回踩 EMA20
        pullback_pct = p.get("pullback_pct", 0.03)
        dist_to_ema = (last_close - last_ema_fast) / last_ema_fast if last_ema_fast > 0 else 1
        if 0 <= dist_to_ema <= pullback_pct:
            score += 25
            reasons.append(f"回踩EMA20({dist_to_ema:.1%})")

        # 成交量
        vol = daily_bars["volume"]
        avg_vol = vol.iloc[-20:].mean()
        if avg_vol > 0 and vol.iloc[-1] > avg_vol:
            score += 10
            reasons.append("量>均量")

        # 50日涨幅
        if len(close) >= 50 and close.iloc[-1] > close.iloc[-50]:
            score += 5
            reasons.append("50日上涨")

        # 确定信号
        signal = "NEUTRAL"
        entry_price = None
        stop_loss = None
        take_profit = None

        if score >= 60:
            signal = "BUY"
            entry_price = last_ema_fast
            # EMA50 作为结构支撑，止损设在其下方 sl_atr_mult×ATR
            ema50_stop = last_ema_slow - p.get("sl_atr_mult", 1.0) * last_atr
            # 备用：入场价下方 2×ATR（当 EMA50 过低或过远时更合理）
            entry_stop = entry_price - 2.0 * last_atr
            # 取较高者（距离入场较近的止损）
            stop_candidate = max(ema50_stop, entry_stop)
            # 底价保护：止损最多允许偏离入场价 max_stop_pct
            max_stop_pct = p.get("max_stop_pct", 0.12)
            stop_loss = max(stop_candidate, entry_price * (1 - max_stop_pct))
            take_profit = entry_price + p.get("tp_atr_mult", 3.0) * last_atr
        elif score >= 40:
            signal = "HOLD"

        return ScorerResult(
            symbol=symbol, strategy=self.name, score=score,
            signal=signal, entry_price=entry_price,
            stop_loss=stop_loss, take_profit=take_profit,
            confidence=min(score / 100, 1.0),
            reason=" | ".join(reasons) if reasons else "无信号",
        )
