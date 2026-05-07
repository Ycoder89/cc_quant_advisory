"""
advisory/scorers/indicators.py — 纯 pandas 技术指标计算

所有指标用 pandas 实现，不依赖 ta-lib。
"""
from __future__ import annotations

import numpy as np
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False).mean()


def sma(series: pd.Series, period: int) -> pd.Series:
    return series.rolling(window=period).mean()


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average True Range（Wilder 平滑，与 ADX 一致）"""
    high, low, close = df["high"], df["low"], df["close"]
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)
    # Wilder 平滑：alpha = 1/period（比 span=period 衰减更慢，对单日极端值更稳定）
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def adx(df: pd.DataFrame, period: int = 14) -> pd.Series:
    """Average Directional Index（Wilder 平滑版）

    旧实现用 ewm(span=period, alpha=2/(n+1)) 会在单日极端行情（如大涨/大跌）后
    将 ADX 推至接近 100，严重失真。
    Wilder 原始公式用 alpha=1/period（等价于 ewm(com=period-1, adjust=False)），
    衰减更缓慢，对极端单日数值的响应更稳健。
    """
    high, low, close = df["high"], df["low"], df["close"]

    up_move = high - high.shift(1)
    down_move = low.shift(1) - low

    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0),
        index=df.index,
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0),
        index=df.index,
    )

    # True Range（含跳空）
    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)

    # Wilder 平滑：alpha = 1/period（比 span=period 衰减更慢，抗单日异常值）
    alpha = 1.0 / period
    tr14    = tr.ewm(alpha=alpha, adjust=False).mean()
    plus14  = plus_dm.ewm(alpha=alpha, adjust=False).mean()
    minus14 = minus_dm.ewm(alpha=alpha, adjust=False).mean()

    plus_di  = 100 * plus14  / tr14.replace(0, np.nan)
    minus_di = 100 * minus14 / tr14.replace(0, np.nan)

    dx = 100 * (plus_di - minus_di).abs() / (plus_di + minus_di).replace(0, np.nan)
    # ADX = Wilder 平滑的 DX
    adx_val = dx.ewm(alpha=alpha, adjust=False).mean()
    return adx_val


def directional_index(df: pd.DataFrame, period: int = 14) -> tuple[pd.Series, pd.Series]:
    """返回 (+DI, -DI)，使用 Wilder 平滑。
    用于判断趋势方向：+DI > -DI 表示上涨趋势，-DI > +DI 表示下跌趋势。
    配合 ADX 使用：ADX 强 + +DI>-DI = 上升趋势确认。
    """
    high, low, close = df["high"], df["low"], df["close"]

    up_move   = high - high.shift(1)
    down_move = low.shift(1) - low

    plus_dm = pd.Series(
        np.where((up_move > down_move) & (up_move > 0), up_move, 0.0),
        index=df.index,
    )
    minus_dm = pd.Series(
        np.where((down_move > up_move) & (down_move > 0), down_move, 0.0),
        index=df.index,
    )

    prev_close = close.shift(1)
    tr = pd.concat([
        high - low,
        (high - prev_close).abs(),
        (low - prev_close).abs(),
    ], axis=1).max(axis=1)

    alpha   = 1.0 / period
    tr14    = tr.ewm(alpha=alpha, adjust=False).mean()
    plus14  = plus_dm.ewm(alpha=alpha, adjust=False).mean()
    minus14 = minus_dm.ewm(alpha=alpha, adjust=False).mean()

    plus_di  = 100 * plus14  / tr14.replace(0, np.nan)
    minus_di = 100 * minus14 / tr14.replace(0, np.nan)
    return plus_di, minus_di


def rsi(series: pd.Series, period: int = 14) -> pd.Series:
    """Relative Strength Index"""
    delta = series.diff()
    gain = delta.where(delta > 0, 0)
    loss = (-delta).where(delta < 0, 0)
    avg_gain = gain.ewm(span=period, adjust=False).mean()
    avg_loss = loss.ewm(span=period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - (100 / (1 + rs))


def bollinger_bands(series: pd.Series, period: int = 20, std_mult: float = 2.0):
    """返回 (middle, upper, lower)"""
    middle = sma(series, period)
    std = series.rolling(window=period).std()
    upper = middle + std_mult * std
    lower = middle - std_mult * std
    return middle, upper, lower


def macd(series: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9):
    """返回 (macd_line, signal_line, histogram)"""
    ema_fast = ema(series, fast)
    ema_slow = ema(series, slow)
    macd_line = ema_fast - ema_slow
    signal_line = ema(macd_line, signal)
    histogram = macd_line - signal_line
    return macd_line, signal_line, histogram


def relative_strength(stock_close: pd.Series, benchmark_close: pd.Series, period: int = 20) -> float:
    """计算相对强度：stock 涨幅 / benchmark 涨幅"""
    if len(stock_close) < period or len(benchmark_close) < period:
        return 0
    stock_ret = stock_close.iloc[-1] / stock_close.iloc[-period] - 1
    bench_ret = benchmark_close.iloc[-1] / benchmark_close.iloc[-period] - 1
    if bench_ret == 0:
        return stock_ret
    return stock_ret / bench_ret
