"""
advisory/run_fundamentals_validation.py — 阶段0：历史季度基本面数据覆盖率验证

目的：验证 FundamentalsHistoryProvider 是否能为回测区间（2021-04-01 起）
      提供足够覆盖率的历史 ROE / profit_margin 数据，以消除前视偏差。

判断标准：
  - ≥80% 的股票在 2021-04-01 前有至少1条 available_date 记录 → 可采用
  - <80% → 放弃历史ROE，仅保留为实盘参考，回测中不使用

用法：
  python -m advisory.run_fundamentals_validation
  python -m advisory.run_fundamentals_validation --sample 30   # 快速测试
  python -m advisory.run_fundamentals_validation --save         # 保存结果到 CSV
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

import pandas as pd

# 项目根目录
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from advisory.universe.fundamentals import FundamentalsHistoryProvider

logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(message)s")
logger = logging.getLogger(__name__)

ADVISORY_DB = ROOT / "data" / "db" / "advisory.db"
OUTPUT_DIR = ROOT / "advisory" / "output" / "fundamentals_validation"
BACKTEST_START = "2021-04-01"  # R5 回测起点


def _load_symbols() -> list[str]:
    conn = sqlite3.connect(str(ADVISORY_DB))
    try:
        cur = conn.execute(
            "SELECT DISTINCT symbol FROM daily_prices WHERE symbol != 'SPY' ORDER BY symbol"
        )
        return [r[0] for r in cur.fetchall()]
    finally:
        conn.close()


def _analyze_coverage(symbol: str, history: list[dict]) -> dict:
    """分析单只股票的历史数据覆盖情况"""
    if not history:
        return {
            "symbol": symbol,
            "total_quarters": 0,
            "has_data_before_backtest_start": False,
            "earliest_available": None,
            "latest_available": None,
            "roe_at_backtest_start": None,
            "pm_at_backtest_start": None,
            "roe_values": 0,
            "pm_values": 0,
        }

    provider = FundamentalsHistoryProvider()
    snapshot_at_start = provider.get_as_of(symbol, BACKTEST_START, history)

    available_dates = sorted([h["available_date"] for h in history])
    roe_vals = [h["roe"] for h in history if h.get("roe") is not None]
    pm_vals = [h["profit_margin"] for h in history if h.get("profit_margin") is not None]

    return {
        "symbol": symbol,
        "total_quarters": len(history),
        "has_data_before_backtest_start": snapshot_at_start is not None,
        "earliest_available": available_dates[0] if available_dates else None,
        "latest_available": available_dates[-1] if available_dates else None,
        "roe_at_backtest_start": snapshot_at_start.get("roe") if snapshot_at_start else None,
        "pm_at_backtest_start": snapshot_at_start.get("profit_margin") if snapshot_at_start else None,
        "roe_values": len(roe_vals),
        "pm_values": len(pm_vals),
    }


def run_validation(symbols: list[str]) -> pd.DataFrame:
    provider = FundamentalsHistoryProvider()
    results = []
    total = len(symbols)

    print(f"\n检查 {total} 只股票的历史季度数据（SEC延迟 +45天）...")
    print(f"回测起点：{BACKTEST_START}\n")

    for i, sym in enumerate(symbols, 1):
        if i % 10 == 0 or i == total:
            print(f"  进度: {i}/{total} ({100*i//total}%)", end="\r")
        history = provider.fetch_history(sym)
        results.append(_analyze_coverage(sym, history))

    print()
    return pd.DataFrame(results)


def print_report(df: pd.DataFrame):
    total = len(df)
    no_data = (df["total_quarters"] == 0).sum()
    has_start = df["has_data_before_backtest_start"].sum()
    coverage_pct = 100 * has_start / total

    roe_available = df["roe_at_backtest_start"].notna().sum()
    pm_available = df["pm_at_backtest_start"].notna().sum()
    roe_pct = 100 * roe_available / total
    pm_pct = 100 * pm_available / total

    print("=" * 60)
    print("历史基本面数据覆盖率报告")
    print("=" * 60)
    print(f"总股票数             : {total}")
    print(f"完全无历史数据        : {no_data} ({100*no_data//total}%)")
    print(f"在回测起点前有数据    : {has_start} ({coverage_pct:.1f}%)")
    print(f"  - 其中有历史ROE    : {roe_available} ({roe_pct:.1f}%)")
    print(f"  - 其中有历史PM     : {pm_available} ({pm_pct:.1f}%)")

    # 中位季度数
    has_data = df[df["total_quarters"] > 0]
    if not has_data.empty:
        print(f"\n有历史数据的股票（{len(has_data)} 只）:")
        print(f"  中位季度数        : {has_data['total_quarters'].median():.0f}")
        print(f"  最早 available_date: {has_data['earliest_available'].min()}")
        print(f"  最晚 available_date: {has_data['latest_available'].max()}")

    # 覆盖率判断
    print("\n" + "=" * 60)
    if roe_pct >= 80:
        print(f"✅ ROE 覆盖率 {roe_pct:.1f}% ≥ 80%  → 可采用历史ROE消除前视偏差")
    elif roe_pct >= 60:
        print(f"⚠️  ROE 覆盖率 {roe_pct:.1f}% (60%~80%)  → 需补充数据或降低依赖")
    else:
        print(f"❌ ROE 覆盖率 {roe_pct:.1f}% < 60%  → 建议放弃历史ROE用于回测")

    if pm_pct >= 80:
        print(f"✅ PM  覆盖率 {pm_pct:.1f}% ≥ 80%  → 可采用历史PM消除前视偏差")
    else:
        print(f"❌ PM  覆盖率 {pm_pct:.1f}% < 80%  → PM数据不足")
    print("=" * 60)

    # 无数据的股票列表
    no_hist = df[df["total_quarters"] == 0]["symbol"].tolist()
    if no_hist:
        print(f"\n无历史数据({len(no_hist)}只): {', '.join(no_hist[:20])}"
              + ("..." if len(no_hist) > 20 else ""))

    # ROE 分布（有数据的）
    roe_data = df["roe_at_backtest_start"].dropna()
    if not roe_data.empty:
        print(f"\n回测起点时的历史ROE分布（n={len(roe_data)}）:")
        print(f"  >15% 满足R5条件  : {(roe_data > 0.15).sum()} ({100*(roe_data>0.15).mean():.1f}%)")
        print(f"  中位数            : {roe_data.median():.3f}")
        print(f"  均值              : {roe_data.mean():.3f}")


def main():
    parser = argparse.ArgumentParser(description="历史基本面数据覆盖率验证")
    parser.add_argument("--sample", type=int, default=0, help="仅测试前N只股票（0=全部）")
    parser.add_argument("--save", action="store_true", help="保存结果到 CSV")
    args = parser.parse_args()

    symbols = _load_symbols()
    if args.sample > 0:
        symbols = symbols[: args.sample]
        print(f"[测试模式] 仅处理前 {args.sample} 只股票")

    df = run_validation(symbols)
    print_report(df)

    if args.save:
        OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M")
        out = OUTPUT_DIR / f"coverage_{ts}.csv"
        df.to_csv(out, index=False)
        print(f"\n结果已保存: {out}")


if __name__ == "__main__":
    main()
