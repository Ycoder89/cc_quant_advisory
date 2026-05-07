"""
advisory/backtest/signal_stats.py — 信号级分层统计 + 组合挖掘（Stage 3+4）

输入：signal_analysis.scan_all_signals 产出的 DataFrame
输出：
    by_stock.csv             每只股票胜率/均R/样本数
    by_sector.csv            8大行业横向对比
    by_feature_quintile.csv  每个特征分5档胜率曲线
    feature_cross_*.csv      关键双维交叉表
    decision_tree_rules.txt  scikit-learn 决策树发现的规则
    recommended_filters.md   最终推荐的条件组合
"""
from __future__ import annotations

import logging
from pathlib import Path

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)


NUMERIC_FEATURES = [
    "atr14_pct", "hv20", "range_20d_pct",
    "rsi14", "pct_from_52w_high", "pct_from_sma50", "pct_from_sma200",
    "adv_20d",                                # 体量：20日均成交额
    "vol_ratio", "vol_breakout_vs_pullback",
    "pullback_depth_pct", "pullback_bars", "breakout_distance_pct", "sl_distance_pct",
    "ma20_slope_20d", "trend_age_days",
    "roe", "profit_margin",                   # 基本面（ROE为连续变量）
    "spy_vs_sma50_pct", "vix_level",
]

CATEGORICAL_FEATURES = ["sector", "market_regime_simple"]


# ─── 通用聚合 ─────────────────────────────────────────────────────────────────

def _agg_group(df: pd.DataFrame) -> pd.Series:
    """基本聚合：样本数、胜率、均R、期望值（E=胜率×均胜 - 败率×均败）"""
    wins = df[df["outcome"] == "WIN"]
    losses = df[df["outcome"] == "LOSS"]
    n = len(df)
    win_rate = len(wins) / n if n else 0.0
    avg_win_r = wins["r_multiple"].mean() if len(wins) else 0.0
    avg_loss_r = losses["r_multiple"].mean() if len(losses) else 0.0
    avg_r = df["r_multiple"].mean() if n else 0.0
    expectancy = win_rate * avg_win_r + (1 - win_rate) * avg_loss_r
    return pd.Series({
        "n": n,
        "win_rate": win_rate,
        "avg_r": avg_r,
        "avg_win_r": avg_win_r,
        "avg_loss_r": avg_loss_r,
        "expectancy": expectancy,
        "mfe_r_median": df["mfe_r"].median() if n else 0.0,
        "mae_r_median": df["mae_r"].median() if n else 0.0,
        "avg_hold_days": df["holding_days"].mean() if n else 0.0,
    })


# ─── Stage 3.1: 按股票统计（含综合历史标识） ─────────────────────────────────

def by_stock(df: pd.DataFrame, min_samples: int = 3) -> pd.DataFrame:
    """
    每只股票的策略历史记录综合标识：
      n, win_rate, avg_r, avg_win_r, avg_loss_r, expectancy
      win_rate_delta  — vs 全局基线的胜率差
      avg_r_delta     — vs 全局基线的均R差
      label           — 综合定性标签（ALPHA/NEUTRAL/BELOW）
    """
    res = df.groupby("symbol").apply(_agg_group).reset_index()
    res = res[res["n"] >= min_samples].copy()

    # vs 基线 delta（基线 = 全量信号）
    baseline_win_rate = df["outcome"].eq("WIN").mean()
    baseline_avg_r = df["r_multiple"].mean()
    res["win_rate_delta"] = (res["win_rate"] - baseline_win_rate).round(4)
    res["avg_r_delta"] = (res["avg_r"] - baseline_avg_r).round(4)

    # 综合标签：胜率超基线 +3pp 且 avg_r 超基线 +0.1 → ALPHA
    #          胜率低基线 -3pp 或 avg_r 低基线 -0.1 → BELOW
    def _label(row):
        if row["win_rate_delta"] >= 0.03 and row["avg_r_delta"] >= 0.1:
            return "ALPHA"
        elif row["win_rate_delta"] <= -0.03 or row["avg_r_delta"] <= -0.1:
            return "BELOW"
        return "NEUTRAL"

    res["label"] = res.apply(_label, axis=1)

    # 附加 sector（取该股最常见板块）
    sector_map = df.groupby("symbol")["sector"].agg(lambda x: x.mode().iloc[0] if len(x) > 0 else "")
    res = res.merge(sector_map.rename("sector"), on="symbol", how="left")

    return res.sort_values("expectancy", ascending=False)


# ─── Stage 3.2: 按板块统计 ────────────────────────────────────────────────────

def by_sector(df: pd.DataFrame) -> pd.DataFrame:
    res = df.groupby("sector").apply(_agg_group).reset_index()
    return res.sort_values("expectancy", ascending=False)


# ─── Stage 3.3: 按单维特征分位统计 ───────────────────────────────────────────

def by_feature_quintile(df: pd.DataFrame, feature: str, n_bins: int = 5) -> pd.DataFrame:
    """对某连续特征分 n_bins 档（等频 quantile），每档内算胜率/均R。"""
    col = df[feature].dropna()
    if len(col) < n_bins * 5:
        return pd.DataFrame()
    try:
        edges = np.unique(np.quantile(col, np.linspace(0, 1, n_bins + 1)))
        if len(edges) < 3:
            return pd.DataFrame()
        labels = [f"Q{i + 1}" for i in range(len(edges) - 1)]
        bins = pd.cut(df[feature], bins=edges, labels=labels, include_lowest=True)
        df2 = df.assign(_bin=bins).dropna(subset=["_bin"])
        res = df2.groupby("_bin", observed=False).apply(_agg_group).reset_index()
        res["feature"] = feature
        # 附加每档的区间
        bin_ranges = [f"[{edges[i]:.4f}, {edges[i + 1]:.4f}]" for i in range(len(edges) - 1)]
        res["range"] = bin_ranges[:len(res)]
        cols = ["feature", "_bin", "range"] + [c for c in res.columns if c not in ("feature", "_bin", "range")]
        return res[cols].rename(columns={"_bin": "quintile"})
    except Exception as e:
        logger.warning(f"[SignalStats] 特征 {feature} 分档失败: {e}")
        return pd.DataFrame()


def all_feature_quintiles(df: pd.DataFrame, n_bins: int = 5) -> pd.DataFrame:
    frames = []
    for f in NUMERIC_FEATURES:
        if f in df.columns:
            frames.append(by_feature_quintile(df, f, n_bins))
    return pd.concat([f for f in frames if not f.empty], ignore_index=True)


# ─── Stage 3.4: 双维交叉表 ────────────────────────────────────────────────────

def cross_tab(df: pd.DataFrame, f1: str, f2: str, n_bins: int = 4) -> pd.DataFrame:
    """对两个连续特征各分 n_bins 档，生成胜率/样本数 heatmap 表。"""
    d = df.dropna(subset=[f1, f2, "outcome"]).copy()
    if len(d) < n_bins * n_bins * 3:
        return pd.DataFrame()

    try:
        edges1 = np.unique(np.quantile(d[f1], np.linspace(0, 1, n_bins + 1)))
        edges2 = np.unique(np.quantile(d[f2], np.linspace(0, 1, n_bins + 1)))
        if len(edges1) < 3 or len(edges2) < 3:
            return pd.DataFrame()
        b1 = pd.cut(d[f1], bins=edges1, include_lowest=True,
                    labels=[f"{f1}_Q{i + 1}" for i in range(len(edges1) - 1)])
        b2 = pd.cut(d[f2], bins=edges2, include_lowest=True,
                    labels=[f"{f2}_Q{i + 1}" for i in range(len(edges2) - 1)])
        d["_b1"] = b1
        d["_b2"] = b2
        d = d.dropna(subset=["_b1", "_b2"])
        g = d.groupby(["_b1", "_b2"], observed=False).apply(_agg_group).reset_index()
        g = g.rename(columns={"_b1": f1, "_b2": f2})
        return g
    except Exception as e:
        logger.warning(f"[SignalStats] 交叉 {f1}×{f2} 失败: {e}")
        return pd.DataFrame()


# ─── Stage 4: 决策树规则挖掘 ──────────────────────────────────────────────────

def mine_decision_tree(df: pd.DataFrame, max_depth: int = 3, min_samples_leaf: int = 30) -> str:
    """
    用 sklearn DecisionTreeClassifier 对 (features) → (WIN/LOSS) 学习分裂规则，
    返回可读的树结构文本。
    """
    try:
        from sklearn.tree import DecisionTreeClassifier, export_text
    except ImportError:
        return "[未安装 scikit-learn，跳过决策树挖掘]"

    feats = [f for f in NUMERIC_FEATURES if f in df.columns]
    d = df.dropna(subset=feats + ["outcome"]).copy()
    d = d[d["outcome"].isin(["WIN", "LOSS"])]
    if len(d) < 100:
        return f"[样本不足：{len(d)}]"

    X = d[feats].values
    y = (d["outcome"] == "WIN").astype(int).values

    clf = DecisionTreeClassifier(
        max_depth=max_depth,
        min_samples_leaf=min_samples_leaf,
        class_weight="balanced",
        random_state=42,
    )
    clf.fit(X, y)

    tree_text = export_text(clf, feature_names=feats, decimals=4, show_weights=True)

    # 叶子节点胜率汇总
    leaf_ids = clf.apply(X)
    leaf_stats = []
    for lid in np.unique(leaf_ids):
        mask = leaf_ids == lid
        n = int(mask.sum())
        wr = float(y[mask].mean())
        leaf_stats.append((lid, n, wr))
    leaf_stats.sort(key=lambda r: r[2], reverse=True)

    summary = ["\n\n=== 叶子节点胜率排序 ===", f"基线胜率（全样本）: {y.mean():.3f}"]
    for lid, n, wr in leaf_stats:
        summary.append(f"  叶子 #{lid}: n={n} 胜率={wr:.3f}")

    return tree_text + "\n".join(summary)


# ─── Stage 4.2: 手工候选组合 ──────────────────────────────────────────────────

def evaluate_combo(df: pd.DataFrame, name: str, mask: pd.Series, baseline_wr: float) -> dict:
    """评估一个 boolean mask 子集的表现。"""
    sub = df[mask]
    s = _agg_group(sub)
    return {
        "combo": name,
        "n": int(s["n"]),
        "win_rate": s["win_rate"],
        "win_rate_lift": s["win_rate"] - baseline_wr,
        "avg_r": s["avg_r"],
        "expectancy": s["expectancy"],
        "avg_win_r": s["avg_win_r"],
        "avg_loss_r": s["avg_loss_r"],
    }


def generate_combo_candidates(df: pd.DataFrame) -> pd.DataFrame:
    """
    枚举常见的单维/双维条件组合，输出按期望值排序的表。
    规则：每个阈值取全样本的 30/50/70 百分位。
    """
    baseline_wr = (df["outcome"] == "WIN").mean()
    results = []

    def q(feat, p):
        col = df[feat].dropna()
        if col.empty:
            return None
        return float(np.quantile(col, p))

    # ── 单维过滤 ──
    single_rules = [
        ("rsi14 < P30", df["rsi14"] < q("rsi14", 0.30)),
        ("rsi14 < P50", df["rsi14"] < q("rsi14", 0.50)),
        ("rsi14 > P70", df["rsi14"] > q("rsi14", 0.70)),
        ("vol_ratio > P50", df["vol_ratio"] > q("vol_ratio", 0.50)),
        ("vol_ratio > P70", df["vol_ratio"] > q("vol_ratio", 0.70)),
        ("atr14_pct < P50 (低波动)", df["atr14_pct"] < q("atr14_pct", 0.50)),
        ("atr14_pct > P70 (高波动)", df["atr14_pct"] > q("atr14_pct", 0.70)),
        ("pct_from_52w_high < P30 (离高点近)", df["pct_from_52w_high"] < q("pct_from_52w_high", 0.30)),
        ("pct_from_52w_high > P70 (离高点远)", df["pct_from_52w_high"] > q("pct_from_52w_high", 0.70)),
        ("pct_from_sma50 > P70", df["pct_from_sma50"] > q("pct_from_sma50", 0.70)),
        ("breakout_distance_pct > P50", df["breakout_distance_pct"] > q("breakout_distance_pct", 0.50)),
        ("pullback_depth_pct < P50 (浅回调)", df["pullback_depth_pct"] < q("pullback_depth_pct", 0.50)),
        ("pullback_depth_pct > P70 (深回调)", df["pullback_depth_pct"] > q("pullback_depth_pct", 0.70)),
        ("ma20_slope_20d > P50 (强上升)", df["ma20_slope_20d"] > q("ma20_slope_20d", 0.50)),
        ("trend_age_days < P30 (新趋势)", df["trend_age_days"] < q("trend_age_days", 0.30)),
        ("trend_age_days > P70 (老趋势)", df["trend_age_days"] > q("trend_age_days", 0.70)),
        ("roe > P70", df["roe"] > q("roe", 0.70)),
        ("spy_vs_sma50_pct > 0 (大盘强)", df["spy_vs_sma50_pct"] > 0),
        ("spy_vs_sma50_pct <= 0 (大盘弱)", df["spy_vs_sma50_pct"] <= 0),
        ("vix_level < 20 (低VIX)", df["vix_level"] < 20),
        ("vix_level > 25 (高VIX)", df["vix_level"] > 25),
        ("market_regime_simple == GREEN", df["market_regime_simple"] == "GREEN"),
    ]

    for name, mask in single_rules:
        try:
            results.append(evaluate_combo(df, name, mask.fillna(False), baseline_wr))
        except Exception:
            pass

    # ── 双维过滤 ──
    double_rules = [
        ("vol_ratio>P50 & rsi14<P70",
         (df["vol_ratio"] > q("vol_ratio", 0.50)) & (df["rsi14"] < q("rsi14", 0.70))),
        ("vol_ratio>P70 & rsi14<P50",
         (df["vol_ratio"] > q("vol_ratio", 0.70)) & (df["rsi14"] < q("rsi14", 0.50))),
        ("atr14_pct<P50 & spy_vs_sma50>0",
         (df["atr14_pct"] < q("atr14_pct", 0.50)) & (df["spy_vs_sma50_pct"] > 0)),
        ("regime=GREEN & vol_ratio>P50",
         (df["market_regime_simple"] == "GREEN") & (df["vol_ratio"] > q("vol_ratio", 0.50))),
        ("regime=GREEN & rsi14<P50",
         (df["market_regime_simple"] == "GREEN") & (df["rsi14"] < q("rsi14", 0.50))),
        ("pct_from_52w_high<P30 & rsi14<P70",
         (df["pct_from_52w_high"] < q("pct_from_52w_high", 0.30)) & (df["rsi14"] < q("rsi14", 0.70))),
        ("ma20_slope>P50 & pullback_depth<P50",
         (df["ma20_slope_20d"] > q("ma20_slope_20d", 0.50)) & (df["pullback_depth_pct"] < q("pullback_depth_pct", 0.50))),
        ("trend_age>P50 & pct_from_52w<P30",
         (df["trend_age_days"] > q("trend_age_days", 0.50)) & (df["pct_from_52w_high"] < q("pct_from_52w_high", 0.30))),
        ("vol_ratio>P50 & breakout_dist>P50",
         (df["vol_ratio"] > q("vol_ratio", 0.50)) & (df["breakout_distance_pct"] > q("breakout_distance_pct", 0.50))),
        ("regime=GREEN & trend_age>P50",
         (df["market_regime_simple"] == "GREEN") & (df["trend_age_days"] > q("trend_age_days", 0.50))),
    ]

    for name, mask in double_rules:
        try:
            results.append(evaluate_combo(df, name, mask.fillna(False), baseline_wr))
        except Exception:
            pass

    # ── 三维过滤 ──
    triple_rules = [
        ("regime=GREEN & vol_ratio>P50 & rsi14<P70",
         (df["market_regime_simple"] == "GREEN") &
         (df["vol_ratio"] > q("vol_ratio", 0.50)) &
         (df["rsi14"] < q("rsi14", 0.70))),
        ("spy_vs_sma50>0 & vol_ratio>P50 & atr14_pct<P70",
         (df["spy_vs_sma50_pct"] > 0) &
         (df["vol_ratio"] > q("vol_ratio", 0.50)) &
         (df["atr14_pct"] < q("atr14_pct", 0.70))),
        ("regime=GREEN & trend_age>P30 & pct_from_52w<P50",
         (df["market_regime_simple"] == "GREEN") &
         (df["trend_age_days"] > q("trend_age_days", 0.30)) &
         (df["pct_from_52w_high"] < q("pct_from_52w_high", 0.50))),
    ]
    for name, mask in triple_rules:
        try:
            results.append(evaluate_combo(df, name, mask.fillna(False), baseline_wr))
        except Exception:
            pass

    res_df = pd.DataFrame(results)
    if not res_df.empty:
        res_df = res_df.sort_values("expectancy", ascending=False)
        res_df.insert(1, "baseline_win_rate", baseline_wr)
    return res_df


# ─── 报告生成 ─────────────────────────────────────────────────────────────────

def build_markdown_report(
    df: pd.DataFrame,
    by_stock_df: pd.DataFrame,
    by_sector_df: pd.DataFrame,
    combo_df: pd.DataFrame,
    tree_text: str,
    output_path: Path,
):
    lines = []
    lines.append("# N2M3+ROE15 信号级诊断分析报告\n")
    baseline_wr = (df["outcome"] == "WIN").mean()
    baseline_r = df["r_multiple"].mean()
    lines.append(f"**基线统计**: 总信号数 {len(df)}，胜率 {baseline_wr:.2%}，平均 R {baseline_r:+.3f}\n")
    lines.append(f"**区间**: {df['date'].min()} ~ {df['date'].max()}\n")
    lines.append(f"**股票数**: {df['symbol'].nunique()}\n")
    lines.append("---\n")

    # ── 板块对比 ──
    lines.append("## 1. 板块横向对比（按期望值降序）\n")
    lines.append("| 板块 | 信号数 | 胜率 | 均R | 期望值 | 均胜R | 均败R |")
    lines.append("|---|---:|---:|---:|---:|---:|---:|")
    for _, r in by_sector_df.iterrows():
        lines.append(
            f"| {r['sector']} | {int(r['n'])} | {r['win_rate']:.2%} | "
            f"{r['avg_r']:+.3f} | {r['expectancy']:+.3f} | "
            f"{r['avg_win_r']:+.2f} | {r['avg_loss_r']:+.2f} |"
        )
    lines.append("")

    # ── 股票 TOP/BOTTOM ──
    lines.append("## 2. 股票表现 TOP 20 / BOTTOM 20（信号数≥3）\n")
    top20 = by_stock_df.head(20)
    lines.append("### TOP 20（期望值最高）")
    lines.append("| symbol | n | 胜率 | 期望值 | 均R |")
    lines.append("|---|---:|---:|---:|---:|")
    for _, r in top20.iterrows():
        lines.append(f"| {r['symbol']} | {int(r['n'])} | {r['win_rate']:.2%} | "
                     f"{r['expectancy']:+.3f} | {r['avg_r']:+.3f} |")
    lines.append("")
    bot20 = by_stock_df.tail(20)
    lines.append("### BOTTOM 20（期望值最低）")
    lines.append("| symbol | n | 胜率 | 期望值 | 均R |")
    lines.append("|---|---:|---:|---:|---:|")
    for _, r in bot20.iterrows():
        lines.append(f"| {r['symbol']} | {int(r['n'])} | {r['win_rate']:.2%} | "
                     f"{r['expectancy']:+.3f} | {r['avg_r']:+.3f} |")
    lines.append("")

    # ── 组合过滤 TOP 10 ──
    lines.append("## 3. 候选条件组合 TOP 15（按期望值降序）\n")
    lines.append("| 条件 | 样本数 | 胜率 | 胜率提升 | 期望值 | 均R |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    top_combos = combo_df[combo_df["n"] >= 30].head(15)
    for _, r in top_combos.iterrows():
        lines.append(
            f"| {r['combo']} | {int(r['n'])} | {r['win_rate']:.2%} | "
            f"{r['win_rate_lift']:+.2%} | {r['expectancy']:+.3f} | {r['avg_r']:+.3f} |"
        )
    lines.append("")

    # ── 决策树规则 ──
    lines.append("## 4. 决策树挖掘（max_depth=3, min_samples_leaf=30）\n")
    lines.append("```")
    lines.append(tree_text)
    lines.append("```")
    lines.append("")

    # ── 最终推荐 ──
    lines.append("## 5. 最终推荐条件（供 R5 入场过滤使用）\n")
    rec = combo_df[(combo_df["n"] >= 50) & (combo_df["win_rate_lift"] > 0.05)].head(5)
    if rec.empty:
        lines.append("> 未找到满足样本≥50且胜率提升≥5%的组合，需要放宽标准或引入新特征。")
    else:
        lines.append("按样本充足性 + 胜率提升选出以下候选：\n")
        lines.append("| 推荐条件 | n | 胜率 | vs 基线 | 期望值 |")
        lines.append("|---|---:|---:|---:|---:|")
        for _, r in rec.iterrows():
            lines.append(
                f"| {r['combo']} | {int(r['n'])} | {r['win_rate']:.2%} | "
                f"{r['win_rate_lift']:+.2%} | {r['expectancy']:+.3f} |"
            )
    lines.append("")
    lines.append("> **下一步**：选其中 1-2 个条件作为 R5 入场过滤器，跑完整回测对比 Sharpe/MDD。")
    lines.append("")

    output_path.write_text("\n".join(lines), encoding="utf-8")
    logger.info(f"[SignalStats] 报告已写入: {output_path}")
