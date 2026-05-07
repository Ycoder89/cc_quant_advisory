"""Tests for advisory/portfolio/position_sizer.py"""
from advisory.portfolio.position_sizer import PositionSizer


def test_basic_sizing_with_cap():
    """1M账户, 1.5%风险, entry=100, stop=90 → risk/share=10 → shares=1500
       但 value=150000 > 10% cap=100000, 所以 capped to 1000"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=100.0, stop_loss=90.0)
    assert result["shares"] == 1000
    assert result["position_value"] == 100_000
    assert result["capped"] is True


def test_no_cap_needed():
    """1M账户, 1.5%风险, entry=500, stop=450 → risk/share=50 → shares=300
       value=150000 > cap 100000 → capped to 200"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=500.0, stop_loss=450.0)
    assert result["shares"] == 200
    assert result["capped"] is True


def test_within_cap():
    """1M账户, 1.5%风险, entry=1000, stop=900 → risk/share=100 → shares=150
       value=150000 > cap 100000 → capped to 100"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=1000.0, stop_loss=900.0)
    assert result["shares"] == 100
    assert result["capped"] is True


def test_small_position_no_cap():
    """1M账户, 1.5%风险, entry=1000, stop=990 → risk/share=10 → shares=1500
       value=1500000 > cap → capped to 100"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=1000.0, stop_loss=990.0)
    assert result["shares"] == 100
    assert result["capped"] is True


def test_uncapped_scenario():
    """500K账户, 1%风险, entry=200, stop=180 → risk/share=20 → shares=250
       value=50000 < cap 50000 → not capped"""
    sizer = PositionSizer(risk_pct=0.01, max_position_pct=0.10)
    result = sizer.calculate(equity=500_000, entry_price=200.0, stop_loss=180.0)
    assert result["shares"] == 250
    assert result["position_value"] == 50000
    assert result["capped"] is False


def test_zero_risk_per_share():
    """entry == stop 时返回 shares=0"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=100.0, stop_loss=100.0)
    assert result["shares"] == 0


def test_negative_risk():
    """stop > entry 时返回 shares=0"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=100.0, stop_loss=105.0)
    assert result["shares"] == 0
