"""
advisory/reports/retrospective.py — 回顾反思分析器

回溯过去 1、2、3 个交易日的未买入候选，判断当前状态。
"""
from __future__ import annotations
import logging
from collections import defaultdict
from dataclasses import dataclass
from pandas.tseries.offsets import BDay
import pandas as pd

logger = logging.getLogger(__name__)

STATUS_ENTERED  = "ENTERED"
STATUS_FLIPPED  = "FLIPPED"
STATUS_STOPPED  = "STOPPED"
STATUS_WEAKENED = "WEAKENED"
STATUS_MISSED   = "MISSED"
STATUS_CAUTION  = "CAUTION"
STATUS_VALID    = "VALID"

STATUS_ICONS = {
    STATUS_VALID:    "✓",
    STATUS_CAUTION:  "~",
    STATUS_MISSED:   "⚠",
    STATUS_STOPPED:  "⚠",
    STATUS_WEAKENED: "✗",
    STATUS_FLIPPED:  "⚡",
    STATUS_ENTERED:  "●",
}

STRATEGY_ABBR = {
    "trend_momentum":   "TM",
    "high52w_breakout": "H52W",
    "mean_reversion":   "MR",
    "fundamental_tech": "FT",
    "j2_signal":        "J2",
    "n2m3_signal":      "N2M3",
}

# 回顾反思只追踪主策略推荐（j2/n2m3 是辅助扫描，不属于"未买入候选"）
MAIN_STRATS = {"trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"}


@dataclass
class RetrospectiveItem:
    symbol: str
    days_ago: int           # 1、2、3、4 或 5（交易日）
    prior_date: str         # 实际日期，如 "2026-03-24"
    prior_entry: float      # 当时推荐入场价
    prior_stop: float       # 当时止损价
    prior_score: float      # 当时最高分 BUY 策略分数
    prior_strategy: str     # 当时主推策略缩写
    today_price: float      # 今日收盘价
    today_signal: str       # 今日最高分策略的信号（UNKNOWN 表示无数据）
    today_score: float      # 今日最高分策略的分数
    today_composite: float  # 今日综合得分（来自 Ranker candidates，0 表示未进入候选）
    price_change_pct: float # (today_price - prior_entry) / prior_entry * 100
    status: str             # 状态枚举常量
    verdict: str            # 中文一句话判断


class RetrospectiveAnalyzer:
    def __init__(self, db, config: dict):
        self.db = db
        self.buy_threshold = config.get("single_strategy_candidate", 70)
        self.default_stop_pct = config.get("default_stop_pct", 0.05)
        self.min_buy_count = config.get("min_buy_count", 2)  # 与 Ranker 保持一致
        # 每日回顾候选上限：与 Ranker max_daily_candidates 保持一致，避免展示
        # 日报中从未出现过的股票（Ranker 有行业上限+排名截断，这里用分数截断近似）
        self.max_candidates = config.get("max_daily_candidates", 7)

    def _get_prior_trading_dates(self, run_date: str, n: int) -> list[str]:
        """返回 run_date 前 n 个交易日日期列表 [1日前, 2日前, ..., n日前]"""
        ts = pd.Timestamp(run_date)
        return [(ts - BDay(i)).strftime("%Y-%m-%d") for i in range(1, n + 1)]

    def _determine_status(
        self,
        today_price: float,
        today_signal: str,
        today_score: float,
        prior_entry: float,
        prior_stop: float,
        is_in_portfolio: bool,
        today_composite: float = 0.0,
    ) -> tuple[str, str]:
        """按优先链判断状态，返回 (status, verdict)

        优先链（严格顺序）：
        1. ENTERED（最优先）
        2. FLIPPED（today_signal == "SELL"，UNKNOWN 跳过）
        3. STOPPED（today_price < prior_stop）
        4. WEAKENED（today_signal == "NEUTRAL"，UNKNOWN 跳过）
        5. MISSED（涨幅 > missed_pct，动态阈值）
        6. CAUTION（涨幅 > caution_pct，动态阈值）
        7. VALID（兜底）
        """
        pct = (today_price - prior_entry) / prior_entry * 100

        if is_in_portfolio:
            return STATUS_ENTERED, "已持仓，继续跟踪止盈止损"
        if today_signal == "SELL":
            return STATUS_FLIPPED, "信号翻转为SELL，立即放弃"
        if prior_stop is not None and prior_stop < prior_entry and today_price < prior_stop:
            return STATUS_STOPPED, f"已跌破当时止损价${prior_stop:.2f}，信号失效"
        if today_signal == "NEUTRAL":
            return STATUS_WEAKENED, "信号减弱至NEUTRAL，放弃等待"

        # 动态阈值：以止损距离为基准
        if prior_stop is not None and prior_stop > 0 and prior_entry is not None and prior_entry > 0:
            stop_dist_pct = (prior_entry - prior_stop) / prior_entry
        else:
            stop_dist_pct = 0.05  # 默认 5%

        caution_pct = max(stop_dist_pct * 100, 2.0)   # 至少 2%
        missed_pct = max(stop_dist_pct * 200, 7.0)    # 至少 7%

        if pct > missed_pct:
            return STATUS_MISSED, f"涨幅{pct:.1f}%已超{missed_pct:.0f}%，错过最佳入场，放弃"
        if pct > caution_pct:
            return STATUS_CAUTION, f"涨幅{pct:.1f}%偏高（止损距{stop_dist_pct:.1%}），追高需谨慎"
        # VALID（兜底）
        score_display = f"综合{today_composite:.0f}分" if today_composite > 0 else f"策略{today_score:.0f}分"
        if today_signal == "UNKNOWN":
            verdict = f"今日无评分数据，价格{pct:+.1f}%，请结合其他信息判断"
        elif pct < 0:
            verdict = f"价格{pct:.1f}%更便宜，信号仍BUY({score_display})，可考虑入场"
        else:
            verdict = f"信号仍BUY({score_display})，价格{pct:+.1f}%，可考虑入场"
        return STATUS_VALID, verdict

    def analyze(
        self,
        run_date: str,
        today_prices: dict[str, float],
        today_scores: dict[str, dict],
        open_positions: list[dict],
        today_composite_scores: dict[str, float] | None = None,
    ) -> list[RetrospectiveItem]:
        """分析过去 1-5 个交易日的未买入候选，返回 RetrospectiveItem 列表

        去重：同一 symbol 保留 days_ago 最小（最近）的记录。
        today_composite_scores: {symbol: composite_score}，来自当日 Ranker candidates。
        """
        prior_dates = self._get_prior_trading_dates(run_date, 5)
        composite_map = today_composite_scores or {}
        in_portfolio = {p["symbol"] for p in open_positions}
        seen: dict[str, RetrospectiveItem] = {}

        for days_ago, prior_date in enumerate(prior_dates, start=1):
            raw_scores = self.db.get_daily_scores(prior_date)
            if not raw_scores:
                continue
            candidates = self._reconstruct_prior_candidates(raw_scores)
            for symbol, prior_entry, prior_stop, prior_score, prior_strategy in candidates:
                if symbol in seen:
                    continue  # 已有更近记录
                today_price = today_prices.get(symbol)
                if today_price is None:
                    logger.debug(f"[Retrospective] {symbol} 无今日价格数据，跳过")
                    continue
                today_signal, today_score = self._get_today_signal(symbol, today_scores)
                today_composite = composite_map.get(symbol, 0.0)
                price_change_pct = (today_price - prior_entry) / prior_entry * 100
                is_in_portfolio = symbol in in_portfolio
                status, verdict = self._determine_status(
                    today_price=today_price,
                    today_signal=today_signal,
                    today_score=today_score,
                    prior_entry=prior_entry,
                    prior_stop=prior_stop,
                    is_in_portfolio=is_in_portfolio,
                    today_composite=today_composite,
                )
                seen[symbol] = RetrospectiveItem(
                    symbol=symbol,
                    days_ago=days_ago,
                    prior_date=prior_date,
                    prior_entry=prior_entry,
                    prior_stop=prior_stop,
                    prior_score=prior_score,
                    prior_strategy=prior_strategy,
                    today_price=today_price,
                    today_signal=today_signal,
                    today_score=today_score,
                    today_composite=today_composite,
                    price_change_pct=price_change_pct,
                    status=status,
                    verdict=verdict,
                )
        return list(seen.values())

    def _reconstruct_prior_candidates(
        self, raw_scores: list[dict]
    ) -> list[tuple[str, float, float, float, str]]:
        """从历史评分重建 BUY 候选（仅主策略，需≥min_buy_count 策略同时 BUY）。

        返回 [(symbol, entry, stop, score, abbr), ...]

        过滤规则与 Ranker 对齐：
        1. 只看 MAIN_STRATS（排除 j2_signal / n2m3_signal 等辅助策略）
        2. 资格门槛：至少 min_buy_count 个主策略 signal="BUY"（不限分数，与 Ranker 一致）
        3. 入场价选取：优先选分数最高且有 entry_price 的 BUY 策略
        4. 综合分近似：best_score（与 Ranker 的 composite 近似，误差可接受）
        """
        # all_buys：所有主策略 BUY 信号（用于资格判断，不设分数门槛，对齐 Ranker buy_count）
        all_buys: dict[str, list[dict]] = defaultdict(list)
        for row in raw_scores:
            if row.get("strategy") not in MAIN_STRATS:
                continue
            if row.get("signal") == "BUY":
                all_buys[row["symbol"]].append(row)

        results = []
        for symbol, rows in all_buys.items():
            if len(rows) < self.min_buy_count:
                continue  # 未满足多策略共振要求（与 Ranker buy_count 门槛一致）

            # 按分数降序，优先取有 entry_price 的行作为入场参考
            rows.sort(key=lambda r: r.get("score") or 0, reverse=True)
            best = None
            for row in rows:
                if row.get("entry_price") is not None:
                    best = row
                    break
            if best is None:
                continue

            entry_price = best["entry_price"]
            stop_loss = best.get("stop_loss")
            if stop_loss is None:
                stop_loss = entry_price * (1.0 - self.default_stop_pct)
            abbr = STRATEGY_ABBR.get(best["strategy"], best["strategy"])
            best_score = best.get("score") or 0.0
            results.append((symbol, entry_price, stop_loss, best_score, abbr))

        # 按最高策略分数降序，截断到 max_candidates，与日报 Ranker 展示数量对齐
        results.sort(key=lambda x: x[3], reverse=True)
        return results[: self.max_candidates]

    def _get_today_signal(
        self, symbol: str, today_scores: dict
    ) -> tuple[str, float]:
        """获取今日最高分策略的信号，无数据时返回 UNKNOWN"""
        sym_scores = today_scores.get(symbol)
        if not sym_scores:
            return "UNKNOWN", 0.0
        best_score = 0.0
        best_signal = "NEUTRAL"
        for result in sym_scores.values():
            if hasattr(result, "score"):
                score = result.score or 0.0
                signal = result.signal
            elif isinstance(result, dict):
                score = result.get("score") or 0.0
                signal = result.get("signal", "NEUTRAL")
            else:
                continue
            if score > best_score:
                best_score = score
                best_signal = signal
        return best_signal, best_score
