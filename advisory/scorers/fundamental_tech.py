"""
advisory/scorers/fundamental_tech.py — 策略D：基本面+技术复合评分

逻辑：基本面筛选(0-50) + 技术面择时(0-50)
"""
from __future__ import annotations

import pandas as pd

from advisory.scorers.base_scorer import BaseScorer, ScorerResult
from advisory.scorers import indicators as ind


class FundamentalTechScorer(BaseScorer):

    @property
    def name(self) -> str:
        return "fundamental_tech"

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
        sma200 = ind.sma(close, 200)
        last_sma200 = sma200.iloc[-1]
        atr_val = ind.atr(daily_bars, p.get("atr_period", 14))
        last_atr = atr_val.iloc[-1]

        score = 0
        reasons = []

        # 检查持仓出场信号
        # 价格跌破 SMA200 超过 5 日
        below_sma200_days = 0
        for i in range(-1, max(-7, -len(close)), -1):
            if close.iloc[i] < sma200.iloc[i]:
                below_sma200_days += 1
        if below_sma200_days >= 5 and last_close < last_sma200:
            return ScorerResult(
                symbol=symbol, strategy=self.name, score=0,
                signal="SELL", entry_price=None, stop_loss=None,
                take_profit=None, confidence=0.7,
                reason=f"价格跌破SMA200超过{below_sma200_days}日",
            )

        # ===== 第一步：基本面筛选 (0-50) =====
        fund_score = 0
        if fundamentals:
            # 营收增速 > 10%
            rev_growth = fundamentals.get("revenue_growth")
            if rev_growth is not None and rev_growth > p.get("min_rev_growth", 0.10):
                fund_score += 15
                reasons.append(f"营收+{rev_growth:.0%}")

            # ROE > 15%
            roe = fundamentals.get("roe")
            if roe is not None and roe > p.get("min_roe", 0.15):
                fund_score += 10
                reasons.append(f"ROE={roe:.0%}")

            # 利润率 > 10%
            margin = fundamentals.get("profit_margin")
            if margin is not None and margin > p.get("min_margin", 0.10):
                fund_score += 10
                reasons.append(f"利润率{margin:.0%}")

            # PE < 30
            pe = fundamentals.get("pe_ratio")
            if pe is not None and 0 < pe < p.get("max_pe", 30):
                fund_score += 10
                reasons.append(f"PE={pe:.1f}")

            # 市值 > $20B
            mcap = fundamentals.get("market_cap")
            if mcap is not None and mcap > p.get("min_market_cap", 20e9):
                fund_score += 5
                reasons.append("大市值")
        else:
            reasons.append("无基本面数据")

        score += fund_score

        # ===== 第二步：技术面择时 (0-50) =====
        tech_score = 0

        # 价格 > 200日均线
        if last_close > last_sma200:
            tech_score += 15
            reasons.append("价格>SMA200")

        # MACD 金叉
        macd_line, signal_line, histogram = ind.macd(
            close, p.get("macd_fast", 12), p.get("macd_slow", 26), p.get("macd_signal", 9)
        )
        if (macd_line.iloc[-1] > signal_line.iloc[-1] and
                macd_line.iloc[-2] <= signal_line.iloc[-2]):
            tech_score += 15
            reasons.append("MACD金叉")
        elif macd_line.iloc[-1] > signal_line.iloc[-1]:
            tech_score += 5
            reasons.append("MACD多头")

        # 成交量趋势向上：近10日均量 > 前10日均量
        if len(volume) >= 20:
            recent_vol = volume.iloc[-10:].mean()
            prev_vol = volume.iloc[-20:-10].mean()
            if prev_vol > 0 and recent_vol > prev_vol * 1.1:
                tech_score += 10
                reasons.append("量能趋增")

        # 近20日相对强度 > SPY（简化为20日涨幅 > 0）
        if len(close) >= 20 and close.iloc[-20] > 0:
            ret_20d = close.iloc[-1] / close.iloc[-20] - 1
            if ret_20d > 0:
                tech_score += 10
                reasons.append(f"20日+{ret_20d:.1%}")

        score += tech_score

        # 确定信号
        signal = "NEUTRAL"
        entry_price = None
        stop_loss = None
        take_profit = None

        buy_threshold = p.get("buy_threshold", 60)
        hold_threshold = p.get("hold_threshold", 40)
        if score >= buy_threshold:
            signal = "BUY"
            entry_price = last_close
            stop_loss = last_sma200 - p.get("sl_atr_mult", 1.0) * last_atr
            take_profit = entry_price + p.get("tp_atr_mult", 3.0) * last_atr
        elif score >= hold_threshold:
            signal = "HOLD"

        return ScorerResult(
            symbol=symbol, strategy=self.name, score=score,
            signal=signal, entry_price=entry_price,
            stop_loss=stop_loss, take_profit=take_profit,
            confidence=min(score / 100, 1.0),
            reason=" | ".join(reasons) if reasons else "无信号",
        )
