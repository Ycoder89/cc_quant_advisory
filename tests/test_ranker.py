"""Tests for advisory/scorers/ranker.py"""
from advisory.scorers.ranker import Ranker
from advisory.scorers.base_scorer import ScorerResult


def _make_result(symbol, strategy, score, signal, entry=None, sl=None, tp=None, reason=""):
    return ScorerResult(
        symbol=symbol, strategy=strategy, score=score, signal=signal,
        entry_price=entry, stop_loss=sl, take_profit=tp,
        confidence=min(score / 100, 1.0), reason=reason,
    )


WEIGHTS = {
    "trend_momentum": 0.30,
    "high52w_breakout": 0.25,
    "mean_reversion": 0.20,
    "fundamental_tech": 0.25,
}

CONFIG = {
    "min_composite_score": 60,
    "single_strategy_candidate": 70,
    "strong_recommend_composite": 80,
    "strong_recommend_single": 85,
    "max_daily_candidates": 5,
    "max_sector_positions": 3,
}


def _ranker():
    return Ranker(weights=WEIGHTS, config=CONFIG)


class TestRanker:

    def test_composite_score_best_first(self):
        """一只趋势强股(TM=90, others=0) → composite = 90*0.5 + (90*0.3)*0.5 = 45+13.5 = 58.5"""
        scores = {
            "AAPL": {
                "trend_momentum": _make_result("AAPL", "trend_momentum", 90, "BUY", 175, 165, 195),
                "high52w_breakout": _make_result("AAPL", "high52w_breakout", 0, "NEUTRAL"),
                "mean_reversion": _make_result("AAPL", "mean_reversion", 0, "NEUTRAL"),
                "fundamental_tech": _make_result("AAPL", "fundamental_tech", 0, "NEUTRAL"),
            }
        }
        results = _ranker().rank(scores, sector_map={"AAPL": "tech"})
        assert len(results) == 1
        assert results[0]["composite_score"] == 58.5

    def test_weighted_avg_wins(self):
        """多策略均匀得分时 composite = best*0.5 + wavg*0.5"""
        scores = {
            "MSFT": {
                "trend_momentum": _make_result("MSFT", "trend_momentum", 70, "BUY", 420, 410, 450),
                "high52w_breakout": _make_result("MSFT", "high52w_breakout", 65, "BUY", 420, 410, 450),
                "mean_reversion": _make_result("MSFT", "mean_reversion", 60, "HOLD"),
                "fundamental_tech": _make_result("MSFT", "fundamental_tech", 70, "BUY", 420, 410, 450),
            }
        }
        results = _ranker().rank(scores, sector_map={"MSFT": "tech"})
        assert len(results) == 1
        # weighted_avg = 70*0.3 + 65*0.25 + 60*0.2 + 70*0.25 = 21+16.25+12+17.5 = 66.75
        # best = 70
        # composite = 70*0.5 + 66.75*0.5 = 35 + 33.375 = 68.375 → 68.4
        assert results[0]["composite_score"] == 68.4  # rounded

    def test_candidate_min_score(self):
        """composite < 60 且无单策略 BUY ≥70 → 不入选"""
        scores = {
            "WEAK": {
                "trend_momentum": _make_result("WEAK", "trend_momentum", 30, "NEUTRAL"),
                "high52w_breakout": _make_result("WEAK", "high52w_breakout", 20, "NEUTRAL"),
                "mean_reversion": _make_result("WEAK", "mean_reversion", 10, "NEUTRAL"),
                "fundamental_tech": _make_result("WEAK", "fundamental_tech", 15, "NEUTRAL"),
            }
        }
        results = _ranker().rank(scores, sector_map={"WEAK": "tech"})
        assert len(results) == 0

    def test_single_strategy_strong_signal(self):
        """某策略 score=75 + BUY，即使 composite < 60 也入选"""
        scores = {
            "TSLA": {
                "trend_momentum": _make_result("TSLA", "trend_momentum", 75, "BUY", 250, 240, 280),
                "high52w_breakout": _make_result("TSLA", "high52w_breakout", 0, "NEUTRAL"),
                "mean_reversion": _make_result("TSLA", "mean_reversion", 0, "NEUTRAL"),
                "fundamental_tech": _make_result("TSLA", "fundamental_tech", 0, "NEUTRAL"),
            }
        }
        results = _ranker().rank(scores, sector_map={"TSLA": "auto"})
        # composite = 75*0.5 + (75*0.3)*0.5 = 37.5 + 11.25 = 48.75 < 60
        # 但单策略 75 >= 70 + BUY → 入选
        assert len(results) == 1
        assert results[0]["single_buy"] is True
        assert results[0]["label"] == "单策略推荐"

    def test_max_5_candidates_per_day(self):
        """超过5个候选时只返回 top 5"""
        scores = {}
        for i in range(8):
            sym = f"STOCK{i}"
            scores[sym] = {
                "trend_momentum": _make_result(sym, "trend_momentum", 90 - i * 2, "BUY", 100, 90, 120),
                "high52w_breakout": _make_result(sym, "high52w_breakout", 70, "BUY", 100, 90, 120),
                "mean_reversion": _make_result(sym, "mean_reversion", 60, "HOLD"),
                "fundamental_tech": _make_result(sym, "fundamental_tech", 65, "BUY", 100, 90, 120),
            }
        sector_map = {f"STOCK{i}": f"sector{i}" for i in range(8)}
        results = _ranker().rank(scores, sector_map=sector_map)
        assert len(results) == 5

    def test_max_3_per_sector(self):
        """同行业超过3只时只保留前3"""
        scores = {}
        for i in range(5):
            sym = f"TECH{i}"
            scores[sym] = {
                "trend_momentum": _make_result(sym, "trend_momentum", 80, "BUY", 100, 90, 120),
                "high52w_breakout": _make_result(sym, "high52w_breakout", 70, "BUY", 100, 90, 120),
                "mean_reversion": _make_result(sym, "mean_reversion", 50, "HOLD"),
                "fundamental_tech": _make_result(sym, "fundamental_tech", 60, "BUY", 100, 90, 120),
            }
        # 全部同行业
        sector_map = {f"TECH{i}": "tech" for i in range(5)}
        results = _ranker().rank(scores, sector_map=sector_map)
        assert len(results) <= 3

    def test_strong_recommend_label(self):
        """composite >= 80 标记'强烈推荐'"""
        scores = {
            "NVDA": {
                "trend_momentum": _make_result("NVDA", "trend_momentum", 95, "BUY", 900, 880, 960),
                "high52w_breakout": _make_result("NVDA", "high52w_breakout", 80, "BUY", 900, 880, 960),
                "mean_reversion": _make_result("NVDA", "mean_reversion", 40, "NEUTRAL"),
                "fundamental_tech": _make_result("NVDA", "fundamental_tech", 85, "BUY", 900, 880, 960),
            }
        }
        results = _ranker().rank(scores, sector_map={"NVDA": "semi"})
        assert results[0]["label"] == "强烈推荐"

    def test_signal_conflict_resolution(self):
        """趋势 BUY + 均值回归 SELL → 以最高分策略为主，标记冲突"""
        scores = {
            "MSFT": {
                "trend_momentum": _make_result("MSFT", "trend_momentum", 80, "BUY", 420, 408, 450),
                "high52w_breakout": _make_result("MSFT", "high52w_breakout", 30, "NEUTRAL"),
                "mean_reversion": _make_result("MSFT", "mean_reversion", 10, "SELL"),
                "fundamental_tech": _make_result("MSFT", "fundamental_tech", 60, "HOLD"),
            }
        }
        results = _ranker().rank(scores, sector_map={"MSFT": "tech"})
        assert len(results) == 1
        assert results[0]["primary_signal"] == "BUY"
        assert results[0]["primary_strategy"] == "trend_momentum"
        assert results[0]["entry_price"] == 420
        assert results[0]["conflict"] is True

    def test_no_conflict_when_aligned(self):
        """所有策略信号一致时无冲突"""
        scores = {
            "GOOG": {
                "trend_momentum": _make_result("GOOG", "trend_momentum", 70, "BUY", 170, 160, 190),
                "high52w_breakout": _make_result("GOOG", "high52w_breakout", 65, "BUY", 170, 160, 190),
                "mean_reversion": _make_result("GOOG", "mean_reversion", 30, "NEUTRAL"),
                "fundamental_tech": _make_result("GOOG", "fundamental_tech", 60, "HOLD"),
            }
        }
        results = _ranker().rank(scores, sector_map={"GOOG": "tech"})
        assert results[0]["conflict"] is False

    def test_composite_multi_strategy_resonance(self):
        """两策略都买时，合成得分应高于单策略"""
        config_no_gate = {**CONFIG, "min_buy_count": 1}
        ranker = Ranker(weights=WEIGHTS, config=config_no_gate)
        scores = {
            "AAPL": {
                "trend_momentum": _make_result("AAPL", "trend_momentum", 90, "BUY", 175, 165, 195),
                "high52w_breakout": _make_result("AAPL", "high52w_breakout", 80, "BUY", 175, 165, 195),
                "mean_reversion": _make_result("AAPL", "mean_reversion", 40, "NEUTRAL"),
                "fundamental_tech": _make_result("AAPL", "fundamental_tech", 40, "NEUTRAL"),
            }
        }
        results = ranker.rank(scores, sector_map={"AAPL": "tech"})
        # weighted_avg = 90*0.3 + 80*0.25 + 40*0.2 + 40*0.25 = 27+20+8+10 = 65.0
        # composite = 90*0.5 + 65.0*0.5 = 45 + 32.5 = 77.5 > 70 ✓
        assert len(results) == 1
        assert results[0]["composite_score"] > 70  # multi-strategy resonance pushes above 70

    def test_composite_single_strategy_below_60(self):
        """单策略买时，合成得分应低于60"""
        config_no_gate = {**CONFIG, "min_buy_count": 1}
        ranker = Ranker(weights=WEIGHTS, config=config_no_gate)
        scores = {
            "AAPL": {
                "trend_momentum": _make_result("AAPL", "trend_momentum", 80, "BUY", 175, 165, 195),
                "high52w_breakout": _make_result("AAPL", "high52w_breakout", 0, "NEUTRAL"),
                "mean_reversion": _make_result("AAPL", "mean_reversion", 0, "NEUTRAL"),
                "fundamental_tech": _make_result("AAPL", "fundamental_tech", 0, "NEUTRAL"),
            }
        }
        results = ranker.rank(scores, sector_map={"AAPL": "tech"})
        # weighted_avg = 80*0.3 + 0*0.25 + 0*0.2 + 0*0.25 = 24.0
        # composite = 80*0.5 + 24.0*0.5 = 40 + 12 = 52.0 < 60 ✓
        # 单策略 TM=80 >= 70 + BUY → single_buy=True → 入选
        assert len(results) == 1
        assert results[0]["composite_score"] < 60  # single strategy can't push above 60

    def test_hard_gate_single_buy_excluded(self):
        """min_buy_count=2时，单策略BUY不应入选"""
        config_strict = {**CONFIG, "min_buy_count": 2}
        ranker = Ranker(weights=WEIGHTS, config=config_strict)
        scores = {
            "AAPL": {
                "trend_momentum": _make_result("AAPL", "trend_momentum", 85, "BUY", 175, 165, 195),
                "high52w_breakout": _make_result("AAPL", "high52w_breakout", 40, "HOLD"),
                "mean_reversion": _make_result("AAPL", "mean_reversion", 40, "HOLD"),
                "fundamental_tech": _make_result("AAPL", "fundamental_tech", 40, "HOLD"),
            }
        }
        result = ranker.rank(scores, sector_map={"AAPL": "tech"})
        assert len(result) == 0  # hard gate: only 1 BUY < min_buy_count=2

    def test_hard_gate_two_buys_pass(self):
        """min_buy_count=2时，两策略BUY应入选"""
        config_strict = {**CONFIG, "min_buy_count": 2}
        ranker = Ranker(weights=WEIGHTS, config=config_strict)
        scores = {
            "AAPL": {
                "trend_momentum": _make_result("AAPL", "trend_momentum", 75, "BUY", 175, 165, 195),
                "high52w_breakout": _make_result("AAPL", "high52w_breakout", 65, "BUY", 175, 165, 195),
                "mean_reversion": _make_result("AAPL", "mean_reversion", 40, "HOLD"),
                "fundamental_tech": _make_result("AAPL", "fundamental_tech", 40, "HOLD"),
            }
        }
        result = ranker.rank(scores, sector_map={"AAPL": "tech"})
        assert len(result) == 1  # 2 BUYs >= min_buy_count=2

    def test_regime_weights_trending_down_suppresses_mr(self):
        """TRENDING_DOWN 时 MR 权重应被压低"""
        regime_weights = {
            "TRENDING_DOWN": {
                "trend_momentum": 1.3, "high52w_breakout": 0.8,
                "mean_reversion": 0.2, "fundamental_tech": 1.0,
            }
        }
        config_with_regime = {**CONFIG, "regime_weights": regime_weights}
        ranker = Ranker(weights=WEIGHTS, config=config_with_regime)
        effective = ranker._get_effective_weights("TRENDING_DOWN")
        assert effective["mean_reversion"] < WEIGHTS["mean_reversion"]
        assert effective["trend_momentum"] > WEIGHTS["trend_momentum"]

    def test_regime_weights_normalization(self):
        """调整后权重总和应与基础权重总和相同"""
        regime_weights = {"RANGING": {"trend_momentum": 0.8, "high52w_breakout": 1.0,
                                       "mean_reversion": 1.5, "fundamental_tech": 1.0}}
        config_with_regime = {**CONFIG, "regime_weights": regime_weights}
        ranker = Ranker(weights=WEIGHTS, config=config_with_regime)
        effective = ranker._get_effective_weights("RANGING")
        assert abs(sum(effective.values()) - sum(WEIGHTS.values())) < 0.001

    def test_regime_unknown_falls_back_to_base_weights(self):
        """传入未知 regime（如 'CRASH'）应回退到基础权重"""
        regime_weights = {"RANGING": {"trend_momentum": 0.8, "high52w_breakout": 1.0,
                                       "mean_reversion": 1.5, "fundamental_tech": 1.0}}
        config_with_regime = {**CONFIG, "regime_weights": regime_weights}
        ranker = Ranker(weights=WEIGHTS, config=config_with_regime)
        effective = ranker._get_effective_weights("CRASH")
        assert effective == WEIGHTS
