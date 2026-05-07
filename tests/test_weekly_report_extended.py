"""
tests/advisory/test_weekly_report_extended.py

扩展测试：pool_changes 参数 + 评分动量 section
"""
from __future__ import annotations

from unittest.mock import patch, MagicMock

import pandas as pd
import pytest

from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.reports.weekly_report import WeeklyReporter


@pytest.fixture
def db(tmp_path):
    return PortfolioDB(str(tmp_path / "test.db"))


@pytest.fixture
def reporter(db, tmp_path):
    return WeeklyReporter(db=db, output_dir=str(tmp_path / "output"))


# ---------------------------------------------------------------------------
# Fix 1: composite_score → score in _get_watchlist
# ---------------------------------------------------------------------------

class TestGetWatchlistFieldName:
    """_get_watchlist 应使用 'score' 字段而非 'composite_score'"""

    def test_watchlist_uses_score_field(self, reporter, db):
        """直接插入 daily_score 并确认 watchlist 能正确过滤"""
        db.upsert_daily_score("2026-03-21", "NVDA", "trend_momentum", 60, "BUY",
                               None, None, None, 0.8, "test")
        watchlist = reporter._get_watchlist("2026-03-21")
        # 如果字段名错误会取 0，导致过滤失败；正确时 60 在 55-65 区间内
        symbols = [w.get("symbol") for w in watchlist]
        assert "NVDA" in symbols

    def test_watchlist_excludes_out_of_range(self, reporter, db):
        """score 在 55-65 外的不应出现在 watchlist"""
        db.upsert_daily_score("2026-03-21", "LOW_SCORE", "trend_momentum", 40, "NEUTRAL",
                               None, None, None, 0.5, "test")
        db.upsert_daily_score("2026-03-21", "HIGH_SCORE", "trend_momentum", 80, "BUY",
                               None, None, None, 0.9, "test")
        watchlist = reporter._get_watchlist("2026-03-21")
        symbols = [w.get("symbol") for w in watchlist]
        assert "LOW_SCORE" not in symbols
        assert "HIGH_SCORE" not in symbols


# ---------------------------------------------------------------------------
# Fix 2: pool_changes 参数（向后兼容）
# ---------------------------------------------------------------------------

class TestPoolChangesParameter:
    """generate() 新增 pool_changes 参数，需保持向后兼容"""

    def test_generate_without_pool_changes(self, reporter):
        """不传 pool_changes 时不报错（向后兼容）"""
        text = reporter.generate("2026-03-17", "2026-03-21")
        assert "WEEKLY REPORT" in text

    def test_pool_changes_none_shows_no_suggestion(self, reporter):
        """pool_changes=None 显示暂无建议"""
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=None)
        assert "暂无建议" in text

    def test_pool_changes_empty_list_shows_no_suggestion(self, reporter):
        """pool_changes=[] 显示暂无建议"""
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=[])
        assert "暂无建议" in text

    def test_pool_changes_with_data_shows_entries(self, reporter):
        """pool_changes 有内容时展示对应条目"""
        changes = [
            {
                "symbol": "SQ",
                "status": "watch",
                "reason": "连续 90 天无 BUY 信号",
                "last_buy_date": "2025-12-01",
            },
            {
                "symbol": "CRCL",
                "status": "candidate_removal",
                "reason": "连续 180 天无 BUY 信号",
                "last_buy_date": "2025-09-15",
            },
            {
                "symbol": "HOOD",
                "status": "watch",
                "reason": "连续发现 3 次",
                "first_seen": "2026-03-10",
                "score_days": 0,
            },
        ]
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=changes)
        assert "股票池变动建议" in text
        assert "SQ" in text
        assert "CRCL" in text
        assert "HOOD" in text

    def test_pool_changes_candidate_removal_label(self, reporter):
        """候选淘汰应显示对应文字"""
        changes = [
            {
                "symbol": "CRCL",
                "status": "candidate_removal",
                "reason": "连续 180 天无 BUY 信号",
                "last_buy_date": "2025-09-15",
            }
        ]
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=changes)
        assert "候选淘汰" in text

    def test_pool_changes_watch_removal_label(self, reporter):
        """观察期（来自 evaluate_removals）应显示观察期文字"""
        changes = [
            {
                "symbol": "SQ",
                "status": "watch",
                "reason": "连续 90 天无 BUY 信号",
                "last_buy_date": "2025-12-01",
            }
        ]
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=changes)
        assert "观察期" in text

    def test_pool_changes_addition_label(self, reporter):
        """建议纳入（来自 evaluate_additions）应显示纳入文字"""
        changes = [
            {
                "symbol": "HOOD",
                "status": "watch",
                "reason": "连续发现 3 次",
                "first_seen": "2026-03-10",
                "score_days": 0,
            }
        ]
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=changes)
        assert "纳入" in text


# ---------------------------------------------------------------------------
# Fix 3: 评分动量 section（mock analyze_rising / analyze_consecutive_buy）
# ---------------------------------------------------------------------------

class TestScoreMomentumSection:
    """评分动量 section 渲染正确"""

    def _make_empty_df(self) -> pd.DataFrame:
        return pd.DataFrame()

    def _make_rising_df(self) -> pd.DataFrame:
        return pd.DataFrame([
            {
                "symbol": "NVDA",
                "slope": 4.2,
                "earliest_score": 62.0,
                "latest_score": 83.0,
                "change": 21.0,
                "days": 5,
            },
            {
                "symbol": "TSM",
                "slope": 2.1,
                "earliest_score": 55.0,
                "latest_score": 66.0,
                "change": 11.0,
                "days": 5,
            },
        ])

    def _make_high_floor_df(self) -> pd.DataFrame:
        return pd.DataFrame([
            {
                "symbol": "AAPL",
                "floor_score": 75.0,
                "avg_score": 78.0,
                "latest_score": 80.0,
                "score_seq": {"2026-03-17": 75.0, "2026-03-18": 78.0, "2026-03-19": 80.0},
                "days": 3,
            },
            {
                "symbol": "AMD",
                "floor_score": 70.0,
                "avg_score": 73.0,
                "latest_score": 75.0,
                "score_seq": {"2026-03-17": 70.0, "2026-03-18": 73.0, "2026-03-19": 75.0},
                "days": 3,
            },
        ])

    def test_score_momentum_no_data_shows_placeholder(self, reporter):
        """无数据时显示占位提示"""
        with patch.object(reporter, "_get_score_momentum", return_value=(self._make_empty_df(), self._make_empty_df(), [])):
            text = reporter.generate("2026-03-17", "2026-03-21")
        assert "评分动量" in text
        assert "数据积累中" in text

    def test_score_momentum_with_rising(self, reporter):
        """有评分上升数据时正确展示"""
        with patch.object(reporter, "_get_score_momentum", return_value=(self._make_rising_df(), self._make_empty_df(), [])):
            text = reporter.generate("2026-03-17", "2026-03-21")
        assert "NVDA" in text
        assert "TSM" in text
        assert "斜率" in text

    def test_score_momentum_with_high_floor(self, reporter):
        """有高位持续数据时正确展示"""
        with patch.object(reporter, "_get_score_momentum", return_value=(self._make_empty_df(), self._make_high_floor_df(), [])):
            text = reporter.generate("2026-03-17", "2026-03-21")
        assert "AAPL" in text
        assert "AMD" in text
        assert "高位" in text

    def test_score_momentum_with_full_data(self, reporter):
        """rising + high_floor 同时有数据"""
        with patch.object(reporter, "_get_score_momentum", return_value=(self._make_rising_df(), self._make_high_floor_df(), [])):
            text = reporter.generate("2026-03-17", "2026-03-21")
        assert "NVDA" in text
        assert "AAPL" in text
        assert "高位" in text

    def test_score_momentum_no_crash_on_none(self, reporter):
        """_get_score_momentum 返回 None 时不崩溃"""
        with patch.object(reporter, "_get_score_momentum", return_value=(None, None, [])):
            text = reporter.generate("2026-03-17", "2026-03-21")
        assert "评分动量" in text

    def test_score_momentum_exception_graceful(self, reporter):
        """评分动量计算异常时，_get_score_momentum 内部 try/except 应返回空 DataFrame"""
        with patch("advisory.reports.weekly_report.load_scores_df", side_effect=Exception("DB error")):
            rising, high_floor, week_dates = reporter._get_score_momentum("2026-03-17", "2026-03-21")
        assert hasattr(rising, "empty")
        assert hasattr(high_floor, "empty")
        assert week_dates == []


# ---------------------------------------------------------------------------
# HTML 生成测试
# ---------------------------------------------------------------------------

class TestHTMLWithNewSections:
    """HTML 周报包含新 section"""

    def test_html_contains_pool_changes_section(self, reporter, tmp_path):
        """HTML 包含股票池变动建议"""
        changes = [
            {
                "symbol": "SQ",
                "status": "watch",
                "reason": "连续 90 天无 BUY 信号",
                "last_buy_date": "2025-12-01",
            }
        ]
        reporter.generate("2026-03-17", "2026-03-21", pool_changes=changes)
        html_files = list(reporter.output_dir.glob("advisory_weekly_*.html"))
        assert html_files
        content = html_files[0].read_text(encoding="utf-8")
        assert "股票池变动建议" in content
        assert "SQ" in content

    def test_html_contains_score_momentum_section(self, reporter, tmp_path):
        """HTML 包含评分动量 section"""
        reporter.generate("2026-03-17", "2026-03-21")
        html_files = list(reporter.output_dir.glob("advisory_weekly_*.html"))
        assert html_files
        content = html_files[0].read_text(encoding="utf-8")
        assert "评分动量" in content

    def test_html_pool_changes_none(self, reporter, tmp_path):
        """HTML pool_changes=None 时显示暂无建议"""
        reporter.generate("2026-03-17", "2026-03-21", pool_changes=None)
        html_files = list(reporter.output_dir.glob("advisory_weekly_*.html"))
        assert html_files
        content = html_files[0].read_text(encoding="utf-8")
        assert "暂无建议" in content


# ---------------------------------------------------------------------------
# 本周策略信号（J2/N2M3）测试
# ---------------------------------------------------------------------------

class TestWeeklyStrategySignals:
    """周报策略信号（J2/N2M3）展示测试"""

    SIGNALS = [
        {"date": "2026-04-07", "symbol": "AAPL", "strategy": "j2_signal",
         "entry_price": 175.0, "stop_loss": 168.0, "take_profit": 0.0,
         "reason": "EMA8上穿EMA21", "signal": "BUY", "score": 100.0,
         "confidence": 1.0},
        {"date": "2026-04-08", "symbol": "NVDA", "strategy": "n2m3_signal",
         "entry_price": 890.0, "stop_loss": 845.0, "take_profit": 980.0,
         "reason": "回调后突破结构高点", "signal": "BUY", "score": 100.0,
         "confidence": 1.0},
    ]

    def test_strategy_signals_section_in_terminal(self, reporter):
        text = reporter.generate(
            "2026-04-07", "2026-04-11",
            strategy_signals=self.SIGNALS,
        )
        assert "策略信号" in text
        assert "J2" in text
        assert "N2M3" in text

    def test_strategy_signals_symbols_listed(self, reporter):
        text = reporter.generate(
            "2026-04-07", "2026-04-11",
            strategy_signals=self.SIGNALS,
        )
        assert "AAPL" in text
        assert "NVDA" in text

    def test_strategy_signals_empty_shows_placeholder(self, reporter):
        text = reporter.generate(
            "2026-04-07", "2026-04-11",
            strategy_signals=[],
        )
        assert "无 J2/N2M3/N5M3 BUY 信号" in text

    def test_strategy_signals_backward_compat(self, reporter):
        """不传 strategy_signals 时不应报错"""
        text = reporter.generate("2026-04-07", "2026-04-11")
        assert "ADVISORY WEEKLY REPORT" in text

    def test_html_contains_strategy_signals(self, reporter):
        reporter.generate(
            "2026-04-07", "2026-04-11",
            strategy_signals=self.SIGNALS,
        )
        html_files = list(reporter.output_dir.glob("advisory_weekly_*.html"))
        assert html_files
        content = html_files[0].read_text(encoding="utf-8")
        assert "策略信号" in content
        assert "J2" in content
        assert "NVDA" in content
