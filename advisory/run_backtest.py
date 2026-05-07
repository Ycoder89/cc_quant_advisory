"""
Advisory 系统历史回测

用法：
    python -m advisory.run_backtest                                          # 默认: 2025-07-01 ~ 2025-12-31
    python -m advisory.run_backtest --start 2025-01-01 --end 2025-06-30      # 自定义区间
    python -m advisory.run_backtest --equity 500000                          # 自定义初始资金
    python -m advisory.run_backtest --no-fundamentals                        # 跳过基本面数据（更快）

回测逻辑:
    - 无前视偏差：每日仅使用截至当日的数据评分
    - T 日评分 → T+1 日开盘价入场
    - 盘中止损/止盈以当日 High/Low 判断
    - 策略发出 SELL → 下一日开盘价平仓
"""
from __future__ import annotations

import argparse
import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

logger = logging.getLogger(__name__)


def download_backtest_data(
    symbols: list[str],
    start_date: str,
    end_date: str,
    lookback_days: int = 400,
) -> dict[str, pd.DataFrame]:
    """下载回测所需的完整历史数据"""
    import yfinance as yf

    # 需要额外回溯 lookback_days（SMA200 等指标需要）
    data_start = (datetime.strptime(start_date, "%Y-%m-%d") - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    # 结束日期多加几天确保覆盖
    data_end = (datetime.strptime(end_date, "%Y-%m-%d") + timedelta(days=5)).strftime("%Y-%m-%d")

    logger.info(f"[Backtest] 下载数据: {len(symbols)} 只股票, {data_start} ~ {data_end}")

    # 分批下载避免 yfinance 限流
    batch_size = 50
    all_data = {}

    for i in range(0, len(symbols), batch_size):
        batch = symbols[i:i + batch_size]
        logger.info(f"[Backtest] 下载批次 {i // batch_size + 1}: {len(batch)} 只")
        try:
            if len(batch) == 1:
                df = yf.download(batch[0], start=data_start, end=data_end, progress=False)
                if not df.empty:
                    df.columns = [c.lower() if isinstance(c, str) else c for c in df.columns]
                    # yfinance 2.x 可能返回多级列
                    if isinstance(df.columns, pd.MultiIndex):
                        df.columns = df.columns.get_level_values(0)
                    df.columns = [c.lower() for c in df.columns]
                    all_data[batch[0]] = df
            else:
                raw = yf.download(batch, start=data_start, end=data_end,
                                  group_by="ticker", progress=False, threads=True)
                for sym in batch:
                    try:
                        if sym in raw.columns.get_level_values(0):
                            df = raw[sym].dropna(how="all").copy()
                            df.columns = [c.lower() for c in df.columns]
                            if not df.empty and len(df) > 50:
                                all_data[sym] = df
                    except Exception:
                        pass
        except Exception as e:
            logger.warning(f"[Backtest] 批次下载失败: {e}")
            # fallback: 逐只下载
            for sym in batch:
                try:
                    df = yf.download(sym, start=data_start, end=data_end, progress=False)
                    if not df.empty:
                        if isinstance(df.columns, pd.MultiIndex):
                            df.columns = df.columns.get_level_values(0)
                        df.columns = [c.lower() for c in df.columns]
                        if len(df) > 50:
                            all_data[sym] = df
                except Exception:
                    pass

        if i + batch_size < len(symbols):
            time.sleep(1)

    logger.info(f"[Backtest] 数据下载完成: {len(all_data)}/{len(symbols)} 只")
    return all_data


def fetch_fundamentals(symbols: list[str]) -> dict[str, dict]:
    """获取基本面数据"""
    import yfinance as yf
    result = {}
    for sym in symbols:
        try:
            info = yf.Ticker(sym).info
            if info and info.get("symbol"):
                result[sym] = {
                    "market_cap": info.get("marketCap"),
                    "pe_ratio": info.get("trailingPE"),
                    "ps_ratio": info.get("priceToSalesTrailing12Months"),
                    "roe": info.get("returnOnEquity"),
                    "revenue_growth": info.get("revenueGrowth"),
                    "profit_margin": info.get("profitMargins"),
                    "sector": info.get("sector"),
                    "industry": info.get("industry"),
                }
        except Exception:
            pass
    logger.info(f"[Backtest] 基本面获取: {len(result)}/{len(symbols)}")
    return result


def format_report(stats: dict) -> str:
    """格式化终端报告"""
    lines = []
    lines.append("")
    lines.append("=" * 70)
    lines.append("  ADVISORY BACKTEST REPORT")
    lines.append("=" * 70)

    # 概览
    lines.append("")
    lines.append("【回测概览】")
    lines.append(f"  初始资金:      ${stats['initial_equity']:>12,.0f}")
    lines.append(f"  最终净值:      ${stats['final_equity']:>12,.0f}")
    total_ret = stats['total_return']
    lines.append(f"  总收益率:        {total_ret:>+10.2%}")
    lines.append(f"  年化收益率:      {stats['annualized_return']:>+10.2%}")
    lines.append(f"  最大回撤:        {stats['max_drawdown']:>10.2%}")
    lines.append(f"  回撤区间:      {stats['max_dd_period']}")
    lines.append(f"  夏普比率:        {stats['sharpe_ratio']:>10.2f}")
    lines.append(f"  交易日数:        {stats['trading_days']:>10d}")

    # 交易统计
    lines.append("")
    lines.append("【交易统计】")
    lines.append(f"  总交易次数:      {stats['total_trades']:>10d}")
    lines.append(f"  胜率:            {stats['win_rate']:>10.1%}")
    lines.append(f"  平均盈利:      ${stats['avg_win']:>12,.0f}")
    lines.append(f"  平均亏损:      ${stats['avg_loss']:>12,.0f}")
    lines.append(f"  盈亏比:          {stats['profit_factor']:>10.2f}")
    lines.append(f"  总盈亏:        ${stats['total_pnl']:>12,.0f}")

    # 月度收益
    lines.append("")
    lines.append("【月度收益】")
    monthly = stats.get("monthly_returns", {})
    for month, ret in sorted(monthly.items()):
        bar_len = int(abs(ret) * 200)
        bar = ("+" * bar_len if ret >= 0 else "-" * bar_len)[:30]
        color_marker = "▲" if ret >= 0 else "▼"
        lines.append(f"  {month}: {ret:>+7.2%} {color_marker} {bar}")

    # 前10交易
    lines.append("")
    lines.append("【盈利最多的交易 TOP 10】")
    trades = stats.get("trades", [])
    exit_trades = sorted([t for t in trades if t.action == "EXIT"],
                         key=lambda t: t.pnl, reverse=True)
    for t in exit_trades[:10]:
        lines.append(f"  {t.date} {t.symbol:6s} {t.strategy:18s} "
                     f"PnL=${t.pnl:>+10,.0f}  ({t.reason[:40]})")

    lines.append("")
    lines.append("【亏损最多的交易 TOP 10】")
    for t in exit_trades[-10:]:
        lines.append(f"  {t.date} {t.symbol:6s} {t.strategy:18s} "
                     f"PnL=${t.pnl:>+10,.0f}  ({t.reason[:40]})")

    lines.append("")
    lines.append("=" * 70)
    return "\n".join(lines)


def export_results(stats: dict, output_dir: str):
    """导出回测结果到 CSV"""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    # 净值曲线
    eq_df = pd.DataFrame([{
        "date": e.date, "equity": e.total_equity, "cash": e.cash,
        "positions_value": e.positions_value, "num_positions": e.num_positions,
        "daily_return": e.daily_return,
    } for e in stats.get("equity_curve", [])])
    if not eq_df.empty:
        eq_df.to_csv(out / "backtest_equity_curve.csv", index=False, encoding="utf-8-sig")

    # 交易明细
    trades_df = pd.DataFrame([{
        "date": t.date, "symbol": t.symbol, "action": t.action,
        "price": t.price, "shares": t.shares, "strategy": t.strategy,
        "reason": t.reason, "pnl": t.pnl,
    } for t in stats.get("trades", [])])
    if not trades_df.empty:
        trades_df.to_csv(out / "backtest_trades.csv", index=False, encoding="utf-8-sig")

    # 摘要
    summary = {k: v for k, v in stats.items()
               if k not in ("equity_curve", "trades", "monthly_returns")}
    summary_df = pd.DataFrame([summary])
    summary_df.to_csv(out / "backtest_summary.csv", index=False, encoding="utf-8-sig")

    # 月度收益
    if stats.get("monthly_returns"):
        monthly_df = pd.DataFrame([
            {"month": m, "return": r} for m, r in stats["monthly_returns"].items()
        ])
        monthly_df.to_csv(out / "backtest_monthly.csv", index=False, encoding="utf-8-sig")

    logger.info(f"[Backtest] 结果已导出到 {out}/")


def _generate_walk_forward_windows(start: str, end: str, months: int) -> list[tuple[str, str]]:
    """生成 walk-forward 窗口列表"""
    from dateutil.relativedelta import relativedelta
    windows = []
    current = datetime.strptime(start, "%Y-%m-%d")
    end_dt = datetime.strptime(end, "%Y-%m-%d")

    while current < end_dt:
        w_end = min(current + relativedelta(months=months) - timedelta(days=1), end_dt)
        windows.append((current.strftime("%Y-%m-%d"), w_end.strftime("%Y-%m-%d")))
        current = current + relativedelta(months=months)

    return windows


def main():
    parser = argparse.ArgumentParser(description="Advisory 系统历史回测")
    parser.add_argument("--start", type=str, default="2025-07-01", help="回测开始日期")
    parser.add_argument("--end", type=str, default="2025-12-31", help="回测结束日期")
    parser.add_argument("--equity", type=float, default=1_000_000, help="初始资金")
    parser.add_argument(
        "--fundamentals-mode",
        type=str,
        choices=["historical", "current", "none"],
        default=None,
        help="基本面数据模式: historical（历史季度快照，无前视偏差）| current（当前值）| none（跳过）",
    )
    parser.add_argument("--no-fundamentals", action="store_true",
                        help="跳过基本面数据（等同于 --fundamentals-mode none）")
    parser.add_argument("--output", type=str, default="advisory/output/backtest", help="输出目录")
    parser.add_argument("--verbose", action="store_true", help="详细日志")
    parser.add_argument("--walk-forward", type=int, default=0, metavar="MONTHS",
                        help="Walk-forward 滚动验证：每 N 个月一段（如 --walk-forward 3）")
    args = parser.parse_args()

    log_level = logging.DEBUG if args.verbose else logging.INFO
    logging.basicConfig(
        level=log_level,
        format="%(asctime)s [%(name)s] %(message)s",
        handlers=[logging.StreamHandler()],
    )

    # 加载配置
    base = Path(__file__).parent / "config"
    settings = yaml.safe_load((base / "advisory_settings.yaml").read_text(encoding="utf-8"))
    strategies = yaml.safe_load((base / "strategies.yaml").read_text(encoding="utf-8"))
    config = {"settings": settings, "strategies": strategies}

    # 加载股票池
    from advisory.universe.core_pool import load_universe
    universe_path = str(Path(__file__).parent / "config" / "universe.yaml")
    universe = load_universe(universe_path)
    symbols = universe.symbols
    sector_map = universe.sector_map
    logger.info(f"[Backtest] 股票池: {len(symbols)} 只")

    # 下载数据
    print(f"\n正在下载 {len(symbols)} 只股票的历史数据...")
    print(f"回测区间: {args.start} ~ {args.end}")
    print(f"初始资金: ${args.equity:,.0f}\n")

    all_data = download_backtest_data(symbols, args.start, args.end, lookback_days=400)
    if len(all_data) < 10:
        print(f"错误: 仅获取到 {len(all_data)} 只股票数据，数据不足")
        return

    # 下载市场状态所需数据（SPY 已在 all_data 中，补充 ^VIX）
    regime_symbols = settings.get("data", {}).get("regime_symbols", ["SPY", "^VIX"])
    if "^VIX" not in all_data:
        vix_data = download_backtest_data(["^VIX"], args.start, args.end, lookback_days=400)
        all_data.update(vix_data)

    # 预计算市场状态
    regime_map: dict | None = None
    spy_df  = all_data.get("SPY")
    vix_df  = all_data.get("^VIX")
    if spy_df is not None and vix_df is not None:
        try:
            from data.market_regime import MarketRegimeClassifier
            regime_map = MarketRegimeClassifier().compute_from_dataframes(
                spy_df, vix_df, args.start, args.end
            )
            logger.info(f"[Backtest] 市场状态预计算完成: {len(regime_map)} 天")
        except Exception as e:
            logger.warning(f"[Backtest] 市场状态计算失败，使用 None: {e}")
    else:
        logger.warning("[Backtest] SPY 或 ^VIX 数据缺失，跳过市场状态计算")

    # 基本面数据模式：--fundamentals-mode 优先，--no-fundamentals 为 alias
    # 配置文件默认值：settings.data.fundamentals_mode
    default_mode = settings.get("data", {}).get("fundamentals_mode", "historical")
    if args.no_fundamentals:
        fund_mode = "none"
    elif args.fundamentals_mode is not None:
        fund_mode = args.fundamentals_mode
    else:
        fund_mode = default_mode

    fundamentals: dict = {}
    fundamentals_history: dict = {}

    if fund_mode == "historical":
        print("正在获取历史季度基本面数据（无前视偏差，可用 --fundamentals-mode none 跳过）...")
        from advisory.universe.fundamentals import FundamentalsHistoryProvider
        fundamentals_history = FundamentalsHistoryProvider().fetch_batch(list(all_data.keys()))
    elif fund_mode == "current":
        print("正在获取当前基本面数据（可用 --fundamentals-mode none 跳过）...")
        fundamentals = fetch_fundamentals(list(all_data.keys()))
    else:
        print("跳过基本面数据获取")

    # 运行回测
    from advisory.backtest.backtester import AdvisoryBacktester
    start_time = time.time()

    if args.walk_forward > 0:
        # Walk-Forward 滚动验证
        print(f"\n Walk-Forward 滚动验证（每 {args.walk_forward} 个月一段）\n")
        windows = _generate_walk_forward_windows(args.start, args.end, args.walk_forward)
        all_window_stats = []

        for i, (w_start, w_end) in enumerate(windows):
            print(f"\n--- 窗口 {i+1}/{len(windows)}: {w_start} ~ {w_end} ---")
            bt = AdvisoryBacktester(
                start_date=w_start, end_date=w_end,
                initial_equity=args.equity, config=config,
            )
            w_stats = bt.run(
                all_data, sector_map,
                fundamentals=fundamentals or None,
                fundamentals_history=fundamentals_history or None,
                regime_map=regime_map,
            )
            if w_stats:
                all_window_stats.append((w_start, w_end, w_stats))
                print(f"  收益={w_stats['total_return']:+.2%}  "
                      f"MDD={w_stats['max_drawdown']:.2%}  "
                      f"Sharpe={w_stats['sharpe_ratio']:.2f}  "
                      f"交易={w_stats['total_trades']}笔")

        # 汇总报告
        if all_window_stats:
            print("\n" + "=" * 70)
            print("  WALK-FORWARD 滚动验证汇总")
            print("=" * 70)
            print(f"\n{'窗口':<25s} {'收益':>8s} {'MDD':>8s} {'Sharpe':>8s} {'交易':>6s}")
            print("-" * 60)
            returns, sharpes = [], []
            for w_start, w_end, ws in all_window_stats:
                r = ws['total_return']
                returns.append(r)
                sharpes.append(ws['sharpe_ratio'])
                print(f"  {w_start} ~ {w_end}  {r:>+7.2%}  {ws['max_drawdown']:>7.2%}  "
                      f"{ws['sharpe_ratio']:>7.2f}  {ws['total_trades']:>5d}")

            # 统计
            positive = sum(1 for r in returns if r > 0)
            print("-" * 60)
            print(f"  正收益窗口: {positive}/{len(returns)}")
            print(f"  平均收益:   {np.mean(returns):+.2%}")
            print(f"  平均Sharpe: {np.mean(sharpes):.2f}")
            print(f"  最差窗口:   {min(returns):+.2%}")
            print(f"  最佳窗口:   {max(returns):+.2%}")
            print("=" * 70)
    else:
        # 单段回测
        print(f"\n开始回测 ({len(all_data)} 只股票)...\n")
        bt = AdvisoryBacktester(
            start_date=args.start,
            end_date=args.end,
            initial_equity=args.equity,
            config=config,
        )

        stats = bt.run(
            all_data, sector_map,
            fundamentals=fundamentals or None,
            fundamentals_history=fundamentals_history or None,
            regime_map=regime_map,
        )

        if not stats:
            print("回测失败: 无结果")
            return

        # 输出报告
        report = format_report(stats)
        print(report)

        # 导出
        export_results(stats, args.output)
        print(f"详细结果已导出到: {args.output}/")

    elapsed = time.time() - start_time
    print(f"\n回测耗时: {elapsed:.1f} 秒")


if __name__ == "__main__":
    main()
