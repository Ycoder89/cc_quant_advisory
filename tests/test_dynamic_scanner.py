"""Tests for advisory/universe/dynamic_scanner.py"""
import pandas as pd
import numpy as np
from advisory.universe.dynamic_scanner import DynamicScanner


def _make_df(n=60, close_start=100, close_end=110, volume=1_000_000):
    """生成 mock 日线 DataFrame"""
    dates = pd.date_range(end="2026-03-20", periods=n, freq="B")
    closes = np.linspace(close_start, close_end, n)
    return pd.DataFrame({
        "open": closes * 0.99,
        "high": closes * 1.01,
        "low": closes * 0.98,
        "close": closes,
        "volume": [volume] * n,
    }, index=dates)


def test_rs_strength_detection():
    scanner = DynamicScanner()
    spy = _make_df(60, 450, 460)  # SPY +2.2%
    strong_stock = _make_df(60, 100, 120)  # +20% >> SPY×2
    results = scanner.scan(
        core_symbols=set(),
        scan_data={"STRONG": strong_stock},
        spy_data=spy,
    )
    assert len(results) == 1
    assert "RS强度" in results[0]["reason"]


def test_volume_spike_detection():
    scanner = DynamicScanner()
    spy = _make_df(60)
    df = _make_df(60, volume=100_000)
    # 最后一天量暴增
    df.iloc[-1, df.columns.get_loc("volume")] = 500_000  # 5× > 3×
    results = scanner.scan(set(), {"SPIKE": df}, spy)
    assert any("成交量异动" in r["reason"] for r in results)


def test_new_high_detection():
    scanner = DynamicScanner()
    spy = _make_df(60)
    # 创60日新高
    df = _make_df(60, 100, 150)  # 持续上涨
    results = scanner.scan(set(), {"NEWHIGH": df}, spy)
    assert any("60日新高" in r["reason"] for r in results)


def test_excludes_core_pool():
    scanner = DynamicScanner()
    spy = _make_df(60, 450, 460)
    strong = _make_df(60, 100, 120)
    results = scanner.scan(
        core_symbols={"STRONG"},  # 在核心池中
        scan_data={"STRONG": strong},
        spy_data=spy,
    )
    assert len(results) == 0


def test_marks_source_dynamic():
    scanner = DynamicScanner()
    spy = _make_df(60, 450, 460)
    strong = _make_df(60, 100, 120)
    results = scanner.scan(set(), {"TEST": strong}, spy)
    if results:
        assert results[0]["source"] == "dynamic"
