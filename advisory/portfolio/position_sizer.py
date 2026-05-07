"""
advisory/portfolio/position_sizer.py — 固定风险仓位计算

根据止损距离反推仓位大小，确保每笔交易风险 = 账户权益 × risk_pct。
"""
from __future__ import annotations

import math


class PositionSizer:
    def __init__(self, risk_pct: float = 0.015, max_position_pct: float = 0.10):
        self.risk_pct = risk_pct
        self.max_position_pct = max_position_pct

    def calculate(
        self, equity: float, entry_price: float, stop_loss: float
    ) -> dict:
        """
        计算仓位大小。

        返回:
            shares: 建议股数
            position_value: 持仓市值
            risk_amount: 实际风险金额
            capped: 是否被 max_position_pct 限制
        """
        risk_per_share = entry_price - stop_loss
        if risk_per_share <= 0:
            return {"shares": 0, "position_value": 0, "risk_amount": 0, "capped": False}

        risk_budget = equity * self.risk_pct
        shares = math.floor(risk_budget / risk_per_share)
        position_value = shares * entry_price
        max_value = equity * self.max_position_pct
        capped = False

        if position_value > max_value:
            shares = math.floor(max_value / entry_price)
            position_value = shares * entry_price
            capped = True

        return {
            "shares": shares,
            "position_value": position_value,
            "risk_amount": shares * risk_per_share,
            "capped": capped,
        }
