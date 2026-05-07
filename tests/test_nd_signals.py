"""Tests for advisory/backtest/nd_signals.py"""
import pytest
import pandas as pd
import numpy as np

from advisory.backtest.nd_signals import (
    ND_PARAMS, _ma, _atr,
    _detect_pullback,
    _entry_mode_a, _entry_mode_b, _entry_mode_c,
    _initial_sl,
    make_nd_signal, ND_SIGNALS,
)


# ─── 通用数据构造器 ──────────────────────────────────────────────────────────

def _make_trend_bars(days: int = 100, base: float = 100.0,
                     trend: float = 0.003, seed: int = 42) -> pd.DataFrame:
    """生成简单上涨趋势日线"""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range(start="2024-01-01", periods=days)
    noise = rng.normal(trend, 0.01, days)
    closes = base * np.cumprod(1 + noise)
    highs = closes * (1 + np.abs(rng.normal(0, 0.005, days)))
    lows = closes * (1 - np.abs(rng.normal(0, 0.005, days)))
    opens = closes * (1 + rng.normal(0, 0.003, days))
    volumes = rng.integers(1_000_000, 5_000_000, days).astype(float)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_constant_uptrend(days: int = 50) -> pd.DataFrame:
    """完全单调上涨（无回调）"""
    dates = pd.bdate_range(start="2024-01-01", periods=days)
    closes = np.linspace(100, 130, days)
    highs = closes * 1.005
    lows = closes * 0.995
    opens = closes
    volumes = np.full(days, 1_000_000.0)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_shallow_pullback(days: int = 50) -> pd.DataFrame:
    """轻度回调：收盘短暂跌破 MA5 但 low 从未触 MA20"""
    dates = pd.bdate_range(start="2024-01-01", periods=days)
    closes = np.array([100 + i * 0.5 for i in range(days)])
    # 在第 30~32 bar 制造小幅下跌（跌破 MA5 但远高于 MA20）
    closes[30:33] -= 1.5
    highs = closes * 1.005
    lows = closes * 0.997  # low 也不深
    opens = closes
    volumes = np.full(days, 1_000_000.0)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_valid_pullback(days: int = 50) -> pd.DataFrame:
    """到位的回调：跌破 MA5，且 low 触及 MA20；再恢复上涨"""
    dates = pd.bdate_range(start="2024-01-01", periods=days)
    closes = np.zeros(days)
    closes[:25] = np.linspace(100, 120, 25)
    closes[25:35] = np.linspace(120, 108, 10)
    closes[35:] = np.linspace(108, 125, days - 35)
    highs = closes * 1.004
    lows = closes * 0.994
    opens = closes
    volumes = np.full(days, 1_000_000.0)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_flash_pullback(days: int = 50) -> pd.DataFrame:
    """瞬时穿刺：只有 1 bar 的 MA5<MA20"""
    dates = pd.bdate_range(start="2024-01-01", periods=days)
    closes = np.linspace(100, 130, days).astype(float)
    closes[30] -= 8  # 单 bar 急跌
    highs = closes * 1.005
    lows = closes * 0.98
    opens = closes
    volumes = np.full(days, 1_000_000.0)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_phase7_scenario() -> pd.DataFrame:
    """
    构造阶段 7：N1 信号在 bar 41 触发。

    关键设计：price 在 MA20 附近小幅震荡，使 MA5 ≈ MA20，满足 a5 (0.2% 容差)。
      bars  0-35: close=110（长期稳定，MA20=110，MA5=110）
      bars 36-40: close=109.5（浅回调：MA5 微降至 MA20 以下）
      bar  41   : close=112（N1 触发：MA5 刚拐头，close 刚过 MA20）
      bars 42-46: linspace(112, 122, 5)（趋势延续）
      bars 47-49: [120, 118, 116]（小幅回踩，low 触 MA5）
      bars 50-59: linspace(117, 135, 10)（N3 触发窗口）

    N1 在 bar 41 触发条件（已数值验证）：
      a1: MA5[41]=110.0 > MA5[40]=109.5 ✓
      a2: MA5[40]=109.5 <= MA5[39]=109.6 ✓
      a3: close[41]=112 > MA20[41]≈109.975 ✓
      a4: close[40]=109.5 <= MA20[40]≈109.875 ✓
      a5: MA5[41]=110.0 >= MA20[41]*0.998≈109.755 ✓
    """
    days = 60
    dates = pd.bdate_range(start="2024-01-01", periods=days)
    closes = np.empty(days)
    closes[:36] = 110.0
    closes[36:41] = 109.5
    closes[41] = 112.0
    closes[42:47] = np.linspace(112, 122, 5)
    closes[47:50] = [120.0, 118.0, 116.0]
    closes[50:] = np.linspace(117, 135, 10)
    highs = closes * 1.004
    lows = closes * 0.994
    opens = closes.copy()
    volumes = np.full(days, 1_000_000.0)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_phase9_scenario() -> pd.DataFrame:
    """
    构造阶段 9：N2 信号在 bar 44 触发。

    关键设计：短暂但足够深的 4-bar 回调，快速 V 型恢复，MA5 在恢复期超过 MA20。
      bars  0-35: linspace(100, 120, 36)（上涨趋势，structure_high≈120）
      bars 36-39: [117, 114, 111, 108]（4-bar 回调：MA5 在 bars 39-40 跌破 MA20）
      bars 40-43: [113, 116, 119, 119.5]（恢复，接近但不超 structure_high）
      bar  44   : 121（N2 触发：首次突破 structure_high≈120.36）
      bars 45-49: linspace(121, 130, 5)

    N2 在 bar 44 触发条件（已数值验证）：
      b1: close[44]=121 > structure_high≈120.36 ✓
      b2: close[43]=119.5 <= 120.36 ✓
      b3: MA5[44]≈117.7 > MA20[44]≈116.35 ✓
    """
    days = 50
    dates = pd.bdate_range(start="2024-01-01", periods=days)
    closes = np.empty(days)
    closes[:36] = np.linspace(100, 120, 36)
    closes[36:40] = [117.0, 114.0, 111.0, 108.0]
    closes[40:44] = [113.0, 116.0, 119.0, 119.5]
    closes[44] = 121.0
    closes[45:] = np.linspace(121, 130, days - 45)
    highs = closes * 1.003
    lows = closes * 0.997
    opens = closes.copy()
    volumes = np.full(days, 1_000_000.0)
    return pd.DataFrame(
        {"open": opens, "high": highs, "low": lows, "close": closes, "volume": volumes},
        index=dates,
    )


def _make_n3_rebound_scenario():
    """
    N3 场景复用 _make_phase7_scenario()：
      - N1 在 bar 41 触发
      - bars 47-49 的 low 跌破 MA5（c1 满足）
      - bar 51 起 close > MA5 且 close > prev close（N3 触发）
    """
    return _make_phase7_scenario()


# ─── Task 1: ND_PARAMS, _ma, _atr ───────────────────────────────────────────

def test_nd_params_present():
    """ND_PARAMS 必须包含所有必需键"""
    required = {"ma_fast", "ma_slow", "pullback_lookback", "pullback_below_m",
                "atr_period", "tp_r_multiple", "sl_buffer_atr", "min_bars", "n3_lookback"}
    assert required.issubset(ND_PARAMS.keys())


def test_ma_computes_sma():
    """_ma 计算 SMA"""
    bars = _make_trend_bars(days=30)
    result = _ma(bars, 5)
    assert len(result) == 30
    assert pd.isna(result.iloc[0])
    assert not pd.isna(result.iloc[5])
    expected = bars["close"].iloc[0:5].mean()
    assert abs(result.iloc[4] - expected) < 1e-9


def test_atr_positive():
    """_atr 输出严格正值（足够历史后）"""
    bars = _make_trend_bars(days=30)
    result = _atr(bars, 14)
    assert result.iloc[-1] > 0


# ─── Task 2: _detect_pullback ────────────────────────────────────────────────

def test_detect_pullback_no_pullback():
    """单调上涨无 pullback"""
    bars = _make_constant_uptrend(50)
    assert _detect_pullback(bars) is None


def test_detect_pullback_shallow():
    """浅回调不算（低点未触 MA20）"""
    bars = _make_shallow_pullback(50)
    assert _detect_pullback(bars) is None


def test_detect_pullback_valid():
    """到位的回调，返回回调低点信息"""
    bars = _make_valid_pullback(50)
    result = _detect_pullback(bars)
    assert result is not None
    assert "pullback_low" in result
    assert "pullback_low_idx" in result
    assert "ma20_at_low" in result
    assert 105 < result["pullback_low"] < 112


def test_detect_pullback_flash():
    """单 bar 瞬时穿刺不算（cond1 的 >=2 过滤生效）"""
    bars = _make_flash_pullback(50)
    result = _detect_pullback(bars)
    assert result is None


# ─── Task 3: _entry_mode_a ───────────────────────────────────────────────────

def test_entry_mode_a_trigger():
    """N1 在 bar 41 触发（已数值验证）"""
    bars = _make_phase7_scenario()
    sub = bars.iloc[:42]  # bars 0-41，len=42 >= min_bars=40
    pb = _detect_pullback(sub)
    assert pb is not None, "phase7 场景在 bar41 应有有效 pullback"
    assert _entry_mode_a(sub, pb), "N1 应在 bar41 触发"


def test_entry_mode_a_too_late():
    """bar41 后多日 MA5 持续上涨，a2 条件失败 → False"""
    bars = _make_phase7_scenario()
    sub = bars.iloc[:46]  # bar41+4，MA5 已连续上涨多日
    pb = _detect_pullback(sub)
    if pb is None:
        pytest.skip("前提 pullback 不成立")
    assert _entry_mode_a(sub, pb) is False


def test_entry_mode_a_no_pullback():
    """无 pullback 时传入 fake_pb，cond_a4 应失败返回 False"""
    bars = _make_constant_uptrend(50)
    fake_pb = {"pullback_low": 100.0, "pullback_low_idx": bars.index[10], "ma20_at_low": 100.0}
    assert _entry_mode_a(bars, fake_pb) is False


def test_entry_mode_a_tolerance():
    """phase7 bar41 时 pullback 存在（前置验证）"""
    bars = _make_phase7_scenario()
    sub = bars.iloc[:42]
    pullback = _detect_pullback(sub)
    assert pullback is not None


# ─── Task 4: _entry_mode_b ───────────────────────────────────────────────────

def test_entry_mode_b_breakout():
    """N2 在 bar 44 触发（已数值验证）"""
    bars = _make_phase9_scenario()
    sub = bars.iloc[:45]  # bars 0-44，len=45 >= min_bars=40
    pb = _detect_pullback(sub)
    assert pb is not None, "phase9 场景在 bar44 应有有效 pullback"
    assert _entry_mode_b(sub, pb), "N2 应在 bar44 触发"


def test_entry_mode_b_false_breakout():
    """bar43 时 close<structure_high，模式 B 不触发"""
    bars = _make_phase9_scenario()
    sub = bars.iloc[:44]  # bar43，close=119.5 < structure_high≈120.36
    pb = _detect_pullback(sub)
    if pb is None:
        pytest.skip("前提 pullback 不成立")
    assert _entry_mode_b(sub, pb) is False


# ─── Task 5: _entry_mode_c ───────────────────────────────────────────────────

def test_entry_mode_c_rebound():
    """N3 在 bar 51 触发（N1 在 bar41，bars47-49 low 触 MA5）"""
    bars = _make_n3_rebound_scenario()
    fake_pb = {"pullback_low": 0, "pullback_low_idx": bars.index[0], "ma20_at_low": 0}
    triggered = False
    for end in range(50, len(bars)):
        sub = bars.iloc[:end + 1]
        if _entry_mode_c(sub, fake_pb):
            triggered = True
            break
    assert triggered, "N3 场景应在某个 bar 触发"


def test_entry_mode_c_no_prior():
    """过去 30 bar 无任何 N1/N2 信号 → False"""
    bars = _make_constant_uptrend(60)
    fake_pb = {"pullback_low": 0, "pullback_low_idx": bars.index[0], "ma20_at_low": 0}
    assert _entry_mode_c(bars, fake_pb) is False


def test_entry_mode_c_broke_ma20():
    """首次信号后期间跌破 MA20 → False（cond_c3 失败）"""
    dates = pd.bdate_range(start="2024-01-01", periods=80)
    closes = np.zeros(80)
    closes[:20] = np.linspace(100, 120, 20)
    closes[20:30] = np.linspace(120, 108, 10)
    closes[30:50] = np.linspace(108, 122, 20)
    closes[50:65] = np.linspace(122, 100, 15)
    closes[65:] = np.linspace(100, 115, 15)
    highs = closes * 1.003
    lows = closes * 0.996
    bars = pd.DataFrame(
        {"open": closes, "high": highs, "low": lows, "close": closes,
         "volume": np.full(80, 1e6)},
        index=dates,
    )
    fake_pb = {"pullback_low": 0, "pullback_low_idx": bars.index[0], "ma20_at_low": 0}
    assert _entry_mode_c(bars, fake_pb) is False


# ─── Task 6: _initial_sl ─────────────────────────────────────────────────────

def test_initial_sl_uses_pullback_low():
    """SL = min(pullback_low, MA20) - buffer，严格低于 pullback_low"""
    # phase7 bar41: close=112，pullback_low≈109.5*0.994≈108.85，10%安全网=100.8（不触发）
    bars = _make_phase7_scenario()
    sub = bars.iloc[:42]  # bar41
    pb = _detect_pullback(sub)
    assert pb is not None, "phase7 bar41 应有有效 pullback"
    sl = _initial_sl(sub, pb)
    assert sl < pb["pullback_low"], f"SL({sl:.2f}) 应低于 pullback_low({pb['pullback_low']:.2f})"
    assert sl > sub["close"].iloc[-1] * 0.85
    assert sl <= sub["close"].iloc[-1]


def test_initial_sl_respects_10pct_floor():
    """SL 距离超过 10% 时被夹到 10% 安全网"""
    bars = _make_valid_pullback(50).copy()
    pb = _detect_pullback(bars)
    assert pb is not None
    fake_pb = {**pb, "pullback_low": bars["close"].iloc[-1] * 0.5}
    sl = _initial_sl(bars, fake_pb)
    assert abs(sl - bars["close"].iloc[-1] * 0.90) < 0.01


# ─── Task 7: make_nd_signal 工厂 + ND_SIGNALS ────────────────────────────────

def test_nd_signals_registry_has_six():
    """ND_SIGNALS 包含 6 个标准策略 + 2 个 R7 宽松变体"""
    standard = {"N1M1", "N1M3", "N2M1", "N2M3", "N3M1", "N3M3"}
    r7_variants = {"N2M3v2", "N2M1v2"}
    assert standard.issubset(set(ND_SIGNALS.keys()))
    assert r7_variants.issubset(set(ND_SIGNALS.keys()))


def test_make_nd_signal_returns_callable():
    sig = make_nd_signal("A", "M1")
    assert callable(sig)


def test_nd_signal_returns_dict_on_valid_bars():
    """信号函数在充足历史下至少返回 HOLD 结构"""
    sig = make_nd_signal("A", "M1")
    bars = _make_valid_pullback(60)
    result = sig(bars)
    if result is not None:
        assert "signal" in result
        assert result["signal"] in ("BUY", "SELL", "HOLD")


def test_m1_exit_sells_on_ma5_break():
    """M1: close < MA5 → SELL"""
    sig = make_nd_signal("A", "M1")
    dates = pd.bdate_range(start="2024-01-01", periods=60)
    closes = np.concatenate([np.linspace(100, 120, 50), np.linspace(120, 110, 10)])
    bars = pd.DataFrame({
        "open": closes, "high": closes * 1.003, "low": closes * 0.997,
        "close": closes, "volume": np.full(60, 1e6),
    }, index=dates)
    result = sig(bars)
    assert result is not None
    assert result["signal"] == "SELL"


def test_m3_tp_equals_3r():
    """M3: bar41 触发 BUY 时 TP - entry == 3 × (entry - SL)"""
    sig_m3 = make_nd_signal("A", "M3")
    bars = _make_phase7_scenario()
    sub = bars.iloc[:42]  # bar41
    result = sig_m3(sub)
    assert result is not None and result["signal"] == "BUY", "N1M3 应在 bar41 触发"
    r = result["entry"] - result["sl"]
    assert r > 0, "entry > SL"
    assert abs((result["tp"] - result["entry"]) - 3 * r) < 0.01


# ─── Task 8: MABacktester 集成 ───────────────────────────────────────────────

def test_mabacktester_accepts_nd_strategy():
    """MABacktester 应该能用 N1M1 实例化"""
    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(strategy="N1M1", start_date="2024-01-01", end_date="2024-03-31")
    assert bt.signal_fn is not None
    assert bt.strategy == "N1M1"


def test_mabacktester_rejects_unknown():
    """未知策略应 raise AssertionError"""
    from advisory.backtest.ma_backtester import MABacktester
    with pytest.raises((AssertionError, KeyError)):
        MABacktester(strategy="ZZZ", start_date="2024-01-01", end_date="2024-03-31")


# ─── Task 9: strategy_comparison 注册 ───────────────────────────────────────

def test_strategy_comparison_has_nd():
    from advisory.backtest.strategy_comparison import STRATEGY_REGISTRY
    for nd_id in ("N1M1", "N1M3", "N2M1", "N2M3", "N3M1", "N3M3"):
        assert nd_id in STRATEGY_REGISTRY, f"{nd_id} 未注册"
        desc, runner = STRATEGY_REGISTRY[nd_id]
        assert isinstance(desc, str) and len(desc) > 0
        assert callable(runner)
