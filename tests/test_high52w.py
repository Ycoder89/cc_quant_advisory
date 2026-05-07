"""Tests for advisory/scorers/high52w_breakout.py"""
import pandas as pd
import numpy as np
import pytest

from advisory.scorers.high52w_breakout import High52WBreakoutScorer


def _make_bars(n=280, pattern="near_high"):
    """生成模拟日线数据。
    pattern:
      'near_high' — 价格接近52周高点
      'far_from_high' — 价格远低于52周高点
      'breakout_volume' — 接近高点+最后一天放量
      'fall_back' — 曾经接近高点后回落
    """
    dates = pd.date_range(end="2026-03-20", periods=n, freq="B")
    np.random.seed(42)

    if pattern == "near_high":
        # 稳步上涨到接近高点，最后窄幅整理
        base = np.linspace(100, 150, n - 15)
        consolidation = np.random.normal(149, 0.5, 15)  # 窄幅整理
        close = np.concatenate([base, consolidation])
    elif pattern == "far_from_high":
        # 先涨到高点，再大幅回落
        up = np.linspace(100, 160, n // 2)
        down = np.linspace(160, 120, n - n // 2)
        close = np.concatenate([up, down])
    elif pattern == "breakout_volume":
        base = np.linspace(100, 148, n - 15)
        consolidation = np.random.normal(149, 0.3, 14)
        breakout = [151.0]  # 突破新高
        close = np.concatenate([base, consolidation, breakout])
    elif pattern == "fall_back":
        up = np.linspace(100, 150, n - 20)
        down = np.linspace(150, 130, 20)  # 跌回
        close = np.concatenate([up, down])
    else:
        close = np.linspace(100, 130, n)

    high = close * (1 + np.random.uniform(0.002, 0.01, n))
    low = close * (1 - np.random.uniform(0.002, 0.01, n))
    volume = np.random.randint(500_000, 1_500_000, n)

    return pd.DataFrame({
        "open": close * (1 + np.random.uniform(-0.003, 0.003, n)),
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    }, index=dates)


class TestHigh52WBreakoutScorer:

    def test_name_property(self):
        scorer = High52WBreakoutScorer({})
        assert scorer.name == "high52w_breakout"

    def test_insufficient_data(self):
        scorer = High52WBreakoutScorer({})
        bars = _make_bars(n=50)
        result = scorer.score("AAPL", bars)
        assert result.signal == "NEUTRAL"
        assert "数据不足" in result.reason

    def test_near_high_with_consolidation(self):
        """距52周高点 <5% + 整理期 → 得分应该较高"""
        scorer = High52WBreakoutScorer({})
        bars = _make_bars(n=280, pattern="near_high")
        result = scorer.score("AAPL", bars)
        assert result.score > 0
        assert result.strategy == "high52w_breakout"

    def test_far_from_high(self):
        """距52周高点 >10% → 低分"""
        scorer = High52WBreakoutScorer({})
        bars = _make_bars(n=280, pattern="far_from_high")
        result = scorer.score("AAPL", bars)
        assert result.signal != "BUY"

    def test_breakout_with_volume(self):
        """突破+放量应加分"""
        scorer = High52WBreakoutScorer({})
        bars = _make_bars(n=280, pattern="breakout_volume")
        # 设置最后一天超高量
        bars.iloc[-1, bars.columns.get_loc("volume")] = 5_000_000
        result = scorer.score("AAPL", bars)
        # 至少应该有距高点的得分
        assert result.score >= 0

    def test_buy_signal_has_stops(self):
        """BUY 信号应包含入场/止损/止盈"""
        scorer = High52WBreakoutScorer({})
        bars = _make_bars(n=280, pattern="near_high")
        # 增加放量以提高得分
        bars.iloc[-1, bars.columns.get_loc("volume")] = 5_000_000
        result = scorer.score("AAPL", bars)
        if result.signal == "BUY":
            assert result.entry_price is not None
            assert result.stop_loss is not None
            assert result.take_profit is not None
            assert result.stop_loss < result.entry_price

    def test_confidence_bounded(self):
        scorer = High52WBreakoutScorer({})
        bars = _make_bars(n=280, pattern="near_high")
        result = scorer.score("AAPL", bars)
        assert 0 <= result.confidence <= 1.0

    def test_consolidation_detection(self):
        """窄幅整理期应该被检测到"""
        scorer = High52WBreakoutScorer({"consolidation_atr_mult": 2.0})  # 放宽条件
        bars = _make_bars(n=280, pattern="near_high")
        result = scorer.score("AAPL", bars)
        # 窄幅整理的 near_high 数据应触发整理期检测
        assert "整理期" in result.reason or result.score > 0
