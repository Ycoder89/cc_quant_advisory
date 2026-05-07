"""
advisory/universe/pool_manager.py — 股票池动态管理

规则：
  淘汰：连续 N 天无 BUY 信号 + RS < SPY → 观察 → 候选淘汰（需人工确认）
  纳入：DynamicScanner 连续发现 M 次 → 观察池 → 正式池（30 天评分后）
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd
import yaml

logger = logging.getLogger(__name__)


# yfinance sector → 中文行业
YFINANCE_SECTOR_MAP: dict[str, str] = {
    "Technology":             "科技",
    "Semiconductors":         "半导体",
    "Financial Services":     "金融",
    "Healthcare":             "医疗",
    "Energy":                 "能源",
    "Consumer Cyclical":      "消费",
    "Consumer Defensive":     "消费",
    "Industrials":            "工业",
    "Communication Services": "科技",   # META/GOOGL/NFLX
    "Real Estate":            "其他",
    "Utilities":              "其他",
    "Basic Materials":        "其他",
}

# 中文行业 → universe.yaml 中的 key
CHINESE_TO_YAML_SECTOR: dict[str, str] = {
    "科技":   "tech",
    "半导体": "semiconductors",
    "金融":   "financials",
    "医疗":   "healthcare",
    "能源":   "energy",
    "消费":   "consumer",
    "工业":   "industrials",
    "其他":   "alternatives",
}


class PoolManager:
    """股票池动态管理"""

    def __init__(self, db, config: dict):
        self.db = db
        self.removal_watch_days = config.get("removal_watch_days", 90)
        self.removal_candidate_days = config.get("removal_candidate_days", 180)
        self.addition_discovery_count = config.get("addition_discovery_count", 3)
        self.addition_observe_days = config.get("addition_observe_days", 30)

    def evaluate_removals(
        self, symbols: list[str], spy_data: pd.DataFrame
    ) -> list[dict]:
        """评估淘汰候选"""
        results = []
        cutoff = (datetime.now() - timedelta(days=self.removal_candidate_days)).strftime("%Y-%m-%d")
        for symbol in symbols:
            scores = self.db.get_scores_history(start_date=cutoff, symbol=symbol)
            if not scores:
                continue

            # 查找最近 BUY 信号
            buy_dates = [s["date"] for s in scores if s.get("signal") == "BUY"]
            if buy_dates:
                last_buy = max(buy_dates)
                days_since_buy = (datetime.now() - datetime.strptime(last_buy, "%Y-%m-%d")).days
            else:
                # 用最早评分日期估算实际观察天数（避免系统刚启动就显示"181天"）
                earliest = min(s["date"] for s in scores)
                days_since_buy = (datetime.now() - datetime.strptime(earliest, "%Y-%m-%d")).days

            if days_since_buy >= self.removal_candidate_days:
                results.append({
                    "symbol": symbol,
                    "status": "candidate_removal",
                    "reason": f"连续 {days_since_buy} 天无 BUY 信号",
                    "last_buy_date": max(buy_dates) if buy_dates else "N/A",
                })
            elif days_since_buy >= self.removal_watch_days:
                results.append({
                    "symbol": symbol,
                    "status": "watch",
                    "reason": f"连续 {days_since_buy} 天无 BUY 信号",
                    "last_buy_date": max(buy_dates) if buy_dates else "N/A",
                })

        logger.info(f"[PoolManager] 淘汰评估: {len(results)} 只标记")
        return results

    def evaluate_additions(self) -> list[dict]:
        """评估纳入候选"""
        discoveries = self.db.get_discovery_log()
        if not discoveries:
            return []

        # 按 symbol 计数
        symbol_counts: dict[str, list[str]] = {}
        for d in discoveries:
            sym = d["symbol"]
            symbol_counts.setdefault(sym, []).append(d["date"])

        results = []
        for symbol, dates in symbol_counts.items():
            if len(dates) >= self.addition_discovery_count:
                results.append({
                    "symbol": symbol,
                    "status": "watch",
                    "reason": f"连续发现 {len(dates)} 次",
                    "first_seen": min(dates),
                    "score_days": 0,
                })

        logger.info(f"[PoolManager] 纳入评估: {len(results)} 只候选")
        return results

    def auto_add_to_yaml(
        self,
        new_symbols: list[str],
        yaml_path: str,
        updater,
    ) -> list[str]:
        """
        将新股票自动写入 universe.yaml 并下载历史数据。

        Args:
            new_symbols: 候选新增 symbol 列表
            yaml_path:   universe.yaml 的完整路径
            updater:     DataUpdater 实例（用于下载历史数据）

        Returns:
            实际新增的 symbol 列表（已在池中的跳过）
        """
        import yfinance as yf
        from advisory.universe.core_pool import normalize_symbol

        path = Path(yaml_path)
        with open(path, encoding="utf-8") as f:
            config = yaml.safe_load(f)

        # 收集已有 symbol 集合
        existing: set[str] = set()
        for sector_items in config.get("core_pool", {}).values():
            if not isinstance(sector_items, list):
                continue
            for line in sector_items:
                if not isinstance(line, str):
                    continue
                for sym in line.split(","):
                    existing.add(normalize_symbol(sym.strip()))

        added: list[str] = []
        for sym in new_symbols:
            norm = normalize_symbol(sym)
            if norm in existing:
                logger.info(f"[PoolManager] {sym} 已在股票池，跳过")
                continue

            # 行业映射
            try:
                info = yf.Ticker(sym).info
                yf_sector = info.get("sector", "")
                chinese_sector = YFINANCE_SECTOR_MAP.get(yf_sector, "其他")
            except Exception as e:
                logger.warning(f"[PoolManager] {sym} 获取行业失败，归入其他: {e}")
                chinese_sector = "其他"

            yaml_sector = CHINESE_TO_YAML_SECTOR.get(chinese_sector, "alternatives")

            # 确保 sector key 存在
            if yaml_sector not in config["core_pool"]:
                config["core_pool"][yaml_sector] = []

            config["core_pool"][yaml_sector].append(sym)
            existing.add(norm)
            added.append(sym)
            logger.info(f"[PoolManager] 自动加入: {sym} → {yaml_sector}（{chinese_sector}）")

            # 下载历史数据
            try:
                updater.update([sym])
            except Exception as e:
                logger.warning(f"[PoolManager] {sym} 历史数据下载失败: {e}")

        if added:
            with open(path, "w", encoding="utf-8") as f:
                yaml.dump(config, f, allow_unicode=True, default_flow_style=False,
                          sort_keys=False)
            logger.info(f"[PoolManager] universe.yaml 已更新，新增: {added}")

        return added
