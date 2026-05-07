"""tests/test_dynamic_scanner_active.py — 活跃股探测测试（get_top_active_by_volume）"""
from __future__ import annotations

from unittest.mock import patch

import pandas as pd
import pytest

from advisory.universe.dynamic_scanner import DynamicScanner


# ── Mock helper ──────────────────────────────────────────────────────────────

def _make_mock_download(volume_map: dict[str, int]) -> callable:
    """
    生成 mock yf.download，返回 yfinance 2.x 格式的 MultiIndex DataFrame。
    volume_map: {symbol: volume}（最新交易日成交量）
    """
    def _mock(tickers, **kwargs):
        if not tickers:
            return pd.DataFrame()
        syms = tickers if isinstance(tickers, list) else [s.strip() for s in tickers.split()]
        dates = pd.date_range("2025-04-09", periods=2, freq="B")

        vol_data = {sym: [int(volume_map.get(sym, 0) * 0.9), volume_map.get(sym, 0)]
                    for sym in syms}
        vol_df = pd.DataFrame(vol_data, index=dates)
        # 构造 (field, ticker) MultiIndex
        combined = pd.concat({"Volume": vol_df}, axis=1)
        return combined

    return _mock


# 测试数据：三只股票，成交量 A > B > C
VOLUME_MAP = {
    "SYM_A": 2_000_000,   # 最高成交量
    "SYM_B": 1_000_000,
    "SYM_C":   500_000,   # 最低成交量
}


class TestGetTopActiveByVolume:
    def setup_method(self):
        self.scanner = DynamicScanner()

    def test_returns_list(self):
        mock_dl = _make_mock_download(VOLUME_MAP)
        with patch.object(self.scanner, "get_scan_universe", return_value=list(VOLUME_MAP)):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=mock_dl):
                result = self.scanner.get_top_active_by_volume(n=2, pool=set())
        assert isinstance(result, list)

    def test_respects_n_limit(self):
        mock_dl = _make_mock_download(VOLUME_MAP)
        with patch.object(self.scanner, "get_scan_universe", return_value=list(VOLUME_MAP)):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=mock_dl):
                result = self.scanner.get_top_active_by_volume(n=2, pool=set())
        assert len(result) <= 2

    def test_highest_volume_first(self):
        """SYM_A 成交量最高，应排第一"""
        mock_dl = _make_mock_download(VOLUME_MAP)
        with patch.object(self.scanner, "get_scan_universe", return_value=list(VOLUME_MAP)):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=mock_dl):
                result = self.scanner.get_top_active_by_volume(n=3, pool=set())
        assert len(result) > 0
        assert result[0] == "SYM_A"

    def test_all_in_pool_returns_empty(self):
        """若全市场 Top-N 都已在池里，应返回 []，不再新增股票"""
        mock_dl = _make_mock_download(VOLUME_MAP)
        all_in_pool = set(VOLUME_MAP.keys())
        with patch.object(self.scanner, "get_scan_universe", return_value=list(VOLUME_MAP)):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=mock_dl):
                result = self.scanner.get_top_active_by_volume(n=3, pool=all_in_pool)
        assert result == [], "若 Top-N 都在池里，不应返回任何新股（防止无限膨胀）"

    def test_partial_pool_returns_missing(self):
        """池里已有 Top-1（SYM_A），应只返回 SYM_B、SYM_C"""
        mock_dl = _make_mock_download(VOLUME_MAP)
        with patch.object(self.scanner, "get_scan_universe", return_value=list(VOLUME_MAP)):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=mock_dl):
                result = self.scanner.get_top_active_by_volume(n=3, pool={"SYM_A"})
        assert "SYM_A" not in result
        assert result[0] == "SYM_B"

    def test_get_scan_universe_failure_returns_empty(self):
        with patch.object(self.scanner, "get_scan_universe", return_value=[]):
            result = self.scanner.get_top_active_by_volume(n=5, pool=set())
        assert result == []

    def test_download_failure_returns_empty(self):
        with patch.object(self.scanner, "get_scan_universe", return_value=["SYM_A"]):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=Exception("网络错误")):
                result = self.scanner.get_top_active_by_volume(n=5, pool=set())
        assert result == []

    def test_backward_compat_alias(self):
        """get_top_active_by_turnover 应作为别名继续可用"""
        mock_dl = _make_mock_download(VOLUME_MAP)
        with patch.object(self.scanner, "get_scan_universe", return_value=list(VOLUME_MAP)):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=mock_dl):
                result = self.scanner.get_top_active_by_turnover(n=2, exclude=set())
        assert isinstance(result, list)
        assert len(result) <= 2
