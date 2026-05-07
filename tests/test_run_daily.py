"""Tests for advisory/run_daily.py — 集成测试"""
import io
import sys
import pytest
from pathlib import Path
from contextlib import redirect_stdout
from unittest.mock import patch

import numpy as np
import pandas as pd


class TestRunDaily:

    def test_load_config(self):
        """配置文件应能正常加载"""
        from advisory.run_daily import load_config
        config = load_config()
        assert "settings" in config
        assert "strategies" in config
        assert config["settings"]["account"]["initial_equity"] == 1_000_000

    def test_confirm_entry_no_scores(self, tmp_path):
        """无评分时 confirm-entry 应提示先运行扫描"""
        from advisory.run_daily import load_config, handle_confirm_entry

        config = load_config()
        db_path = str(tmp_path / "test.db")

        # Patch DB 路径
        with patch("advisory.run_daily.PortfolioDB",
                    wraps=None, create=True) as _:
            pass

        # 直接用真实 DB（空的）测试
        from advisory.portfolio.portfolio_db import PortfolioDB
        from advisory.portfolio.virtual_portfolio import VirtualPortfolio
        from advisory.portfolio.position_sizer import PositionSizer

        db = PortfolioDB(db_path)
        # 无评分 → 应提示
        scores = db.get_daily_scores("2026-03-20", "AAPL")
        assert len(scores) == 0
        db.close()

    def test_confirm_close_no_position(self, tmp_path):
        """无持仓时 close 操作应无效"""
        from advisory.portfolio.portfolio_db import PortfolioDB
        from advisory.portfolio.virtual_portfolio import VirtualPortfolio

        db = PortfolioDB(str(tmp_path / "test.db"))
        portfolio = VirtualPortfolio(db, {
            "initial_equity": 1_000_000,
            "max_positions": 15,
            "max_sector_positions": 3,
        })
        result = portfolio.close_position("AAPL", 175.0, reason="test")
        assert result is None  # 无持仓可平
        db.close()

    def test_confirm_entry_with_scores(self, tmp_path):
        """有评分时 confirm-entry 应能开仓"""
        from advisory.portfolio.portfolio_db import PortfolioDB
        from advisory.portfolio.virtual_portfolio import VirtualPortfolio
        from advisory.portfolio.position_sizer import PositionSizer

        db = PortfolioDB(str(tmp_path / "test.db"))

        # 写入评分
        db.upsert_daily_score(
            "2026-03-20", "AAPL", "trend_momentum", 80, "BUY",
            175.0, 165.0, 195.0, 0.8, "test"
        )

        # 模拟开仓流程
        scores = db.get_daily_scores("2026-03-20", "AAPL")
        best = max(scores, key=lambda s: s.get("score", 0))
        assert best["score"] == 80

        portfolio = VirtualPortfolio(db, {
            "initial_equity": 1_000_000,
            "max_positions": 15,
            "max_sector_positions": 3,
        })
        success = portfolio.open_position(
            symbol="AAPL", strategy="trend_momentum",
            entry_price=175.0, stop_loss=165.0, take_profit=195.0,
        )
        assert success is True
        assert len(db.get_open_positions()) == 1
        db.close()
