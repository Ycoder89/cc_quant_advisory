"""Tests for advisory/run_score_analysis.py"""
import pytest
import pandas as pd
from datetime import date, timedelta

from advisory.run_score_analysis import (
    build_pivot,
    analyze_rising,
    analyze_consecutive_buy,
    analyze_breakout,
    analyze_multi_strategy_agreement,
    symbol_detail,
    compute_score_momentum,
    detect_signal_flips,
)


def _make_scores_df(symbols, days, base_scores=None):
    """生成测试用评分 DataFrame"""
    rows = []
    today = date.today()
    strategies = ["trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"]
    base_scores = base_scores or {}

    for i in range(days):
        d = (today - timedelta(days=days - 1 - i)).isoformat()
        for sym in symbols:
            for strat in strategies:
                base = base_scores.get((sym, strat), 50)
                # 默认评分随时间略增
                score = base + i * 2
                signal = "BUY" if score >= 65 else "NEUTRAL"
                rows.append({
                    "date": d, "symbol": sym, "strategy": strat,
                    "score": score, "signal": signal,
                    "entry_price": 100, "stop_loss": 95,
                    "take_profit": 115, "confidence": 0.6,
                    "reason": "test",
                })
    return pd.DataFrame(rows)


class TestBuildPivot:

    def test_basic_pivot(self):
        df = _make_scores_df(["AAPL"], 3)
        pivot = build_pivot(df)
        assert len(pivot) == 3  # 3 days
        assert "composite" in pivot.columns
        assert "best_score" in pivot.columns

    def test_empty_df(self):
        pivot = build_pivot(pd.DataFrame())
        assert pivot.empty


class TestAnalyzeRising:

    def test_detects_rising(self):
        """评分持续上升的股票应被检测到"""
        # 用更大的增量(+5/天)确保超过阈值
        df = _make_scores_df(["AAPL"], 5,
                             base_scores={("AAPL", "trend_momentum"): 30,
                                          ("AAPL", "mean_reversion"): 30,
                                          ("AAPL", "high52w_breakout"): 30,
                                          ("AAPL", "fundamental_tech"): 30})
        # 手动设置更大增量
        rows = []
        today = date.today()
        for i in range(5):
            d = (today - timedelta(days=4 - i)).isoformat()
            for strat in ["trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"]:
                rows.append({"date": d, "symbol": "AAPL", "strategy": strat,
                             "score": 30 + i * 5, "signal": "BUY" if 30 + i * 5 >= 65 else "NEUTRAL",
                             "entry_price": 175, "stop_loss": 165,
                             "take_profit": 195, "confidence": 0.6, "reason": "test"})
        df = pd.DataFrame(rows)
        pivot = build_pivot(df)
        rising = analyze_rising(pivot, min_days=3)
        assert len(rising) >= 1
        assert rising.iloc[0]["symbol"] == "AAPL"

    def test_flat_not_detected(self):
        """平稳评分不应被检测"""
        rows = []
        today = date.today()
        for i in range(5):
            d = (today - timedelta(days=4 - i)).isoformat()
            rows.append({"date": d, "symbol": "FLAT", "strategy": "trend_momentum",
                         "score": 50, "signal": "NEUTRAL",
                         "entry_price": 100, "stop_loss": 95,
                         "take_profit": 115, "confidence": 0.5, "reason": "test"})
        df = pd.DataFrame(rows)
        pivot = build_pivot(df)
        rising = analyze_rising(pivot, min_days=3)
        assert rising.empty or "FLAT" not in rising["symbol"].values


class TestAnalyzeConsecutiveBuy:

    def test_detects_streak(self):
        """连续BUY应被检测"""
        rows = []
        today = date.today()
        for i in range(4):
            d = (today - timedelta(days=3 - i)).isoformat()
            rows.append({"date": d, "symbol": "AAPL", "strategy": "trend_momentum",
                         "score": 80, "signal": "BUY",
                         "entry_price": 175, "stop_loss": 165,
                         "take_profit": 195, "confidence": 0.8, "reason": "test"})
        df = pd.DataFrame(rows)
        result = analyze_consecutive_buy(df, min_streak=3)
        assert len(result) >= 1
        assert result.iloc[0]["symbol"] == "AAPL"
        assert result.iloc[0]["streak_days"] >= 3

    def test_no_streak_below_threshold(self):
        """低于阈值不应返回"""
        rows = []
        today = date.today()
        rows.append({"date": today.isoformat(), "symbol": "X", "strategy": "trend_momentum",
                     "score": 80, "signal": "BUY",
                     "entry_price": 50, "stop_loss": 45,
                     "take_profit": 60, "confidence": 0.8, "reason": "test"})
        df = pd.DataFrame(rows)
        result = analyze_consecutive_buy(df, min_streak=2)
        assert result.empty


class TestAnalyzeBreakout:

    def test_detects_breakout(self):
        """评分突变应被检测"""
        rows = []
        today = date.today()
        # 前5天低分
        for i in range(5):
            d = (today - timedelta(days=5 - i)).isoformat()
            rows.append({"date": d, "symbol": "AAPL", "strategy": "trend_momentum",
                         "score": 30, "signal": "NEUTRAL",
                         "entry_price": 175, "stop_loss": 165,
                         "take_profit": 195, "confidence": 0.3, "reason": "low"})
        # 最后一天高分
        rows.append({"date": today.isoformat(), "symbol": "AAPL", "strategy": "trend_momentum",
                     "score": 85, "signal": "BUY",
                     "entry_price": 180, "stop_loss": 170,
                     "take_profit": 200, "confidence": 0.9, "reason": "breakout"})
        df = pd.DataFrame(rows)
        pivot = build_pivot(df)
        result = analyze_breakout(pivot, lookback=5, threshold=20)
        assert len(result) >= 1
        assert result.iloc[0]["symbol"] == "AAPL"


class TestMultiStrategyAgreement:

    def test_detects_agreement(self):
        """多策略同时BUY应被检测"""
        today = date.today().isoformat()
        rows = [
            {"date": today, "symbol": "MU", "strategy": "trend_momentum",
             "score": 85, "signal": "BUY", "entry_price": 100,
             "stop_loss": 90, "take_profit": 120, "confidence": 0.85, "reason": "t"},
            {"date": today, "symbol": "MU", "strategy": "fundamental_tech",
             "score": 90, "signal": "BUY", "entry_price": 100,
             "stop_loss": 90, "take_profit": 120, "confidence": 0.9, "reason": "t"},
            {"date": today, "symbol": "MU", "strategy": "mean_reversion",
             "score": 30, "signal": "NEUTRAL", "entry_price": None,
             "stop_loss": None, "take_profit": None, "confidence": 0.3, "reason": "t"},
        ]
        df = pd.DataFrame(rows)
        result = analyze_multi_strategy_agreement(df)
        assert len(result) == 1
        assert result.iloc[0]["symbol"] == "MU"
        assert result.iloc[0]["buy_strategies"] == 2

    def test_single_buy_not_flagged(self):
        """单策略BUY不应被标记"""
        today = date.today().isoformat()
        rows = [
            {"date": today, "symbol": "X", "strategy": "trend_momentum",
             "score": 80, "signal": "BUY", "entry_price": 50,
             "stop_loss": 45, "take_profit": 60, "confidence": 0.8, "reason": "t"},
        ]
        df = pd.DataFrame(rows)
        result = analyze_multi_strategy_agreement(df)
        assert result.empty


class TestSymbolDetail:

    def test_symbol_detail(self):
        df = _make_scores_df(["AAPL"], 3)
        text = symbol_detail(df, "AAPL")
        assert "AAPL" in text
        assert "评分历史" in text
        assert "TM" in text

    def test_missing_symbol(self):
        df = _make_scores_df(["AAPL"], 3)
        text = symbol_detail(df, "XYZ")
        assert "未找到" in text


class TestScoreMomentum:
    """评分动量：7 日线性回归斜率"""

    def test_rising_scores_positive_slope(self):
        """连续上升的评分 → 正斜率"""
        from advisory.run_score_analysis import compute_score_momentum
        scores = [{"date": f"2025-03-{10+i:02d}", "composite": 50 + i * 5}
                  for i in range(7)]
        slope = compute_score_momentum(scores)
        assert slope > 0

    def test_flat_scores_near_zero(self):
        """平稳评分 → 斜率接近 0"""
        from advisory.run_score_analysis import compute_score_momentum
        scores = [{"date": f"2025-03-{10+i:02d}", "composite": 60}
                  for i in range(7)]
        slope = compute_score_momentum(scores)
        assert abs(slope) < 1.0

    def test_single_score_returns_zero(self):
        """单条记录 → 返回 0"""
        from advisory.run_score_analysis import compute_score_momentum
        scores = [{"date": "2025-03-10", "composite": 50}]
        slope = compute_score_momentum(scores)
        assert slope == 0.0

    def test_empty_returns_zero(self):
        """空列表 → 返回 0"""
        from advisory.run_score_analysis import compute_score_momentum
        assert compute_score_momentum([]) == 0.0


class TestSignalFlips:
    """信号翻转记录"""

    def test_detect_neutral_to_buy(self):
        from advisory.run_score_analysis import detect_signal_flips
        history = [
            {"date": "2025-03-10", "signal": "NEUTRAL"},
            {"date": "2025-03-11", "signal": "BUY"},
        ]
        flips = detect_signal_flips(history)
        assert len(flips) == 1
        assert flips[0]["from"] == "NEUTRAL"
        assert flips[0]["to"] == "BUY"

    def test_no_flip_when_same(self):
        from advisory.run_score_analysis import detect_signal_flips
        history = [
            {"date": "2025-03-10", "signal": "BUY"},
            {"date": "2025-03-11", "signal": "BUY"},
        ]
        flips = detect_signal_flips(history)
        assert len(flips) == 0

    def test_multiple_flips(self):
        from advisory.run_score_analysis import detect_signal_flips
        history = [
            {"date": "2025-03-10", "signal": "NEUTRAL"},
            {"date": "2025-03-11", "signal": "BUY"},
            {"date": "2025-03-12", "signal": "SELL"},
        ]
        flips = detect_signal_flips(history)
        assert len(flips) == 2

    def test_empty_history(self):
        from advisory.run_score_analysis import detect_signal_flips
        assert detect_signal_flips([]) == []
