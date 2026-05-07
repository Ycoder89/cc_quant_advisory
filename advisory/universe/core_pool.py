"""
advisory/universe/core_pool.py — 核心股票池加载

从 universe.yaml 加载手动维护的股票池，可选补全纳指100成分股。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)

# 特殊符号映射：YAML 格式 → yfinance 格式
SYMBOL_MAP = {
    "BRK B": "BRK-B",
}
SYMBOL_MAP_REVERSE = {v: k for k, v in SYMBOL_MAP.items()}


@dataclass
class UniverseResult:
    symbols: list[str]
    sector_map: dict[str, str]       # symbol → sector
    source_map: dict[str, str] = field(default_factory=dict)  # symbol → "manual" | "nasdaq100"


def normalize_symbol(symbol: str) -> str:
    """将 YAML 中的符号转为 yfinance 格式"""
    s = symbol.strip()
    return SYMBOL_MAP.get(s, s)


def parse_symbol_line(line: str) -> list[str]:
    """解析逗号分隔的符号行"""
    return [normalize_symbol(s) for s in line.split(",") if s.strip()]


def load_universe(yaml_path: str) -> UniverseResult:
    """
    从 universe.yaml 加载股票池。

    返回:
        UniverseResult: 包含 symbols, sector_map, source_map
    """
    path = Path(yaml_path)
    with open(path) as f:
        config = yaml.safe_load(f)

    symbols = []
    sector_map = {}
    source_map = {}
    seen = set()

    core_pool = config.get("core_pool", {})
    for sector, lines in core_pool.items():
        if not isinstance(lines, list):
            continue
        for line in lines:
            for sym in parse_symbol_line(str(line)):
                if sym not in seen:
                    symbols.append(sym)
                    sector_map[sym] = sector
                    source_map[sym] = "manual"
                    seen.add(sym)

    # 纳指100补全
    if config.get("nasdaq100_fill", False):
        try:
            nasdaq_symbols = _get_nasdaq100_symbols()
            for sym in nasdaq_symbols:
                if sym not in seen:
                    symbols.append(sym)
                    sector_map[sym] = "nasdaq100"
                    source_map[sym] = "nasdaq100"
                    seen.add(sym)
            logger.info(f"[CorePool] 纳指100补全: 新增 {len(nasdaq_symbols) - len(seen.intersection(nasdaq_symbols))} 只")
        except Exception as e:
            logger.warning(f"[CorePool] 纳指100补全失败: {e}")

    logger.info(f"[CorePool] 加载完成: {len(symbols)} 只股票, {len(core_pool)} 个行业")
    return UniverseResult(symbols=symbols, sector_map=sector_map, source_map=source_map)


def _get_nasdaq100_symbols() -> list[str]:
    """通过 yfinance 获取纳指100成分股"""
    import yfinance as yf
    qqq = yf.Ticker("QQQ")
    holdings = qqq.funds_data.top_holdings
    if holdings is not None and not holdings.empty:
        return [str(sym) for sym in holdings.index.tolist()]
    # fallback: 硬编码前 20 只主要成分股
    return [
        "AAPL", "MSFT", "AMZN", "NVDA", "META", "GOOGL", "GOOG", "TSLA",
        "AVGO", "COST", "NFLX", "AMD", "ADBE", "PEP", "CSCO", "TMUS",
        "INTC", "INTU", "CMCSA", "TXN",
    ]
