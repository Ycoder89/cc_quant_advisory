"""
advisory/scorers/high52w_breakout.py — 策略B：52周新高突破评分

逻辑：价格接近52周高点 + 整理期确认 + 放量突破
"""
from __future__ import annotations

import pandas as pd

from advisory.scorers.base_scorer import BaseScorer, ScorerResult
from advisory.scorers import indicators as ind


class High52WBreakoutScorer(BaseScorer):

    @property
    def name(self) -> str:
        return "high52w_breakout"

    def score(
        self, symbol: str, daily_bars: pd.DataFrame,
        fundamentals: dict | None = None,
        market_regime: str | None = None,
    ) -> ScorerResult:
        p = self.params
        min_bars = max(p.get("lookback_weeks", 52) * 5, 252) + 10

        if len(daily_bars) < min_bars:
            return self._neutral_result(symbol, f"数据不足: {len(daily_bars)}<{min_bars}")

        close = daily_bars["close"]
        high = daily_bars["high"]
        low = daily_bars["low"]
        volume = daily_bars["volume"]

        last_close = close.iloc[-1]
        atr_val = ind.atr(daily_bars, p.get("atr_period", 14))
        last_atr = atr_val.iloc[-1]

        # 52周高点 (约252个交易日)
        # 排除最近 fresh_high_days 天：避免当日极端反弹（如+9.5%跳空）制造虚假"接近阻力位"信号
        lookback = p.get("lookback_weeks", 52) * 5
        fresh_days = p.get("fresh_high_days", 5)
        _hi_window = high.iloc[-lookback:-fresh_days] if len(high) > fresh_days else pd.Series(dtype=float)
        high_52w = _hi_window.max() if not _hi_window.empty else high.iloc[-lookback:].max()

        score = 0
        reasons = []

        # 检查持仓出场信号
        # 跌回整理区间下方
        consolidation_days = p.get("consolidation_days", 10)
        if len(close) >= consolidation_days + 5:
            consolidation_low = low.iloc[-(consolidation_days + 5):-1].min()
            if last_close < consolidation_low:
                return ScorerResult(
                    symbol=symbol, strategy=self.name, score=0,
                    signal="SELL", entry_price=None, stop_loss=None,
                    take_profit=None, confidence=0.7,
                    reason=f"跌回整理区间下方 (${consolidation_low:.2f})",
                )

        # 距52周高点距离
        dist_to_high = (high_52w - last_close) / high_52w if high_52w > 0 else 1
        near_high_pct = p.get("near_high_pct", 0.05)
        very_near_pct = p.get("very_near_pct", 0.02)

        if dist_to_high <= near_high_pct:
            score += 30
            reasons.append(f"距52周高点{dist_to_high:.1%}")
        if dist_to_high <= very_near_pct:
            score += 15
            reasons.append("即将突破")

        # 整理期检测：最近N日 ATR < 基准期 ATR × ratio
        # 用 ATR 对比 ATR（而非日内振幅 vs ATR），避免跳空大涨日 ATR 膨胀导致误判
        baseline_days = p.get("consolidation_baseline_days", 50)
        required_bars = consolidation_days + baseline_days
        if len(daily_bars) >= required_bars:
            recent_atr = atr_val.iloc[-consolidation_days:].mean()
            baseline_atr = atr_val.iloc[-(consolidation_days + baseline_days):-consolidation_days].mean()
            atr_ratio = p.get("consolidation_atr_ratio", 0.7)
            if baseline_atr > 0 and recent_atr < baseline_atr * atr_ratio:
                score += 20
                reasons.append(f"整理期≥{consolidation_days}日")

        # 突破量 > 1.5×均量
        avg_vol = volume.iloc[-20:].mean()
        vol_mult = p.get("breakout_vol_mult", 1.5)
        if avg_vol > 0 and volume.iloc[-1] > avg_vol * vol_mult:
            score += 15
            vol_ratio = volume.iloc[-1] / avg_vol
            reasons.append(f"放量突破({vol_ratio:.1f}×)")

        # 50日均线 > 200日均线
        sma50 = ind.sma(close, 50)
        sma200 = ind.sma(close, 200)
        if sma50.iloc[-1] > sma200.iloc[-1]:
            score += 10
            reasons.append("SMA50>SMA200")

        # RS vs SPY (需要 benchmark，这里简化为50日涨幅正)
        if len(close) >= 50 and close.iloc[-50] > 0 and close.iloc[-1] > close.iloc[-50]:
            ret_50d = close.iloc[-1] / close.iloc[-50] - 1
            if ret_50d > 0.05:  # 50日涨幅 > 5%
                score += 10
                reasons.append(f"相对强势(50日+{ret_50d:.1%})")

        # 确定信号
        signal = "NEUTRAL"
        entry_price = None
        stop_loss = None
        take_profit = None

        if score >= 60:
            signal = "BUY"
            entry_price = high_52w  # 突破确认价
            # 止损：整理区间低点下方 0.5×ATR
            if len(low) >= consolidation_days:
                consolidation_low = low.iloc[-consolidation_days:].min()
                stop_loss = consolidation_low - p.get("sl_atr_mult", 0.5) * last_atr
            else:
                stop_loss = last_close - 2 * last_atr
            # 兜底约束：止损不得低于入场价的 25%（防止近期大涨股票止损落入涨前区间）
            max_stop_pct = p.get("max_stop_pct", 0.25)
            min_stop = entry_price * (1 - max_stop_pct)
            if stop_loss < min_stop:
                stop_loss = last_close - 2 * last_atr
            take_profit = entry_price + p.get("tp_atr_mult", 4.0) * last_atr
        elif score >= 40:
            signal = "HOLD"

        return ScorerResult(
            symbol=symbol, strategy=self.name, score=score,
            signal=signal, entry_price=entry_price,
            stop_loss=stop_loss, take_profit=take_profit,
            confidence=min(score / 100, 1.0),
            reason=" | ".join(reasons) if reasons else "无信号",
        )
