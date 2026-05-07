"""
advisory/reports/score_exporter.py — 评分结果 CSV 导出

每日扫描后，将所有股票的 4 策略评分 + 综合分 + 信号汇总为宽表 CSV，
方便查阅和后续时间序列分析。

输出格式（每行一只股票）：
  symbol, sector, TM_score, TM_signal, H52W_score, H52W_signal,
  MR_score, MR_signal, FT_score, FT_signal, composite, primary_signal, label
"""
from __future__ import annotations

import logging
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

# 策略缩写映射
STRATEGY_ABBR = {
    "trend_momentum": "TM",
    "high52w_breakout": "H52W",
    "mean_reversion": "MR",
    "fundamental_tech": "FT",
}

STRATEGY_ORDER = ["trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"]


class ScoreExporter:
    """将每日评分导出为 CSV 宽表"""

    def __init__(self, output_dir: str = "advisory/output"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def export_daily(
        self,
        date: str,
        all_scores: dict[str, dict],
        candidates: list[dict],
        sector_map: dict[str, str],
        weights: dict[str, float] | None = None,
    ) -> str:
        """
        导出某日全部评分为 CSV。

        参数:
            date: 日期字符串 YYYY-MM-DD
            all_scores: {symbol: {strategy_name: ScorerResult}}
            candidates: ranker 输出的候选列表
            sector_map: {symbol: sector}
            weights: 策略权重（用于计算 weighted_avg）

        返回: CSV 文件路径
        """
        weights = weights or {}
        candidate_map = {c["symbol"]: c for c in candidates}

        rows = []
        for symbol, strategy_scores in sorted(all_scores.items()):
            row = {"date": date, "symbol": symbol, "sector": sector_map.get(symbol, "")}

            best_score = 0
            best_strategy = ""
            weighted_sum = 0.0
            total_weight = 0.0

            for strat_name in STRATEGY_ORDER:
                abbr = STRATEGY_ABBR.get(strat_name, strat_name)
                result = strategy_scores.get(strat_name)
                if result:
                    row[f"{abbr}_score"] = result.score
                    row[f"{abbr}_signal"] = result.signal
                    row[f"{abbr}_confidence"] = round(result.confidence, 2)

                    w = weights.get(strat_name, 0)
                    weighted_sum += result.score * w
                    total_weight += w

                    if result.score > best_score:
                        best_score = result.score
                        best_strategy = abbr
                else:
                    row[f"{abbr}_score"] = None
                    row[f"{abbr}_signal"] = None
                    row[f"{abbr}_confidence"] = None

            # 综合分
            weighted_avg = weighted_sum / total_weight if total_weight > 0 else 0
            composite = best_score * 0.5 + weighted_avg * 0.5
            row["composite"] = round(composite, 1)
            row["weighted_avg"] = round(weighted_avg, 1)
            row["best_score"] = best_score
            row["best_strategy"] = best_strategy

            # 候选信息
            cand = candidate_map.get(symbol)
            if cand:
                row["primary_signal"] = cand.get("primary_signal", "")
                row["label"] = cand.get("label", "")
                row["entry_price"] = cand.get("entry_price")
                row["stop_loss"] = cand.get("stop_loss")
                row["take_profit"] = cand.get("take_profit")
                row["conflict"] = cand.get("conflict", False)
            else:
                # 非候选也记录主信号（最高分策略的信号）
                best_result = None
                for strat_name in STRATEGY_ORDER:
                    r = strategy_scores.get(strat_name)
                    if r and r.score == best_score:
                        best_result = r
                        break
                row["primary_signal"] = best_result.signal if best_result else ""
                row["label"] = ""
                row["entry_price"] = None
                row["stop_loss"] = None
                row["take_profit"] = None
                row["conflict"] = False

            rows.append(row)

        df = pd.DataFrame(rows)

        # 按综合分降序排列
        if not df.empty:
            df.sort_values("composite", ascending=False, inplace=True)

        # 保存（空数据也写 header）
        filename = self.output_dir / f"scores_{date}.csv"
        if df.empty:
            # 写入空 CSV（含 header）
            cols = ["date", "symbol", "sector"]
            for strat in STRATEGY_ORDER:
                abbr = STRATEGY_ABBR.get(strat, strat)
                cols.extend([f"{abbr}_score", f"{abbr}_signal", f"{abbr}_confidence"])
            cols.extend(["composite", "weighted_avg", "best_score", "best_strategy",
                         "primary_signal", "label", "entry_price", "stop_loss",
                         "take_profit", "conflict"])
            target_df = pd.DataFrame(columns=cols)
        else:
            target_df = df

        try:
            target_df.to_csv(filename, index=False, encoding="utf-8-sig")
            logger.info(f"[ScoreExporter] 评分汇总已导出: {filename} ({len(df)} 只股票)")
        except PermissionError:
            # 文件可能被 Excel 等程序占用，写入带时间戳的备用文件
            from datetime import datetime as _dt
            ts = _dt.now().strftime("%H%M%S")
            fallback = self.output_dir / f"scores_{date}_{ts}.csv"
            target_df.to_csv(fallback, index=False, encoding="utf-8-sig")
            logger.warning(
                f"[ScoreExporter] scores_{date}.csv 被占用（可能已在 Excel 中打开），"
                f"已写入备用文件: {fallback.name}"
            )
            filename = fallback

        return str(filename)

    def export_from_db(self, db, date: str, sector_map: dict[str, str] | None = None) -> str:
        """
        从数据库导出某日评分为 CSV（用于补导历史数据）。

        参数:
            db: PortfolioDB 实例
            date: 日期
            sector_map: 可选的行业映射
        """
        scores = db.get_all_scores_for_date(date)
        if not scores:
            logger.warning(f"[ScoreExporter] {date} 无评分数据")
            return ""

        sector_map = sector_map or {}

        # 按 symbol 聚合
        from collections import defaultdict
        symbol_scores: dict[str, dict] = defaultdict(dict)
        for s in scores:
            symbol_scores[s["symbol"]][s["strategy"]] = s

        rows = []
        for symbol in sorted(symbol_scores.keys()):
            strats = symbol_scores[symbol]
            row = {"date": date, "symbol": symbol, "sector": sector_map.get(symbol, "")}

            best_score = 0
            best_strategy = ""

            for strat_name in STRATEGY_ORDER:
                abbr = STRATEGY_ABBR.get(strat_name, strat_name)
                s = strats.get(strat_name)
                if s:
                    row[f"{abbr}_score"] = s["score"]
                    row[f"{abbr}_signal"] = s["signal"]
                    row[f"{abbr}_confidence"] = s.get("confidence")
                    if s["score"] and s["score"] > best_score:
                        best_score = s["score"]
                        best_strategy = abbr
                else:
                    row[f"{abbr}_score"] = None
                    row[f"{abbr}_signal"] = None
                    row[f"{abbr}_confidence"] = None

            row["best_score"] = best_score
            row["best_strategy"] = best_strategy
            rows.append(row)

        df = pd.DataFrame(rows)
        df.sort_values("best_score", ascending=False, inplace=True)

        filename = self.output_dir / f"scores_{date}.csv"
        df.to_csv(filename, index=False, encoding="utf-8-sig")
        logger.info(f"[ScoreExporter] DB 评分导出: {filename} ({len(df)} 只)")
        return str(filename)
