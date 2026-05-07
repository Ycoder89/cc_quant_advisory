"""
advisory/scorers/base_scorer.py — 策略评分抽象基类

所有 Scorer 继承此类，实现 score() 方法。
评分范围 0-100，信号为 BUY/HOLD/SELL/NEUTRAL。
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass

import pandas as pd


@dataclass
class ScorerResult:
    """单只股票在单个策略下的评分结果"""
    symbol: str
    strategy: str
    score: float           # 0-100
    signal: str            # "BUY" | "HOLD" | "SELL" | "NEUTRAL"
    entry_price: float | None   # 实际买入价（收盘价）
    stop_loss: float | None
    take_profit: float | None
    confidence: float      # 0-1
    reason: str
    trigger_price: float | None = None  # 触发价（如MR策略的布林下轨）


class BaseScorer(ABC):
    """策略评分基类。子类实现 name 和 score 方法。"""

    def __init__(self, params: dict):
        self.params = params

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def score(
        self, symbol: str, daily_bars: pd.DataFrame,
        fundamentals: dict | None = None,
        market_regime: str | None = None,
    ) -> ScorerResult:
        """
        对单只股票评分。

        Args:
            symbol: 股票代码
            daily_bars: OHLCV DataFrame，列名 open/high/low/close/volume，按日期升序
            fundamentals: 基本面数据字典（可选）
            market_regime: 当前市场状态，如 TRENDING_UP/RANGING/HIGH_VOL/PANIC
        """
        ...

    def _neutral_result(self, symbol: str, reason: str = "") -> ScorerResult:
        return ScorerResult(
            symbol=symbol, strategy=self.name, score=0,
            signal="NEUTRAL", entry_price=None, stop_loss=None,
            take_profit=None, confidence=0, reason=reason,
        )
