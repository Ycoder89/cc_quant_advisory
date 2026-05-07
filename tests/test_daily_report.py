"""Tests for advisory/reports/daily_report.py"""
import os
import tempfile
import pytest

from advisory.reports.daily_report import DailyReporter
from advisory.reports.retrospective import RetrospectiveItem


@pytest.fixture
def reporter(tmp_path):
    return DailyReporter(output_dir=str(tmp_path))


EQUITY = {"total_equity": 1_000_000, "cash": 800_000, "unrealized_pnl": 5000, "realized_pnl": 2000}

CANDIDATES = [
    {
        "symbol": "AAPL", "composite_score": 93.0, "best_score": 88.0,
        "primary_signal": "BUY", "primary_strategy": "trend_momentum",
        "entry_price": 175.0, "stop_loss": 165.0, "take_profit": 195.0,
        "label": "强烈推荐", "conflict": False, "buy_count": 2,
        "strategy_details": {
            "trend_momentum": {"score": 88.0, "signal": "BUY",
                               "reason": "ADX=32超阈值, 价格突破20日高点"},
            "high52w_breakout": {"score": 75.0, "signal": "BUY",
                                 "reason": "距52周高点1.2%"},
            "mean_reversion": {"score": 40.0, "signal": "NEUTRAL", "reason": ""},
            "fundamental_tech": {"score": 55.0, "signal": "NEUTRAL", "reason": ""},
        },
    },
    {
        "symbol": "MSFT", "composite_score": 72.0, "best_score": 74.0,
        "primary_signal": "BUY", "primary_strategy": "trend_momentum",
        "entry_price": 420.0, "stop_loss": 410.0, "take_profit": 450.0,
        "label": "共振推荐", "conflict": False, "buy_count": 2,
        "strategy_details": {
            "trend_momentum": {"score": 74.0, "signal": "BUY", "reason": "ADX=25, EMA金叉"},
            "mean_reversion": {"score": 68.0, "signal": "BUY", "reason": "RSI(2)=8超卖反弹"},
            "high52w_breakout": {"score": 40.0, "signal": "NEUTRAL", "reason": ""},
            "fundamental_tech": {"score": 50.0, "signal": "NEUTRAL", "reason": ""},
        },
    },
]

POSITIONS = [
    {"symbol": "NVDA", "shares": 50, "entry_price": 880.0, "current_price": 920.0},
]

ACTIONS = [
    {"symbol": "NVDA", "action": "MOVE_STOP", "reason": "盈利>2×ATR，建议移动止损到成本价"},
]

DISCOVERIES = [
    {"symbol": "PLTR", "reason": "RS强度: 15.0% vs SPY 3.0%"},
]

RETRO_ITEMS = [
    RetrospectiveItem(
        symbol="NVDA", days_ago=1, prior_date="2026-03-24",
        prior_entry=890.0, prior_stop=850.0, prior_score=88.0, prior_strategy="TM",
        today_price=903.0, today_signal="BUY", today_score=91.0, today_composite=85.0,
        price_change_pct=1.46, status="VALID",
        verdict="信号仍BUY(综合85分)，价格+1.5%，可考虑入场",
    ),
    RetrospectiveItem(
        symbol="MSFT", days_ago=1, prior_date="2026-03-24",
        prior_entry=420.0, prior_stop=405.0, prior_score=76.0, prior_strategy="TM",
        today_price=452.0, today_signal="BUY", today_score=74.0, today_composite=0.0,
        price_change_pct=7.62, status="MISSED",
        verdict="涨幅7.6%已超7%，错过最佳入场，放弃",
    ),
]


class TestDailyReporter:

    def test_terminal_report_format(self, reporter):
        text = reporter.generate("2026-03-20", EQUITY, ACTIONS, CANDIDATES,
                                 POSITIONS, DISCOVERIES, "TRENDING_UP")
        assert "ACTION REQUIRED" in text
        assert "NEW CANDIDATES" in text
        assert "OPEN POSITIONS" in text
        assert "ADVISORY DAILY REPORT" in text

    def test_html_report_generated(self, reporter, tmp_path):
        reporter.generate("2026-03-20", EQUITY, ACTIONS, CANDIDATES,
                          POSITIONS, DISCOVERIES, "TRENDING_UP")
        html_file = tmp_path / "advisory_2026-03-20.html"
        assert html_file.exists()
        content = html_file.read_text(encoding="utf-8")
        assert len(content) > 100

    def test_html_contains_sections(self, reporter, tmp_path):
        reporter.generate("2026-03-20", EQUITY, ACTIONS, CANDIDATES,
                          POSITIONS, DISCOVERIES, "TRENDING_UP")
        html_file = tmp_path / "advisory_2026-03-20.html"
        content = html_file.read_text(encoding="utf-8")
        assert "账户概况" in content
        assert "ACTION REQUIRED" in content
        assert "NEW CANDIDATES" in content
        assert "OPEN POSITIONS" in content
        assert "动态发现" in content

    def test_empty_portfolio(self, reporter):
        text = reporter.generate("2026-03-20", EQUITY, [], [], [], [], "UNKNOWN")
        assert "无需操作" in text
        assert "无新候选信号" in text
        assert "无持仓" in text

    def test_no_candidates(self, reporter):
        text = reporter.generate("2026-03-20", EQUITY, [], [], POSITIONS, [], "RANGING")
        assert "无新候选信号" in text

    def test_conflict_marked(self, reporter):
        conflict_candidates = [
            {
                "symbol": "MSFT", "composite_score": 65, "best_score": 65,
                "primary_signal": "BUY", "primary_strategy": "fundamental_tech",
                "entry_price": 420.0, "stop_loss": 410.0, "take_profit": 450.0,
                "label": "候选", "conflict": True, "buy_count": 1,
                "strategy_details": {},
            }
        ]
        text = reporter.generate("2026-03-20", EQUITY, [], conflict_candidates, [], [], "TRENDING_UP")
        assert "信号冲突" in text

    def test_strong_recommend_marker(self, reporter):
        text = reporter.generate("2026-03-20", EQUITY, [], CANDIDATES, [], [], "TRENDING_UP")
        assert "★" in text or "强烈推荐" in text


class TestDailyReporterRetrospective:

    def test_retrospective_section_appears(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=RETRO_ITEMS,
        )
        assert "回顾反思" in text
        assert "NVDA" in text

    def test_retro_icons_in_output(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=RETRO_ITEMS,
        )
        assert "✓" in text   # VALID
        assert "⚠" in text   # MISSED

    def test_retro_section_empty_when_no_items(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=[],
        )
        assert "回顾反思" in text
        assert "无未解决候选" in text

    def test_backward_compat_no_retro_param(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "ADVISORY DAILY REPORT" in text

    def test_retro_position_after_action_before_candidates(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=RETRO_ITEMS,
        )
        pos_action = text.index("ACTION REQUIRED")
        pos_retro = text.index("回顾反思")
        pos_candidates = text.index("NEW CANDIDATES")
        assert pos_action < pos_retro < pos_candidates


class TestDailyReporterDetailedReasons:

    def test_strong_recommend_shows_trigger(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "强烈推荐" in text
        assert "≥85" in text or "≥80" in text

    def test_strong_recommend_shows_buy_reasons(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "ADX=32超阈值" in text
        assert "距52周高点1.2%" in text

    def test_resonance_shows_strategy_names(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "共振" in text
        assert "TM" in text
        assert "MR" in text

    def test_candidate_without_strategy_details_renders(self, reporter):
        simple = [
            {"symbol": "TSLA", "composite_score": 65.0, "best_score": 65.0,
             "primary_signal": "BUY", "primary_strategy": "trend_momentum",
             "entry_price": 280.0, "stop_loss": 265.0, "take_profit": 310.0,
             "label": "候选", "conflict": False, "buy_count": 1,
             "strategy_details": {}},
        ]
        text = reporter.generate("2026-03-25", EQUITY, [], simple, [], [], "UNKNOWN")
        assert "TSLA" in text


class TestDailyReporterStrategySignals:
    """策略信号扫描（J2/N2M3）展示测试"""

    SIGNALS = [
        {"symbol": "AAPL", "strategy": "j2_signal",
         "entry_price": 175.0, "stop_loss": 168.0, "take_profit": 0.0,
         "reason": "EMA8上穿EMA21"},
        {"symbol": "NVDA", "strategy": "n2m3_signal",
         "entry_price": 890.0, "stop_loss": 840.0, "take_profit": 990.0,
         "reason": "回调后突破结构高点"},
    ]

    def test_strategy_signals_section_appears(self, reporter):
        text = reporter.generate(
            "2026-04-10", EQUITY, [], CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", strategy_signals=self.SIGNALS,
        )
        assert "策略信号扫描" in text
        assert "J2" in text
        assert "N2M3" in text

    def test_strategy_signals_symbols_listed(self, reporter):
        text = reporter.generate(
            "2026-04-10", EQUITY, [], CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", strategy_signals=self.SIGNALS,
        )
        assert "AAPL" in text
        assert "NVDA" in text

    def test_strategy_signals_empty_shows_no_signal(self, reporter):
        text = reporter.generate(
            "2026-04-10", EQUITY, [], CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", strategy_signals=[],
        )
        assert "无 BUY 信号" in text

    def test_backward_compat_no_strategy_signals_param(self, reporter):
        """不传 strategy_signals 不应报错"""
        text = reporter.generate(
            "2026-04-10", EQUITY, [], CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "ADVISORY DAILY REPORT" in text
        assert "策略信号扫描" in text
