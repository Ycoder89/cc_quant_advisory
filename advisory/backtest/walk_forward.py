"""
advisory/backtest/walk_forward.py — N2M3 Walk-Forward 滚动验证

目标：验证 N2M3 的 Sharpe 不是过拟合产物。
方法：将 5 年（2021-04-06 ~ 2026-04-05）拆分为 20 个季度窗口，
     对每个窗口独立运行 N2M3 回测，观察策略在不同市场环境下的稳定性。

评估标准（2026-04-11 确定）：
  ✓ 正收益季度 ≥ 70%（20季度中至少 14 季度为正）
  ✓ 无连续 2 季度亏损

用法：
    python -m advisory.backtest.walk_forward
    python -m advisory.backtest.walk_forward --strategy N2M3
    python -m advisory.backtest.walk_forward --strategy R12_v10  # 同时可验证 R12 变体
    python -m advisory.backtest.walk_forward --output ./output/walk_forward_n2m3.csv
"""
from __future__ import annotations

import argparse
import logging
import time
from pathlib import Path

import numpy as np
import pandas as pd

from advisory.backtest.strategy_comparison import load_all_data, load_spy, STRATEGY_REGISTRY

logger = logging.getLogger(__name__)

OUTPUT_DIR = Path("D:/Python_Projects/cc_quant_advisory/advisory/output/walk_forward")

FULL_START = "2021-04-06"
FULL_END   = "2026-04-05"
NUM_QUARTERS = 20


def build_quarter_windows(start: str, end: str, n: int) -> list[tuple[str, str]]:
    """
    将 [start, end] 均分为 n 个时间窗口。
    返回 [(window_start, window_end), ...] 列表，共 n 条。
    """
    s = pd.Timestamp(start)
    e = pd.Timestamp(end)
    total_days = (e - s).days
    step = total_days / n

    windows = []
    for i in range(n):
        ws = s + pd.Timedelta(days=round(i * step))
        we = s + pd.Timedelta(days=round((i + 1) * step) - 1)
        if i == n - 1:
            we = e  # 最后一个窗口精确到 end
        windows.append((ws.strftime("%Y-%m-%d"), we.strftime("%Y-%m-%d")))
    return windows


def run_walk_forward(
    strategy_id: str = "N2M3",
    start: str = FULL_START,
    end: str   = FULL_END,
    num_quarters: int = NUM_QUARTERS,
    equity: float = 1_000_000,
    verbose: bool = False,
) -> list[dict]:
    """
    执行 Walk-Forward 验证。

    Returns:
        list of dicts，每个 dict 包含该季度的回测结果，附加字段：
          "quarter"     季度标签（如 "Q01 2021-04-06~2021-07-04"）
          "q_return"    季度绝对收益率
          "q_sharpe"    季度 Sharpe
          "positive"    是否正收益
    """
    if strategy_id not in STRATEGY_REGISTRY:
        raise ValueError(f"未知策略: {strategy_id}，可用: {list(STRATEGY_REGISTRY)}")

    desc, runner = STRATEGY_REGISTRY[strategy_id]
    windows = build_quarter_windows(start, end, num_quarters)

    print(f"\n{'='*65}")
    print(f"  Walk-Forward 验证 — {strategy_id} ({desc})")
    print(f"  全区间: {start} ~ {end}  |  季度数: {num_quarters}")
    print(f"{'='*65}")

    # 一次性加载全量数据（含充足 lookback）
    t0 = time.time()
    print("加载价格数据...")
    all_data = load_all_data(start, end, lookback_days=400)
    spy_data = load_spy(start, end, lookback_days=400)
    if spy_data is not None and "SPY" not in all_data:
        all_data["SPY"] = spy_data
    print(f"  {len(all_data)} 只股票，SPY={'✓' if spy_data is not None else '✗'}，"
          f"数据加载 {time.time()-t0:.1f}s\n")

    results = []

    for i, (qs, qe) in enumerate(windows, 1):
        label = f"Q{i:02d} {qs}~{qe}"
        t1 = time.time()
        try:
            r = runner(qs, qe, equity, all_data, spy_data, market_filter=True)
        except Exception as exc:
            logger.warning(f"[WF] {label} 失败: {exc}")
            if verbose:
                import traceback; traceback.print_exc()
            r = {}

        if r:
            # 季度收益 = 总收益率（非年化，因为窗口只有 3 个月）
            q_ret   = r.get("total_return", 0.0)
            q_sharpe = r.get("sharpe_ratio", 0.0)
            positive = q_ret > 0
            elapsed = time.time() - t1

            row = {
                **r,
                "quarter": label,
                "q_return": q_ret,
                "q_sharpe": q_sharpe,
                "positive": positive,
            }
            results.append(row)
            mark = "✓" if positive else "✗"
            print(f"  {mark} {label}  收益={q_ret:+.2%}  Sharpe={q_sharpe:.2f}  "
                  f"交易={r.get('total_trades',0)}笔  ({elapsed:.0f}s)")
        else:
            results.append({
                "quarter": label, "q_return": 0.0, "q_sharpe": 0.0,
                "positive": False, "total_trades": 0,
            })
            print(f"  ? {label}  无结果")

    return results


def evaluate(results: list[dict]) -> dict:
    """评估 Walk-Forward 结果，返回汇总指标。"""
    n = len(results)
    if n == 0:
        return {}

    positive_count = sum(1 for r in results if r.get("positive"))
    positive_pct   = positive_count / n

    # 连续亏损
    max_consec_loss = 0
    cur_consec = 0
    for r in results:
        if not r.get("positive"):
            cur_consec += 1
            max_consec_loss = max(max_consec_loss, cur_consec)
        else:
            cur_consec = 0

    returns  = [r["q_return"]  for r in results]
    sharpes  = [r["q_sharpe"]  for r in results if r["q_sharpe"] != 0]
    trades   = [r.get("total_trades", 0) for r in results]

    return {
        "num_quarters":       n,
        "positive_quarters":  positive_count,
        "positive_pct":       positive_pct,
        "max_consec_loss":    max_consec_loss,
        "avg_q_return":       np.mean(returns),
        "median_q_return":    float(np.median(returns)),
        "min_q_return":       min(returns),
        "max_q_return":       max(returns),
        "avg_sharpe":         np.mean(sharpes) if sharpes else 0.0,
        "total_trades":       sum(trades),
        "avg_trades_per_q":   np.mean(trades),
        # 评估标准
        "pass_positive_pct":  positive_pct >= 0.70,
        "pass_no_consec_loss": max_consec_loss < 2,
        "pass_all":            positive_pct >= 0.70 and max_consec_loss < 2,
    }


def format_report(results: list[dict], eval_stats: dict, strategy_id: str) -> str:
    lines = []
    lines.append("")
    lines.append("=" * 65)
    lines.append(f"  Walk-Forward 验证报告 — {strategy_id}")
    lines.append(f"  {FULL_START} ~ {FULL_END}  |  共 {eval_stats['num_quarters']} 季度")
    lines.append("=" * 65)
    lines.append("")
    lines.append(f"  {'季度':<35s}  {'收益':>7s}  {'Sharpe':>7s}  {'交易数':>6s}")
    lines.append("  " + "-" * 59)
    for r in results:
        mark = "✓" if r.get("positive") else "✗"
        lines.append(f"  {mark} {r['quarter']:<33s}  {r['q_return']:>+7.2%}  "
                     f"{r.get('q_sharpe', 0):>7.2f}  {r.get('total_trades', 0):>6d}")
    lines.append("")
    lines.append("  【汇总统计】")
    lines.append(f"    正收益季度: {eval_stats['positive_quarters']}/{eval_stats['num_quarters']} "
                 f"({eval_stats['positive_pct']:.1%})")
    lines.append(f"    最大连续亏损: {eval_stats['max_consec_loss']} 季度")
    lines.append(f"    平均季度收益: {eval_stats['avg_q_return']:+.2%}")
    lines.append(f"    中位季度收益: {eval_stats['median_q_return']:+.2%}")
    lines.append(f"    最差季度:     {eval_stats['min_q_return']:+.2%}")
    lines.append(f"    最佳季度:     {eval_stats['max_q_return']:+.2%}")
    lines.append(f"    平均 Sharpe:  {eval_stats['avg_sharpe']:.3f}")
    lines.append(f"    总交易次数:   {eval_stats['total_trades']} 笔")
    lines.append(f"    季均交易次数: {eval_stats['avg_trades_per_q']:.1f} 笔")
    lines.append("")
    lines.append("  【评估标准】")
    ok = "✓ 通过" if eval_stats["pass_positive_pct"] else "✗ 未通过"
    lines.append(f"    正收益季度 ≥ 70%:      {ok}  "
                 f"({eval_stats['positive_pct']:.1%} >= 70%)")
    ok2 = "✓ 通过" if eval_stats["pass_no_consec_loss"] else "✗ 未通过"
    lines.append(f"    无连续 2 季度亏损:     {ok2}  "
                 f"(最大连续亏损 = {eval_stats['max_consec_loss']})")
    verdict = "✓ 全部通过 — N2M3 稳健性确认，Sharpe 非过拟合" \
              if eval_stats["pass_all"] else "✗ 未通过 — 需进一步分析"
    lines.append(f"\n    综合评定: {verdict}")
    lines.append("=" * 65)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(
        description="N2M3 Walk-Forward 5年20季度滚动验证",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--strategy", type=str, default="N2M3",
                        help="要验证的策略 ID（默认 N2M3，也可用 R12_v10 等变体）")
    parser.add_argument("--start",    type=str, default=FULL_START)
    parser.add_argument("--end",      type=str, default=FULL_END)
    parser.add_argument("--quarters", type=int, default=NUM_QUARTERS,
                        help="季度数量（默认 20）")
    parser.add_argument("--equity",   type=float, default=1_000_000)
    parser.add_argument("--output",   type=str, default="",
                        help="CSV 输出路径（不填则仅控制台输出）")
    parser.add_argument("--verbose",  action="store_true")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.WARNING,
        format="%(asctime)s [%(levelname)s] %(message)s",
    )

    t0 = time.time()
    results = run_walk_forward(
        strategy_id=args.strategy,
        start=args.start,
        end=args.end,
        num_quarters=args.quarters,
        equity=args.equity,
        verbose=args.verbose,
    )
    eval_stats = evaluate(results)
    report = format_report(results, eval_stats, args.strategy)
    print(report)

    # CSV 导出
    out_path = args.output or str(
        OUTPUT_DIR / f"walk_forward_{args.strategy}_{args.start[:4]}_{args.end[:4]}.csv"
    )
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame(results)[["quarter", "q_return", "q_sharpe",
                                 "positive", "total_trades",
                                 "max_drawdown", "win_rate"]
                                 if "win_rate" in results[0] else
                                ["quarter", "q_return", "q_sharpe",
                                 "positive", "total_trades"]]
    df.to_csv(out_path, index=False, encoding="utf-8-sig")
    print(f"\n  CSV 已保存: {out_path}")
    print(f"  总耗时: {time.time()-t0:.0f}s\n")


if __name__ == "__main__":
    main()
