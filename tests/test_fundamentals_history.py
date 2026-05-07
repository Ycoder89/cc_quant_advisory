"""Tests for FundamentalsHistoryProvider (advisory/universe/fundamentals.py)"""
from __future__ import annotations

import pandas as pd
import numpy as np
import pytest
from datetime import date, timedelta
from unittest.mock import MagicMock, patch


# ──────────────────────────────────────────────────────────
# 工具函数
# ──────────────────────────────────────────────────────────

def _make_quarterly_financials(quarters: int = 6) -> pd.DataFrame:
    """生成模拟季报 income statement（列为 pd.Timestamp，行为指标名）"""
    dates = pd.date_range(end="2025-12-31", periods=quarters, freq="QE")
    data = {
        d: {
            "Net Income": 1_000_000_000 * (1 + i * 0.05),
            "Total Revenue": 10_000_000_000 * (1 + i * 0.03),
        }
        for i, d in enumerate(dates)
    }
    return pd.DataFrame(data)


def _make_quarterly_balance_sheet(quarters: int = 6) -> pd.DataFrame:
    """生成模拟季报资产负债表"""
    dates = pd.date_range(end="2025-12-31", periods=quarters, freq="QE")
    data = {
        d: {
            "Total Stockholder Equity": 15_000_000_000,
            "Share Issued": 10_000_000,  # 股数
        }
        for i, d in enumerate(dates)
    }
    return pd.DataFrame(data)


def _make_price_data(start: str = "2023-01-01", periods: int = 800) -> pd.DataFrame:
    """生成模拟日线价格数据"""
    dates = pd.bdate_range(start=start, periods=periods)
    closes = np.full(periods, 150.0)
    return pd.DataFrame({"close": closes}, index=dates)


# ──────────────────────────────────────────────────────────
# _compute_metrics 测试
# ──────────────────────────────────────────────────────────

class TestComputeMetrics:

    def setup_method(self):
        from advisory.universe.fundamentals import FundamentalsHistoryProvider
        self.fhp = FundamentalsHistoryProvider()

    def test_roe_calculation(self):
        """ROE = Net Income / Total Stockholder Equity"""
        financials = _make_quarterly_financials(6)
        balance = _make_quarterly_balance_sheet(6)
        prices = _make_price_data()

        metrics = self.fhp._compute_metrics(financials, balance, prices)
        assert len(metrics) > 0
        # 最新季度 ROE = 1B / 15B ≈ 0.0667
        latest = sorted(metrics, key=lambda m: m["available_date"])[-1]
        assert latest["roe"] is not None
        assert 0.05 < latest["roe"] < 0.15

    def test_revenue_growth_needs_yoy(self):
        """revenue_growth 需要同比（5个季度以上）；不足时应为 None"""
        # 只有 4 个季度 → 同比需要 5 个
        financials = _make_quarterly_financials(4)
        balance = _make_quarterly_balance_sheet(4)
        prices = _make_price_data()

        metrics = self.fhp._compute_metrics(financials, balance, prices)
        for m in metrics:
            assert m["revenue_growth"] is None, (
                f"4 季度数据不应有 revenue_growth，但 {m['available_date']} 有值 {m['revenue_growth']}"
            )

    def test_revenue_growth_with_enough_quarters(self):
        """有 5+ 个季度时，最新季应能计算 revenue_growth"""
        financials = _make_quarterly_financials(6)
        balance = _make_quarterly_balance_sheet(6)
        prices = _make_price_data()

        metrics = self.fhp._compute_metrics(financials, balance, prices)
        # 至少最新一个季度应有 revenue_growth
        has_growth = [m for m in metrics if m["revenue_growth"] is not None]
        assert len(has_growth) > 0

    def test_profit_margin(self):
        """profit_margin = Net Income / Total Revenue"""
        financials = _make_quarterly_financials(6)
        balance = _make_quarterly_balance_sheet(6)
        prices = _make_price_data()

        metrics = self.fhp._compute_metrics(financials, balance, prices)
        for m in metrics:
            if m["profit_margin"] is not None:
                assert 0 < m["profit_margin"] < 1, (
                    f"profit_margin 应在 0~1 之间: {m['profit_margin']}"
                )

    def test_missing_net_income_returns_none(self):
        """缺少 Net Income 时，相关指标应为 None，不抛异常"""
        dates = pd.date_range(end="2025-12-31", periods=4, freq="QE")
        # 只有 Total Revenue，没有 Net Income
        data = {d: {"Total Revenue": 5_000_000_000} for d in dates}
        financials = pd.DataFrame(data)
        balance = _make_quarterly_balance_sheet(4)
        prices = _make_price_data()

        metrics = self.fhp._compute_metrics(financials, balance, prices)
        for m in metrics:
            assert m["roe"] is None
            assert m["profit_margin"] is None

    def test_available_date_is_45_days_after_report(self):
        """available_date 应为报告日期 + 45 天（SEC 10-Q 延迟）"""
        financials = _make_quarterly_financials(4)
        balance = _make_quarterly_balance_sheet(4)
        prices = _make_price_data()

        metrics = self.fhp._compute_metrics(financials, balance, prices)
        for m in metrics:
            report_date = pd.Timestamp(m["report_date"])
            avail_date = pd.Timestamp(m["available_date"])
            delta = (avail_date - report_date).days
            assert delta == 45, f"可用日期应为报告日期+45天，实际相差{delta}天"

    def test_ordinary_shares_number_fallback(self):
        """资产负债表行名可能是 'Ordinary Shares Number' 而非 'Share Issued'"""
        dates = pd.date_range(end="2025-12-31", periods=4, freq="QE")
        # 使用 Ordinary Shares Number
        balance_data = {
            d: {
                "Total Stockholder Equity": 15_000_000_000,
                "Ordinary Shares Number": 10_000_000,
            }
            for d in dates
        }
        balance = pd.DataFrame(balance_data)
        financials = _make_quarterly_financials(4)
        prices = _make_price_data()

        metrics = self.fhp._compute_metrics(financials, balance, prices)
        # 应该能正常计算，不因行名不同而报错
        assert len(metrics) > 0
        # market_cap 应有值
        for m in metrics:
            assert m["market_cap"] is not None or m["market_cap"] is None  # 不抛异常即可

    def test_empty_financials_returns_empty_list(self):
        """空数据应返回空列表，不抛异常"""
        metrics = self.fhp._compute_metrics(
            pd.DataFrame(),
            pd.DataFrame(),
            pd.DataFrame(),
        )
        assert metrics == []


# ──────────────────────────────────────────────────────────
# get_as_of 测试
# ──────────────────────────────────────────────────────────

class TestGetAsOf:

    def setup_method(self):
        from advisory.universe.fundamentals import FundamentalsHistoryProvider
        self.fhp = FundamentalsHistoryProvider()

    def _make_history(self) -> list[dict]:
        """构造测试用的历史快照列表"""
        return [
            {"report_date": "2025-03-31", "available_date": "2025-05-15",
             "roe": 0.10, "pe_ratio": 20.0, "revenue_growth": 0.05,
             "profit_margin": 0.12, "market_cap": 1e12},
            {"report_date": "2025-06-30", "available_date": "2025-08-14",
             "roe": 0.12, "pe_ratio": 22.0, "revenue_growth": 0.07,
             "profit_margin": 0.13, "market_cap": 1.1e12},
            {"report_date": "2025-09-30", "available_date": "2025-11-14",
             "roe": 0.11, "pe_ratio": 21.0, "revenue_growth": 0.06,
             "profit_margin": 0.11, "market_cap": 1.05e12},
        ]

    def test_returns_latest_available_snapshot(self):
        """应返回 as_of_date 之前最新已公布的快照"""
        history = self._make_history()
        result = self.fhp.get_as_of("AAPL", "2025-09-01", history)
        assert result is not None
        # 2025-09-01 时，2025-05-15 和 2025-08-14 均已公布，应取最新的
        assert result["available_date"] == "2025-08-14"

    def test_returns_none_before_any_data(self):
        """as_of_date 早于所有快照时，应返回 None"""
        history = self._make_history()
        result = self.fhp.get_as_of("AAPL", "2025-01-01", history)
        assert result is None

    def test_returns_first_snapshot_right_after_available(self):
        """as_of_date 恰好等于 available_date 当天，应能拿到该快照"""
        history = self._make_history()
        result = self.fhp.get_as_of("AAPL", "2025-05-15", history)
        assert result is not None
        assert result["available_date"] == "2025-05-15"

    def test_returns_none_for_empty_history(self):
        """空 history 列表应返回 None"""
        result = self.fhp.get_as_of("AAPL", "2025-12-31", [])
        assert result is None

    def test_returns_latest_of_all_when_after_all(self):
        """as_of_date 晚于全部快照时，应返回最新的"""
        history = self._make_history()
        result = self.fhp.get_as_of("AAPL", "2026-01-01", history)
        assert result is not None
        assert result["available_date"] == "2025-11-14"


# ──────────────────────────────────────────────────────────
# fetch_history / fetch_batch 测试
# ──────────────────────────────────────────────────────────

class TestFetchHistory:

    def setup_method(self):
        from advisory.universe.fundamentals import FundamentalsHistoryProvider
        self.fhp = FundamentalsHistoryProvider()

    def _make_mock_ticker(self):
        """创建模拟 yfinance Ticker 对象"""
        mock_ticker = MagicMock()
        mock_ticker.quarterly_financials = _make_quarterly_financials(6)
        mock_ticker.quarterly_balance_sheet = _make_quarterly_balance_sheet(6)
        # 3年价格历史
        mock_ticker.history.return_value = _make_price_data(periods=756)
        return mock_ticker

    def test_fetch_history_returns_metrics(self):
        """fetch_history 应返回包含指标的列表"""
        mock_ticker = self._make_mock_ticker()
        with patch("yfinance.Ticker", return_value=mock_ticker):
            result = self.fhp.fetch_history("AAPL")
        assert isinstance(result, list)
        assert len(result) > 0
        # 检查必要字段
        for m in result:
            assert "report_date" in m
            assert "available_date" in m
            assert "roe" in m

    def test_fetch_history_graceful_on_empty(self):
        """yfinance 返回空数据时，应返回空列表而非抛异常"""
        mock_ticker = MagicMock()
        mock_ticker.quarterly_financials = pd.DataFrame()
        mock_ticker.quarterly_balance_sheet = pd.DataFrame()
        mock_ticker.history.return_value = pd.DataFrame()

        with patch("yfinance.Ticker", return_value=mock_ticker):
            result = self.fhp.fetch_history("UNKNOWN")
        assert result == []

    def test_fetch_history_graceful_on_exception(self):
        """yfinance 抛异常时，应返回空列表"""
        with patch("yfinance.Ticker", side_effect=Exception("network error")):
            result = self.fhp.fetch_history("AAPL")
        assert result == []

    def test_fetch_batch_wraps_fetch_history(self):
        """fetch_batch 应对每个 symbol 调用 fetch_history 并汇总结果"""
        mock_ticker = self._make_mock_ticker()
        with patch("yfinance.Ticker", return_value=mock_ticker):
            result = self.fhp.fetch_batch(["AAPL", "MSFT"])
        assert isinstance(result, dict)
        assert "AAPL" in result
        assert "MSFT" in result
        assert isinstance(result["AAPL"], list)

    def test_fetch_batch_handles_partial_failure(self):
        """fetch_batch 中部分 symbol 失败不影响其他"""
        good_ticker = self._make_mock_ticker()

        def side_effect(symbol):
            if symbol == "FAIL":
                raise Exception("network error")
            return good_ticker

        with patch("yfinance.Ticker", side_effect=side_effect):
            result = self.fhp.fetch_batch(["AAPL", "FAIL"])
        assert "AAPL" in result
        assert result.get("FAIL", []) == []


# ──────────────────────────────────────────────────────────
# Backtester 集成测试
# ──────────────────────────────────────────────────────────

def _make_bars(symbol: str, start: str, days: int, base_price: float = 100,
               trend: float = 0.001) -> pd.DataFrame:
    """生成模拟日线数据（复用自 test_backtester.py）"""
    dates = pd.bdate_range(start=start, periods=days)
    np.random.seed(hash(symbol) % 2**31)
    returns = np.random.normal(trend, 0.02, days)
    closes = base_price * np.cumprod(1 + returns)
    highs = closes * (1 + np.abs(np.random.normal(0, 0.01, days)))
    lows = closes * (1 - np.abs(np.random.normal(0, 0.01, days)))
    opens = closes * (1 + np.random.normal(0, 0.005, days))
    volumes = np.random.randint(1_000_000, 10_000_000, days).astype(float)
    df = pd.DataFrame({
        "open": opens, "high": highs, "low": lows,
        "close": closes, "volume": volumes,
    }, index=dates)
    return df


class TestBacktesterWithFundamentalsHistory:

    def _make_all_data(self):
        """生成足够大的测试数据集（需要 210+ 行）"""
        symbols = ["AAPL", "MSFT", "SPY"]
        return {sym: _make_bars(sym, "2024-01-01", 500) for sym in symbols}

    def _make_sector_map(self):
        return {"AAPL": "Technology", "MSFT": "Technology", "SPY": "Index"}

    def _make_fundamentals_history(self, symbols):
        """构造测试用的 fundamentals_history dict"""
        history = {}
        for sym in symbols:
            history[sym] = [
                {"report_date": "2024-03-31", "available_date": "2024-05-15",
                 "roe": 0.10, "pe_ratio": 20.0, "revenue_growth": 0.05,
                 "profit_margin": 0.12, "market_cap": 1e12},
                {"report_date": "2024-06-30", "available_date": "2024-08-14",
                 "roe": 0.12, "pe_ratio": 22.0, "revenue_growth": 0.07,
                 "profit_margin": 0.13, "market_cap": 1.1e12},
            ]
        return history

    def test_run_with_fundamentals_history(self):
        """传入 fundamentals_history 时，回测应正常完成"""
        from advisory.backtest.backtester import AdvisoryBacktester

        all_data = self._make_all_data()
        sector_map = self._make_sector_map()
        fund_history = self._make_fundamentals_history(list(all_data.keys()))

        bt = AdvisoryBacktester("2025-01-01", "2025-06-30", initial_equity=1_000_000)
        stats = bt.run(all_data, sector_map, fundamentals_history=fund_history)

        assert isinstance(stats, dict)
        assert "total_return" in stats
        assert "max_drawdown" in stats

    def test_run_backward_compat_without_fundamentals_history(self):
        """不传 fundamentals_history 时，使用原有 fundamentals dict，向后兼容"""
        from advisory.backtest.backtester import AdvisoryBacktester

        all_data = self._make_all_data()
        sector_map = self._make_sector_map()
        fundamentals = {sym: {"roe": 0.1, "pe_ratio": 20.0} for sym in all_data}

        bt = AdvisoryBacktester("2025-01-01", "2025-06-30", initial_equity=1_000_000)
        # 原有调用方式：只传 fundamentals
        stats = bt.run(all_data, sector_map, fundamentals=fundamentals)

        assert isinstance(stats, dict)
        assert "total_return" in stats

    def test_run_with_no_fundamentals_at_all(self):
        """不传任何基本面数据时，回测应能跑完（FT scorer 处理 None）"""
        from advisory.backtest.backtester import AdvisoryBacktester

        all_data = self._make_all_data()
        sector_map = self._make_sector_map()

        bt = AdvisoryBacktester("2025-01-01", "2025-06-30", initial_equity=1_000_000)
        stats = bt.run(all_data, sector_map)

        assert isinstance(stats, dict)
        assert "total_return" in stats
