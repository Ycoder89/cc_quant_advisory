"""
advisory/backtest/strategy_comparison.py — 策略对比框架

【如何添加新策略】
  1. 在 advisory/backtest/ma_backtester.py 中实现 signal_jX(bars) → dict
  2. 在本文件 CUSTOM_STRATEGIES 字典中注册
  3. 运行: python -m advisory.backtest.strategy_comparison --strategies J1 J2 J3

【已注册策略】
  J1  : MA Envelope (SMA20 ± 3.5%)
  J2  : EMA 8/21 交叉
  COMP: 四策略综合评分系统（最慢，约50分钟/5年）

用法示例：
    # 对比 J1 J2（约10分钟）
    python -m advisory.backtest.strategy_comparison --strategies J1 J2

    # 对比所有策略（含综合评分，约60分钟）
    python -m advisory.backtest.strategy_comparison --all

    # 自定义区间
    python -m advisory.backtest.strategy_comparison --strategies J1 J2 --start 2023-01-01

    # 不用大盘过滤（测试过滤效果）
    python -m advisory.backtest.strategy_comparison --strategies J1 J2 --no-market-filter
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import time
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd
import yaml

logger = logging.getLogger(__name__)

ADVISORY_DB = Path("D:/Python_Projects/cc_quant_advisory/data/db/advisory.db")
HORSE_DB    = Path("D:/Python_Projects/cc_quant_horse/data/db/stocks_data.db")
OUTPUT_DIR  = Path("D:/Python_Projects/cc_quant_advisory/advisory/output/strategy_comparison")
DOCS_DIR    = Path("D:/Python_Projects/cc_quant_advisory/docs/strategies")

# ─── 策略注册表 ──────────────────────────────────────────────────────────────
# 添加新策略只需在此处注册，无需修改其他代码
#
# 格式: "策略ID": ("策略说明", runner_fn)
# runner_fn 签名: (start, end, equity, all_data, spy_data, **kwargs) -> dict
#
# 对于均线类策略，使用 _make_ma_runner("J1") 快速包装
# 对于综合评分系统，使用 _run_composite
#
# ─────────────────────────────────────────────────────────────────────────────


def _make_ma_runner(strategy_id: str) -> Callable:
    """工厂函数：生成 MABacktester runner"""
    def runner(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
        from advisory.backtest.ma_backtester import MABacktester
        bt = MABacktester(
            strategy=strategy_id,
            start_date=start,
            end_date=end,
            initial_equity=equity,
            market_filter=market_filter,
        )
        return bt.run(all_data, spy_data=spy_data)
    return runner


def _run_n2m3_fundamental(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """R5: N2M3 + 基本面过滤（ROE>15%）runner"""
    conn = sqlite3.connect(str(ADVISORY_DB))
    try:
        rows = pd.read_sql_query("SELECT symbol, roe FROM fundamentals_cache WHERE roe IS NOT NULL", conn)
    finally:
        conn.close()

    # ROE 字段存储为小数（0.15 = 15%）
    qualified = set(rows[rows["roe"] > 0.15]["symbol"].tolist())
    # 保留 SPY（大盘过滤用）和满足基本面条件的股票
    filtered_data = {sym: df for sym, df in all_data.items()
                     if sym in qualified or sym == "SPY"}
    logger.info(f"[R5] ROE>15% 过滤后剩余 {len(filtered_data)} 只（含SPY）")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
    )
    result = bt.run(filtered_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+ROE>15%"
    return result or {}


def _run_r3_regime_strict(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """R3: R5（N2M3+ROE>15%）+ SPY>SMA200 严格大盘过滤

    设计思路：
      - 原 R5 使用 SPY>SMA50，2022熊市仍有59笔交易（短暂反弹被止损）
      - SPY>SMA200 是市场长期趋势的黄金标准；SMA200 以下通常为熊市/结构性下跌
      - 预期：2022年交易数大减（SPY<SMA200 约1月~11月）→ 避免熊市止损
      - 风险：延迟2023年恢复期入场（SPY重穿SMA200约2024年初）
      - 目标：5年Sharpe≥1.05，2022年接近0%（vs -3.82%），总交易数减少
    """
    conn = sqlite3.connect(str(ADVISORY_DB))
    try:
        rows = pd.read_sql_query("SELECT symbol, roe FROM fundamentals_cache WHERE roe IS NOT NULL", conn)
    finally:
        conn.close()

    qualified = set(rows[rows["roe"] > 0.15]["symbol"].tolist())
    filtered_data = {sym: df for sym, df in all_data.items()
                     if sym in qualified or sym == "SPY"}
    logger.info(f"[R3] ROE>15% 过滤后剩余 {len(filtered_data)} 只（含SPY）")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
        market_filter_sma=200,   # 严格：SPY>SMA200 才允许开仓
    )
    result = bt.run(filtered_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+ROE>15%+SMA200"
    return result or {}


def _run_rf2_profit_margin(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """RF2: N2M3 + ROE>15% + profit_margin>8%（质量双因子）

    设计思路：
      - ROE 已验证有效（R5），测量资本回报率
      - profit_margin 测量商业模式质量（定价权/成本控制），与 ROE 互补
      - 两者均来自现有 fundamentals_cache，无需额外数据
      - profit_margin>8% 阈值：排除低质量/周期性商品公司，保留高利润护城河
    """
    conn = sqlite3.connect(str(ADVISORY_DB))
    try:
        rows = pd.read_sql_query(
            "SELECT symbol, roe, profit_margin FROM fundamentals_cache "
            "WHERE roe IS NOT NULL AND profit_margin IS NOT NULL",
            conn,
        )
    finally:
        conn.close()

    qualified = set(
        rows[(rows["roe"] > 0.15) & (rows["profit_margin"] > 0.08)]["symbol"].tolist()
    )
    filtered_data = {sym: df for sym, df in all_data.items()
                     if sym in qualified or sym == "SPY"}
    logger.info(f"[RF2] ROE>15% + profit_margin>8% 过滤后剩余 {len(filtered_data)} 只（含SPY）")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
    )
    result = bt.run(filtered_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+ROE>15%+PM>8%"
    return result or {}


def _run_rf2b_high_margin(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """RF2b: N2M3 + ROE>15% + profit_margin>15%（更严格质量门槛）

    测试更高利润率门槛对信号质量的影响：
      - profit_margin>15% 代表顶级商业模式（软件/平台/专利驱动）
      - 预期：交易数进一步减少，但存活信号质量更高
    """
    conn = sqlite3.connect(str(ADVISORY_DB))
    try:
        rows = pd.read_sql_query(
            "SELECT symbol, roe, profit_margin FROM fundamentals_cache "
            "WHERE roe IS NOT NULL AND profit_margin IS NOT NULL",
            conn,
        )
    finally:
        conn.close()

    qualified = set(
        rows[(rows["roe"] > 0.15) & (rows["profit_margin"] > 0.15)]["symbol"].tolist()
    )
    filtered_data = {sym: df for sym, df in all_data.items()
                     if sym in qualified or sym == "SPY"}
    logger.info(f"[RF2b] ROE>15% + profit_margin>15% 过滤后剩余 {len(filtered_data)} 只（含SPY）")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
    )
    result = bt.run(filtered_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+ROE>15%+PM>15%"
    return result or {}


def _run_rs1_scored(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """RS1: N2M3 + 质量评分排序（不过滤，仅改变信号优先级）

    核心设计：
      - 信号数量与 N2M3 完全相同（无硬过滤，避免 R12/R8 的样本减少问题）
      - BUY 信号携带 quality_score（0-10），MABacktester 用此字段排序
      - 当同日有多个候选时，优先执行高质量信号（max_positions=15 下）
      - 评分维度：close_location + upper_shadow + vol_contraction + vol_expansion
      - 本质：测试 "在原有信号集里，高质量信号是否确实表现更好"

    预期效果：
      - 如果高质量信号确实优于低质量，Sharpe/利润因子应有改善
      - 交易数量不变（仍约 256 笔），但持仓组合质量更优
    """
    from advisory.backtest.nd_signals import make_nd_signal
    signal_fn = make_nd_signal("B", "M3", include_quality_score=True, name_suffix="_rs1")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
        signal_fn_override=signal_fn,
    )
    result = bt.run(all_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+质量评分排序"
    return result or {}


def _run_rs2_score_gate(threshold: float):
    """RS2 工厂: N2M3 + 质量评分门槛过滤（复合评分，非单维度）

    与 R12/R8 的本质区别：
      - R12 只看量（单维度），Rs2 综合4个维度（price+volume复合）
      - 设计允许缩量突破通过（price质量分高），只排除低质量信号
    """
    def runner(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
        from advisory.backtest.nd_signals import make_nd_signal
        signal_fn = make_nd_signal(
            "B", "M3",
            include_quality_score=True,
            quality_score_min=threshold,
            name_suffix=f"_rs2_t{int(threshold*10)}",
        )
        from advisory.backtest.ma_backtester import MABacktester
        bt = MABacktester(
            strategy="N2M3",
            start_date=start,
            end_date=end,
            initial_equity=equity,
            market_filter=market_filter,
            signal_fn_override=signal_fn,
        )
        result = bt.run(all_data, spy_data=spy_data)
        if result:
            result["strategy"] = f"N2M3+评分≥{threshold}"
        return result or {}
    return runner


def _run_r2_split_exit(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """R2: N2M3 + 分段出场（TP1=2R平50%, TP2=4R平剩余50%）

    出场逻辑：
      - TP1 = entry + 2R（触发时平仓50%，止损上移至成本）
      - TP2 = entry + 4R（触发时平仓剩余50%）
      - 止损触发时全部平仓（同 N2M3）
    假设：固定3R可能截断趋势，分段出场可以提升平均盈利且不牺牲胜率
    目标：Sharpe ≥ 1.05，平均盈利↑（vs N2M3 的 $22,997）
    """
    from advisory.backtest.nd_signals import make_nd_signal
    signal_fn = make_nd_signal("B", "M4", name_suffix="_r2")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M4",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
        signal_fn_override=signal_fn,
    )
    result = bt.run(all_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+分段出场(2R/4R)"
    return result or {}


def _run_n6m3_blacklist(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """N6M3: N2M3 + per-stock BELOW 黑名单过滤（扩展池信号分析 2026-04-19）

    从扩展池 by_stock 分析中，以下股票持续拖累信号质量（期望值 <0，胜率 <15%）：
    过滤后对比 N2M3 基线，验证黑名单能否提升 Sharpe。
    """
    BELOW_BLACKLIST = {
        "HBAN", "KHC", "SWKS", "DHR", "PGR", "FTNT", "TT", "GEHC",
        "TMUS", "CSGP", "KDP", "HPQ", "STZ", "ADP", "ADSK",
        "ACN", "WDAY", "PYPL", "BSX", "CEG",
    }
    filtered_data = {sym: df for sym, df in all_data.items()
                     if sym not in BELOW_BLACKLIST}
    logger.info(f"[N6M3] 黑名单过滤后剩余 {len(filtered_data)} 只")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
    )
    result = bt.run(filtered_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+BELOW黑名单"
    return result or {}


def _run_n2_a1_dynamic_structure(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """N2A1: N2M3 + 动态 structure_high 窗口（A1 路线，2026-04-18）

    核心改动（N2 入场逻辑内部升级，非外围过滤）：
      - 基线 N2M3：structure_high = pullback_low 之前 10 bar 的最高 high（硬窗口）
      - A1：     structure_high = pullback_low 之前最近一次 MA5 上穿 MA20 的位置
                 到 pullback_low 之间的最高 high（动态窗口，窗口长 = 本轮趋势长）

    设计理由：硬 10 bar 窗口在两类形态下都失真：
      - 短趋势（X<10）：窗口溢出到上一段下跌的反弹高点 → structure_high 偏高 → 漏单
      - 长趋势（X>15）：窗口太短取不到真趋势顶 → structure_high 偏低 → 假突破
      A1 用 MA cross 锚定本轮趋势起点，窗口长度自适应。

    与 R8/R12/RF1 的本质区别：
      - R8/R12/RF1 = N2 入场之外加门槛（减信号）→ 已全部失败
      - A1        = 重新定义 structure_high（既可能少也可能多信号，且每笔都更"真"）
    """
    from advisory.backtest.nd_signals import make_nd_signal
    signal_fn = make_nd_signal(
        "B", "M3", dynamic_structure_high=True, name_suffix="_a1"
    )
    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
        signal_fn_override=signal_fn,
    )
    result = bt.run(all_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+动态structure_high(A1)"
    return result or {}


def _run_n2_b1_pullback_complete(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """N2B1: N2M3 + 回调完成确认（B1 路线，2026-04-18）

    核心改动（_detect_pullback 内部增加 cond3，非外围过滤）：
      - 基线 N2M3：pullback 仅要求"MA5<MA20 ≥2 bar + low 触及 MA20"（回调发生过）
      - B1：      额外要求 pullback_low 之后存在 ≥1 根 MA5≥MA20 的 bar
                 即 MA5 重新追上 MA20，证明回调结构已被破坏（回调完成）

    设计理由：基线只验证回调"发生"，不验证回调"完成"，导致两种漏洞：
      - 仍在回调中突破 → 下行结构里的诱多反弹
      - pullback_low 之后又创新低后突破 → 双底失败的右侧反弹

    与已否决的 R7（below_m=1）方向相反：R7 放宽回调，B1 收紧回调完成确认。
    预期：信号密度↓ 10-20%，胜率↑、Sharpe 应升。
    """
    from advisory.backtest.nd_signals import make_nd_signal
    signal_fn = make_nd_signal(
        "B", "M3", require_pullback_complete=True, name_suffix="_b1"
    )
    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
        signal_fn_override=signal_fn,
    )
    result = bt.run(all_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+回调完成确认(B1)"
    return result or {}


def _run_n2m3_rs(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """RF1: N2M3 + RS(6M) > 1.0 相对强度过滤"""
    spy_close = spy_data["close"] if spy_data is not None else None
    if spy_close is None:
        logger.warning("[RF1] 无 SPY 数据，RS 过滤无法启用，退化为纯 N2M3")

    from advisory.backtest.nd_signals import make_nd_signal
    signal_fn = make_nd_signal("B", "M3", rs_min=1.0, spy_close=spy_close, name_suffix="_rf1")

    from advisory.backtest.ma_backtester import MABacktester
    bt = MABacktester(
        strategy="N2M3",
        start_date=start,
        end_date=end,
        initial_equity=equity,
        market_filter=market_filter,
        signal_fn_override=signal_fn,
    )
    result = bt.run(all_data, spy_data=spy_data)
    if result:
        result["strategy"] = "N2M3+RS(6M)>1.0"
    return result or {}


def _run_composite(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """综合评分系统 runner（无基本面数据，保证可比性）"""
    base = Path(__file__).parent.parent / "config"
    settings = yaml.safe_load((base / "advisory_settings.yaml").read_text(encoding="utf-8"))
    strategies = yaml.safe_load((base / "strategies.yaml").read_text(encoding="utf-8"))
    config = {"settings": settings, "strategies": strategies}

    from advisory.universe.core_pool import load_universe
    universe = load_universe(str(base / "universe.yaml"))

    from advisory.backtest.backtester import AdvisoryBacktester
    bt = AdvisoryBacktester(start_date=start, end_date=end, initial_equity=equity, config=config)
    result = bt.run(all_data, universe.sector_map, fundamentals=None,
                    fundamentals_history=None, regime_map=None)
    if result:
        result["strategy"] = "综合评分"
    return result or {}


def _run_composite_ema_exit(start, end, equity, all_data, spy_data, market_filter=True, **kwargs):
    """R1: 综合评分系统 + EMA8/21 死叉辅助出场（目标：MDD 从 21.14% → ~18%）"""
    base = Path(__file__).parent.parent / "config"
    settings = yaml.safe_load((base / "advisory_settings.yaml").read_text(encoding="utf-8"))
    strategies = yaml.safe_load((base / "strategies.yaml").read_text(encoding="utf-8"))
    config = {"settings": settings, "strategies": strategies}

    from advisory.universe.core_pool import load_universe
    universe = load_universe(str(base / "universe.yaml"))

    from advisory.backtest.backtester import AdvisoryBacktester
    bt = AdvisoryBacktester(start_date=start, end_date=end, initial_equity=equity,
                            config=config, ema_exit_enabled=True)
    result = bt.run(all_data, universe.sector_map, fundamentals=None,
                    fundamentals_history=None, regime_map=None)
    if result:
        result["strategy"] = "综合评分+EMA死叉出场"
    return result or {}


# ─── 主注册表（在此处添加新策略）──────────────────────────────────────────────

STRATEGY_REGISTRY: dict[str, tuple[str, Callable]] = {
    "J1":   ("MA Envelope (SMA20±3.5%)",   _make_ma_runner("J1")),
    "J2":   ("EMA 8/21 交叉",               _make_ma_runner("J2")),
    "COMP": ("四策略综合评分",               _run_composite),

    # ── ND 系列（日线趋势回调，2026-04-09） ──────────────────────────────────
    "N1M1": ("ND 模式A激进 + MA5跟踪出场",   _make_ma_runner("N1M1")),
    "N1M3": ("ND 模式A激进 + 固定3R出场",    _make_ma_runner("N1M3")),
    "N2M1": ("ND 模式B稳健 + MA5跟踪出场",   _make_ma_runner("N2M1")),
    "N2M3": ("ND 模式B稳健 + 固定3R出场",    _make_ma_runner("N2M3")),
    "N3M1": ("ND 模式C二次入场 + MA5跟踪",   _make_ma_runner("N3M1")),
    "N3M3": ("ND 模式C二次入场 + 固定3R",    _make_ma_runner("N3M3")),
    # ── 研究变体（R7 / R5 / R6，2026-04-11）─────────────────────────────────
    "R7":   ("N2M3 宽松版 pullback≥1bar",    _make_ma_runner("N2M3v2")),
    "R5":   ("N2M3 + ROE>15% 基本面过滤",    _run_n2m3_fundamental),
    "R6":   ("N1M3 OR N2M3 组合入场（3R）",  _make_ma_runner("N1N2M3")),
    # ── N4M3：MA8/MA21 均线参数变体（问题6，2026-04-18）──────────────────────
    # 对比 N2M3（MA5/MA20），测试更宽均线参数是否改善信号质量
    "N4M3": ("N4M3 MA8/MA21 + 固定3R出场",   _make_ma_runner("N4M3")),
    # ── N5M3：N2M3 + 信号质量过滤（2026-04-19）──────────────────────────────
    # 对应扩展池最优条件：regime=GREEN + trend_age>P30(≥4bars) + pct_from_52w<P50(7.5%)
    # 验证信号分析发现的过滤条件能否提升组合回测 Sharpe（基线 N2M3=0.80）
    "N5M3": ("N5M3 trend_age≥4 + pct_from_52w<7.5%",  _make_ma_runner("N5M3")),
    # ── N6M3：N2M3 + BELOW 黑名单过滤（2026-04-19）──────────────────────────
    # 排除扩展池中 per-stock 分析识别的持续拖累股票（期望值<0，胜率<15%）
    "N6M3": ("N2M3 + BELOW股票黑名单",              _run_n6m3_blacklist),
    # ── 出场优化系列（R2，2026-04-15）────────────────────────────────────────
    # R2: 分段出场 — TP1=2R(50%), TP2=4R(50%); 固定3R可能截断趋势
    "R2":   ("N2M3 + 2R/4R 分段出场",        _run_r2_split_exit),
    # ── 大盘过滤强化系列（R3，2026-04-16）────────────────────────────────────
    # R3: R5 + SPY>SMA200（vs R5的SPY>SMA50）；目标：消除熊市止损，改善2022年
    "R3":   ("R5 + SPY>SMA200 严格大盘过滤",  _run_r3_regime_strict),
    # ── 因子研究系列（RF，2026-04-15）────────────────────────────────────────
    # RF1: 相对强度（6M RS > 1.0），过滤过去126天跑输SPY的股票
    # 原理：N2M3 捕捉短期回调买点；RS 确认该股在中期动量维度仍属强者
    "RF1":  ("N2M3 + RS(6M)>1.0 相对强度",  _run_n2m3_rs),
    # ── 质量因子研究系列（RF2，2026-04-15）───────────────────────────────────
    # RF2: N2M3 + ROE>15% + profit_margin>8%（质量双因子）
    # 假设：商业模式质量（利润率）与ROE互补，共同提升信号质量
    # RF2b: 更高门槛（PM>15%），测试顶级质量池效果
    "RF2":  ("N2M3 + ROE>15% + profit_margin>8%",  _run_rf2_profit_margin),
    "RF2b": ("N2M3 + ROE>15% + profit_margin>15%", _run_rf2b_high_margin),
    # ── 突破质量评分系列（RS，2026-04-15）────────────────────────────────────
    # RS1: 评分仅用于排序，不过滤 — 测试高质量信号是否确实有更好表现
    # 核心创新：替代 "按当日涨幅排序" 的原始逻辑
    "RS1":  ("N2M3 + 质量评分排序（不过滤）",       _run_rs1_scored),
    # RS2: 复合评分门槛过滤（与 R12 单维度的根本区别）
    # 测试三档门槛：4.0/5.0/6.0，验证 top 分信号是否显著优于 bottom 分
    "RS2_t40": ("N2M3 + 评分≥4.0（~底部淘汰）",    _run_rs2_score_gate(4.0)),
    "RS2_t50": ("N2M3 + 评分≥5.0（~中位数筛选）",  _run_rs2_score_gate(5.0)),
    "RS2_t60": ("N2M3 + 评分≥6.0（~高质量精选）",  _run_rs2_score_gate(6.0)),
    # ── 科威夫价量研究系列（R8，2026-04-15）──────────────────────────────────
    # 条件A（wyckoff_no_supply）：回调后半段均量 < 前半段均量（供给枯竭）
    # 条件B（wyckoff_theta）   ：突破日量 / 回调窗口均量 ≥ θ（需求激活）
    # 回调窗口 = pullback_lookback(15) 内 MA5<MA20 的 bar 集合，与 N2M3 结构完全一致
    "R8_b10":  ("N2M3 + Wyckoff需求θ=1.0",    _make_ma_runner("R8_b10")),
    "R8_b12":  ("N2M3 + Wyckoff需求θ=1.2",    _make_ma_runner("R8_b12")),
    "R8_b15":  ("N2M3 + Wyckoff需求θ=1.5",    _make_ma_runner("R8_b15")),
    "R8_b20":  ("N2M3 + Wyckoff需求θ=2.0",    _make_ma_runner("R8_b20")),
    "R8_ns":   ("N2M3 + Wyckoff无供给(条件A)", _make_ma_runner("R8_ns")),
    "R8_full": ("N2M3 + Wyckoff双条件(A+B1.2)",_make_ma_runner("R8_full")),
    # ── R12 量比硬门槛（四档，2026-04-11）───────────────────────────────────
    # 预期：胜率从 38.7% → 42%+；量比越高信号质量越好，但信号密度降低
    "R12_v08": ("N2M3 量比≥0.8 硬门槛",    _make_ma_runner("R12_v08")),
    "R12_v10": ("N2M3 量比≥1.0 硬门槛",    _make_ma_runner("R12_v10")),
    "R12_v12": ("N2M3 量比≥1.2 硬门槛",    _make_ma_runner("R12_v12")),
    "R12_v15": ("N2M3 量比≥1.5 硬门槛",    _make_ma_runner("R12_v15")),
    # ── R1 综合评分 + EMA8/21 死叉辅助出场（2026-04-11）─────────────────────
    # 预期：MDD 从 21.14% → ~18%；轻微降低收益换取更小回撤
    "R1":   ("综合评分 + EMA8/21死叉出场",  _run_composite_ema_exit),
    # ── N2 入场逻辑内部升级（A1/B1，2026-04-18）─────────────────────────────
    # A1: structure_high 窗口动态化（MA-cross-anchored），消除 10 bar 硬窗口失真
    # B1: _detect_pullback 增加"回调完成"确认（MA5 重新追上 MA20）
    # 与 R8/R12/RF1（外围加门槛已全部失败）的本质区别：A1/B1 重新定义 N2 入场本身
    "N2A1": ("N2M3 + 动态 structure_high 窗口", _run_n2_a1_dynamic_structure),
    "N2B1": ("N2M3 + 回调完成确认（MA5重新追上）", _run_n2_b1_pullback_complete),
    # ─────────────────────────────────────────────────────────────────────────
}


# ─── 数据加载 ────────────────────────────────────────────────────────────────

def load_all_data(start: str, end: str, lookback_days: int = 400) -> dict[str, pd.DataFrame]:
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    conn = sqlite3.connect(str(ADVISORY_DB))
    df = pd.read_sql_query(
        f"SELECT symbol, date, open, high, low, close, volume FROM daily_prices "
        f"WHERE date >= '{lookback_start}' AND date <= '{end}' ORDER BY symbol, date",
        conn,
    )
    conn.close()
    result = {}
    for sym, grp in df.groupby("symbol"):
        grp = grp.set_index(pd.to_datetime(grp["date"])).drop(columns=["symbol", "date"]).sort_index()
        if len(grp) > 50:
            result[sym] = grp
    return result


def load_spy(start: str, end: str, lookback_days: int = 400) -> pd.DataFrame | None:
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    conn = sqlite3.connect(str(HORSE_DB))
    try:
        df = pd.read_sql_query(
            f'SELECT date, open, high, low, close, volume FROM "SPY_1_day" '
            f'WHERE date >= "{lookback_start}" AND date <= "{end}" ORDER BY date',
            conn,
        )
        df["date"] = pd.to_datetime(df["date"])
        return df.set_index("date").sort_index()
    except Exception:
        return None
    finally:
        conn.close()


# ─── 报告 ────────────────────────────────────────────────────────────────────

def format_comparison(results: dict[str, dict], start: str, end: str) -> str:
    lines = []
    lines.append("")
    lines.append("=" * 80)
    lines.append("  策略对比回测报告")
    lines.append(f"  区间: {start} ~ {end}  |  策略数: {len(results)}")
    lines.append("=" * 80)

    lines.append("")
    col = 15
    hdr = f"  {'指标':<22s}"
    for name in results:
        hdr += f"  {name[:col]:>{col}s}"
    lines.append(hdr)
    lines.append("  " + "-" * (22 + (col + 2) * len(results)))

    rows = [
        ("年化收益率", "annualized_return", "{:>+13.2%}"),
        ("总收益率",   "total_return",       "{:>+13.2%}"),
        ("最大回撤",   "max_drawdown",        "{:>13.2%}"),
        ("夏普比率",   "sharpe_ratio",        "{:>13.2f}"),
        ("胜率",       "win_rate",            "{:>13.1%}"),
        ("盈亏比",     "profit_factor",       "{:>13.2f}"),
        ("总交易次数", "total_trades",        "{:>13d}"),
        ("平均盈利$",  "avg_win",             "{:>13,.0f}"),
        ("平均亏损$",  "avg_loss",            "{:>13,.0f}"),
        ("总盈亏$",    "total_pnl",           "{:>13,.0f}"),
    ]
    for label, key, fmt in rows:
        row = f"  {label:<22s}"
        for stats in results.values():
            val = stats.get(key, 0)
            if key == "profit_factor" and val == float("inf"):
                row += f"  {'∞':>{col}s}"
            else:
                row += f"  {fmt.format(val):>{col}s}"
        lines.append(row)

    lines.append("")
    lines.append("  【最大回撤区间】")
    for name, stats in results.items():
        lines.append(f"    {name}: {stats.get('max_dd_period', 'N/A')}")

    lines.append("")
    lines.append("=" * 80)
    return "\n".join(lines)


def export(results: dict[str, dict], output_dir: Path, start: str, end: str):
    output_dir.mkdir(parents=True, exist_ok=True)
    # 汇总表
    rows = []
    for name, stats in results.items():
        row = {k: v for k, v in stats.items() if k not in ("equity_curve", "trades", "monthly_returns")}
        row["system"] = name
        rows.append(row)
    pd.DataFrame(rows).to_csv(output_dir / "summary.csv", index=False, encoding="utf-8-sig")

    # 净值曲线
    eq_frames = {}
    for name, stats in results.items():
        eq_df = pd.DataFrame([{
            "date": e.date, "equity": e.total_equity, "daily_return": e.daily_return,
        } for e in stats.get("equity_curve", []) if not e.date.endswith("_final")])
        if not eq_df.empty:
            eq_df.to_csv(output_dir / f"equity_{name}.csv", index=False, encoding="utf-8-sig")
            eq_frames[name] = eq_df.set_index("date")["equity"]

    # 合并净值曲线
    if eq_frames:
        combined = pd.DataFrame(eq_frames)
        combined.to_csv(output_dir / "equity_combined.csv", encoding="utf-8-sig")

    logger.info(f"结果已导出到 {output_dir}/")


# ─── 主函数 ──────────────────────────────────────────────────────────────────

def main():
    available = list(STRATEGY_REGISTRY.keys())
    parser = argparse.ArgumentParser(
        description="策略对比回测框架",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=f"可用策略: {', '.join(available)}",
    )
    parser.add_argument("--strategies", nargs="+", metavar="ID",
                        help=f"要对比的策略ID，如: J1 J2。可用: {', '.join(available)}")
    parser.add_argument("--all",  action="store_true", help="运行所有已注册策略（含综合评分，约60分钟）")
    parser.add_argument("--start", type=str, default="2021-04-06", help="回测开始日期")
    parser.add_argument("--end",   type=str, default="2026-04-05", help="回测结束日期")
    parser.add_argument("--equity", type=float, default=1_000_000, help="初始资金")
    parser.add_argument("--no-market-filter", action="store_true", help="关闭SPY大盘过滤")
    parser.add_argument("--output", type=str, default=str(OUTPUT_DIR), help="输出目录")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    # 确定要跑的策略
    if args.all:
        to_run = available
    elif args.strategies:
        unknown = [s for s in args.strategies if s not in STRATEGY_REGISTRY]
        if unknown:
            print(f"❌ 未知策略: {unknown}\n可用: {available}")
            return
        to_run = args.strategies
    else:
        # 默认：快速对比（J1 + J2）
        to_run = ["J1", "J2"]
        print("未指定策略，默认运行 J1 + J2（约10分钟）")
        print(f"要包含综合评分系统，请加 --all 或 --strategies J1 J2 COMP\n")

    print(f"\n{'='*60}")
    print(f"  策略对比回测")
    print(f"  区间: {args.start} ~ {args.end}")
    print(f"  策略: {', '.join(to_run)}")
    print(f"  资金: ${args.equity:,.0f}")
    print(f"{'='*60}\n")

    # 加载数据
    t0 = time.time()
    print("加载价格数据...")
    all_data = load_all_data(args.start, args.end)
    spy_data = load_spy(args.start, args.end)
    if spy_data is not None and "SPY" not in all_data:
        all_data["SPY"] = spy_data
    print(f"  {len(all_data)} 只股票，SPY={'✓' if spy_data is not None else '✗'}，{time.time()-t0:.1f}s\n")

    results: dict[str, dict] = {}

    for strategy_id in to_run:
        desc, runner = STRATEGY_REGISTRY[strategy_id]
        print(f"[{strategy_id}] {desc} ...")
        t1 = time.time()
        try:
            r = runner(
                args.start, args.end, args.equity,
                all_data, spy_data,
                market_filter=not args.no_market_filter,
            )
            elapsed = time.time() - t1
            if r:
                print(f"  ✓ 完成 ({elapsed:.0f}s): 年化={r['annualized_return']:+.2%}, "
                      f"Sharpe={r['sharpe_ratio']:.2f}, MDD={r['max_drawdown']:.2%}, "
                      f"交易={r['total_trades']}笔")
                results[strategy_id] = r
            else:
                print(f"  ✗ 失败（无结果）")
        except Exception as e:
            print(f"  ✗ 错误: {e}")
            if args.verbose:
                import traceback; traceback.print_exc()

    if not results:
        print("\n无有效结果，退出")
        return

    # 报告
    report = format_comparison(results, args.start, args.end)
    print(report)

    out_dir = Path(args.output)
    export(results, out_dir, args.start, args.end)
    print(f"\n结果已保存到: {out_dir}/")
    print(f"总耗时: {time.time()-t0:.0f}s")


if __name__ == "__main__":
    main()
