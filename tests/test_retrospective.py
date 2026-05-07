"""Tests for advisory/reports/retrospective.py"""
import pytest
from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.reports.retrospective import (
    RetrospectiveAnalyzer,
    RetrospectiveItem,
    STATUS_ENTERED,
    STATUS_FLIPPED,
    STATUS_STOPPED,
    STATUS_WEAKENED,
    STATUS_MISSED,
    STATUS_CAUTION,
    STATUS_VALID,
)


# ── helpers ────────────────────────────────────────────────────────────────

def _make_db_with_scores(tmp_path, scores: list[dict]) -> PortfolioDB:
    """Create a PortfolioDB and insert score rows."""
    db = PortfolioDB(str(tmp_path / "test_retro.db"))
    for s in scores:
        db.upsert_daily_score(
            date=s["date"],
            symbol=s["symbol"],
            strategy=s["strategy"],
            score=s.get("score", 75.0),
            signal=s.get("signal", "BUY"),
            entry_price=s.get("entry_price"),
            stop_loss=s.get("stop_loss"),
            take_profit=s.get("take_profit"),
            confidence=s.get("confidence", 0.8),
            reason=s.get("reason", "test"),
        )
    return db


def _make_analyzer(db, buy_threshold=70, min_buy_count=2) -> RetrospectiveAnalyzer:
    return RetrospectiveAnalyzer(
        db=db,
        config={"single_strategy_candidate": buy_threshold, "min_buy_count": min_buy_count},
    )


def _two_strat_buy(
    date: str, symbol: str, score: float = 80.0,
    entry_price: float = 200.0, stop_loss: float = 190.0, take_profit: float = 220.0
) -> list[dict]:
    """两个主策略同时 BUY，满足 min_buy_count=2 要求"""
    return [
        {
            "date": date, "symbol": symbol, "strategy": "trend_momentum",
            "score": score, "signal": "BUY",
            "entry_price": entry_price, "stop_loss": stop_loss, "take_profit": take_profit,
        },
        {
            "date": date, "symbol": symbol, "strategy": "high52w_breakout",
            "score": score - 2.0, "signal": "BUY",
            "entry_price": entry_price, "stop_loss": stop_loss, "take_profit": take_profit,
        },
    ]


# ── TestGetPriorTradingDates ───────────────────────────────────────────────

class TestGetPriorTradingDates:

    def _analyzer(self, tmp_path):
        db = _make_db_with_scores(tmp_path, [])
        return _make_analyzer(db)

    def test_returns_three_dates(self, tmp_path):
        az = self._analyzer(tmp_path)
        dates = az._get_prior_trading_dates("2026-03-25", 3)
        assert len(dates) == 3

    def test_skips_weekend_monday_input(self, tmp_path):
        """Monday 2026-03-23 → 1 day prior should be Friday 2026-03-20"""
        az = self._analyzer(tmp_path)
        dates = az._get_prior_trading_dates("2026-03-23", 3)
        assert dates[0] == "2026-03-20"  # Friday

    def test_returns_descending_dates(self, tmp_path):
        az = self._analyzer(tmp_path)
        dates = az._get_prior_trading_dates("2026-03-25", 3)
        # dates[0] should be most recent (1 day ago), dates[2] is oldest
        assert dates[0] > dates[1] > dates[2]


# ── TestDetermineStatus ───────────────────────────────────────────────────

class TestDetermineStatus:

    @pytest.fixture
    def az(self, tmp_path):
        db = _make_db_with_scores(tmp_path, [])
        return _make_analyzer(db)

    def _call(self, az, today_price=100.0, today_signal="BUY", today_score=75.0,
              prior_entry=100.0, prior_stop=95.0, is_in_portfolio=False):
        return az._determine_status(
            today_price=today_price,
            today_signal=today_signal,
            today_score=today_score,
            prior_entry=prior_entry,
            prior_stop=prior_stop,
            is_in_portfolio=is_in_portfolio,
        )

    def test_entered_when_in_portfolio(self, az):
        status, verdict = self._call(az, is_in_portfolio=True)
        assert status == STATUS_ENTERED
        assert "持仓" in verdict

    def test_flipped_when_sell_signal(self, az):
        status, verdict = self._call(az, today_signal="SELL")
        assert status == STATUS_FLIPPED
        assert "SELL" in verdict

    def test_stopped_when_price_below_stop(self, az):
        status, verdict = self._call(az, today_price=94.0, prior_stop=95.0, today_signal="BUY")
        assert status == STATUS_STOPPED
        assert "止损" in verdict

    def test_weakened_when_neutral_signal(self, az):
        status, verdict = self._call(az, today_signal="NEUTRAL")
        assert status == STATUS_WEAKENED

    def test_missed_when_price_up_more_than_7pct(self, az):
        # prior_stop=95, prior_entry=100 → stop_dist=5%, missed_pct=max(10%,7%)=10%
        # today_price=115 → +15% > 10% → MISSED
        status, verdict = self._call(az, today_price=115.0, prior_entry=100.0, prior_stop=95.0)
        assert status == STATUS_MISSED
        assert "错过" in verdict

    def test_caution_when_price_up_3_to_7pct(self, az):
        # prior_stop=95, prior_entry=100 → stop_dist=5%, caution_pct=max(5%,2%)=5%
        # today_price=106 → +6% > 5% < 10% → CAUTION
        status, verdict = self._call(az, today_price=106.0, prior_entry=100.0, prior_stop=95.0)
        assert status == STATUS_CAUTION
        assert "追高" in verdict or "谨慎" in verdict

    def test_valid_when_price_up_less_than_3pct(self, az):
        status, verdict = self._call(az, today_price=102.0, prior_entry=100.0)
        assert status == STATUS_VALID

    def test_valid_when_price_down_not_at_stop(self, az):
        """Price is below entry but above stop → VALID"""
        status, verdict = self._call(az, today_price=97.0, prior_entry=100.0, prior_stop=95.0)
        assert status == STATUS_VALID
        assert "便宜" in verdict or "BUY" in verdict

    def test_unknown_signal_does_not_trigger_weakened(self, az):
        """UNKNOWN signal should not match NEUTRAL → falls through to VALID"""
        status, verdict = self._call(az, today_signal="UNKNOWN", today_price=102.0)
        assert status != STATUS_WEAKENED

    def test_entered_takes_priority_over_flipped(self, az):
        """is_in_portfolio=True AND sell signal → ENTERED wins"""
        status, verdict = self._call(az, is_in_portfolio=True, today_signal="SELL")
        assert status == STATUS_ENTERED

    def test_stopped_takes_priority_over_weakened(self, az):
        """price < stop AND signal=NEUTRAL → STOPPED wins"""
        status, verdict = self._call(
            az, today_price=94.0, prior_stop=95.0, today_signal="NEUTRAL"
        )
        assert status == STATUS_STOPPED

    def test_caution_uses_stop_distance(self, az):
        """宽止损股票的 CAUTION 阈值应高于固定3%"""
        # prior_stop=540, prior_entry=600, stop_dist=10%, caution_pct=10%
        # today_price=660 (+10%), 恰好在边界，允许 CAUTION 或 VALID
        status, verdict = self._call(az, today_price=660.0, prior_entry=600.0,
                                      prior_stop=540.0, today_signal="BUY")
        assert status in (STATUS_CAUTION, STATUS_VALID)

    def test_missed_low_volatility_stock(self, az):
        """低波动股票（止损距3%），7%涨幅触发MISSED"""
        # prior_stop=97, prior_entry=100, stop_dist=3%, missed_pct=max(6%,7%)=7%
        status, _ = self._call(az, today_price=107.0, prior_entry=100.0,
                                prior_stop=97.0, today_signal="BUY")
        assert status == STATUS_MISSED

    def test_caution_high_volatility_wide_stop(self, az):
        """高波动股票（止损距15%），+5%不触发CAUTION"""
        # prior_stop=85, prior_entry=100, stop_dist=15%, caution_pct=15%
        status, _ = self._call(az, today_price=105.0, prior_entry=100.0,
                                prior_stop=85.0, today_signal="BUY")
        assert status == STATUS_VALID


# ── TestRetrospectiveAnalyzerAnalyze ─────────────────────────────────────

class TestRetrospectiveAnalyzerAnalyze:

    def test_returns_valid_item_for_prior_buy(self, tmp_path):
        """Prior BUY score (2 main strategies) → returns a VALID RetrospectiveItem"""
        # 2026-03-25 is a Wednesday, 1 trading day prior is 2026-03-24
        db = _make_db_with_scores(tmp_path, _two_strat_buy(
            "2026-03-24", "AAPL", score=80.0,
            entry_price=200.0, stop_loss=190.0, take_profit=220.0,
        ))
        az = _make_analyzer(db)
        items = az.analyze(
            run_date="2026-03-25",
            today_prices={"AAPL": 202.0},
            today_scores={"AAPL": {}},
            open_positions=[],
        )
        assert len(items) == 1
        item = items[0]
        assert isinstance(item, RetrospectiveItem)
        assert item.symbol == "AAPL"
        assert item.days_ago == 1
        assert item.prior_date == "2026-03-24"
        assert item.prior_entry == 200.0
        assert item.status == STATUS_VALID

    def test_deduplication_keeps_most_recent(self, tmp_path):
        """Same symbol on days_ago=1 and days_ago=3 → only days_ago=1 kept"""
        # 2026-03-25: prior dates = 2026-03-24 (1d), 2026-03-21 (2d), 2026-03-20 (3d)
        db = _make_db_with_scores(tmp_path,
            _two_strat_buy("2026-03-20", "NVDA", score=78.0,
                           entry_price=850.0, stop_loss=820.0, take_profit=920.0)
            + _two_strat_buy("2026-03-24", "NVDA", score=82.0,
                             entry_price=860.0, stop_loss=830.0, take_profit=930.0)
        )
        az = _make_analyzer(db)
        items = az.analyze(
            run_date="2026-03-25",
            today_prices={"NVDA": 862.0},
            today_scores={},
            open_positions=[],
        )
        nvda_items = [i for i in items if i.symbol == "NVDA"]
        assert len(nvda_items) == 1
        assert nvda_items[0].days_ago == 1
        assert nvda_items[0].prior_entry == 860.0

    def test_entered_when_symbol_in_open_positions(self, tmp_path):
        """Symbol in open_positions → status=ENTERED"""
        db = _make_db_with_scores(tmp_path, _two_strat_buy(
            "2026-03-24", "MSFT", score=75.0,
            entry_price=420.0, stop_loss=400.0, take_profit=460.0,
        ))
        az = _make_analyzer(db)
        items = az.analyze(
            run_date="2026-03-25",
            today_prices={"MSFT": 425.0},
            today_scores={},
            open_positions=[{"symbol": "MSFT", "strategy": "high52w_breakout"}],
        )
        assert len(items) == 1
        assert items[0].status == STATUS_ENTERED

    def test_skips_symbol_without_entry_price(self, tmp_path):
        """BUY score without entry_price → skipped (no item returned)"""
        db = _make_db_with_scores(tmp_path, [
            {
                "date": "2026-03-24",
                "symbol": "TSLA",
                "strategy": "trend_momentum",
                "score": 80.0,
                "signal": "BUY",
                "entry_price": None,  # missing entry
                "stop_loss": None,
                "take_profit": None,
            }
        ])
        az = _make_analyzer(db)
        items = az.analyze(
            run_date="2026-03-25",
            today_prices={"TSLA": 250.0},
            today_scores={},
            open_positions=[],
        )
        tsla_items = [i for i in items if i.symbol == "TSLA"]
        assert len(tsla_items) == 0

    def test_unknown_signal_when_not_in_today_scores_gives_valid(self, tmp_path):
        """Symbol not in today_scores → today_signal=UNKNOWN → status=VALID (not WEAKENED)"""
        db = _make_db_with_scores(tmp_path, _two_strat_buy(
            "2026-03-24", "AMD", score=77.0,
            entry_price=150.0, stop_loss=143.0, take_profit=165.0,
        ))
        az = _make_analyzer(db)
        items = az.analyze(
            run_date="2026-03-25",
            today_prices={"AMD": 152.0},
            today_scores={},   # AMD not present
            open_positions=[],
        )
        assert len(items) == 1
        assert items[0].today_signal == "UNKNOWN"
        assert items[0].status == STATUS_VALID


# ── TestGetTodaySignal ────────────────────────────────────────────────────

    def test_single_strategy_buy_excluded(self, tmp_path):
        """只有 1 个主策略 BUY（不满足 min_buy_count=2）→ 不出现在回顾列表"""
        db = _make_db_with_scores(tmp_path, [
            {
                "date": "2026-03-24", "symbol": "GOOG",
                "strategy": "trend_momentum", "score": 85.0,
                "signal": "BUY", "entry_price": 180.0,
                "stop_loss": 170.0, "take_profit": 200.0,
            }
        ])
        az = _make_analyzer(db)  # min_buy_count=2 by default
        items = az.analyze(
            run_date="2026-03-25",
            today_prices={"GOOG": 182.0},
            today_scores={},
            open_positions=[],
        )
        assert len([i for i in items if i.symbol == "GOOG"]) == 0

    def test_j2_n2m3_signals_excluded_from_retrospective(self, tmp_path):
        """j2_signal / n2m3_signal BUY 不应出现在回顾反思中（非主系统推荐）"""
        db = _make_db_with_scores(tmp_path, [
            {
                "date": "2026-03-24", "symbol": "AAPL",
                "strategy": "j2_signal", "score": 100.0,
                "signal": "BUY", "entry_price": 260.0,
                "stop_loss": 250.0, "take_profit": 280.0,
            },
            {
                "date": "2026-03-24", "symbol": "ABNB",
                "strategy": "n2m3_signal", "score": 100.0,
                "signal": "BUY", "entry_price": 130.0,
                "stop_loss": 120.0, "take_profit": 150.0,
            },
        ])
        az = _make_analyzer(db)
        items = az.analyze(
            run_date="2026-03-25",
            today_prices={"AAPL": 260.49, "ABNB": 129.16},
            today_scores={},
            open_positions=[],
        )
        assert len(items) == 0, "j2/n2m3 信号不应出现在回顾反思中"


# ── TestGetTodaySignal ────────────────────────────────────────────────────


class TestGetTodaySignal:

    def test_returns_unknown_when_symbol_missing(self):
        a = RetrospectiveAnalyzer(db=None, config={})
        signal, score = a._get_today_signal("AAPL", {})
        assert signal == "UNKNOWN"
        assert score == 0.0

    def test_handles_plain_dict_results(self):
        """today_scores contains plain dicts (not ScorerResult objects)"""
        a = RetrospectiveAnalyzer(db=None, config={})
        today_scores = {
            "AAPL": {
                "trend_momentum": {"score": 75.0, "signal": "BUY"},
                "mean_reversion": {"score": 60.0, "signal": "NEUTRAL"},
            }
        }
        signal, score = a._get_today_signal("AAPL", today_scores)
        assert signal == "BUY"
        assert score == 75.0

    def test_handles_object_results(self):
        """today_scores contains ScorerResult-like objects"""
        a = RetrospectiveAnalyzer(db=None, config={})
        MockResult = type("MockResult", (), {"score": 80.0, "signal": "BUY"})
        today_scores = {"AAPL": {"trend_momentum": MockResult()}}
        signal, score = a._get_today_signal("AAPL", today_scores)
        assert signal == "BUY"
        assert score == 80.0


# ── TestReconstructPriorCandidates — 资格修复 ────────────────────────────
#
# Bug（已修复）：旧逻辑在 _reconstruct_prior_candidates 中额外要求 score>=70，
# 比 Ranker 的 buy_count 门槛更严，导致低分 BUY 策略被漏掉。
# 新逻辑：资格判断仅看 signal=="BUY"，不设分数门槛。
#
# 这组测试专门验证该修复行为。

class TestReconstructPriorCandidates:

    def _make_analyzer_with_scores(self, tmp_path, scores) -> RetrospectiveAnalyzer:
        db = _make_db_with_scores(tmp_path, scores)
        return _make_analyzer(db, min_buy_count=2)

    def _raw_scores(self, tmp_path, scores):
        """把 scores 写入 DB，再读出 raw_scores（模拟 DB 返回格式）"""
        db = _make_db_with_scores(tmp_path, scores)
        date = scores[0]["date"]
        return db.get_daily_scores(date)

    # ── 核心修复：低分 BUY 不再被排除 ─────────────────────────────────

    def test_low_score_buy_qualifies_with_second_buy(self, tmp_path):
        """
        BUG FIX 验证：一个策略 score=45（低于旧门槛70），另一个 score=80，
        两者都是 BUY → 应满足 min_buy_count=2，出现在候选列表。

        旧逻辑：score=45 的行被 score>=70 过滤，只剩1条，不满足 min_buy_count=2 → 遗漏。
        新逻辑：无分数门槛，2条BUY都计入 → 满足 min_buy_count=2 → 正确入选。
        """
        scores = [
            {
                "date": "2026-03-24", "symbol": "TPL",
                "strategy": "mean_reversion",
                "score": 45.0,      # 低于旧门槛 70
                "signal": "BUY",
                "entry_price": 410.0, "stop_loss": 380.0, "take_profit": 450.0,
            },
            {
                "date": "2026-03-24", "symbol": "TPL",
                "strategy": "fundamental_tech",
                "score": 80.0,      # 高于门槛
                "signal": "BUY",
                "entry_price": 410.0, "stop_loss": 380.0, "take_profit": 450.0,
            },
        ]
        raw = self._raw_scores(tmp_path, scores)
        az = RetrospectiveAnalyzer(db=None, config={"min_buy_count": 2})
        candidates = az._reconstruct_prior_candidates(raw)
        symbols = [c[0] for c in candidates]
        assert "TPL" in symbols, (
            "score=45 的 BUY 策略在新逻辑下应计入 buy_count；"
            "若不出现说明旧 score>=70 过滤仍存在"
        )

    def test_score_zero_buy_still_counts_toward_min_buy_count(self, tmp_path):
        """极端情况：score=0 的 BUY 也应计入 buy_count（纯 signal 判断）。"""
        scores = [
            {
                "date": "2026-03-24", "symbol": "XOM",
                "strategy": "mean_reversion",
                "score": 0.0,
                "signal": "BUY",
                "entry_price": 100.0, "stop_loss": 90.0, "take_profit": 115.0,
            },
            {
                "date": "2026-03-24", "symbol": "XOM",
                "strategy": "trend_momentum",
                "score": 75.0,
                "signal": "BUY",
                "entry_price": 100.0, "stop_loss": 90.0, "take_profit": 115.0,
            },
        ]
        raw = self._raw_scores(tmp_path, scores)
        az = RetrospectiveAnalyzer(db=None, config={"min_buy_count": 2})
        candidates = az._reconstruct_prior_candidates(raw)
        assert any(c[0] == "XOM" for c in candidates)

    # ── 仍正确排除的情形 ──────────────────────────────────────────────

    def test_single_buy_excluded_regardless_of_score(self, tmp_path):
        """只有 1 条 BUY（即使高分）→ 不满足 min_buy_count=2 → 不入选。"""
        scores = [
            {
                "date": "2026-03-24", "symbol": "NVDA",
                "strategy": "trend_momentum",
                "score": 95.0,
                "signal": "BUY",
                "entry_price": 500.0, "stop_loss": 470.0, "take_profit": 560.0,
            },
            {
                "date": "2026-03-24", "symbol": "NVDA",
                "strategy": "high52w_breakout",
                "score": 88.0,
                "signal": "NEUTRAL",   # 非 BUY
                "entry_price": None, "stop_loss": None, "take_profit": None,
            },
        ]
        raw = self._raw_scores(tmp_path, scores)
        az = RetrospectiveAnalyzer(db=None, config={"min_buy_count": 2})
        candidates = az._reconstruct_prior_candidates(raw)
        assert not any(c[0] == "NVDA" for c in candidates)

    def test_entry_price_selection_prefers_highest_score(self, tmp_path):
        """
        两条 BUY 有不同 entry_price，应选分数最高的那条作为入场参考。
        （新逻辑：低分 BUY 计入资格，但 entry_price 仍取最高分策略）
        """
        scores = [
            {
                "date": "2026-03-24", "symbol": "AMZN",
                "strategy": "trend_momentum",
                "score": 88.0,
                "signal": "BUY",
                "entry_price": 200.0,   # 高分策略的入场价
                "stop_loss": 185.0, "take_profit": 230.0,
            },
            {
                "date": "2026-03-24", "symbol": "AMZN",
                "strategy": "mean_reversion",
                "score": 45.0,
                "signal": "BUY",
                "entry_price": 195.0,   # 低分策略的入场价（不应被选）
                "stop_loss": 180.0, "take_profit": 215.0,
            },
        ]
        raw = self._raw_scores(tmp_path, scores)
        az = RetrospectiveAnalyzer(db=None, config={"min_buy_count": 2})
        candidates = az._reconstruct_prior_candidates(raw)
        amzn = next((c for c in candidates if c[0] == "AMZN"), None)
        assert amzn is not None
        symbol, entry, stop, score, abbr = amzn
        assert entry == 200.0, f"应选最高分策略（score=88）的入场价 200.0，实际得到 {entry}"
        assert score == 88.0

    def test_max_candidates_truncates_results(self, tmp_path):
        """max_daily_candidates 限制返回数量，超出部分被截断。"""
        scores = []
        for i, sym in enumerate(["A", "B", "C", "D", "E"]):
            for strat in ("trend_momentum", "high52w_breakout"):
                scores.append({
                    "date": "2026-03-24", "symbol": sym,
                    "strategy": strat,
                    "score": 70.0 + i,
                    "signal": "BUY",
                    "entry_price": 100.0 + i, "stop_loss": 90.0, "take_profit": 120.0,
                })
        raw = self._raw_scores(tmp_path, scores)
        az = RetrospectiveAnalyzer(
            db=None,
            config={"min_buy_count": 2, "max_daily_candidates": 3},
        )
        candidates = az._reconstruct_prior_candidates(raw)
        assert len(candidates) <= 3
