"""
advisory/run_j2_signal_analysis.py — J2 EMA8/21 金叉信号级统计分析

扫描所有股票的J2金叉信号，对每个信号独立模拟出场结果（SL=2R/TP=3R），
生成 by_stock_j2.csv 和 by_sector_j2.csv，供每日报告展示per-stock/sector历史表现。

与 N2M3 signal_analysis 的区别：
  - 信号条件: EMA8 上穿 EMA21（而非N2M3回调突破）
  - 无ROE过滤（全量扫描）
  - 出场模拟: 相同的 SL/TP 独立模拟（不用死叉出场，统一用固定R出场以可比）
  - 特征: 只保留by_stock/by_sector统计所需的最小字段

用法:
    python -m advisory.run_j2_signal_analysis
    python -m advisory.run_j2_signal_analysis --start 2021-04-06 --end 2026-04-05
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd

from advisory.backtest.signal_analysis import load_all_data, load_index
from advisory.backtest.signal_stats import by_stock, by_sector

logger = logging.getLogger(__name__)

OUTPUT_DIR = Path("D:/Python_Projects/cc_quant_advisory/advisory/output/signal_analysis")
ADVISORY_DB = Path("D:/Python_Projects/cc_quant_advisory/data/db/advisory.db")


# ─── J2 信号检测 ──────────────────────────────────────────────────────────────

def _atr(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    h, l, c = bars["high"], bars["low"], bars["close"]
    tr = pd.concat([(h - l), (h - c.shift(1)).abs(), (l - c.shift(1)).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def _detect_j2_crossover(bars: pd.DataFrame) -> bool:
    """今日EMA8上穿EMA21（金叉），昨日EMA8<=EMA21。"""
    if len(bars) < 30:
        return False
    close = bars["close"]
    ema8  = close.ewm(span=8,  adjust=False).mean()
    ema21 = close.ewm(span=21, adjust=False).mean()
    if pd.isna(ema8.iloc[-1]) or pd.isna(ema21.iloc[-1]):
        return False
    return bool(ema8.iloc[-1] > ema21.iloc[-1] and ema8.iloc[-2] <= ema21.iloc[-2])


# ─── 独立出场模拟（与 signal_analysis._simulate_outcome 一致） ────────────────

def _simulate_outcome(
    bars_future: pd.DataFrame,
    entry: float,
    sl: float,
    tp: float,
    max_hold: int = 100,
) -> dict:
    risk = entry - sl
    if risk <= 0 or bars_future.empty:
        return dict(outcome="INVALID", r_multiple=0.0, holding_days=0, mfe_r=0.0, mae_r=0.0)

    mfe_r = mae_r = 0.0
    for i, (_, row) in enumerate(bars_future.iterrows()):
        lo, hi = float(row["low"]), float(row["high"])
        mfe_r = max(mfe_r, (hi - entry) / risk)
        mae_r = min(mae_r, (lo - entry) / risk)
        if lo <= sl:
            return dict(outcome="LOSS", r_multiple=-1.0, holding_days=i+1, mfe_r=mfe_r, mae_r=mae_r)
        if hi >= tp:
            return dict(outcome="WIN",  r_multiple=3.0,  holding_days=i+1, mfe_r=mfe_r, mae_r=mae_r)
        if i + 1 >= max_hold:
            r = (float(row["close"]) - entry) / risk
            return dict(outcome="WIN" if r > 0 else "LOSS", r_multiple=r,
                        holding_days=i+1, mfe_r=mfe_r, mae_r=mae_r)

    last = float(bars_future["close"].iloc[-1])
    r = (last - entry) / risk
    return dict(outcome="WIN" if r > 0 else "LOSS", r_multiple=r,
                holding_days=len(bars_future), mfe_r=mfe_r, mae_r=mae_r)


# ─── 主扫描 ──────────────────────────────────────────────────────────────────

def scan_j2_signals(
    start: str,
    end: str,
    all_data: dict[str, pd.DataFrame],
    sector_map: dict[str, str],
    spy_bars: pd.DataFrame | None,
    max_hold: int = 100,
) -> pd.DataFrame:
    ref = spy_bars if spy_bars is not None else all_data[
        max(all_data.keys(), key=lambda s: len(all_data[s]))
    ]
    mask = (ref.index >= pd.Timestamp(start)) & (ref.index <= pd.Timestamp(end))
    trading_days = ref[mask].index
    logger.info(f"[J2] 扫描区间: {trading_days[0].date()} ~ {trading_days[-1].date()} "
                f"({len(trading_days)} 交易日, {len(all_data)} 只股票)")

    records = []
    for sym_i, (symbol, bars_all) in enumerate(all_data.items()):
        sector = sector_map.get(symbol, "unknown")
        if sym_i % 30 == 0:
            logger.info(f"[J2] 进度 {sym_i}/{len(all_data)}: {symbol} (已采集 {len(records)} 条)")

        for today_ts in trading_days:
            bars = bars_all[bars_all.index <= today_ts]
            if len(bars) < 30:
                continue
            if not _detect_j2_crossover(bars):
                continue

            entry_raw = float(bars["close"].iloc[-1])
            atr_val = float(_atr(bars, 14).iloc[-1])
            if np.isnan(atr_val) or atr_val <= 0:
                continue
            sl = entry_raw - 2.0 * atr_val
            tp = entry_raw + 3.0 * atr_val

            # T+1 开盘入场
            bars_future = bars_all[bars_all.index > today_ts]
            if bars_future.empty:
                continue
            entry = float(bars_future["open"].iloc[0])
            if entry <= 0 or np.isnan(entry):
                continue

            adj = entry / entry_raw
            outcome = _simulate_outcome(bars_future, entry, sl * adj, tp * adj, max_hold)
            if outcome["outcome"] not in ("WIN", "LOSS"):
                continue

            records.append({
                "symbol":       symbol,
                "date":         today_ts.strftime("%Y-%m-%d"),
                "sector":       sector,
                "outcome":      outcome["outcome"],
                "r_multiple":   outcome["r_multiple"],
                "holding_days": outcome["holding_days"],
                "mfe_r":        outcome["mfe_r"],
                "mae_r":        outcome["mae_r"],
            })

    df = pd.DataFrame(records)
    logger.info(f"[J2] 扫描完成: 共 {len(df)} 条信号")
    return df


# ─── 入口 ────────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="J2 EMA8/21 信号级统计分析")
    parser.add_argument("--start", default="2021-04-06")
    parser.add_argument("--end",   default="2026-04-05")
    parser.add_argument("--max-hold-days", type=int, default=100)
    parser.add_argument("--skip-scan", action="store_true",
                        help="跳过扫描，复用已有 signals_j2.csv 做统计")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    signals_csv = OUTPUT_DIR / "signals_j2.csv"
    t0 = time.time()

    if args.skip_scan and signals_csv.exists():
        logger.info(f"[Main] 跳过扫描，读取 {signals_csv}")
        df = pd.read_csv(signals_csv)
    else:
        logger.info("[Main] === 加载数据 ===")
        from advisory.universe.core_pool import load_universe
        universe_path = Path(__file__).parent / "config" / "universe.yaml"
        universe = load_universe(str(universe_path))
        sector_map = universe.sector_map
        logger.info(f"[Main] 股票池: {len(universe.symbols)} 只")

        all_data = load_all_data(args.start, args.end, lookback_days=400)
        spy_bars = load_index("SPY", args.start, args.end)
        logger.info(f"[Main] 价格数据: {len(all_data)} 只, SPY={len(spy_bars) if spy_bars is not None else 0}")

        logger.info("[Main] === 扫描 J2 信号 ===")
        df = scan_j2_signals(
            args.start, args.end, all_data, sector_map, spy_bars,
            max_hold=args.max_hold_days,
        )
        df.to_csv(signals_csv, index=False, encoding="utf-8-sig")
        logger.info(f"[Main] signals_j2.csv 已保存: {len(df)} 条")

    df_done = df[df["outcome"].isin(["WIN", "LOSS"])].copy()
    logger.info(f"[Main] 可用样本: {len(df_done)}")
    if df_done.empty:
        logger.error("[Main] 无可用样本，终止")
        return

    logger.info("[Main] === 分层统计 ===")
    by_stock_df = by_stock(df_done, min_samples=3)
    by_stock_df.to_csv(OUTPUT_DIR / "by_stock_j2.csv", index=False, encoding="utf-8-sig")
    logger.info(f"[Main] by_stock_j2.csv: {len(by_stock_df)} 行")

    by_sector_df = by_sector(df_done)
    by_sector_df.to_csv(OUTPUT_DIR / "by_sector_j2.csv", index=False, encoding="utf-8-sig")
    logger.info(f"[Main] by_sector_j2.csv: {len(by_sector_df)} 行")

    # 打印摘要
    bl_wr = df_done["outcome"].eq("WIN").mean()
    bl_r  = df_done["r_multiple"].mean()
    logger.info(f"[Main] J2 整体: {len(df_done)} 信号, 胜率 {bl_wr:.1%}, 均R {bl_r:+.3f}")
    logger.info(f"[Main] 完成，耗时 {time.time()-t0:.1f} 秒")
    logger.info(f"[Main] 输出: {OUTPUT_DIR}")

    print("\n=== J2 板块统计 ===")
    print(by_sector_df[["sector","n","win_rate","avg_r","avg_hold_days"]].to_string(index=False))
    print(f"\n=== J2 TOP 15 股票（均R最高）===")
    print(by_stock_df.head(15)[["symbol","sector","n","win_rate","avg_r","label"]].to_string(index=False))


if __name__ == "__main__":
    main()
