"""
advisory/scorers/ranker.py — 综合排序引擎

公式：composite = best_score * 0.5 + weighted_avg * 0.5
候选条件：composite ≥ 60 + 有BUY，或 单策略 ≥ 70 + BUY
"""
from __future__ import annotations

import logging
from advisory.scorers.base_scorer import ScorerResult

logger = logging.getLogger(__name__)


class Ranker:
    def __init__(self, weights: dict[str, float], config: dict):
        self.weights = weights
        self.config = config
        self.min_buy_count = config.get("min_buy_count", 1)
        self.regime_weights = config.get("regime_weights", {})

    def _get_effective_weights(self, regime: str | None) -> dict[str, float]:
        """根据市场状态返回调整后的权重（乘以倍率，然后归一化）"""
        if not regime or not self.regime_weights:
            return self.weights
        multipliers = self.regime_weights.get(regime, self.regime_weights.get("UNKNOWN", {}))
        if not multipliers:
            return self.weights
        adjusted = {
            name: self.weights.get(name, 0) * multipliers.get(name, 1.0)
            for name in self.weights
        }
        # 归一化到原始权重总和
        total_orig = sum(self.weights.values())
        total_adj = sum(adjusted.values())
        if total_adj == 0:
            return self.weights
        scale = total_orig / total_adj
        return {name: w * scale for name, w in adjusted.items()}

    def rank(
        self,
        all_scores: dict[str, dict[str, ScorerResult]],
        sector_map: dict[str, str],
        market_regime: str | None = None,
    ) -> list[dict]:
        """
        综合排序。
        all_scores: {symbol: {strategy_name: ScorerResult}}
        返回排序后的候选列表。
        """
        effective_weights = self._get_effective_weights(market_regime)
        candidates = []
        for symbol, strategy_scores in all_scores.items():
            result = self._compute_composite(symbol, strategy_scores, weights=effective_weights)
            result["sector"] = sector_map.get(symbol, "unknown")
            if self._qualifies(result):
                candidates.append(result)

        candidates.sort(key=lambda x: x["composite_score"], reverse=True)
        candidates = self._enforce_sector_limit(candidates)
        max_candidates = self.config.get("max_daily_candidates", 5)
        return candidates[:max_candidates]

    def _compute_composite(self, symbol: str, strategy_scores: dict[str, ScorerResult], weights: dict[str, float] | None = None) -> dict:
        """composite = best_score * 0.5 + weighted_avg * 0.5"""
        weights = weights or self.weights
        weighted_sum = 0.0
        total_weight = 0.0
        best_score = 0.0
        best_strategy = ""
        best_result: ScorerResult | None = None

        signals = {}

        for name, result in strategy_scores.items():
            weight = weights.get(name, 0)
            weighted_sum += result.score * weight
            total_weight += weight

            if result.score > best_score:
                best_score = result.score
                best_strategy = name
                best_result = result

            if result.signal in ("BUY", "SELL"):
                signals[name] = result.signal

        weighted_avg = weighted_sum / total_weight if total_weight > 0 else 0
        composite = best_score * 0.5 + weighted_avg * 0.5

        # 信号冲突检测
        has_buy = "BUY" in signals.values()
        has_sell = "SELL" in signals.values()
        conflict = has_buy and has_sell

        # 主信号 = 最高分策略的信号
        primary_signal = best_result.signal if best_result else "NEUTRAL"
        entry_price = best_result.entry_price if best_result else None
        trigger_price = best_result.trigger_price if best_result else None
        stop_loss = best_result.stop_loss if best_result else None
        take_profit = best_result.take_profit if best_result else None

        # 是否单策略强烈推荐
        single_buy = any(
            r.score >= self.config.get("single_strategy_candidate", 70) and r.signal == "BUY"
            for r in strategy_scores.values()
        )

        # 标签
        strong_composite = self.config.get("strong_recommend_composite", 80)
        strong_single = self.config.get("strong_recommend_single", 85)
        label = "候选"
        if composite >= strong_composite or best_score >= strong_single:
            label = "强烈推荐"
        elif single_buy and composite < self.config.get("min_composite_score", 60):
            label = "单策略推荐"

        # 统计 BUY 信号数量（共振指标）
        buy_count = sum(1 for s in signals.values() if s == "BUY")

        return {
            "symbol": symbol,
            "composite_score": round(composite, 1),
            "weighted_avg": round(weighted_avg, 1),
            "best_score": best_score,
            "best_strategy": best_strategy,
            "primary_signal": primary_signal,
            "primary_strategy": best_strategy,
            "entry_price": entry_price,
            "trigger_price": trigger_price,
            "stop_loss": stop_loss,
            "take_profit": take_profit,
            "conflict": conflict,
            "single_buy": single_buy,
            "buy_count": buy_count,
            "label": label,
            "strategy_details": {
                name: {"score": r.score, "signal": r.signal, "reason": r.reason}
                for name, r in strategy_scores.items()
            },
        }

    def _qualifies(self, result: dict) -> bool:
        """候选条件：需满足 min_buy_count 门槛，且 composite >= 60 + BUY，或 单策略 >= 70 + BUY。
        注：当 min_buy_count=2（默认）时，single_buy 路径（仅1策略BUY）永远不可达。"""
        # hard gate：BUY 信号数量不足时直接排除
        if result["buy_count"] < self.min_buy_count:
            return False
        min_composite = self.config.get("min_composite_score", 60)
        if result["composite_score"] >= min_composite and result["primary_signal"] == "BUY":
            return True
        if result["single_buy"]:
            return True
        return False

    def _enforce_sector_limit(self, candidates: list[dict]) -> list[dict]:
        """同行业最多 N 只"""
        max_per_sector = self.config.get("max_sector_positions", 3)
        sector_count: dict[str, int] = {}
        filtered = []
        for c in candidates:
            sector = c["sector"]
            count = sector_count.get(sector, 0)
            if count < max_per_sector:
                filtered.append(c)
                sector_count[sector] = count + 1
        return filtered
