"""
advisory/backtest/nd_signals.py — ND 日线趋势回调策略系列

策略家族：
  N1 = 模式A 激进入场（阶段7：MA5 刚拐头 + 刚站上 MA20）
  N2 = 模式B 稳健入场（阶段9：突破回调结构高点）
  N3 = 模式C 二次入场（首次 ND 信号后回踩 MA5 不破再入）
  M1 = MA5 跟踪出场（close < MA5 → SELL）
  M3 = 固定 3R 出场（TP = entry + 3×(entry-SL)）

组合 6 个策略：N1M1 / N1M3 / N2M1 / N2M3 / N3M1 / N3M3

注册方式：
  from advisory.backtest.nd_signals import ND_SIGNALS
  SIGNAL_REGISTRY = {..., **ND_SIGNALS}

详细设计见：docs/specs/2026-04-09-nd-strategy-design.md
"""
from __future__ import annotations

from typing import Callable

import numpy as np
import pandas as pd


# ─── 参数 ────────────────────────────────────────────────────────────────────

ND_PARAMS = {
    "ma_fast": 5,
    "ma_slow": 20,
    "pullback_lookback": 15,    # 回调检测窗口（bar 数）
    "pullback_below_m": 2,      # MA5<MA20 至少持续 M bar
    "atr_period": 14,
    "tp_r_multiple": 3.0,       # M3 固定 3R
    "sl_buffer_atr": 0.5,       # 初始 SL 缓冲（×ATR）
    "min_bars": 40,             # 信号函数所需的最小历史 bar
    "n3_lookback": 30,          # N3 回看窗口
}


# ─── 辅助函数 ────────────────────────────────────────────────────────────────

def _ma(bars: pd.DataFrame, period: int) -> pd.Series:
    """简单移动平均"""
    return bars["close"].rolling(period).mean()


def _atr(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    """平均真实波幅（EMA 版）"""
    h = bars["high"]
    l = bars["low"]
    c = bars["close"]
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


# ─── Pullback 检测 ───────────────────────────────────────────────────────────

def _detect_pullback(
    bars: pd.DataFrame,
    below_m: int | None = None,
    require_complete: bool = False,
    params: dict | None = None,
) -> dict | None:
    """
    检测过去 pullback_lookback 个 bar 内是否有"到位的回调"。

    两个基础条件（始终）：
      cond1: 窗口内 MA5<MA20 至少持续 below_m 个 bar（过滤瞬时穿刺）
             默认使用 ND_PARAMS["pullback_below_m"]（标准版=2）；
             传入 below_m=1 可激活宽松版（R7 变体）
      cond2: 窗口内 low 曾触及/跌破 MA20（深度到位）

    可选条件（require_complete=True 时启用，B1 路线）：
      cond3: pullback_low_idx 之后必须存在至少 1 根 MA5 ≥ MA20 的 bar
             即"回调走出去了"——MA5 重新追上 MA20，证明回调结构已破坏
             区别于基线"回调发生过"（仅 MA5<MA20 的事实）

    Returns:
      dict with keys {"pullback_low", "pullback_low_idx", "ma20_at_low"}
      或 None 如果无效
    """
    p = params if params is not None else ND_PARAMS
    if len(bars) < p["ma_slow"] + p["pullback_lookback"]:
        return None

    ma5 = _ma(bars, p["ma_fast"])
    ma20 = _ma(bars, p["ma_slow"])

    # 窗口：过去 pullback_lookback 个 bar（含当前）
    lookback = p["pullback_lookback"]
    window = bars.iloc[-lookback:]
    ma5_win = ma5.iloc[-lookback:]
    ma20_win = ma20.iloc[-lookback:]

    # cond1: MA5<MA20 至少 below_m 个 bar（below_m=None 时用全局参数）
    required_m = below_m if below_m is not None else p["pullback_below_m"]
    below = (ma5_win < ma20_win).sum()
    if below < required_m:
        return None

    # cond2: low 触及或跌破 MA20
    touched = (window["low"] <= ma20_win).any()
    if not touched:
        return None

    # 回调低点
    pb_low_idx = window["low"].idxmin()
    pb_low = window["low"].min()
    ma20_at_low = ma20_win.loc[pb_low_idx]

    # cond3 (B1): 回调完成确认 — pullback_low 之后 MA5 必须重新追上 MA20
    if require_complete:
        try:
            pb_pos_in_win = window.index.get_loc(pb_low_idx)
        except KeyError:
            return None
        # 检查 pb_low 之后是否有 MA5≥MA20 的 bar（不含 pb_low 本身）
        ma5_after = ma5_win.iloc[pb_pos_in_win + 1:]
        ma20_after = ma20_win.iloc[pb_pos_in_win + 1:]
        if len(ma5_after) == 0:
            return None  # pb_low 是窗口最后一根，无完成证据
        if not (ma5_after >= ma20_after).any():
            return None  # 回调还没走出去（MA5 仍持续在 MA20 下方）

    return {
        "pullback_low": float(pb_low),
        "pullback_low_idx": pb_low_idx,
        "ma20_at_low": float(ma20_at_low),
    }


# ─── 入场模式 ────────────────────────────────────────────────────────────────

def _entry_mode_a(bars: pd.DataFrame, pullback: dict, params: dict | None = None) -> bool:
    """
    模式 A（激进）— 阶段 7：MA5 刚拐头 + close 刚站上 MA20

    必要条件（基于当前 bar t）：
      a1: ma5[t] > ma5[t-1]             MA5 向上
      a2: ma5[t-1] <= ma5[t-2]          昨天还在走平/向下（→ "刚拐头"）
      a3: close[t] > ma20[t]            收盘站上 MA20
      a4: close[t-1] <= ma20[t-1]       前一日未站上（→ "刚站上"）
      a5: ma5[t] >= ma20[t] * 0.998     MA5 接近/上穿 MA20（0.2% 容差）
    """
    p = params if params is not None else ND_PARAMS
    if len(bars) < p["min_bars"]:
        return False

    close = bars["close"]
    ma5 = _ma(bars, p["ma_fast"])
    ma20 = _ma(bars, p["ma_slow"])

    if pd.isna(ma5.iloc[-1]) or pd.isna(ma20.iloc[-1]) or pd.isna(ma5.iloc[-3]):
        return False

    a1 = ma5.iloc[-1] > ma5.iloc[-2]
    a2 = ma5.iloc[-2] <= ma5.iloc[-3]
    a3 = close.iloc[-1] > ma20.iloc[-1]
    a4 = close.iloc[-2] <= ma20.iloc[-2]
    a5 = ma5.iloc[-1] >= ma20.iloc[-1] * 0.998

    return bool(a1 and a2 and a3 and a4 and a5)


def _find_last_ma5_cross_up_pos(
    ma5: pd.Series, ma20: pd.Series, end_pos: int, max_lookback: int = 50
) -> int | None:
    """
    从 end_pos 往前回溯（不含 end_pos），找最近一次 MA5 上穿 MA20 的位置。

    定义"上穿"：bars[i] 满足 ma5[i] >= ma20[i] 且 ma5[i-1] < ma20[i-1]。
    返回 i（不超过 end_pos - 1）；未找到则返回 None。

    用途：A1 路线 — 标定本轮趋势的起涨点，作为 structure_high 的窗口起始。
    """
    start = max(end_pos - max_lookback, 1)
    for i in range(end_pos - 1, start - 1, -1):
        a, b = ma5.iloc[i], ma20.iloc[i]
        a_prev, b_prev = ma5.iloc[i - 1], ma20.iloc[i - 1]
        if pd.isna(a) or pd.isna(b) or pd.isna(a_prev) or pd.isna(b_prev):
            continue
        if a >= b and a_prev < b_prev:
            return i
    return None


def _entry_mode_b(
    bars: pd.DataFrame, pullback: dict, dynamic_structure: bool = False,
    params: dict | None = None,
) -> bool:
    """
    模式 B（稳健）— 阶段 9：突破 pre-pullback 结构高点

    必要条件：
      b1: close[t] > structure_high       突破结构高点
      b2: close[t-1] <= structure_high    当日刚突破
      b3: ma5[t] > ma20[t]                MA5 已在 MA20 上方

    structure_high 计算：
      默认（基线）：pullback_low_idx 之前 10 bar 的最高 high（硬窗口）
      dynamic_structure=True（A1 路线）：
          从 pullback_low_idx 往前找最近一次 MA5 上穿 MA20 的位置 cross_up，
          structure_high = bars[cross_up:pb_pos]["high"].max()。
          物理意义：本轮趋势内（起涨到回调开始之间）的真高点。
          fallback：若 50 bar 内无上穿（趋势太长），退化为 50 bar 全窗口。
    """
    p = params if params is not None else ND_PARAMS
    if len(bars) < p["min_bars"]:
        return False

    close = bars["close"]
    ma5 = _ma(bars, p["ma_fast"])
    ma20 = _ma(bars, p["ma_slow"])

    if pd.isna(ma5.iloc[-1]) or pd.isna(ma20.iloc[-1]):
        return False

    pb_idx = pullback["pullback_low_idx"]
    try:
        pb_pos = bars.index.get_loc(pb_idx)
    except KeyError:
        return False

    if dynamic_structure:
        # A1: 从 pb_pos 往前找最近 MA5 上穿 MA20 的位置作为窗口起点
        cross_up = _find_last_ma5_cross_up_pos(ma5, ma20, pb_pos, max_lookback=50)
        if cross_up is None:
            # fallback: 50 bar 内无上穿（说明趋势已成熟），用 50 bar 全窗口
            pre_start = max(pb_pos - 50, 0)
        else:
            pre_start = cross_up
    else:
        # 基线：硬编码 10 bar 窗口
        pre_start = max(pb_pos - 10, 0)

    if pre_start >= pb_pos:
        return False
    pre_window = bars.iloc[pre_start:pb_pos]
    if pre_window.empty:
        return False
    structure_high = pre_window["high"].max()

    b1 = close.iloc[-1] > structure_high
    b2 = close.iloc[-2] <= structure_high
    b3 = ma5.iloc[-1] > ma20.iloc[-1]

    return bool(b1 and b2 and b3)


def _entry_mode_c(bars: pd.DataFrame, pullback: dict, params: dict | None = None) -> bool:
    """
    模式 C（二次入场）— 首次 ND 信号后回踩 MA5 不破再入

    注意：pullback 参数在此模式下不被使用（签名保持一致以便工厂派发）。
    函数内部会重放历史 N1/N2 信号检测。

    必要条件：
      1. 过去 n3_lookback 个 bar 内曾触发 N1 或 N2 信号
      2. 此后 low 曾回踩 MA5
      3. 当前 close 仍在 MA5 上方
      4. 期间 close 未跌破 MA20
      5. 当日 close > 前一日 close（收阳确认）
    """
    p = params if params is not None else ND_PARAMS
    if len(bars) < p["min_bars"] + 10:
        return False

    close = bars["close"]
    ma5 = _ma(bars, p["ma_fast"])
    ma20 = _ma(bars, p["ma_slow"])

    if pd.isna(ma5.iloc[-1]) or pd.isna(ma20.iloc[-1]):
        return False

    # 步骤 1: 在过去 n3_lookback 内重放找首次 N1/N2 信号
    t = len(bars) - 1
    lookback = p["n3_lookback"]
    # 内层 _detect_pullback 至少需要 ma_slow + pullback_lookback 个 bar
    min_inner = p["ma_slow"] + p["pullback_lookback"]
    start = max(t - lookback, min_inner)

    prior_signal_pos: int | None = None
    for k in range(start, t):
        bars_k = bars.iloc[:k + 1]
        pb_k = _detect_pullback(bars_k, params=p)
        if pb_k is None:
            continue
        if _entry_mode_a(bars_k, pb_k, params=p) or _entry_mode_b(bars_k, pb_k, params=p):
            prior_signal_pos = k
            break

    if prior_signal_pos is None:
        return False

    # 步骤 2-5: 检查 prior 信号后的价格行为
    after = bars.iloc[prior_signal_pos + 1:]
    if len(after) < 2:
        return False
    after_ma5 = ma5.iloc[prior_signal_pos + 1:]
    after_ma20 = ma20.iloc[prior_signal_pos + 1:]

    # c1: 曾回踩 MA5（low <= MA5）
    c1 = (after["low"] <= after_ma5).any()
    # c2: 当前 close 仍在 MA5 上方
    c2 = close.iloc[-1] > ma5.iloc[-1]
    # c3: 期间 close 未跌破 MA20
    c3 = (after["close"] >= after_ma20).all()
    # c4: 当日收阳
    c4 = close.iloc[-1] > close.iloc[-2]

    return bool(c1 and c2 and c3 and c4)


# ─── 初始止损 ────────────────────────────────────────────────────────────────

def _initial_sl(bars: pd.DataFrame, pullback: dict, params: dict | None = None) -> float:
    """
    初始止损 = min(回调低点, MA20) - sl_buffer_atr × ATR
    安全网：SL 不超过入场价 10%
    """
    p = params if params is not None else ND_PARAMS
    close = bars["close"].iloc[-1]
    ma20 = _ma(bars, p["ma_slow"]).iloc[-1]
    atr = _atr(bars, p["atr_period"]).iloc[-1]

    if pd.isna(ma20) or pd.isna(atr) or atr <= 0:
        return float(close * 0.90)

    buffer = p["sl_buffer_atr"] * atr
    sl1 = pullback["pullback_low"] - buffer
    sl2 = ma20 - buffer
    sl = min(sl1, sl2)

    # 10% 安全网
    floor = close * 0.90
    sl = max(sl, floor)
    return float(sl)


# ─── 突破质量评分 ─────────────────────────────────────────────────────────────

def compute_breakout_score(bars: pd.DataFrame, pullback: dict) -> dict:
    """
    N2M3 突破信号质量评分（0-10分）。

    四个维度评估信号质量，每维度 0-2.5 分：
      1. close_location  (0-2.5): 突破当日收盘靠近日内高点 → (close-low)/(high-low)
      2. upper_shadow    (0-2.5): 上影线短（阻力弱、假突破概率低）
      3. vol_contraction (0-2.5): 回调期量能萎缩（供给枯竭，主力未出货）
      4. vol_expansion   (0-2.5): 突破日量能扩张（需求接力确认）

    设计原则：
    - close_location / upper_shadow 纯价格特征，N2M3 条件未覆盖 → 提供增量信息
    - vol 特征仅作评分权重，不做硬门控（区别于失败的 R12/R8 路线）
    - 无量数据时 vol 两项退化为中性分 1.25，不影响价格维度评分
    - 所有特征做 soft clipping，无法处理极端值

    Returns:
        dict with keys:
          "score": float             复合评分 0-10
          "close_location": float    (close-low)/(high-low)，越高越好
          "upper_shadow": float      上影线占高低差比例，越低越好
          "vol_contraction": float   回调均量/突破前涨段均量，越低越好
          "vol_expansion": float     突破日量/20日均量，越高越好
    """
    o = bars["open"]
    h = bars["high"]
    l = bars["low"]
    c = bars["close"]
    has_vol = "volume" in bars.columns

    # ── 特征1: 突破日收盘位置 ──────────────────────────────────────────────
    hl_range = float(h.iloc[-1] - l.iloc[-1])
    if hl_range > 1e-8:
        close_loc = (float(c.iloc[-1]) - float(l.iloc[-1])) / hl_range
    else:
        close_loc = 0.5  # 无范围时中性

    # ── 特征2: 上影线占比 ────────────────────────────────────────────────────
    candle_top = max(float(o.iloc[-1]), float(c.iloc[-1]))
    if hl_range > 1e-8:
        upper_shadow = (float(h.iloc[-1]) - candle_top) / hl_range
    else:
        upper_shadow = 0.0

    # ── 特征3 & 4: 量价特征（无量数据时退化为中性）──────────────────────────
    pb_vol_contraction = 0.8   # 中性（略偏好，非严格 1.0，避免惩罚无量场景）
    breakout_vol_expansion = 1.0  # 中性

    if has_vol and len(bars) >= 25:
        vol = bars["volume"]
        pb_idx = pullback.get("pullback_low_idx")
        if pb_idx is not None:
            try:
                pb_pos = bars.index.get_loc(pb_idx)
                # 回调段：pullback 窗口中 MA5<MA20 的区间（简化：以pb_idx为锚点往前15bar）
                pb_start = max(pb_pos - ND_PARAMS["pullback_lookback"], 0)
                pb_vol_win = vol.iloc[pb_start:pb_pos + 1]
                # 突破前涨段：回调起点再往前 10 bar（代理"上涨期"量能）
                pre_start = max(pb_start - 10, 0)
                pre_vol_win = vol.iloc[pre_start:pb_start]
                if len(pre_vol_win) >= 3 and len(pb_vol_win) >= 2:
                    avg_pre = float(pre_vol_win.mean())
                    avg_pb = float(pb_vol_win.mean())
                    if avg_pre > 0:
                        pb_vol_contraction = avg_pb / avg_pre
            except (KeyError, TypeError, ValueError):
                pass

        # 突破日放量比（vs 过去20日均量，排除今天）
        if len(vol) >= 21:
            avg_20d = float(vol.iloc[-21:-1].mean())
            if avg_20d > 0:
                breakout_vol_expansion = float(vol.iloc[-1]) / avg_20d

    # ── 复合评分（各维度 0-2.5，总分 0-10）─────────────────────────────────
    # 特征1: close_location → 收盘在下半段(0.5)=0分，收盘在上90%(0.9)=2.5分
    s_close = max(0.0, min(2.5, (close_loc - 0.5) / 0.4 * 2.5))

    # 特征2: upper_shadow → 上影30%=0分，无上影=2.5分
    s_shadow = max(0.0, min(2.5, (0.30 - upper_shadow) / 0.30 * 2.5))

    # 特征3: vol_contraction → 回调量=突破前量(1.0)=1.25分(中性)；0.5=2.5分；1.5=0分
    s_vol_cont = max(0.0, min(2.5, (1.5 - pb_vol_contraction) / 1.0 * 2.5))

    # 特征4: vol_expansion → 1.0=0分；1.5=2.5分；2.0=2.5分(封顶)
    s_vol_exp = max(0.0, min(2.5, (breakout_vol_expansion - 1.0) / 0.6 * 2.5))

    composite = s_close + s_shadow + s_vol_cont + s_vol_exp

    return {
        "score": round(composite, 2),
        "close_location": round(close_loc, 3),
        "upper_shadow": round(upper_shadow, 3),
        "vol_contraction": round(pb_vol_contraction, 3),
        "vol_expansion": round(breakout_vol_expansion, 3),
    }


# ─── 信号工厂 ────────────────────────────────────────────────────────────────

_ENTRY_MODES = {
    "A": _entry_mode_a,
    "B": _entry_mode_b,
    "C": _entry_mode_c,
}


def make_nd_signal(
    entry_mode: str,
    exit_method: str,
    below_m: int | None = None,
    name_suffix: str = "",
    vol_ratio_min: float | None = None,
    rs_min: float | None = None,
    spy_close: "pd.Series | None" = None,
    wyckoff_theta: float | None = None,
    wyckoff_no_supply: bool = False,
    include_quality_score: bool = False,
    quality_score_min: float | None = None,
    dynamic_structure_high: bool = False,
    require_pullback_complete: bool = False,
    ma_fast: int | None = None,
    ma_slow: int | None = None,
    min_trend_age_bars: int | None = None,
    max_pct_from_52w: float | None = None,
) -> Callable:
    """
    工厂：生成 ND 信号函数。

    Args:
        entry_mode:           "A" / "B" / "C"
        exit_method:          "M1" (MA5 跟踪) / "M3" (固定 3R)
        below_m:              pullback_below_m 覆盖值；None 使用 ND_PARAMS 默认（2）
        name_suffix:          附加到函数名后的标记（如 "_v2"）
        vol_ratio_min:        量比硬门槛（R12，已验证无效，保留供历史对比用）
        rs_min:               RS(6M) 相对强度门槛（RF1，已验证无效，保留供历史对比用）
        spy_close:            SPY 收盘价 Series，rs_min 不为 None 时必须提供
        wyckoff_theta:        科威夫需求激活门槛（R8，已验证无效，保留供历史对比用）
        wyckoff_no_supply:    科威夫无供给确认（R8，已验证无效，保留供历史对比用）
        include_quality_score: True 时在 BUY 信号字典中附加 "quality_score" 字段（0-10）
                               供 MABacktester 用于信号优先级排序（RS1 路线）
                               不过滤信号，只是额外信息。
        quality_score_min:    质量评分最低门槛（RS2 路线）；低于此分的 BUY 信号被拒绝。
                               None = 不启用（默认）；推荐测试值：4.0 / 5.0 / 6.0
                               注意：这是复合评分（0-10），与单维度 R12/R8 不同。
        dynamic_structure_high: A1 路线 — N2 入场内部升级，
                               structure_high 窗口从硬编码 10 bar 改为
                               "pullback_low 之前最近一次 MA5 上穿 MA20 的位置"。
                               物理意义：本轮趋势内的真高点（窗口长度自适应）。
                               仅 entry_mode="B" 时生效。
        require_pullback_complete: B1 路线 — _detect_pullback 增加 cond3，
                               要求 pullback_low 之后存在 ≥1 根 MA5≥MA20 的 bar，
                               即"回调走出去了"才算有效 pullback。
        min_trend_age_bars:   N5 过滤 — 入场时 MA5 连续在 MA20 上方的最少 bar 数。
                               None = 不启用；建议值 4（对应扩展池信号 P30=3 days）。
        max_pct_from_52w:     N5 过滤 — 入场时收盘价距 52 周高点的最大百分比（小数）。
                               None = 不启用；建议值 0.075（对应扩展池信号 P50）。

    Returns:
        signal function with signature (bars: DataFrame) -> dict | None
    """
    assert entry_mode in _ENTRY_MODES, f"未知 entry_mode: {entry_mode}"
    assert exit_method in ("M1", "M3", "M4"), f"未知 exit_method: {exit_method}"

    entry_fn = _ENTRY_MODES[entry_mode]

    # 构建本信号函数专用的参数字典（仅在有覆盖时才创建新对象）
    _p: dict = {**ND_PARAMS}
    if ma_fast is not None:
        _p["ma_fast"] = ma_fast
    if ma_slow is not None:
        _p["ma_slow"] = ma_slow

    def signal(bars: pd.DataFrame) -> dict | None:
        p = _p
        if len(bars) < p["min_bars"]:
            return None

        close = bars["close"]
        ma5 = _ma(bars, p["ma_fast"])

        if pd.isna(ma5.iloc[-1]):
            return None

        # Pullback 前提（所有模式共用）
        # below_m=None 时使用全局默认；require_complete 启用 B1 cond3
        pullback = _detect_pullback(
            bars, below_m=below_m, require_complete=require_pullback_complete, params=_p
        )

        # 入场判定（N3 允许 pullback 为 None，因为它自己重放）
        entry_triggered = False
        if entry_mode == "C":
            fake_pb = pullback or {"pullback_low": 0.0, "pullback_low_idx": bars.index[0],
                                    "ma20_at_low": 0.0}
            entry_triggered = entry_fn(bars, fake_pb, params=_p)
        elif pullback is not None:
            if entry_mode == "B" and dynamic_structure_high:
                # A1: 用动态 structure_high 窗口
                entry_triggered = _entry_mode_b(bars, pullback, dynamic_structure=True, params=_p)
            else:
                entry_triggered = entry_fn(bars, pullback, params=_p)

        # R12 量比硬门槛：仅在有入场信号时才计算（避免多余开销）
        if entry_triggered and vol_ratio_min is not None and "volume" in bars.columns:
            vol = bars["volume"]
            avg_vol = vol.iloc[-20:].mean()
            if avg_vol > 0:
                vr = float(vol.iloc[-1]) / float(avg_vol)
                if vr < vol_ratio_min:
                    entry_triggered = False  # 量比不足，拒绝入场

        # RF1 RS(6M) 相对强度过滤：仅在有入场信号时才计算
        if entry_triggered and rs_min is not None and spy_close is not None:
            current_date = bars.index[-1]
            spy_up_to = spy_close[spy_close.index <= current_date]
            if len(spy_up_to) >= 126 and len(bars) >= 126:
                stock_ret = float(bars["close"].iloc[-1]) / float(bars["close"].iloc[-126]) - 1
                spy_ret   = float(spy_up_to.iloc[-1])    / float(spy_up_to.iloc[-126])    - 1
                rs_ratio  = (1 + stock_ret) / (1 + spy_ret) if spy_ret > -1 else 1.0
                if rs_ratio < rs_min:
                    entry_triggered = False  # RS 不足，拒绝入场
            # 数据不足 126 根时跳过此过滤（避免偏差）

        # ── R8 科威夫价量过滤（仅在有入场信号 + 有量数据 + pullback 有效时执行）──
        if entry_triggered and (wyckoff_theta is not None or wyckoff_no_supply) \
                and "volume" in bars.columns and pullback is not None:
            p_lb = _p["pullback_lookback"]
            vol       = bars["volume"]
            ma5_s     = _ma(bars, _p["ma_fast"])
            ma20_s    = _ma(bars, _p["ma_slow"])

            # 回调窗口：最近 pullback_lookback 根 bar 中 MA5<MA20 的子集
            win_vol  = vol.iloc[-p_lb:]
            win_ma5  = ma5_s.iloc[-p_lb:]
            win_ma20 = ma20_s.iloc[-p_lb:]
            pb_mask  = win_ma5 < win_ma20
            pb_vols  = win_vol[pb_mask]

            if len(pb_vols) >= 2:
                avg_pb_vol = float(pb_vols.mean())
                cur_vol    = float(vol.iloc[-1])

                # 条件A：无供给确认 — 回调后半段均量 < 前半段均量（量萎缩）
                if wyckoff_no_supply:
                    half = len(pb_vols) // 2
                    first_half_avg  = float(pb_vols.iloc[:half].mean())
                    second_half_avg = float(pb_vols.iloc[half:].mean())
                    if second_half_avg >= first_half_avg:
                        entry_triggered = False  # 回调量未萎缩，无供给条件不满足

                # 条件B：需求激活 — 突破日量 ≥ 回调均量 × θ
                if entry_triggered and wyckoff_theta is not None and avg_pb_vol > 0:
                    demand_ratio = cur_vol / avg_pb_vol
                    if demand_ratio < wyckoff_theta:
                        entry_triggered = False  # 突破量不足，需求未激活
            # pb_vols < 2 时跳过（数据不足，不过滤）

        # ── N5 趋势年龄过滤：MA5 连续在 MA20 上方的 bar 数 ────────────────────
        if entry_triggered and min_trend_age_bars is not None:
            ma5_s = _ma(bars, _p["ma_fast"])
            ma20_s = _ma(bars, _p["ma_slow"])
            above = (ma5_s > ma20_s).values
            age = 0
            for v in above[::-1]:
                if v:
                    age += 1
                else:
                    break
            if age < min_trend_age_bars:
                entry_triggered = False

        # ── N5 距52周高点过滤：收盘价距52周高不超过阈值 ───────────────────────
        if entry_triggered and max_pct_from_52w is not None:
            n52 = min(252, len(bars))
            high_52w = bars["high"].iloc[-n52:].max()
            pct52 = (high_52w - close.iloc[-1]) / high_52w if high_52w > 0 else 0.0
            if pct52 > max_pct_from_52w:
                entry_triggered = False

        cur_close = float(close.iloc[-1])

        if entry_triggered:
            # 初始 SL（N3 若 pullback 为 None，退化用近期 10 bar 最低 low 作为回调低点代理）
            if pullback is None:
                recent_low = float(bars["low"].iloc[-10:].min())
                pb_for_sl = {
                    "pullback_low": recent_low,
                    "pullback_low_idx": bars.index[-10],
                    "ma20_at_low": 0.0,
                }
            else:
                pb_for_sl = pullback
            sl = _initial_sl(bars, pb_for_sl, params=_p)

            if exit_method == "M1":
                tp = 9_999_999.0  # 关闭固定 TP，让 MA5 跟踪接管
                tp2 = None
            elif exit_method == "M4":  # 分段出场：TP1=2R，TP2=4R
                r = cur_close - sl
                if r <= 0:
                    return {"signal": "HOLD", "entry": cur_close, "sl": 0.0, "tp": 0.0}
                tp = cur_close + 2 * r   # TP1：50% 止盈
                tp2 = cur_close + 4 * r  # TP2：剩余 50% 止盈
            else:  # M3
                r = cur_close - sl
                if r <= 0:
                    return {"signal": "HOLD", "entry": cur_close, "sl": 0.0, "tp": 0.0}
                tp = cur_close + p["tp_r_multiple"] * r
                tp2 = None

            # ── 质量评分（include_quality_score 或 quality_score_min 时才计算）──
            quality_score = None
            if include_quality_score or quality_score_min is not None:
                score_info = compute_breakout_score(bars, pb_for_sl)
                quality_score = score_info["score"]

                # RS2 路线：复合评分门槛过滤
                if quality_score_min is not None and quality_score < quality_score_min:
                    return {"signal": "HOLD", "entry": cur_close, "sl": 0.0, "tp": 0.0}

            sig = {"signal": "BUY", "entry": cur_close, "sl": float(sl), "tp": float(tp)}
            if tp2 is not None:
                sig["tp2"] = float(tp2)
            if quality_score is not None:
                sig["quality_score"] = quality_score
            return sig

        # 未触发入场：检查 SELL 条件（仅 M1）
        if exit_method == "M1":
            if cur_close < ma5.iloc[-1]:
                return {"signal": "SELL", "entry": cur_close, "sl": 0.0, "tp": 0.0}

        return {"signal": "HOLD", "entry": cur_close, "sl": 0.0, "tp": 0.0}

    signal.__name__ = f"signal_nd_{entry_mode.lower()}_{exit_method.lower()}{name_suffix}"
    return signal


# ─── 导出函数（供外部直接使用 M4 策略）──────────────────────────────────────

def make_n2m4_signal(**kwargs):
    """N2M4：ND 模式B + 分段出场（TP1=2R, TP2=4R）。"""
    return make_nd_signal("B", "M4", **kwargs)


# ─── 导出注册表 ──────────────────────────────────────────────────────────────

def make_combined_or(fn_a: Callable, fn_b: Callable, name: str = "") -> Callable:
    """
    组合入场信号（OR）：fn_a 或 fn_b 任一触发 BUY 时入场。
    优先使用 fn_b 的参数（entry/sl/tp）；出场完全由 intraday SL/TP 驱动，
    不发出 SELL 信号（适合 M3 固定 3R 出场场景）。

    用途：R6 — N1M3 OR N2M3，测试两种入场模式的组合效果。
    """
    def signal(bars: pd.DataFrame) -> dict | None:
        r_b = fn_b(bars)
        r_a = fn_a(bars)
        # 优先采用 fn_b（N2M3 稳健版）的 BUY 信号
        for r in [r_b, r_a]:
            if r and r["signal"] == "BUY":
                return r
        close = float(bars["close"].iloc[-1])
        return {"signal": "HOLD", "entry": close, "sl": 0.0, "tp": 0.0}

    signal.__name__ = name or f"signal_combined_{fn_a.__name__}_{fn_b.__name__}"
    return signal


_n1m3 = make_nd_signal("A", "M3")
_n2m3 = make_nd_signal("B", "M3")

ND_SIGNALS: dict[str, Callable] = {
    # ── 标准版（pullback_below_m=2，需 MA5<MA20 持续 ≥2 bar）────────────────
    "N1M1": make_nd_signal("A", "M1"),
    "N1M3": _n1m3,
    "N2M1": make_nd_signal("B", "M1"),
    "N2M3": _n2m3,
    "N2M4": make_nd_signal("B", "M4"),   # R2：分段出场（TP1=2R, TP2=4R）
    "N3M1": make_nd_signal("C", "M1"),
    "N3M3": make_nd_signal("C", "M3"),
    # ── N4M3：MA8/MA21 变体（对应用户问题6，测试更宽均线参数）─────────────────
    "N4M3": make_nd_signal("B", "M3", ma_fast=8, ma_slow=21, name_suffix="_n4"),
    # ── N5M3：N2M3 + 信号质量过滤（trend_age≥4 + pct_from_52w<7.5%，2026-04-19）
    # 对应扩展池信号分析最优条件：regime=GREEN + trend_age>P30 + pct_from_52w<P50
    # regime=GREEN 由 MABacktester market_filter 处理（SPY>SMA50）
    "N5M3": make_nd_signal("B", "M3",
                           min_trend_age_bars=4, max_pct_from_52w=0.075,
                           name_suffix="_n5"),
    # ── R7 宽松版（pullback_below_m=1，回调只需 1 bar 低于 MA20）────────────
    # 用途：回测对比，评估信号增量 vs 质量损耗；生产切换前须先验证 Sharpe 不下降
    "N2M3v2": make_nd_signal("B", "M3", below_m=1, name_suffix="_v2"),
    "N2M1v2": make_nd_signal("B", "M1", below_m=1, name_suffix="_v2"),
    # ── R6 组合入场（N1M3 OR N2M3，均用 3R 出场）─────────────────────────────
    # 用途：测试两种入场模式组合能否提升信号密度 + 保持质量
    "N1N2M3": make_combined_or(_n1m3, _n2m3, name="signal_n1m3_n2m3_or"),
    # ── R12 量比硬门槛（四档阈值）─────────────────────────────────────────────
    # 用途：测试量比作为硬过滤条件对 N2M3 胜率的提升效果（预期 38.7% → 42%+）
    # 当天量比 = 当日成交量 / 近20日均量；低于阈值时拒绝入场
    "R12_v08": make_nd_signal("B", "M3", vol_ratio_min=0.8,  name_suffix="_r12_v08"),
    "R12_v10": make_nd_signal("B", "M3", vol_ratio_min=1.0,  name_suffix="_r12_v10"),
    "R12_v12": make_nd_signal("B", "M3", vol_ratio_min=1.2,  name_suffix="_r12_v12"),
    "R12_v15": make_nd_signal("B", "M3", vol_ratio_min=1.5,  name_suffix="_r12_v15"),
    # ── R8 科威夫价量过滤（2026-04-15）───────────────────────────────────────
    # 条件B：突破日量 / 回调窗口（MA5<MA20的bar集合）均量 ≥ θ（需求激活）
    # 条件A：回调后半段均量 < 前半段均量（供给枯竭）
    # 与 R12 的区别：R12 对比20日绝对均量；R8 对比回调期间本身的量（相对比较）
    "R8_b10":  make_nd_signal("B", "M3", wyckoff_theta=1.0,                          name_suffix="_r8_b10"),
    "R8_b12":  make_nd_signal("B", "M3", wyckoff_theta=1.2,                          name_suffix="_r8_b12"),
    "R8_b15":  make_nd_signal("B", "M3", wyckoff_theta=1.5,                          name_suffix="_r8_b15"),
    "R8_b20":  make_nd_signal("B", "M3", wyckoff_theta=2.0,                          name_suffix="_r8_b20"),
    "R8_ns":   make_nd_signal("B", "M3", wyckoff_no_supply=True,                     name_suffix="_r8_ns"),
    "R8_full": make_nd_signal("B", "M3", wyckoff_theta=1.2, wyckoff_no_supply=True,  name_suffix="_r8_full"),
}
