"""tests/test_strategy_signal_scanner.py — J2 / N2M3 信号检测器测试"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


def _make_bars(n: int = 60, close: float = 100.0) -> pd.DataFrame:
    """生成 n 根 K 线，close 固定为给定值"""
    dates = pd.date_range("2025-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {"open": [close * 0.99] * n,
         "high": [close * 1.02] * n,
         "low":  [close * 0.98] * n,
         "close": [close] * n,
         "volume": [1_000_000] * n},
        index=dates,
    )


def _make_golden_cross_bars(n: int = 60) -> pd.DataFrame:
    """
    前 n-1 根收盘 80（EMA8≈EMA21≈80），最后一根收盘 200。
    最后一根 bar：EMA8 跳升幅度 > EMA21 → 金叉发生在最后 bar。
    """
    dates = pd.date_range("2025-01-01", periods=n, freq="B")
    close_vals = [80.0] * (n - 1) + [200.0]
    return pd.DataFrame(
        {"open": [c * 0.99 for c in close_vals],
         "high": [c * 1.02 for c in close_vals],
         "low":  [c * 0.98 for c in close_vals],
         "close": close_vals, "volume": 1_000_000},
        index=dates,
    )


class TestJ2SignalDetector:
    def setup_method(self):
        from advisory.scorers.strategy_signal_scanner import J2SignalDetector
        self.det = J2SignalDetector()

    def test_insufficient_bars_returns_neutral(self):
        bars = _make_bars(20)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_golden_cross_returns_buy(self):
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        assert result.signal == "BUY"

    def test_golden_cross_entry_is_last_close(self):
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.entry_price == pytest.approx(bars["close"].iloc[-1])

    def test_stop_loss_below_entry(self):
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.stop_loss < result.entry_price

    def test_take_profit_is_zero(self):
        """J2 无固定止盈"""
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        assert result.take_profit == 0.0

    def test_flat_price_no_cross_returns_neutral(self):
        """价格不变 → EMA 值相等 → 无金叉"""
        bars = _make_bars(60, close=100.0)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_ema_nan_returns_neutral(self):
        bars = _make_bars(60, close=100.0)
        bars = bars.copy()
        # 直接用 loc 避免 chained assignment 警告
        bars.loc[bars.index[-1], "close"] = float("nan")
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"


def _make_nd_bars(n: int = 80) -> pd.DataFrame:
    """
    构造满足 N2M3 条件的 K 线：
      1. 前段上涨（形成结构高点）
      2. 中段回调（MA5<MA20 持续 ≥2 bar，low 触及 MA20）
      3. 末段突破结构高点
    """
    dates = pd.date_range("2024-01-01", periods=n, freq="B")
    close = []
    # 前30根: 从100涨到130（形成结构高点）
    for i in range(30):
        close.append(100 + i)
    # 中间20根: 从130跌到110（回调，触及MA20）
    for i in range(20):
        close.append(130 - i)
    # 后30根: 从110涨到140（突破结构高点130）
    for i in range(30):
        close.append(110 + i)

    close_arr = np.array(close, dtype=float)
    df = pd.DataFrame(
        {
            "open": close_arr * 0.99,
            "high": close_arr * 1.01,
            "low": close_arr * 0.97,
            "close": close_arr,
            "volume": [1_000_000] * len(close_arr),
        },
        index=dates,
    )
    return df


def _make_recent_pullback_bars() -> pd.DataFrame:
    """
    构造"回调在最近15日内、突破发生在3日前"的 K 线。
    这是宽松扫描模式的典型场景（模拟 4 月 9 日市场反弹后的状态）：

      前60根: 稳步上涨 100→160（MA20 锚定在高位）
      第61-68根: 回调至 130（MA5 < MA20，low 触及 MA20，在15日窗口内）
      第69-75根: 反弹 130→155（越过结构高点 ~145 发生在第73根）
      第76-78根: 继续小涨 155→160（突破发生在3日前）
    """
    n_base = 60        # 上涨基础段
    n_pullback = 8     # 回调段
    n_recovery = 7     # 反弹段（突破发生在这段）
    n_post = 3         # 突破后持续3根
    n = n_base + n_pullback + n_recovery + n_post  # = 78

    dates = pd.date_range("2024-01-01", periods=n, freq="B")
    close: list[float] = []

    # 上涨: 100 → 160
    for i in range(n_base):
        close.append(100.0 + i)

    # 回调: 160 → 132
    pb_step = (160.0 - 132.0) / n_pullback
    for i in range(n_pullback):
        close.append(160.0 - pb_step * (i + 1))

    # 反弹: 132 → 160（逐步回升，大约在第 4 根越过结构高点约 150）
    rec_step = (160.0 - 132.0) / n_recovery
    for i in range(n_recovery):
        close.append(132.0 + rec_step * (i + 1))

    # 突破后继续小涨 160 → 163
    for i in range(n_post):
        close.append(160.0 + i + 1)

    close_arr = np.array(close, dtype=float)
    df = pd.DataFrame(
        {
            "open": close_arr * 0.99,
            "high": close_arr * 1.01,
            "low": close_arr * 0.97,
            "close": close_arr,
            "volume": [1_000_000] * len(close_arr),
        },
        index=dates,
    )
    return df


class TestN2M3SignalDetector:
    def setup_method(self):
        from advisory.scorers.strategy_signal_scanner import N2M3SignalDetector
        self.det = N2M3SignalDetector()

    def test_insufficient_bars_returns_neutral(self):
        bars = _make_bars(30)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_flat_bars_no_pullback_returns_neutral(self):
        bars = _make_bars(80, close=100.0)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_valid_nd_pattern_returns_buy_or_neutral(self):
        """N2M3 条件苛刻，构造数据可能不满足精确条件，至少不应抛异常"""
        bars = _make_nd_bars()
        result = self.det.detect("TEST", bars)
        assert result.signal in ("BUY", "NEUTRAL")
        assert result.entry_price >= 0
        assert result.stop_loss >= 0

    def test_buy_has_positive_tp(self):
        """若为 BUY，止盈 > 入场价"""
        bars = _make_nd_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.take_profit > result.entry_price

    def test_buy_stop_loss_safety_net(self):
        """止损不低于入场价的 90%"""
        bars = _make_nd_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.stop_loss >= result.entry_price * 0.90

    def test_no_exception_on_random_data(self):
        """随机数据不应抛异常"""
        rng = np.random.default_rng(42)
        n = 60
        dates = pd.date_range("2025-01-01", periods=n, freq="B")
        close = pd.Series(rng.uniform(50, 200, n), index=dates)
        df = pd.DataFrame({
            "open": close * 0.99, "high": close * 1.02,
            "low": close * 0.97, "close": close, "volume": 1_000_000,
        })
        result = self.det.detect("TEST", df)
        assert result.signal in ("BUY", "NEUTRAL")

    def test_result_has_required_fields(self):
        """SignalResult 包含所有必要字段"""
        bars = _make_bars(60)
        result = self.det.detect("TEST", bars)
        assert hasattr(result, "signal")
        assert hasattr(result, "entry_price")
        assert hasattr(result, "stop_loss")
        assert hasattr(result, "take_profit")
        assert hasattr(result, "reason")

    def test_relaxed_window_fires_when_breakout_was_3_days_ago(self):
        """
        宽松模式：回调在最近15日内，突破发生在3日前（非今日）。
        旧的严格 b2 条件（yesterday <= structure_high）会漏掉这种信号；
        新的宽松条件（最近5日内有close<=structure_high）应能正常触发。
        """
        bars = _make_recent_pullback_bars()
        result = self.det.detect("TEST", bars)
        # 构造数据满足回调+突破形态，宽松模式下应能返回 BUY
        assert result.signal == "BUY", (
            f"宽松扫描模式下应能检测到突破，实际: {result.signal}, reason: {result.reason}"
        )
