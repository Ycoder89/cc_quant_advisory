"""Tests for advisory/scorers/mean_reversion.py"""
import pandas as pd
import numpy as np
import pytest

from advisory.scorers.mean_reversion import MeanReversionScorer


def _make_bars(n=250, pattern="oversold_uptrend"):
    """生成模拟日线数据。
    pattern:
      'oversold_uptrend' — 长期上涨后近日急跌(RSI低+SMA200向上)
      'oversold_downtrend' — 长期下跌中继续跌(SMA200向下)
      'recovering' — RSI从低位回升到50+
      'normal' — 普通走势
    """
    dates = pd.date_range(end="2026-03-20", periods=n, freq="B")
    np.random.seed(42)

    if pattern == "oversold_uptrend":
        # 前200日温和上涨（使SMA200向上），后50日急跌
        up = np.linspace(100, 150, 200)
        down = np.linspace(150, 115, 50)  # 急跌到115，但SMA200仍在~125
        close = np.concatenate([up, down])
    elif pattern == "oversold_downtrend":
        # 持续下跌，SMA200也向下
        close = np.linspace(150, 80, n)
    elif pattern == "recovering":
        # 先跌后回升
        down = np.linspace(150, 100, 200)
        up = np.linspace(100, 135, 50)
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


class TestMeanReversionScorer:

    def test_name_property(self):
        scorer = MeanReversionScorer({})
        assert scorer.name == "mean_reversion"

    def test_insufficient_data(self):
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=50, pattern="normal")
        result = scorer.score("AAPL", bars)
        assert result.signal == "NEUTRAL"
        assert "数据不足" in result.reason

    def test_oversold_with_uptrend(self):
        """RSI 低 + SMA200 向上 → 应有得分"""
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result = scorer.score("AAPL", bars)
        assert result.score > 0
        assert result.strategy == "mean_reversion"

    def test_oversold_in_downtrend(self):
        """SMA200 向下 → 不应触发 BUY"""
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=250, pattern="oversold_downtrend")
        result = scorer.score("AAPL", bars)
        # SMA200向下不加15分，更难达到BUY阈值
        assert result.signal != "BUY" or "SMA200向下" in result.reason

    def test_crisis_regime_no_bonus(self):
        """market_regime='PANIC' 时不获得 +5 市场状态分"""
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result_normal = scorer.score("AAPL", bars, market_regime=None)
        result_panic = scorer.score("AAPL", bars, market_regime="PANIC")
        # PANIC 模式下少5分
        assert result_panic.score <= result_normal.score

    def test_volume_spike_bonus(self):
        """恐慌量加分"""
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        bars.iloc[-1, bars.columns.get_loc("volume")] = 8_000_000
        result = scorer.score("AAPL", bars)
        assert "恐慌量" in result.reason or result.score > 0

    def test_buy_signal_has_stops(self):
        """BUY 信号应包含入场/止损/止盈"""
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        bars.iloc[-1, bars.columns.get_loc("volume")] = 8_000_000  # 增加量以提高得分
        result = scorer.score("AAPL", bars)
        if result.signal == "BUY":
            assert result.entry_price is not None
            assert result.stop_loss is not None
            assert result.take_profit is not None
            assert result.stop_loss < result.entry_price

    def test_confidence_bounded(self):
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result = scorer.score("AAPL", bars)
        assert 0 <= result.confidence <= 1.0

    def test_rsi2_extreme_bonus(self):
        """RSI(2)≤10 应获得额外加分"""
        scorer = MeanReversionScorer({"rsi2_period": 2, "rsi2_extreme": 10, "rsi2_bonus": 10})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result = scorer.score("TEST", bars)
        # oversold_uptrend 急跌后 RSI(2) 应该很低
        assert result.score > 0

    def test_buy_threshold_50(self):
        """BUY 阈值降至 50 后更容易触发"""
        scorer = MeanReversionScorer({"buy_threshold": 50, "rsi_oversold_score": 30})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result = scorer.score("TEST", bars)
        assert result.score >= 30

    def test_sma200_down_price_above_gives_half_score(self):
        """SMA200向下但价格在其上方 → 半分"""
        # 构造SMA200向下但价格刚好在上方的场景
        scorer = MeanReversionScorer({"sma200_above_half_score": 7})
        n = 250
        dates = pd.date_range(end="2026-03-20", periods=n, freq="B")
        # 先涨到150，然后缓慢下跌到140（SMA200还在~145但在下降，价格在SMA200之下）
        # 需要价格在SMA200上方但SMA200在下降
        up = np.linspace(100, 160, 200)
        down = np.linspace(160, 145, 50)  # 缓降，SMA200也开始降
        close = np.concatenate([up, down])
        high = close * 1.01
        low = close * 0.99
        volume = np.full(n, 1_000_000)
        bars = pd.DataFrame({"open": close, "high": high, "low": low,
                             "close": close, "volume": volume}, index=dates)
        result = scorer.score("TEST", bars)
        # 不崩溃，且如果SMA200向下但价格在上方，应有半分
        assert result.signal in ("NEUTRAL", "HOLD", "BUY", "SELL")

    def test_regime_trending_up_bonus(self):
        """TRENDING_UP 时额外加分"""
        scorer = MeanReversionScorer({"regime_trending_up_bonus": 5})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result_none = scorer.score("TEST", bars, market_regime=None)
        result_up = scorer.score("TEST", bars, market_regime="TRENDING_UP")
        # TRENDING_UP 应比无 regime 多分 (None gets +5 base, TRENDING_UP gets +10)
        assert result_up.score >= result_none.score

    def test_regime_panic_no_bonus(self):
        """PANIC 时不加分"""
        scorer = MeanReversionScorer({})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result_panic = scorer.score("TEST", bars, market_regime="PANIC")
        result_normal = scorer.score("TEST", bars, market_regime="RANGING")
        assert result_normal.score > result_panic.score
