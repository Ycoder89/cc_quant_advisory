"""
advisory/run_signal_analysis.py — N2M3+ROE15 信号级诊断分析 CLI 入口

用法:
    python -m advisory.run_signal_analysis
    python -m advisory.run_signal_analysis --start 2021-04-06 --end 2026-04-05
    python -m advisory.run_signal_analysis --min-roe 0.15
    python -m advisory.run_signal_analysis --skip-scan   # 只重算统计，复用 signals.csv

输出目录: advisory/output/signal_analysis/
    signals.csv                  — 原始信号明细
    by_stock.csv                 — 按股票
    by_sector.csv                — 按板块
    by_feature_quintile.csv      — 单维分位
    feature_cross_*.csv          — 双维交叉（重点特征）
    combo_candidates.csv         — 候选组合
    decision_tree_rules.txt      — 决策树规则
    report.md                    — 最终报告
"""
from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import pandas as pd

from advisory.backtest import signal_analysis as sa
from advisory.backtest import signal_stats as ss


OUTPUT_DIR = Path("D:/Python_Projects/cc_quant_advisory/advisory/output/signal_analysis")


def main():
    parser = argparse.ArgumentParser(description="N2M3+ROE15 信号级诊断")
    parser.add_argument("--start", default="2021-04-06")
    parser.add_argument("--end", default="2026-04-05")
    parser.add_argument("--min-roe", type=float, default=0.15)
    parser.add_argument("--no-roe-filter", action="store_true",
                        help="禁用ROE过滤，扫描所有DB中的股票（扩展池分析模式）")
    parser.add_argument("--max-hold-days", type=int, default=100)
    parser.add_argument("--skip-scan", action="store_true",
                        help="跳过扫描，复用已有 signals.csv 做统计分析")
    parser.add_argument("--verbose", action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )
    logger = logging.getLogger(__name__)

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    signals_csv = OUTPUT_DIR / "signals.csv"

    t0 = time.time()

    # ── Stage 1+2: 信号扫描 + 结果模拟 ──
    if args.skip_scan and signals_csv.exists():
        logger.info(f"[Main] 跳过扫描，读取 {signals_csv}")
        df = pd.read_csv(signals_csv)
    else:
        logger.info("[Main] === Stage 1+2: 信号扫描 + 结果模拟 ===")

        # 加载股票池（用于 sector_map）
        from advisory.universe.core_pool import load_universe
        universe_path = Path(__file__).parent / "config" / "universe.yaml"
        universe = load_universe(str(universe_path))
        sector_map = universe.sector_map
        logger.info(f"[Main] 股票池(sector_map): {len(universe.symbols)} 只")

        # ROE 过滤（可选关闭以支持扩展池分析）
        _, fund_map = sa.load_roe_filter(min_roe=0.0)  # 始终获取完整基本面字典
        if args.no_roe_filter:
            # 不过滤：所有 DB 中有价格数据的股票都参与
            all_data_tmp = sa.load_all_data(args.start, args.end, lookback_days=400)
            qualified = set(all_data_tmp.keys())
            logger.info(f"[Main] 扩展池模式：所有 {len(qualified)} 只股票（无ROE过滤）")
        else:
            qualified, _ = sa.load_roe_filter(min_roe=args.min_roe)
            logger.info(f"[Main] ROE>{args.min_roe} 合格: {len(qualified)} 只")

        # 价格数据
        all_data = sa.load_all_data(args.start, args.end, lookback_days=400)
        logger.info(f"[Main] 价格数据: {len(all_data)} 只")

        # SPY / VIX
        spy_bars = sa.load_index("SPY", args.start, args.end)
        vix_bars = sa.load_index("VIX", args.start, args.end)
        logger.info(f"[Main] SPY={len(spy_bars) if spy_bars is not None else 0} "
                    f"VIX={len(vix_bars) if vix_bars is not None else 0}")

        df = sa.scan_all_signals(
            args.start, args.end, all_data, qualified,
            fund_map, sector_map, spy_bars, vix_bars,
            max_hold_days=args.max_hold_days,
        )
        df.to_csv(signals_csv, index=False, encoding="utf-8-sig")
        logger.info(f"[Main] 信号 CSV 已保存: {signals_csv} ({len(df)} 条)")

    if df.empty:
        logger.error("[Main] 无信号数据，终止")
        return

    # 剔除 OPEN/INVALID（未完成模拟的）
    df_done = df[df["outcome"].isin(["WIN", "LOSS"])].copy()
    logger.info(f"[Main] 可用样本: {len(df_done)} / {len(df)}")

    # ── Stage 3: 分层统计 ──
    logger.info("[Main] === Stage 3: 分层统计 ===")

    by_stock_df = ss.by_stock(df_done, min_samples=3)
    by_stock_df.to_csv(OUTPUT_DIR / "by_stock.csv", index=False, encoding="utf-8-sig")
    logger.info(f"[Main] by_stock.csv: {len(by_stock_df)} 行")

    by_sector_df = ss.by_sector(df_done)
    by_sector_df.to_csv(OUTPUT_DIR / "by_sector.csv", index=False, encoding="utf-8-sig")
    logger.info(f"[Main] by_sector.csv: {len(by_sector_df)} 行")

    fq_df = ss.all_feature_quintiles(df_done, n_bins=5)
    fq_df.to_csv(OUTPUT_DIR / "by_feature_quintile.csv", index=False, encoding="utf-8-sig")
    logger.info(f"[Main] by_feature_quintile.csv: {len(fq_df)} 行")

    # 双维交叉表（重点特征，含新增ADV和ROE连续变量）
    crosses = [
        ("rsi14", "vol_ratio"),
        ("atr14_pct", "pct_from_52w_high"),
        ("ma20_slope_20d", "vol_ratio"),
        ("trend_age_days", "pullback_depth_pct"),
        ("spy_vs_sma50_pct", "vix_level"),
        ("rsi14", "pct_from_52w_high"),
        ("adv_20d", "pct_from_52w_high"),   # 体量×位置
        ("roe", "profit_margin"),            # ROE连续×利润率
    ]
    for f1, f2 in crosses:
        ct = ss.cross_tab(df_done, f1, f2, n_bins=4)
        if not ct.empty:
            fn = f"feature_cross_{f1}__{f2}.csv"
            ct.to_csv(OUTPUT_DIR / fn, index=False, encoding="utf-8-sig")
            logger.info(f"[Main] {fn}: {len(ct)} 行")

    # ── Stage 4: 组合挖掘 + 决策树 ──
    logger.info("[Main] === Stage 4: 组合挖掘 ===")

    combo_df = ss.generate_combo_candidates(df_done)
    combo_df.to_csv(OUTPUT_DIR / "combo_candidates.csv", index=False, encoding="utf-8-sig")
    logger.info(f"[Main] combo_candidates.csv: {len(combo_df)} 行")

    tree_text = ss.mine_decision_tree(df_done, max_depth=3, min_samples_leaf=30)
    (OUTPUT_DIR / "decision_tree_rules.txt").write_text(tree_text, encoding="utf-8")
    logger.info("[Main] decision_tree_rules.txt 已保存")

    # ── 最终报告 ──
    logger.info("[Main] === 生成报告 ===")
    ss.build_markdown_report(
        df_done, by_stock_df, by_sector_df, combo_df, tree_text,
        OUTPUT_DIR / "report.md",
    )

    elapsed = time.time() - t0
    logger.info(f"[Main] 完成，耗时 {elapsed:.1f} 秒")
    logger.info(f"[Main] 输出目录: {OUTPUT_DIR}")


if __name__ == "__main__":
    main()
