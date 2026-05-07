"""
Tests for advisory/run_daily.py — RetrospectiveAnalyzer 优雅降级

验证：当 RetrospectiveAnalyzer.analyze() 抛出异常时，
run_daily_scan() 仍能正常完成，报告仍被生成。
"""
from __future__ import annotations

import pytest
import pandas as pd
from unittest.mock import patch, MagicMock


def _make_bars(n=60):
    """生成 n 条模拟日线 OHLCV 数据"""
    idx = pd.date_range("2025-12-01", periods=n, freq="B")
    return pd.DataFrame({
        "open":   [100.0] * n,
        "high":   [105.0] * n,
        "low":    [95.0]  * n,
        "close":  [102.0] * n,
        "volume": [1_000_000] * n,
    }, index=idx)


# Minimal config used by all tests
_CONFIG = {
    "settings": {
        "account": {"initial_equity": 1_000_000},
        "data": {"lookback_days": 60, "score_retention_days": 30},
        "risk": {
            "max_positions": 15,
            "max_sector_positions": 3,
            "max_daily_candidates": 5,
        },
        "scoring": {
            "min_composite_score": 60,
            "single_strategy_candidate": 70,
            "strong_recommend_composite": 85,
            "strong_recommend_single": 80,
            "default_stop_pct": 0.05,
        },
        "report": {"output_dir": "output/reports"},
    },
    "strategies": {
        "weights": {},
        "trend_momentum": {},
        "high52w_breakout": {},
        "mean_reversion": {},
        "fundamental_tech": {},
    },
}


def _make_db_mock():
    mock_db = MagicMock()
    mock_db.get_open_positions.return_value = []
    mock_db.get_daily_scores.return_value = []
    return mock_db


def _make_portfolio_mock():
    mock_portfolio = MagicMock()
    mock_portfolio.daily_check.return_value = []
    mock_portfolio.get_equity_snapshot.return_value = {
        "total_equity": 1_000_000,
        "cash": 900_000,
        "positions_value": 100_000,
        "daily_pnl": 0,
        "realized_pnl": 0,
        "unrealized_pnl": 0,
    }
    return mock_portfolio


def _run_scan(retro_side_effect=None, retro_return_value=None):
    """
    Patch all heavy dependencies of run_daily_scan and call it.
    Returns the mock reporter so callers can assert on generate().
    """
    from advisory.run_daily import run_daily_scan

    bars = _make_bars()

    mock_db = _make_db_mock()
    mock_portfolio = _make_portfolio_mock()

    mock_updater = MagicMock()
    mock_updater.update.return_value = {"SPY": bars}

    mock_fund = MagicMock()
    mock_fund.get_batch.return_value = {}

    mock_ranker = MagicMock()
    mock_ranker.rank.return_value = []

    mock_scanner = MagicMock()
    mock_scanner.scan.return_value = []

    mock_exporter = MagicMock()
    mock_exporter.export_daily.return_value = "output/scores.csv"

    mock_reporter = MagicMock()
    mock_reporter.generate.return_value = "=== Daily Report ==="

    # RetrospectiveAnalyzer instance mock
    mock_retro_instance = MagicMock()
    if retro_side_effect is not None:
        mock_retro_instance.analyze.side_effect = retro_side_effect
    else:
        mock_retro_instance.analyze.return_value = retro_return_value or []

    # RetrospectiveAnalyzer class mock (constructor returns the instance)
    mock_retro_class = MagicMock(return_value=mock_retro_instance)

    # Scorer mocks — score() raises to skip actual scoring, caught inside run_daily_scan
    scorer_mock = MagicMock()
    scorer_mock.score.side_effect = Exception("mock scorer skip")

    with patch("advisory.portfolio.portfolio_db.PortfolioDB", return_value=mock_db), \
         patch("advisory.portfolio.virtual_portfolio.VirtualPortfolio",
               return_value=mock_portfolio), \
         patch("advisory.universe.data_updater.DataUpdater",
               return_value=mock_updater), \
         patch("advisory.universe.fundamentals.FundamentalsProvider",
               return_value=mock_fund), \
         patch("advisory.scorers.trend_momentum.TrendMomentumScorer",
               return_value=scorer_mock), \
         patch("advisory.scorers.high52w_breakout.High52WBreakoutScorer",
               return_value=scorer_mock), \
         patch("advisory.scorers.mean_reversion.MeanReversionScorer",
               return_value=scorer_mock), \
         patch("advisory.scorers.fundamental_tech.FundamentalTechScorer",
               return_value=scorer_mock), \
         patch("advisory.scorers.ranker.Ranker", return_value=mock_ranker), \
         patch("advisory.universe.dynamic_scanner.DynamicScanner",
               return_value=mock_scanner), \
         patch("advisory.reports.score_exporter.ScoreExporter",
               return_value=mock_exporter), \
         patch("advisory.reports.daily_report.DailyReporter",
               return_value=mock_reporter), \
         patch("advisory.universe.core_pool.load_universe",
               return_value=MagicMock(symbols=["SPY"], sector_map={})), \
         patch("advisory.reports.retrospective.RetrospectiveAnalyzer",
               mock_retro_class), \
         patch("yfinance.download", return_value=pd.DataFrame(), create=True):

        run_daily_scan("2026-03-25", _CONFIG)

    return mock_reporter


class TestRunDailyDegradation:

    def test_retro_exception_does_not_propagate(self):
        """analyze() 抛出任意异常时，run_daily_scan 不应传播该异常"""
        # 如果异常传播，这里会直接抛出，测试失败
        _run_scan(retro_side_effect=RuntimeError("DB 连接失败"))

    def test_reporter_still_called_on_retro_exception(self):
        """即使 analyze() 失败，reporter.generate() 仍应被调用"""
        mock_reporter = _run_scan(retro_side_effect=RuntimeError("DB 连接失败"))
        assert mock_reporter.generate.called, "reporter.generate 应被调用"

    def test_reporter_called_with_empty_retro_on_exception(self):
        """analyze() 失败时，reporter.generate 收到的 retrospective_items 应为空列表"""
        mock_reporter = _run_scan(retro_side_effect=ValueError("无效配置"))
        _, kwargs = mock_reporter.generate.call_args
        retro = kwargs.get("retrospective_items", None)
        assert retro == [], f"期望空列表，实际: {retro}"

    def test_reporter_called_with_retro_items_on_success(self):
        """analyze() 成功时，reporter.generate 收到的 retrospective_items 应包含结果"""
        from advisory.reports.retrospective import RetrospectiveItem, STATUS_VALID
        fake_item = RetrospectiveItem(
            symbol="AAPL", days_ago=1, prior_date="2026-03-24",
            prior_entry=175.0, prior_stop=165.0, prior_score=82.0,
            prior_strategy="TM", today_price=178.0, today_signal="BUY",
            today_score=80.0, today_composite=75.0, price_change_pct=1.71,
            status=STATUS_VALID, verdict="信号仍BUY，可考虑入场",
        )
        mock_reporter = _run_scan(retro_return_value=[fake_item])
        _, kwargs = mock_reporter.generate.call_args
        retro = kwargs.get("retrospective_items", [])
        assert len(retro) == 1
        assert retro[0].symbol == "AAPL"

    def test_various_exception_types_degrade_gracefully(self):
        """多种异常类型（RuntimeError / ValueError / KeyError）均应优雅降级"""
        for exc in [RuntimeError("rt"), ValueError("val"), KeyError("key")]:
            mock_reporter = _run_scan(retro_side_effect=exc)
            assert mock_reporter.generate.called, f"reporter.generate 应被调用（exc={exc!r}）"
