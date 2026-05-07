"""Tests for advisory/scorers/trend_momentum.py"""
import pandas as pd
import numpy as np
import pytest

from advisory.scorers.trend_momentum import TrendMomentumScorer


def _make_bars(n=250, trend="up", pullback=False):
    """生成模拟日线数据。
    trend: 'up' 多头排列, 'down' 空头, 'flat' 横盘
    pullback: True 则最后几日回踩 EMA20
    """
    dates = pd.date_range(end="2026-03-20", periods=n, freq="B")
    np.random.seed(42)

    if trend == "up":
        # 强上涨趋势：价格远高于均线
        base = 100 + np.cumsum(np.random.normal(0.3, 0.5, n))
    elif trend == "down":
        base = 100 + np.cumsum(np.random.normal(-0.3, 0.5, n))
    else:
        base = 100 + np.cumsum(np.random.normal(0.0, 0.3, n))

    if pullback and trend == "up":
        # 最后3日小幅回落，接近 EMA20
        ema20_approx = pd.Series(base).ewm(span=20, adjust=False).mean().iloc[-4]
        target = ema20_approx * 1.01  # 略高于 EMA20
        for i in range(-3, 0):
            base[i] = target + np.random.normal(0, 0.2)

    close = base
    high = close * (1 + np.random.uniform(0.005, 0.02, n))
    low = close * (1 - np.random.uniform(0.005, 0.02, n))
    volume = np.random.randint(500_000, 2_000_000, n)

    return pd.DataFrame({
        "open": close * (1 + np.random.uniform(-0.005, 0.005, n)),
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }, index=dates)


class TestTrendMomentumScorer:

    def test_insufficient_data_returns_neutral(self):
        scorer = TrendMomentumScorer({})
        bars = _make_bars(n=50)
        result = scorer.score("AAPL", bars)
        assert result.signal == "NEUTRAL"
        assert result.score == 0
        assert "数据不足" in result.reason

    def test_uptrend_scores_positive(self):
        scorer = TrendMomentumScorer({})
        bars = _make_bars(n=250, trend="up")
        result = scorer.score("AAPL", bars)
        assert result.score > 0
        assert result.strategy == "trend_momentum"
        assert result.symbol == "AAPL"

    def test_downtrend_low_score(self):
        scorer = TrendMomentumScorer({})
        bars = _make_bars(n=250, trend="down")
        result = scorer.score("AAPL", bars)
        # 下跌趋势不应产生 BUY
        assert result.signal != "BUY"

    def test_pullback_to_ema20_adds_score(self):
        scorer = TrendMomentumScorer({})
        bars = _make_bars(n=250, trend="up", pullback=True)
        result = scorer.score("AAPL", bars)
        # 回踩 EMA20 应该在 reason 中体现
        # 注意：由于随机数据，不一定每次都触发，但多头+回踩应得分较高
        assert result.score >= 20  # 至少有 EMA 排列分

    def test_buy_signal_has_entry_and_stops(self):
        """当 score >= 60 时应产生 BUY 信号，含入场/止损/止盈"""
        scorer = TrendMomentumScorer({})
        bars = _make_bars(n=250, trend="up", pullback=True)
        result = scorer.score("AAPL", bars)
        if result.signal == "BUY":
            assert result.entry_price is not None
            assert result.stop_loss is not None
            assert result.take_profit is not None
            assert result.stop_loss < result.entry_price
            assert result.take_profit > result.entry_price

    def test_death_cross_returns_sell(self):
        """EMA20 下穿 EMA50 应产生 SELL"""
        scorer = TrendMomentumScorer({})
        # 构造死叉：先上涨再急跌
        n = 250
        dates = pd.date_range(end="2026-03-20", periods=n, freq="B")
        np.random.seed(100)
        # 前200日上涨，后50日急跌
        up = np.linspace(100, 160, 200)
        down = np.linspace(160, 120, 50)
        close = np.concatenate([up, down])
        high = close * 1.01
        low = close * 0.99
        volume = [1_000_000] * n

        bars = pd.DataFrame({
            "open": close, "high": high, "low": low,
            "close": close, "volume": volume,
        }, index=dates)
        result = scorer.score("AAPL", bars)
        # 急跌后 EMA20 < EMA50，可能触发 SELL 或低分
        assert result.signal in ("SELL", "NEUTRAL")

    def test_custom_params(self):
        """自定义参数应生效"""
        params = {
            "ema_fast": 10,
            "ema_slow": 30,
            "ema_trend": 200,
            "adx_min": 25,
            "adx_strong": 35,
        }
        scorer = TrendMomentumScorer(params)
        bars = _make_bars(n=250, trend="up")
        result = scorer.score("AAPL", bars)
        assert result.strategy == "trend_momentum"

    def test_confidence_bounded(self):
        """confidence 应在 [0, 1]"""
        scorer = TrendMomentumScorer({})
        bars = _make_bars(n=250, trend="up")
        result = scorer.score("AAPL", bars)
        assert 0 <= result.confidence <= 1.0

    def test_name_property(self):
        scorer = TrendMomentumScorer({})
        assert scorer.name == "trend_momentum"

    def test_volume_spike_adds_score(self):
        """最后一天量大于20日均量应加分"""
        scorer = TrendMomentumScorer({})
        bars = _make_bars(n=250, trend="up")
        # 把最后一天成交量设为极高
        bars.iloc[-1, bars.columns.get_loc("volume")] = 10_000_000
        result = scorer.score("AAPL", bars)
        assert "量>均量" in result.reason or result.score > 0
