"""
advisory/portfolio/virtual_portfolio.py — 虚拟持仓管理

管理虚拟 $1M 账户的持仓状态，包括开仓/平仓/减仓/每日检查。
不连接任何经纪商，仅用于记录和跟踪。
"""
from __future__ import annotations

import logging
from datetime import date

from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.portfolio.position_sizer import PositionSizer

logger = logging.getLogger(__name__)


class VirtualPortfolio:
    """虚拟持仓管理器"""

    def __init__(self, db: PortfolioDB, config: dict):
        self.db = db
        self.config = config
        self.sizer = PositionSizer(
            risk_pct=config.get("risk_per_trade", 0.015),
            max_position_pct=config.get("max_position_pct", 0.10),
        )
        self._max_positions = config.get("max_positions", 15)
        self._max_sector = config.get("max_sector_positions", 3)
        self._initial_equity = config.get("initial_equity", 1_000_000)

    def get_cash(self) -> float:
        """计算当前可用现金"""
        equity_hist = self.db.get_equity_history()
        if equity_hist:
            return equity_hist[-1]["cash"]
        # 初始状态：全部是现金
        open_positions = self.db.get_open_positions()
        invested = sum(p["shares"] * p["entry_price"] for p in open_positions)
        return self._initial_equity - invested

    def open_position(
        self, symbol: str, strategy: str, entry_price: float,
        stop_loss: float, take_profit: float, sector: str = "",
        notes: str = "", run_date: str | None = None,
    ) -> bool:
        """开仓。返回 True 表示成功。"""
        open_positions = self.db.get_open_positions()

        # 检查最大持仓数
        if len(open_positions) >= self._max_positions:
            logger.warning(f"[VirtualPortfolio] 拒绝开仓 {symbol}: 已达最大持仓数 {self._max_positions}")
            return False

        # 检查同行业限制
        if sector:
            same_sector = sum(1 for p in open_positions if p.get("notes", "").startswith(f"[{sector}]"))
            if same_sector >= self._max_sector:
                logger.warning(f"[VirtualPortfolio] 拒绝开仓 {symbol}: 同行业 {sector} 已达 {self._max_sector} 只")
                return False

        # 检查是否已持有
        for p in open_positions:
            if p["symbol"] == symbol:
                logger.warning(f"[VirtualPortfolio] 拒绝开仓 {symbol}: 已持有")
                return False

        # 计算仓位
        equity = self._get_total_equity(open_positions)
        sizing = self.sizer.calculate(equity, entry_price, stop_loss)
        if sizing["shares"] == 0:
            logger.warning(f"[VirtualPortfolio] 拒绝开仓 {symbol}: 计算仓位为 0")
            return False

        entry_date = run_date or date.today().isoformat()
        notes_with_sector = f"[{sector}] {notes}" if sector else notes

        pos_id = self.db.insert_position(
            symbol=symbol, strategy=strategy, entry_date=entry_date,
            entry_price=entry_price, initial_shares=sizing["shares"],
            shares=sizing["shares"], stop_loss=stop_loss,
            take_profit=take_profit, notes=notes_with_sector,
        )
        self.db.insert_trade_log(
            date=entry_date, symbol=symbol, action="ENTRY",
            price=entry_price, shares=sizing["shares"],
            strategy=strategy, reason=notes,
        )
        logger.info(f"[VirtualPortfolio] 开仓 {symbol}: {sizing['shares']}股 @ {entry_price}, "
                     f"止损={stop_loss}, 止盈={take_profit}")
        return True

    def close_position(
        self, symbol: str, exit_price: float, reason: str = "",
        run_date: str | None = None,
    ) -> dict | None:
        """平仓。返回 realized_pnl 信息。"""
        positions = self.db.get_open_positions()
        pos = next((p for p in positions if p["symbol"] == symbol), None)
        if not pos:
            # 也检查 PENDING_CLOSE
            pending = self.db.get_positions_by_status("PENDING_CLOSE")
            pos = next((p for p in pending if p["symbol"] == symbol), None)
        if not pos:
            logger.warning(f"[VirtualPortfolio] 平仓失败 {symbol}: 未找到持仓")
            return None

        exit_date = run_date or date.today().isoformat()
        realized_pnl = (exit_price - pos["entry_price"]) * pos["shares"]

        self.db.close_position(pos["id"], exit_date, exit_price, realized_pnl)
        self.db.insert_trade_log(
            date=exit_date, symbol=symbol, action="EXIT",
            price=exit_price, shares=pos["shares"],
            strategy=pos["strategy"], reason=reason,
        )
        logger.info(f"[VirtualPortfolio] 平仓 {symbol}: {pos['shares']}股 @ {exit_price}, PnL={realized_pnl:.2f}")
        return {"symbol": symbol, "realized_pnl": realized_pnl, "shares": pos["shares"]}

    def trim_position(
        self, symbol: str, trim_shares: int, price: float,
        run_date: str | None = None,
    ) -> dict | None:
        """减仓。"""
        positions = self.db.get_open_positions()
        pos = next((p for p in positions if p["symbol"] == symbol), None)
        if not pos:
            return None

        if trim_shares >= pos["shares"]:
            return self.close_position(symbol, price, "trim_full", run_date)

        trim_date = run_date or date.today().isoformat()
        realized_pnl = (price - pos["entry_price"]) * trim_shares
        new_shares = pos["shares"] - trim_shares

        self.db.update_position_shares(pos["id"], new_shares)
        self.db.insert_trade_log(
            date=trim_date, symbol=symbol, action="TRIM",
            price=price, shares=trim_shares,
            strategy=pos["strategy"], reason=f"减仓 {trim_shares}股",
        )
        logger.info(f"[VirtualPortfolio] 减仓 {symbol}: -{trim_shares}股 @ {price}, 剩余{new_shares}股")
        return {"symbol": symbol, "realized_pnl": realized_pnl, "remaining_shares": new_shares}

    def update_prices(self, price_map: dict[str, float]):
        """批量更新持仓当前价格（用于计算未实现盈亏）。价格存储在内存中供 daily_check 使用。"""
        self._current_prices = price_map

    def daily_check(self, price_map: dict[str, float] | None = None) -> list[dict]:
        """
        每日检查所有持仓，返回需要行动的列表。

        返回: [{"symbol", "action", "reason", "details"}]
        action: "SELL" | "TRIM" | "MOVE_STOP" | "REVIEW"
        """
        if price_map:
            self._current_prices = price_map
        prices = getattr(self, "_current_prices", {})

        actions = []
        for pos in self.db.get_open_positions():
            symbol = pos["symbol"]
            current_price = prices.get(symbol)
            if current_price is None:
                continue

            entry = pos["entry_price"]
            stop = pos["stop_loss"]
            tp = pos["take_profit"]

            # 1. 止损检查
            if current_price <= stop:
                self.db.update_position_status(pos["id"], "PENDING_CLOSE")
                actions.append({
                    "symbol": symbol, "action": "SELL",
                    "reason": f"触及止损 ${stop:.2f}",
                    "details": {"current_price": current_price, "stop_loss": stop,
                                "pnl": (current_price - entry) * pos["shares"]},
                })
                continue

            # 2. 止盈检查
            if current_price >= tp:
                self.db.update_position_status(pos["id"], "PENDING_CLOSE")
                actions.append({
                    "symbol": symbol, "action": "SELL",
                    "reason": f"触及止盈 ${tp:.2f}",
                    "details": {"current_price": current_price, "take_profit": tp,
                                "pnl": (current_price - entry) * pos["shares"]},
                })
                continue

            # 计算 ATR 近似（用止盈/止损距离估算）
            atr_approx = (tp - entry) / 3.0 if tp > entry else (entry - stop)

            # 3. 盈利 > 3×ATR → 建议减仓
            profit_per_share = current_price - entry
            if atr_approx > 0 and profit_per_share > 3 * atr_approx:
                actions.append({
                    "symbol": symbol, "action": "TRIM",
                    "reason": f"盈利 > 3×ATR, 建议减半",
                    "details": {"current_price": current_price, "profit_pct": profit_per_share / entry * 100},
                })
            # 4. 盈利 > 2×ATR → 建议移动止损到成本价
            elif atr_approx > 0 and profit_per_share > 2 * atr_approx:
                if stop < entry:
                    actions.append({
                        "symbol": symbol, "action": "MOVE_STOP",
                        "reason": f"盈利 > 2×ATR, 建议移动止损至成本价 ${entry:.2f}",
                        "details": {"current_price": current_price, "new_stop": entry},
                    })

            # 5. 时间止损（通用 40 天检查，具体策略天数在 scorer 层处理）
            from datetime import datetime
            entry_date = datetime.strptime(pos["entry_date"], "%Y-%m-%d").date()
            hold_days = (date.today() - entry_date).days
            if hold_days > 40:
                actions.append({
                    "symbol": symbol, "action": "REVIEW",
                    "reason": f"持仓 {hold_days} 天，建议复查",
                    "details": {"hold_days": hold_days},
                })

        return actions

    def get_equity_snapshot(self, price_map: dict[str, float] | None = None) -> dict:
        """返回当前净值快照"""
        prices = price_map or getattr(self, "_current_prices", {})
        open_positions = self.db.get_open_positions()

        positions_value = 0
        for pos in open_positions:
            price = prices.get(pos["symbol"], pos["entry_price"])
            positions_value += pos["shares"] * price

        invested = sum(p["shares"] * p["entry_price"] for p in open_positions)
        cash = self._initial_equity - invested

        # 加上已实现盈亏
        closed = self.db.get_positions_by_status("CLOSED")
        realized_total = sum(p.get("realized_pnl", 0) or 0 for p in closed)
        cash += realized_total

        # 也加上 TRIM 的已实现盈亏
        trade_logs = self.db.get_trade_log()
        trim_pnl = 0
        for log in trade_logs:
            if log["action"] == "TRIM":
                # 需要找到对应的 entry_price
                pass  # TRIM PnL 已经在 trade_log 中，暂不重复计算

        total_equity = cash + positions_value
        unrealized_pnl = positions_value - invested

        return {
            "total_equity": total_equity,
            "cash": cash,
            "positions_value": positions_value,
            "unrealized_pnl": unrealized_pnl,
            "realized_pnl": realized_total,
            "num_positions": len(open_positions),
        }

    def get_open_positions(self) -> list[dict]:
        return self.db.get_open_positions()

    def _get_total_equity(self, open_positions: list[dict] | None = None) -> float:
        """计算当前总权益（用于仓位计算）"""
        if open_positions is None:
            open_positions = self.db.get_open_positions()
        invested = sum(p["shares"] * p["entry_price"] for p in open_positions)
        closed = self.db.get_positions_by_status("CLOSED")
        realized = sum(p.get("realized_pnl", 0) or 0 for p in closed)
        return self._initial_equity - invested + realized + invested  # ≈ initial + realized
