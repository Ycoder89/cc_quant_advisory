"""Tests for advisory/scorers/base_scorer.py"""
import pytest
import pandas as pd
from advisory.scorers.base_scorer import BaseScorer, ScorerResult


def test_scorer_result_creation():
    r = ScorerResult(
        symbol="AAPL", strategy="test", score=75, signal="BUY",
        entry_price=175, stop_loss=165, take_profit=195,
        confidence=0.8, reason="test reason",
    )
    assert r.score == 75
    assert r.signal == "BUY"
    assert r.symbol == "AAPL"


def test_cannot_instantiate_base():
    with pytest.raises(TypeError):
        BaseScorer(params={})


def test_neutral_result():
    class DummyScorer(BaseScorer):
        @property
        def name(self):
            return "dummy"

        def score(self, symbol, daily_bars, fundamentals=None, market_regime=None):
            return self._neutral_result(symbol, "no signal")

    s = DummyScorer(params={})
    r = s.score("AAPL", pd.DataFrame())
    assert r.score == 0
    assert r.signal == "NEUTRAL"
    assert r.strategy == "dummy"
    assert r.reason == "no signal"
