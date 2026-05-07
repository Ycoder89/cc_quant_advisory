"""
Advisory 评分历史分析工具

用法：
    python -m advisory.run_score_analysis                         # 全部分析（默认最近30天）
    python -m advisory.run_score_analysis --days 60               # 最近60天
    python -m advisory.run_score_analysis --symbol AAPL           # 单只股票详情
    python -m advisory.run_score_analysis --rising                # 评分持续上升的股票
    python -m advisory.run_score_analysis --consecutive-buy       # 连续BUY信号
    python -m advisory.run_score_analysis --breakout              # 评分突变（近期飙升）
    python -m advisory.run_score_analysis --export                # 导出分析结果到 CSV

分析维度：
    1. 评分趋势排行：哪些股票的综合分在持续上升？
    2. 连续信号追踪：哪些股票连续多日发出 BUY 信号？
    3. 评分突变检测：哪些股票近期评分突然飙升？
    4. 策略一致性：哪些股票被多个策略同时看好？
    5. 个股时间序列：单只股票的评分变化轨迹
"""
from __future__ import annotations

import argparse
import logging
from datetime import date, timedelta
from pathlib import Path
from collections import defaultdict

import pandas as pd
import yaml

logger = logging.getLogger(__name__)

STRATEGY_ORDER = ["trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"]
STRATEGY_ABBR = {"trend_momentum": "TM", "high52w_breakout": "H52W",
                 "mean_reversion": "MR", "fundamental_tech": "FT"}


def load_scores_df(db, days: int) -> pd.DataFrame:
    """从 DB 加载历史评分为 DataFrame"""
    end = date.today().isoformat()
    start = (date.today() - timedelta(days=days)).isoformat()
    rows = db.get_scores_history(start_date=start, end_date=end)
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    df["score"] = pd.to_numeric(df["score"], errors="coerce")
    return df


def build_pivot(df: pd.DataFrame) -> pd.DataFrame:
    """
    构建宽表：每行 = (date, symbol)，列 = 各策略分数 + composite
    """
    if df.empty:
        return pd.DataFrame()

    pivot = df.pivot_table(
        index=["date", "symbol"],
        columns="strategy",
        values="score",
        aggfunc="first",
    ).reset_index()
    pivot.columns.name = None

    # 计算综合分
    for strat in STRATEGY_ORDER:
        if strat not in pivot.columns:
            pivot[strat] = None

    scores = pivot[STRATEGY_ORDER].apply(pd.to_numeric, errors="coerce")
    pivot["best_score"] = scores.max(axis=1)
    pivot["composite"] = scores.mean(axis=1).combine(
        pivot["best_score"] * 0.7, max
    )
    pivot.sort_values(["date", "composite"], ascending=[True, False], inplace=True)
    return pivot


def analyze_rising(
    pivot: pd.DataFrame,
    min_days: int = 3,
    min_last_day_score: float = 0.0,
) -> pd.DataFrame:
    """
    评分趋势上升：最近 N 天综合分持续上升的股票

    方法：对每只股票计算最近 N 天 composite 的线性斜率（N 天平均）
    min_last_day_score: 最后一天综合分的最低门槛，低于此分不上榜
    """
    if pivot.empty:
        return pd.DataFrame()

    results = []
    dates = sorted(pivot["date"].unique())
    if len(dates) < min_days:
        return pd.DataFrame()

    recent_dates = dates[-min_days:]
    recent = pivot[pivot["date"].isin(recent_dates)]

    for symbol, group in recent.groupby("symbol"):
        if len(group) < min_days:
            continue
        group = group.sort_values("date")
        composites = group["composite"].values
        # N 天线性斜率（= N 天平均斜率）
        n = len(composites)
        x = list(range(n))
        x_mean = sum(x) / n
        y_mean = sum(composites) / n
        numerator = sum((xi - x_mean) * (yi - y_mean) for xi, yi in zip(x, composites))
        denominator = sum((xi - x_mean) ** 2 for xi in x)
        slope = numerator / denominator if denominator > 0 else 0

        latest = float(composites[-1])
        earliest = float(composites[0])
        change = latest - earliest

        if slope > 0 and change > 5:  # 至少上升5分
            if latest < min_last_day_score:
                continue  # 周五末日分数未达门槛，不上榜
            results.append({
                "symbol": symbol,
                "slope": round(slope, 2),
                "earliest_score": round(earliest, 1),
                "latest_score": round(latest, 1),
                "change": round(change, 1),
                "days": n,
            })

    result_df = pd.DataFrame(results)
    if not result_df.empty:
        result_df.sort_values("slope", ascending=False, inplace=True)
    return result_df


def analyze_weekly_high_floor(
    pivot: pd.DataFrame,
    week_dates: list[str],
    top_n: int = 10,
) -> pd.DataFrame:
    """
    全周综合分持续高位：取周内每只股票的最低综合分排序，取前 top_n 名。

    排名逻辑：最低分越高说明全周"地板"越高，即最稳定的高分股票。
    返回含 score_seq（{日期: 分数} 字典）的 DataFrame。
    """
    if pivot.empty or not week_dates:
        return pd.DataFrame()

    pivot_week = pivot[pivot["date"].isin(week_dates)].copy()
    if pivot_week.empty:
        return pd.DataFrame()

    results = []
    for symbol, group in pivot_week.groupby("symbol"):
        group = group.sort_values("date")
        dates_in_data = group["date"].tolist()
        composites = group["composite"].fillna(0).tolist()
        if len(composites) < 2:
            continue

        floor_score = min(composites)
        avg_score = sum(composites) / len(composites)
        latest_score = float(composites[-1])
        score_seq = {d: round(float(c), 0) for d, c in zip(dates_in_data, composites)}

        results.append({
            "symbol": symbol,
            "floor_score": round(float(floor_score), 1),
            "avg_score": round(float(avg_score), 1),
            "latest_score": round(latest_score, 1),
            "score_seq": score_seq,
            "days": len(composites),
        })

    if not results:
        return pd.DataFrame()

    result_df = pd.DataFrame(results)
    result_df.sort_values("floor_score", ascending=False, inplace=True)
    return result_df.head(top_n).reset_index(drop=True)


def analyze_consecutive_buy(df: pd.DataFrame, min_streak: int = 2) -> pd.DataFrame:
    """
    连续BUY信号：哪些股票连续多日被某策略评为 BUY

    返回：symbol, strategy, streak_days, latest_score
    """
    if df.empty:
        return pd.DataFrame()

    results = []
    buy_df = df[df["signal"] == "BUY"].copy()
    buy_df.sort_values(["symbol", "strategy", "date"], inplace=True)

    for (symbol, strategy), group in buy_df.groupby(["symbol", "strategy"]):
        dates = sorted(group["date"].unique())
        if len(dates) < min_streak:
            continue

        # 检查最近的连续天数
        streak = 1
        for i in range(len(dates) - 1, 0, -1):
            d1 = pd.Timestamp(dates[i])
            d2 = pd.Timestamp(dates[i - 1])
            # 允许周末间隔（1-3天都算连续）
            if (d1 - d2).days <= 3:
                streak += 1
            else:
                break

        if streak >= min_streak:
            latest_row = group[group["date"] == dates[-1]].iloc[0]
            results.append({
                "symbol": symbol,
                "strategy": STRATEGY_ABBR.get(strategy, strategy),
                "streak_days": streak,
                "latest_score": latest_row["score"],
                "latest_date": dates[-1],
            })

    result_df = pd.DataFrame(results)
    if not result_df.empty:
        result_df.sort_values("streak_days", ascending=False, inplace=True)
    return result_df


def analyze_breakout(pivot: pd.DataFrame, lookback: int = 10, threshold: float = 20) -> pd.DataFrame:
    """
    评分突变：最近一天的 composite 比之前 N 天均值高出 threshold 分

    捕捉突然从低分区跃升到高分区的股票（可能是新的催化剂出现）
    """
    if pivot.empty:
        return pd.DataFrame()

    dates = sorted(pivot["date"].unique())
    if len(dates) < 3:
        return pd.DataFrame()

    latest_date = dates[-1]
    prior_dates = dates[max(0, len(dates) - lookback - 1):-1]

    latest = pivot[pivot["date"] == latest_date].set_index("symbol")
    prior = pivot[pivot["date"].isin(prior_dates)]

    if prior.empty:
        return pd.DataFrame()

    prior_avg = prior.groupby("symbol")["composite"].mean()

    results = []
    for symbol in latest.index:
        if symbol not in prior_avg.index:
            continue
        avg = prior_avg[symbol]
        current = latest.loc[symbol, "composite"]
        delta = current - avg
        if delta >= threshold:
            results.append({
                "symbol": symbol,
                "current_score": round(current, 1),
                "prior_avg": round(avg, 1),
                "delta": round(delta, 1),
                "date": latest_date,
            })

    result_df = pd.DataFrame(results)
    if not result_df.empty:
        result_df.sort_values("delta", ascending=False, inplace=True)
    return result_df


def analyze_multi_strategy_agreement(df: pd.DataFrame) -> pd.DataFrame:
    """
    多策略一致性：最新一天被多个策略同时评为 BUY 的股票
    """
    if df.empty:
        return pd.DataFrame()

    latest_date = df["date"].max()
    latest = df[(df["date"] == latest_date) & (df["signal"] == "BUY")]

    results = []
    for symbol, group in latest.groupby("symbol"):
        strategies = group["strategy"].tolist()
        if len(strategies) >= 2:
            scores = {STRATEGY_ABBR.get(s, s): group[group["strategy"] == s]["score"].iloc[0]
                      for s in strategies}
            avg_score = sum(scores.values()) / len(scores)
            results.append({
                "symbol": symbol,
                "buy_strategies": len(strategies),
                "strategies": ", ".join(scores.keys()),
                "scores": ", ".join(f"{k}={v:.0f}" for k, v in scores.items()),
                "avg_buy_score": round(avg_score, 1),
                "date": latest_date,
            })

    result_df = pd.DataFrame(results)
    if not result_df.empty:
        result_df.sort_values("buy_strategies", ascending=False, inplace=True)
    return result_df


def symbol_detail(df: pd.DataFrame, symbol: str) -> str:
    """生成单只股票的评分时间序列详情"""
    sym_df = df[df["symbol"] == symbol].copy()
    if sym_df.empty:
        return f"未找到 {symbol} 的评分数据"

    lines = [f"\n{'='*60}", f"  {symbol} 评分历史", f"{'='*60}"]

    dates = sorted(sym_df["date"].unique())
    lines.append(f"  数据范围: {dates[0]} ~ {dates[-1]} ({len(dates)} 天)")

    # 按日期展示
    for d in dates:
        day_data = sym_df[sym_df["date"] == d]
        scores_str = []
        for _, row in day_data.iterrows():
            abbr = STRATEGY_ABBR.get(row["strategy"], row["strategy"])
            scores_str.append(f"{abbr}={row['score']:.0f}({row['signal']})")
        lines.append(f"  {d}: {' | '.join(scores_str)}")

    # 统计摘要
    lines.append("")
    lines.append("  【统计摘要】")
    for strat in STRATEGY_ORDER:
        strat_data = sym_df[sym_df["strategy"] == strat]
        if strat_data.empty:
            continue
        abbr = STRATEGY_ABBR.get(strat, strat)
        avg = strat_data["score"].mean()
        mx = strat_data["score"].max()
        mn = strat_data["score"].min()
        buy_count = (strat_data["signal"] == "BUY").sum()
        sell_count = (strat_data["signal"] == "SELL").sum()
        lines.append(f"  {abbr}: 均分={avg:.1f}  最高={mx:.0f}  最低={mn:.0f}  "
                     f"BUY={buy_count}次  SELL={sell_count}次")

    lines.append(f"{'='*60}")
    return "\n".join(lines)


def compute_score_momentum(scores: list[dict], window: int = 7) -> float:
    """计算评分动量（7日线性回归斜率）"""
    if len(scores) < 2:
        return 0.0
    recent = scores[-window:] if len(scores) >= window else scores
    y = [s.get("composite", 0) for s in recent]
    x = list(range(len(y)))
    n = len(x)
    if n < 2:
        return 0.0
    x_mean = sum(x) / n
    y_mean = sum(y) / n
    numerator = sum((x[i] - x_mean) * (y[i] - y_mean) for i in range(n))
    denominator = sum((x[i] - x_mean) ** 2 for i in range(n))
    return numerator / denominator if denominator > 0 else 0.0


def detect_signal_flips(history: list[dict]) -> list[dict]:
    """检测信号翻转事件"""
    flips = []
    for i in range(1, len(history)):
        prev_sig = history[i - 1].get("signal", "NEUTRAL")
        curr_sig = history[i].get("signal", "NEUTRAL")
        if prev_sig != curr_sig:
            flips.append({
                "date": history[i]["date"],
                "from": prev_sig,
                "to": curr_sig,
            })
    return flips


def format_report(
    rising: pd.DataFrame,
    consecutive: pd.DataFrame,
    breakout: pd.DataFrame,
    agreement: pd.DataFrame,
    days: int,
) -> str:
    """格式化终端报告"""
    lines = []
    lines.append("=" * 60)
    lines.append(f"  ADVISORY 评分历史分析 — 最近 {days} 天")
    lines.append("=" * 60)

    # 1. 评分趋势上升
    lines.append("")
    lines.append("【评分趋势上升 — 潜力股】")
    if rising.empty:
        lines.append("  暂无持续上升的股票")
    else:
        for _, r in rising.head(15).iterrows():
            lines.append(f"  ▲ {r['symbol']:6s} "
                         f"斜率={r['slope']:+.1f}/天  "
                         f"{r['earliest_score']:.0f} → {r['latest_score']:.0f} "
                         f"(+{r['change']:.0f}分, {r['days']}天)")

    # 2. 连续BUY信号
    lines.append("")
    lines.append("【连续BUY信号 — 趋势确认】")
    if consecutive.empty:
        lines.append("  暂无连续BUY信号")
    else:
        for _, r in consecutive.head(15).iterrows():
            lines.append(f"  ● {r['symbol']:6s} "
                         f"{r['strategy']:5s} "
                         f"连续 {r['streak_days']} 天BUY  "
                         f"最新分={r['latest_score']:.0f}")

    # 3. 评分突变
    lines.append("")
    lines.append("【评分突变 — 新催化剂】")
    if breakout.empty:
        lines.append("  暂无评分突变")
    else:
        for _, r in breakout.head(10).iterrows():
            lines.append(f"  ★ {r['symbol']:6s} "
                         f"当前={r['current_score']:.0f}  "
                         f"之前均={r['prior_avg']:.0f}  "
                         f"突变 +{r['delta']:.0f}")

    # 4. 多策略一致看好
    lines.append("")
    lines.append("【多策略一致看好 — 高确信度】")
    if agreement.empty:
        lines.append("  暂无多策略一致BUY")
    else:
        for _, r in agreement.head(10).iterrows():
            lines.append(f"  ◆ {r['symbol']:6s} "
                         f"{r['buy_strategies']}策略BUY  "
                         f"({r['scores']})")

    lines.append("")
    lines.append("=" * 60)
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description="Advisory 评分历史分析")
    parser.add_argument("--days", type=int, default=30, help="分析天数 (默认30)")
    parser.add_argument("--symbol", type=str, default=None, help="查看单只股票详情")
    parser.add_argument("--rising", action="store_true", help="仅显示评分上升")
    parser.add_argument("--consecutive-buy", action="store_true", help="仅显示连续BUY")
    parser.add_argument("--breakout", action="store_true", help="仅显示评分突变")
    parser.add_argument("--export", action="store_true", help="导出分析结果到 CSV")
    parser.add_argument("--min-streak", type=int, default=2, help="连续BUY最少天数 (默认2)")
    parser.add_argument("--min-rising-days", type=int, default=3, help="上升趋势最少天数 (默认3)")
    parser.add_argument("--breakout-threshold", type=float, default=20, help="突变阈值 (默认20分)")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(name)s] %(message)s")

    from advisory.portfolio.portfolio_db import PortfolioDB
    db_path = "data/db/advisory.db"
    if not Path(db_path).exists():
        print("错误: 数据库不存在，请先运行 python -m advisory.run_daily")
        return

    db = PortfolioDB(db_path)

    # 加载数据
    df = load_scores_df(db, args.days)
    if df.empty:
        print(f"最近 {args.days} 天无评分数据。请先运行每日扫描积累数据。")
        db.close()
        return

    dates = sorted(df["date"].unique())
    print(f"\n数据范围: {dates[0]} ~ {dates[-1]} ({len(dates)} 个交易日, "
          f"{df['symbol'].nunique()} 只股票)")

    # 单只股票详情
    if args.symbol:
        print(symbol_detail(df, args.symbol.upper()))
        db.close()
        return

    # 构建宽表
    pivot = build_pivot(df)

    # 各维度分析
    specific = args.rising or args.consecutive_buy or args.breakout

    rising = pd.DataFrame()
    consecutive = pd.DataFrame()
    breakout_df = pd.DataFrame()
    agreement = pd.DataFrame()

    if not specific or args.rising:
        rising = analyze_rising(pivot, min_days=args.min_rising_days)
    if not specific or args.consecutive_buy:
        consecutive = analyze_consecutive_buy(df, min_streak=args.min_streak)
    if not specific or args.breakout:
        breakout_df = analyze_breakout(pivot, threshold=args.breakout_threshold)
    if not specific:
        agreement = analyze_multi_strategy_agreement(df)

    # 输出
    if specific:
        if args.rising and not rising.empty:
            print("\n【评分趋势上升】")
            print(rising.to_string(index=False))
        if args.consecutive_buy and not consecutive.empty:
            print("\n【连续BUY信号】")
            print(consecutive.to_string(index=False))
        if args.breakout and not breakout_df.empty:
            print("\n【评分突变】")
            print(breakout_df.to_string(index=False))
    else:
        print(format_report(rising, consecutive, breakout_df, agreement, args.days))

    # 导出
    if args.export:
        output_dir = Path("advisory/output")
        output_dir.mkdir(parents=True, exist_ok=True)
        today = date.today().isoformat()
        if not rising.empty:
            rising.to_csv(output_dir / f"analysis_rising_{today}.csv", index=False, encoding="utf-8-sig")
        if not consecutive.empty:
            consecutive.to_csv(output_dir / f"analysis_consecutive_buy_{today}.csv", index=False, encoding="utf-8-sig")
        if not breakout_df.empty:
            breakout_df.to_csv(output_dir / f"analysis_breakout_{today}.csv", index=False, encoding="utf-8-sig")
        if not agreement.empty:
            agreement.to_csv(output_dir / f"analysis_agreement_{today}.csv", index=False, encoding="utf-8-sig")
        print(f"\n分析结果已导出到 {output_dir}/")

    db.close()


if __name__ == "__main__":
    main()
