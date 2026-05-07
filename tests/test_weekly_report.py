"""Tests for advisory/reports/weekly_report.py"""
import pytest

from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.reports.weekly_report import WeeklyReporter


@pytest.fixture
def db(tmp_path):
    return PortfolioDB(str(tmp_path / "test.db"))


@pytest.fixture
def reporter(db, tmp_path):
    return WeeklyReporter(db=db, output_dir=str(tmp_path / "output"))


class TestWeeklyReporter:

    def test_weekly_no_trades(self, reporter):
        """无交易记录时不报错"""
        text = reporter.generate("2026-03-17", "2026-03-21")
        assert "WEEKLY REPORT" in text
        assert "本周无平仓交易" in text or "无平仓数据" in text

    def test_weekly_with_trades(self, reporter, db):
        """有交易记录时正确汇总"""
        db.insert_trade_log("2026-03-18", "AAPL", "ENTRY", 175.0, 100, "trend_momentum", "BUY")
        db.insert_trade_log("2026-03-20", "AAPL", "EXIT", 185.0, 100, "trend_momentum", "止盈")
        text = reporter.generate("2026-03-17", "2026-03-21")
        assert "AAPL" in text
        assert "新开仓: 1" in text
        assert "平仓: 1" in text

    def test_strategy_performance_section(self, reporter, db):
        """输出包含策略表现"""
        db.insert_trade_log("2026-03-18", "AAPL", "EXIT", 185.0, 100, "trend_momentum", "止盈")
        text = reporter.generate("2026-03-17", "2026-03-21")
        assert "策略表现" in text

    def test_sector_distribution_section(self, reporter, db):
        """输出包含行业分布"""
        db.insert_position("AAPL", "trend_momentum", "2026-03-15", 175.0, 100, 100, 165.0, 195.0, "[tech] Apple")
        text = reporter.generate("2026-03-17", "2026-03-21")
        assert "行业分布" in text
        assert "tech" in text

    def test_html_generated(self, reporter, db, tmp_path):
        """HTML 周报文件应被生成"""
        reporter.generate("2026-03-17", "2026-03-21")
        html_files = list((tmp_path / "output").glob("advisory_weekly_*.html"))
        assert len(html_files) == 1
