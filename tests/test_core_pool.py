"""Tests for advisory/universe/core_pool.py"""
import os
import tempfile
from unittest.mock import patch, MagicMock

import yaml

from advisory.universe.core_pool import (
    load_universe, normalize_symbol, parse_symbol_line,
)


def _write_yaml(tmp_path, data):
    path = os.path.join(str(tmp_path), "test_universe.yaml")
    with open(path, "w") as f:
        yaml.dump(data, f)
    return path


def test_parse_symbol_line():
    symbols = parse_symbol_line("AAPL, MSFT, GOOGL")
    assert symbols == ["AAPL", "MSFT", "GOOGL"]


def test_symbol_normalization():
    assert normalize_symbol("BRK B") == "BRK-B"
    assert normalize_symbol("AAPL") == "AAPL"
    assert normalize_symbol(" MSFT ") == "MSFT"


def test_load_from_yaml(tmp_path):
    data = {
        "core_pool": {
            "tech": ["AAPL, MSFT, NVDA"],
            "healthcare": ["UNH, JNJ"],
        },
        "nasdaq100_fill": False,
    }
    path = _write_yaml(tmp_path, data)
    result = load_universe(path)
    assert len(result.symbols) == 5
    assert "AAPL" in result.symbols
    assert result.sector_map["UNH"] == "healthcare"
    assert result.source_map["AAPL"] == "manual"


def test_dedup(tmp_path):
    data = {
        "core_pool": {
            "tech": ["AAPL, MSFT"],
            "also_tech": ["AAPL, NVDA"],  # AAPL 重复
        },
        "nasdaq100_fill": False,
    }
    path = _write_yaml(tmp_path, data)
    result = load_universe(path)
    assert result.symbols.count("AAPL") == 1
    assert len(result.symbols) == 3


def test_brk_b_mapping(tmp_path):
    data = {
        "core_pool": {
            "financials": ["JPM, BRK B, GS"],
        },
        "nasdaq100_fill": False,
    }
    path = _write_yaml(tmp_path, data)
    result = load_universe(path)
    assert "BRK-B" in result.symbols
    assert "BRK B" not in result.symbols


def test_nasdaq100_fill(tmp_path):
    data = {
        "core_pool": {
            "tech": ["AAPL, MSFT"],
        },
        "nasdaq100_fill": True,
    }
    path = _write_yaml(tmp_path, data)
    mock_symbols = ["AAPL", "MSFT", "AMZN", "NVDA", "META"]
    with patch("advisory.universe.core_pool._get_nasdaq100_symbols", return_value=mock_symbols):
        result = load_universe(path)
    # AAPL, MSFT already in core, AMZN/NVDA/META added
    assert len(result.symbols) == 5
    assert result.source_map["AMZN"] == "nasdaq100"
    assert result.source_map["AAPL"] == "manual"


def test_get_sector_map(tmp_path):
    data = {
        "core_pool": {
            "tech": ["AAPL, MSFT"],
            "energy": ["XOM"],
        },
        "nasdaq100_fill": False,
    }
    path = _write_yaml(tmp_path, data)
    result = load_universe(path)
    assert result.sector_map["AAPL"] == "tech"
    assert result.sector_map["XOM"] == "energy"
