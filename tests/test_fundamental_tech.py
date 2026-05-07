"""Tests for advisory/scorers/fundamental_tech.py"""
import pandas as pd
import numpy as np
import pytest

from advisory.scorers.fundamental_tech import FundamentalTechScorer


def _make_bars(n=250, pattern="uptrend"):
    """生成模拟日线数据。"""
    dates = pd.date_range(end="2026-03-20", periods=n, freq="B")
    np.random.seed(42)

    if pattern == "uptrend":
        close = np.linspace(100, 160, n)
    elif pattern == "downtrend":
        close = np.linspace(160, 90, n)
    elif pattern == "macd_cross":
        # 先跌再涨，使 MACD 产生金叉
        down = np.linspace(140, 110, n // 2)
        up = np.linspace(110, 145, n - n // 2)
        close = np.concatenate([down, up])
    else:
        close = 100 + np.cumsum(np.random.normal(0.05, 0.5, n))

    high = close * (1 + np.random.uniform(0.005, 0.015, n))
    low = close * (1 - np.random.uniform(0.005, 0.015, n))
    volume = np.random.randint(500_000, 1_500_000, n)

    return pd.DataFrame({
        "open": close * (1 + np.random.uniform(-0.003, 0.003, n)),
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }, index=dates)


GOOD_FUNDAMENTALS = {
    "revenue_growth": 0.25,
    "roe": 0.20,
    "profit_margin": 0.15,
    "pe_ratio": 22.0,
    "market_cap": 50e9,
}

BAD_FUNDAMENTALS = {
    "revenue_growth": -0.05,
    "roe": 0.05,
    "profit_margin": 0.03,
    "pe_ratio": 45.0,
    "market_cap": 5e9,
}


class TestFundamentalTechScorer:

    def test_name_property(self):
        scorer = FundamentalTechScorer({})
        assert scorer.name == "fundamental_tech"

    def test_insufficient_data(self):
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=50)
        result = scorer.score("AAPL", bars)
        assert result.signal == "NEUTRAL"
        assert "数据不足" in result.reason

    def test_strong_fundamentals_and_tech(self):
        """好基本面 + 上涨趋势 → 高分"""
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=250, pattern="uptrend")
        result = scorer.score("AAPL", bars, fundamentals=GOOD_FUNDAMENTALS)
        assert result.score > 0
        assert "营收" in result.reason or "ROE" in result.reason

    def test_good_fundamentals_bad_tech(self):
        """好基本面 + 下跌趋势 → 技术面分低"""
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=250, pattern="downtrend")
        result = scorer.score("AAPL", bars, fundamentals=GOOD_FUNDAMENTALS)
        # 下跌趋势中不应 BUY（除非基本面分极高）
        # 至少技术面不加 "价格>SMA200" 的分
        assert "价格>SMA200" not in result.reason

    def test_no_fundamentals(self):
        """fundamentals=None 时只算技术面"""
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=250, pattern="uptrend")
        result = scorer.score("AAPL", bars, fundamentals=None)
        assert "无基本面数据" in result.reason
        # 仍应有技术面得分
        assert result.score >= 0

    def test_sell_below_sma200(self):
        """持续跌破 SMA200 → SELL"""
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=250, pattern="downtrend")
        result = scorer.score("AAPL", bars)
        # 长期下跌中，价格会长期低于 SMA200
        assert result.signal in ("SELL", "NEUTRAL")

    def test_buy_signal_has_stops(self):
        """BUY 信号应包含入场/止损/止盈"""
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=250, pattern="uptrend")
        result = scorer.score("AAPL", bars, fundamentals=GOOD_FUNDAMENTALS)
        if result.signal == "BUY":
            assert result.entry_price is not None
            assert result.stop_loss is not None
            assert result.take_profit is not None

    def test_confidence_bounded(self):
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=250, pattern="uptrend")
        result = scorer.score("AAPL", bars, fundamentals=GOOD_FUNDAMENTALS)
        assert 0 <= result.confidence <= 1.0

    def test_fundamental_score_components(self):
        """验证各基本面条件独立计分"""
        scorer = FundamentalTechScorer({})
        bars = _make_bars(n=250, pattern="uptrend")

        # 只有营收增速
        partial = {"revenue_growth": 0.25}
        r1 = scorer.score("AAPL", bars, fundamentals=partial)

        # 全部好基本面
        r2 = scorer.score("AAPL", bars, fundamentals=GOOD_FUNDAMENTALS)
        assert r2.score >= r1.score
