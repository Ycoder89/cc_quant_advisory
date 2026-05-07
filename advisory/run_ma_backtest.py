"""
advisory/run_ma_backtest.py — J1/J2 均线系统 vs 综合评分系统 对比回测

用法:
    cd D:/Python_Projects/cc_quant_advisory
    python -m advisory.run_ma_backtest                        # 默认 5 年
    python -m advisory.run_ma_backtest --start 2021-04-01 --end 2026-04-05
    python -m advisory.run_ma_backtest --strategy J1          # 只跑 J1
    python -m advisory.run_ma_backtest --no-composite         # 跳过综合系统（较慢）
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import time
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

logger = logging.getLogger(__name__)

ADVISORY_DB = Path("D:/Python_Projects/cc_quant_advisory/data/db/advisory.db")
HORSE_DB    = Path("D:/Python_Projects/cc_quant_horse/data/db/stocks_data.db")
OUTPUT_DIR  = Path("D:/Python_Projects/cc_quant_advisory/advisory/output/ma_backtest")


# ─── 数据加载 ────────────────────────────────────────────────────────────────

def load_advisory_prices(start_date: str, end_date: str, lookback_days: int = 400) -> dict[str, pd.DataFrame]:
    """从 advisory.db 加载 daily_prices，含 lookback 期"""
    import datetime
    lookback_start = (pd.Timestamp(start_date) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")

    conn = sqlite3.connect(str(ADVISORY_DB))
    df = pd.read_sql_query(
        f"SELECT symbol, date, open, high, low, close, volume FROM daily_prices "
        f"WHERE date >= '{lookback_start}' AND date <= '{end_date}' ORDER BY symbol, date",
        conn,
    )
    conn.close()

    result = {}
    for sym, grp in df.groupby("symbol"):
        grp = grp.set_index(pd.to_datetime(grp["date"]))
        grp = grp.drop(columns=["symbol", "date"]).sort_index()
        if len(grp) > 50:
            result[sym] = grp
    return result


def load_spy(start_date: str, end_date: str, lookback_days: int = 400) -> pd.DataFrame | None:
    """从 cc_quant_horse 加载 SPY 日线（含 lookback）"""
    lookback_start = (pd.Timestamp(start_date) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    conn = sqlite3.connect(str(HORSE_DB))
    try:
        df = pd.read_sql_query(
            f'SELECT date, open, high, low, close, volume FROM "SPY_1_day" '
            f'WHERE date >= "{lookback_start}" AND date <= "{end_date}" ORDER BY date',
            conn,
        )
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        return df
    except Exception as e:
        logger.warning(f"SPY 加载失败: {e}")
        return None
    finally:
        conn.close()


# ─── 格式化报告 ──────────────────────────────────────────────────────────────

def format_report(results: dict[str, dict], start_date: str, end_date: str) -> str:
    """输出对比报告"""
    lines = []
    lines.append("")
    lines.append("=" * 75)
    lines.append("  均线系统 vs 综合评分系统  对比回测报告")
    lines.append(f"  回测区间: {start_date} ~ {end_date}")
    lines.append("=" * 75)

    # 概览表头
    lines.append("")
    header = f"  {'指标':<20s}"
    for name in results:
        header += f"  {name:>12s}"
    lines.append(header)
    lines.append("  " + "-" * (20 + 14 * len(results)))

    metrics = [
        ("年化收益率", "annualized_return", "{:>+11.2%}"),
        ("总收益率",   "total_return",       "{:>+11.2%}"),
        ("最大回撤",   "max_drawdown",        "{:>11.2%}"),
        ("夏普比率",   "sharpe_ratio",        "{:>11.2f}"),
        ("胜率",       "win_rate",            "{:>11.1%}"),
        ("盈亏比",     "profit_factor",       "{:>11.2f}"),
        ("总交易次数", "total_trades",        "{:>11d}"),
        ("平均盈利$",  "avg_win",             "{:>11,.0f}"),
        ("平均亏损$",  "avg_loss",            "{:>11,.0f}"),
        ("总盈亏$",    "total_pnl",           "{:>11,.0f}"),
    ]

    for label, key, fmt in metrics:
        row = f"  {label:<20s}"
        for name, stats in results.items():
            val = stats.get(key, 0)
            if key == "profit_factor" and val == float("inf"):
                row += f"  {'∞':>12s}"
            else:
                row += f"  {fmt.format(val):>12s}"
        lines.append(row)

    lines.append("")

    # 最大回撤区间
    lines.append("  【最大回撤区间】")
    for name, stats in results.items():
        lines.append(f"    {name}: {stats.get('max_dd_period', 'N/A')}")

    # 月度收益对比
    lines.append("")
    lines.append("  【月度收益】")
    all_months = sorted(set(
        m for stats in results.values() for m in stats.get("monthly_returns", {})
    ))
    col_w = 10
    month_header = f"  {'月份':<9s}"
    for name in results:
        month_header += f"  {name:>{col_w}s}"
    lines.append(month_header)
    lines.append("  " + "-" * (9 + (col_w + 2) * len(results)))

    for m in all_months:
        row = f"  {m:<9s}"
        for name, stats in results.items():
            ret = stats.get("monthly_returns", {}).get(m)
            if ret is None:
                row += f"  {'N/A':>{col_w}s}"
            else:
                mark = "▲" if ret >= 0 else "▼"
                row += f"  {ret:>+7.2%} {mark} "
        lines.append(row)

    lines.append("")
    lines.append("=" * 75)
    return "\n".join(lines)


def export_results(results: dict[str, dict], output_dir: Path):
    """导出 CSV"""
    output_dir.mkdir(parents=True, exist_ok=True)

    # 汇总
    summary_rows = []
    for name, stats in results.items():
        row = {k: v for k, v in stats.items()
               if k not in ("equity_curve", "trades", "monthly_returns")}
        row["system"] = name
        summary_rows.append(row)
    pd.DataFrame(summary_rows).to_csv(output_dir / "comparison_summary.csv", index=False, encoding="utf-8-sig")

    # 净值曲线对比
    for name, stats in results.items():
        eq_df = pd.DataFrame([{
            "date": e.date, "equity": e.total_equity,
            "daily_return": e.daily_return, "num_positions": e.num_positions,
        } for e in stats.get("equity_curve", [])])
        if not eq_df.empty:
            eq_df.to_csv(output_dir / f"equity_{name}.csv", index=False, encoding="utf-8-sig")

    # 交易明细
    for name, stats in results.items():
        trades_df = pd.DataFrame([{
            "date": t.date, "symbol": t.symbol, "action": t.action,
            "price": t.price, "shares": t.shares, "reason": t.reason,
            "pnl": getattr(t, "pnl", 0),
        } for t in stats.get("trades", [])])
        if not trades_df.empty:
            trades_df.to_csv(output_dir / f"trades_{name}.csv", index=False, encoding="utf-8-sig")

    logger.info(f"结果已导出到 {output_dir}/")


# ─── 主函数 ──────────────────────────────────────────────────────────────────

def main():
    parser = argparse.ArgumentParser(description="均线系统 vs 综合评分系统 对比回测")
    parser.add_argument("--start",    type=str, default="2021-04-06", help="回测开始日期")
    parser.add_argument("--end",      type=str, default="2026-04-05", help="回测结束日期")
    parser.add_argument("--equity",   type=float, default=1_000_000,  help="初始资金")
    parser.add_argument("--strategy", type=str, choices=["J1", "J2", "both"], default="both",
                        help="均线策略: J1 / J2 / both（默认）")
    parser.add_argument("--no-composite", action="store_true", help="跳过综合评分系统回测")
    parser.add_argument("--no-market-filter", action="store_true", help="关闭大盘过滤")
    parser.add_argument("--verbose",  action="store_true", help="详细日志")
    parser.add_argument("--output",   type=str, default=str(OUTPUT_DIR), help="输出目录")
    args = parser.parse_args()

    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(levelname)s] %(message)s",
        handlers=[logging.StreamHandler()],
    )

    print(f"\n{'='*60}")
    print(f"  均线系统 vs 综合评分系统  对比回测")
    print(f"  区间: {args.start} ~ {args.end}")
    print(f"  初始资金: ${args.equity:,.0f}")
    print(f"{'='*60}\n")

    # 加载数据
    print("正在加载历史价格数据...")
    t0 = time.time()
    all_data = load_advisory_prices(args.start, args.end)
    spy_data = load_spy(args.start, args.end)
    print(f"  已加载 {len(all_data)} 只股票, SPY={'✓' if spy_data is not None else '✗'}, "
          f"耗时 {time.time()-t0:.1f}s")

    # 添加 SPY 到 all_data（某些函数需要）
    if spy_data is not None and "SPY" not in all_data:
        all_data["SPY"] = spy_data

    results: dict[str, dict] = {}

    # ── J1 回测 ─────────────────────────────────────────────────────────────
    if args.strategy in ("J1", "both"):
        print(f"\n[J1] MA Envelope (SMA20 ± 3.5%) 回测中...")
        from advisory.backtest.ma_backtester import MABacktester
        bt_j1 = MABacktester(
            strategy="J1",
            start_date=args.start,
            end_date=args.end,
            initial_equity=args.equity,
            market_filter=not args.no_market_filter,
        )
        t1 = time.time()
        r_j1 = bt_j1.run(all_data, spy_data=spy_data)
        print(f"  完成 (耗时 {time.time()-t1:.1f}s): 年化={r_j1['annualized_return']:+.2%}, "
              f"Sharpe={r_j1['sharpe_ratio']:.2f}, MDD={r_j1['max_drawdown']:.2%}, "
              f"交易={r_j1['total_trades']}笔")
        results["J1_MA_Envelope"] = r_j1

    # ── J2 回测 ─────────────────────────────────────────────────────────────
    if args.strategy in ("J2", "both"):
        print(f"\n[J2] EMA8/21 交叉系统 回测中...")
        from advisory.backtest.ma_backtester import MABacktester
        bt_j2 = MABacktester(
            strategy="J2",
            start_date=args.start,
            end_date=args.end,
            initial_equity=args.equity,
            market_filter=not args.no_market_filter,
        )
        t2 = time.time()
        r_j2 = bt_j2.run(all_data, spy_data=spy_data)
        print(f"  完成 (耗时 {time.time()-t2:.1f}s): 年化={r_j2['annualized_return']:+.2%}, "
              f"Sharpe={r_j2['sharpe_ratio']:.2f}, MDD={r_j2['max_drawdown']:.2%}, "
              f"交易={r_j2['total_trades']}笔")
        results["J2_EMA8_21"] = r_j2

    # ── 综合评分系统 ─────────────────────────────────────────────────────────
    if not args.no_composite:
        print(f"\n[综合] 四策略综合评分系统 回测中（较慢，可加 --no-composite 跳过）...")

        base = Path(__file__).parent / "config"
        settings = yaml.safe_load((base / "advisory_settings.yaml").read_text(encoding="utf-8"))
        strategies = yaml.safe_load((base / "strategies.yaml").read_text(encoding="utf-8"))
        config = {"settings": settings, "strategies": strategies}

        from advisory.universe.core_pool import load_universe
        universe_path = str(base / "universe.yaml")
        universe = load_universe(universe_path)
        sector_map = universe.sector_map

        from advisory.backtest.backtester import AdvisoryBacktester
        bt_comp = AdvisoryBacktester(
            start_date=args.start,
            end_date=args.end,
            initial_equity=args.equity,
            config=config,
        )
        t3 = time.time()
        r_comp = bt_comp.run(
            all_data, sector_map,
            fundamentals=None,
            fundamentals_history=None,
            regime_map=None,
        )
        if r_comp:
            r_comp["strategy"] = "Composite"
            print(f"  完成 (耗时 {time.time()-t3:.1f}s): 年化={r_comp['annualized_return']:+.2%}, "
                  f"Sharpe={r_comp['sharpe_ratio']:.2f}, MDD={r_comp['max_drawdown']:.2%}, "
                  f"交易={r_comp['total_trades']}笔")
            results["综合评分"] = r_comp
        else:
            print("  综合系统回测失败（数据不足）")

    # ── 输出对比报告 ─────────────────────────────────────────────────────────
    if not results:
        print("无结果，退出")
        return

    report = format_report(results, args.start, args.end)
    print(report)

    out_dir = Path(args.output)
    export_results(results, out_dir)
    print(f"\n详细结果已导出到: {out_dir}/")
    print(f"总耗时: {time.time()-t0:.1f}s")


if __name__ == "__main__":
    main()
