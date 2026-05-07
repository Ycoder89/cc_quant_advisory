"""Tests for advisory/universe/pool_manager.py"""
import pytest
import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from unittest.mock import MagicMock

from advisory.universe.pool_manager import PoolManager


class TestEvaluateRemovals:

    def test_no_buy_90_days_marks_watch(self):
        """连续 90 天无 BUY → 标记观察"""
        db = MagicMock()
        # 模拟 90 天全 NEUTRAL
        scores = [{"date": f"2025-{m:02d}-{d:02d}", "signal": "NEUTRAL"}
                  for m in range(1, 4) for d in range(1, 29)]
        db.get_scores_history.return_value = scores

        config = {"removal_watch_days": 90, "removal_candidate_days": 180}
        pm = PoolManager(db, config)

        spy_data = pd.DataFrame({"close": np.linspace(500, 520, 100)},
                                index=pd.bdate_range("2025-01-01", periods=100))

        result = pm.evaluate_removals(["WEAK_STOCK"], spy_data)
        assert len(result) >= 1
        assert result[0]["status"] in ("watch", "candidate_removal")

    def test_active_stock_not_flagged(self):
        """有近期 BUY 信号的股票不被标记"""
        db = MagicMock()
        # 使用相对日期：10 天前有 BUY 信号，远未超过 watch 阈值
        recent_buy = (datetime.now() - timedelta(days=10)).strftime("%Y-%m-%d")
        scores = [{"date": recent_buy, "signal": "BUY"}]
        db.get_scores_history.return_value = scores

        config = {"removal_watch_days": 90, "removal_candidate_days": 180}
        pm = PoolManager(db, config)
        spy_data = pd.DataFrame({"close": [500]},
                                index=pd.to_datetime([datetime.now().strftime("%Y-%m-%d")]))

        result = pm.evaluate_removals(["ACTIVE_STOCK"], spy_data)
        assert len(result) == 0

    def test_empty_scores_not_flagged(self):
        """无评分历史的股票不被标记"""
        db = MagicMock()
        db.get_scores_history.return_value = []

        config = {"removal_watch_days": 90, "removal_candidate_days": 180}
        pm = PoolManager(db, config)
        spy_data = pd.DataFrame({"close": [500]},
                                index=pd.to_datetime(["2025-03-20"]))

        result = pm.evaluate_removals(["NO_HISTORY"], spy_data)
        assert len(result) == 0

    def test_candidate_removal_after_180_days(self):
        """连续 180 天无 BUY → candidate_removal"""
        db = MagicMock()
        # All NEUTRAL, no BUY at all
        scores = [{"date": f"2024-{m:02d}-{d:02d}", "signal": "NEUTRAL"}
                  for m in range(1, 7) for d in range(1, 29)]
        db.get_scores_history.return_value = scores

        config = {"removal_watch_days": 90, "removal_candidate_days": 180}
        pm = PoolManager(db, config)
        spy_data = pd.DataFrame({"close": [500]},
                                index=pd.to_datetime(["2025-03-20"]))

        result = pm.evaluate_removals(["VERY_WEAK"], spy_data)
        assert len(result) >= 1
        assert result[0]["status"] == "candidate_removal"


class TestEvaluateAdditions:

    def test_3_discoveries_enters_watch(self):
        """连续发现 3 次 → 进入观察池"""
        db = MagicMock()
        db.get_discovery_log.return_value = [
            {"symbol": "NEW1", "date": "2025-03-01"},
            {"symbol": "NEW1", "date": "2025-03-08"},
            {"symbol": "NEW1", "date": "2025-03-15"},
        ]

        config = {"addition_discovery_count": 3, "addition_observe_days": 30}
        pm = PoolManager(db, config)

        result = pm.evaluate_additions()
        assert len(result) >= 1
        assert result[0]["symbol"] == "NEW1"
        assert result[0]["status"] == "watch"

    def test_fewer_discoveries_not_added(self):
        """发现次数不足 → 不进入观察池"""
        db = MagicMock()
        db.get_discovery_log.return_value = [
            {"symbol": "NEW2", "date": "2025-03-01"},
            {"symbol": "NEW2", "date": "2025-03-08"},
        ]

        config = {"addition_discovery_count": 3, "addition_observe_days": 30}
        pm = PoolManager(db, config)

        result = pm.evaluate_additions()
        assert len(result) == 0

    def test_empty_discovery_log(self):
        """无发现记录 → 空结果"""
        db = MagicMock()
        db.get_discovery_log.return_value = []

        config = {"addition_discovery_count": 3}
        pm = PoolManager(db, config)

        result = pm.evaluate_additions()
        assert len(result) == 0

    def test_multiple_symbols_mixed(self):
        """多个标的混合：NEW1 够 3 次, NEW2 只有 2 次"""
        db = MagicMock()
        db.get_discovery_log.return_value = [
            {"symbol": "NEW1", "date": "2025-03-01"},
            {"symbol": "NEW1", "date": "2025-03-08"},
            {"symbol": "NEW1", "date": "2025-03-15"},
            {"symbol": "NEW2", "date": "2025-03-01"},
            {"symbol": "NEW2", "date": "2025-03-08"},
        ]

        config = {"addition_discovery_count": 3, "addition_observe_days": 30}
        pm = PoolManager(db, config)

        result = pm.evaluate_additions()
        symbols = [r["symbol"] for r in result]
        assert "NEW1" in symbols
        assert "NEW2" not in symbols
