"""tests/test_pool_manager_auto_add.py — 自动加入股票池测试"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from advisory.universe.pool_manager import PoolManager, YFINANCE_SECTOR_MAP, CHINESE_TO_YAML_SECTOR

MINIMAL_YAML = """\
core_pool:
  tech:
    - AAPL, MSFT
  financials:
    - JPM
nasdaq100_fill: true
"""


def _make_pm() -> PoolManager:
    cfg = {"removal_watch_days": 90, "removal_candidate_days": 180}
    return PoolManager(MagicMock(), cfg)


class TestAutoAddToYaml:
    def test_new_symbol_added(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = _make_pm()
        updater = MagicMock()

        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {"sector": "Technology"}
            added = pm.auto_add_to_yaml(["NVDA"], str(yaml_path), updater)

        assert "NVDA" in added
        config = yaml.safe_load(yaml_path.read_text())
        all_syms = []
        for items in config["core_pool"].values():
            if isinstance(items, list):
                for line in items:
                    if isinstance(line, str):
                        all_syms.extend([s.strip() for s in line.split(",")])
        assert "NVDA" in all_syms

    def test_existing_symbol_skipped(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = _make_pm()
        updater = MagicMock()

        with patch("yfinance.Ticker"):
            added = pm.auto_add_to_yaml(["AAPL"], str(yaml_path), updater)

        assert "AAPL" not in added
        # updater 不应被调用
        updater.update.assert_not_called()

    def test_idempotent_double_call(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = _make_pm()
        updater = MagicMock()

        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {"sector": "Technology"}
            pm.auto_add_to_yaml(["TSLA"], str(yaml_path), updater)
            pm.auto_add_to_yaml(["TSLA"], str(yaml_path), updater)  # 第二次

        config = yaml.safe_load(yaml_path.read_text())
        all_syms = []
        for items in config["core_pool"].values():
            if isinstance(items, list):
                for item in items:
                    if isinstance(item, str):
                        all_syms.extend([s.strip() for s in item.split(",")])
        assert all_syms.count("TSLA") == 1

    def test_sector_mapping_technology(self):
        assert YFINANCE_SECTOR_MAP.get("Technology") == "科技"
        assert CHINESE_TO_YAML_SECTOR.get("科技") == "tech"

    def test_sector_mapping_communication_services(self):
        """Communication Services（META/GOOGL）应映射到科技"""
        assert YFINANCE_SECTOR_MAP.get("Communication Services") == "科技"

    def test_unknown_sector_fallback(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = _make_pm()
        updater = MagicMock()

        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {}  # 无 sector 字段
            added = pm.auto_add_to_yaml(["UNKNOWN1"], str(yaml_path), updater)

        assert "UNKNOWN1" in added

    def test_updater_called_for_new_symbol(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = _make_pm()
        updater = MagicMock()

        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {"sector": "Healthcare"}
            pm.auto_add_to_yaml(["ABBV"], str(yaml_path), updater)

        updater.update.assert_called_once_with(["ABBV"])

    def test_yfinance_info_failure_fallback_to_other(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = _make_pm()
        updater = MagicMock()

        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = property(lambda s: (_ for _ in ()).throw(Exception("API失败")))
            # Simpler: make .info raise
            mock_ticker.side_effect = Exception("API失败")
            added = pm.auto_add_to_yaml(["FAILSYM"], str(yaml_path), updater)

        # 即使失败也应正常加入（归入其他）
        assert "FAILSYM" in added
