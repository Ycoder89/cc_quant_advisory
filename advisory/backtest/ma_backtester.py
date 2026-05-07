"""
advisory/backtest/ma_backtester.py — 纯均线策略回测引擎

支持两种策略：
  J1: Moving Average Envelope（MA中线 ± 百分比 envelope）
      - 入场: 收盘价突破上轨（趋势动量确认）
      - 出场: 收盘价跌破中线
      - 止损: 入场价 - 2×ATR14
      - 止盈: 入场价 + 3×ATR14

  J2: EMA 8/21 交叉系统
      - 入场: EMA8 上穿 EMA21（金叉）
      - 出场: EMA8 下穿 EMA21（死叉）
      - 止损: 入场价 - 2×ATR14
      - 止盈: 入场价 + 3×ATR14

组合管理（与 AdvisoryBacktester 一致）：
  - 最大持仓数: 15
  - 单笔风险: 1.5% 净值
  - 单仓上限: 10% 净值
  - 市场过滤: SPY > SMA50 才允许新开仓
  - T日信号 → T+1日开盘执行
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from typing import Callable, Literal

import numpy as np
import pandas as pd

logger = logging.getLogger(__name__)

# 策略 ID 由 SIGNAL_REGISTRY 动态决定（保留 Literal 仅用于旧类型注解兼容）
Strategy = str


# ─── 参数 ────────────────────────────────────────────────────────────────────

J1_PARAMS = {
    "ma_period": 20,           # MA 中线周期
    "envelope_pct": 0.035,     # 上下轨偏移百分比（±3.5%）
    "sl_atr_mult": 2.0,        # 止损 = 入场价 - N×ATR
    "tp_atr_mult": 3.0,        # 止盈 = 入场价 + N×ATR
    "atr_period": 14,
    "min_bars": 30,            # 最少需要的 K 线数
}

J2_PARAMS = {
    "ema_fast": 8,
    "ema_slow": 21,
    "sl_atr_mult": 2.0,
    "tp_atr_mult": 3.0,
    "atr_period": 14,
    "min_bars": 30,
}


# ─── 辅助函数 ────────────────────────────────────────────────────────────────

def _atr(bars: pd.DataFrame, period: int = 14) -> pd.Series:
    """计算 ATR(period)"""
    h = bars["high"]
    l = bars["low"]
    c = bars["close"]
    prev_c = c.shift(1)
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    return tr.ewm(span=period, adjust=False).mean()


def signal_j1(bars: pd.DataFrame) -> dict | None:
    """
    J1 MA Envelope 信号计算。
    返回 {"signal": "BUY"/"SELL"/"HOLD", "entry", "sl", "tp"} 或 None
    """
    p = J1_PARAMS
    if len(bars) < p["min_bars"]:
        return None

    close = bars["close"]
    ma = close.rolling(p["ma_period"]).mean()
    upper = ma * (1 + p["envelope_pct"])
    atr = _atr(bars, p["atr_period"])

    cur_close = close.iloc[-1]
    prev_close = close.iloc[-2]
    cur_ma = ma.iloc[-1]
    cur_upper = upper.iloc[-1]
    prev_upper = upper.iloc[-2]
    cur_atr = atr.iloc[-1]

    if pd.isna(cur_ma) or pd.isna(cur_upper) or pd.isna(cur_atr) or cur_atr <= 0:
        return None

    # 入场: 收盘价上穿上轨（当天收于上轨之上，前一天收于上轨之下）
    if prev_close <= prev_upper and cur_close > cur_upper:
        sl = cur_close - p["sl_atr_mult"] * cur_atr
        tp = cur_close + p["tp_atr_mult"] * cur_atr
        return {"signal": "BUY", "entry": cur_close, "sl": sl, "tp": tp}

    # 出场: 收盘价跌破 MA 中线
    if cur_close < cur_ma:
        return {"signal": "SELL", "entry": cur_close, "sl": 0, "tp": 0}

    return {"signal": "HOLD", "entry": cur_close, "sl": 0, "tp": 0}


def signal_j2(bars: pd.DataFrame) -> dict | None:
    """
    J2 EMA8/21 交叉信号计算。
    返回 {"signal": "BUY"/"SELL"/"HOLD", "entry", "sl", "tp"} 或 None
    """
    p = J2_PARAMS
    if len(bars) < p["min_bars"]:
        return None

    close = bars["close"]
    ema_fast = close.ewm(span=p["ema_fast"], adjust=False).mean()
    ema_slow = close.ewm(span=p["ema_slow"], adjust=False).mean()
    atr = _atr(bars, p["atr_period"])

    cur_close = close.iloc[-1]
    cur_fast = ema_fast.iloc[-1]
    prev_fast = ema_fast.iloc[-2]
    cur_slow = ema_slow.iloc[-1]
    prev_slow = ema_slow.iloc[-2]
    cur_atr = atr.iloc[-1]

    if pd.isna(cur_fast) or pd.isna(cur_slow) or pd.isna(cur_atr) or cur_atr <= 0:
        return None

    # 金叉: EMA8 上穿 EMA21
    if prev_fast <= prev_slow and cur_fast > cur_slow:
        sl = cur_close - p["sl_atr_mult"] * cur_atr
        tp = cur_close + p["tp_atr_mult"] * cur_atr
        return {"signal": "BUY", "entry": cur_close, "sl": sl, "tp": tp}

    # 死叉: EMA8 下穿 EMA21
    if prev_fast >= prev_slow and cur_fast < cur_slow:
        return {"signal": "SELL", "entry": cur_close, "sl": 0, "tp": 0}

    return {"signal": "HOLD", "entry": cur_close, "sl": 0, "tp": 0}


# ─── 信号注册表 ──────────────────────────────────────────────────────────────
# ND 系列从 nd_signals 批量导入；未来新增策略只需在此处或 nd_signals.py 注册

from advisory.backtest.nd_signals import ND_SIGNALS  # noqa: E402

SIGNAL_REGISTRY: dict[str, Callable] = {
    "J1": signal_j1,
    "J2": signal_j2,
    **ND_SIGNALS,
}


# ─── 数据类 ──────────────────────────────────────────────────────────────────

@dataclass
class MAPosition:
    symbol: str
    entry_date: str
    entry_price: float
    shares: int
    stop_loss: float
    take_profit: float
    highest_since_entry: float = 0.0
    take_profit_2: float = 0.0   # M4 分段出场：TP2（首次止盈后的第二目标）
    tp1_hit: bool = False         # M4 分段出场：TP1 已触发标记

    def __post_init__(self):
        if self.highest_since_entry == 0.0:
            self.highest_since_entry = self.entry_price


@dataclass
class MATrade:
    date: str
    symbol: str
    action: str   # ENTRY / EXIT
    price: float
    shares: int
    reason: str
    pnl: float = 0.0


@dataclass
class MAEquity:
    date: str
    total_equity: float
    cash: float
    positions_value: float
    num_positions: int
    daily_return: float = 0.0


# ─── 回测引擎 ────────────────────────────────────────────────────────────────

class MABacktester:
    """纯均线策略回测引擎（J1 / J2）"""

    def __init__(
        self,
        strategy: Strategy,
        start_date: str,
        end_date: str,
        initial_equity: float = 1_000_000,
        risk_per_trade: float = 0.015,
        max_position_pct: float = 0.10,
        max_positions: int = 15,
        max_daily_candidates: int = 5,
        market_filter: bool = True,
        market_filter_sma: int = 50,   # 大盘过滤用的 SMA 周期（50=宽松，200=严格）
        use_intraday_stops: bool = True,
        signal_fn_override: "Callable | None" = None,
    ):
        self.strategy = strategy
        if signal_fn_override is not None:
            self.signal_fn = signal_fn_override
        else:
            assert strategy in SIGNAL_REGISTRY, f"未知策略: {strategy}, 可用: {list(SIGNAL_REGISTRY)}"
            self.signal_fn = SIGNAL_REGISTRY[strategy]
        self.start_date = start_date
        self.end_date = end_date
        self.initial_equity = initial_equity
        self.risk_per_trade = risk_per_trade
        self.max_position_pct = max_position_pct
        self.max_positions = max_positions
        self.max_daily_candidates = max_daily_candidates
        self.market_filter = market_filter
        self.market_filter_sma = market_filter_sma
        self.use_intraday_stops = use_intraday_stops

        # 状态
        self.cash = initial_equity
        self.positions: list[MAPosition] = []
        self.trades: list[MATrade] = []
        self.equity_curve: list[MAEquity] = []

        # 待执行订单（T日信号 → T+1日执行）
        self._pending_entries: list[dict] = []
        self._pending_exits: list[dict] = []

    def run(
        self,
        all_data: dict[str, pd.DataFrame],
        spy_data: pd.DataFrame | None = None,
    ) -> dict:
        """
        运行回测。

        参数:
            all_data:  {symbol: DataFrame} — 全历史日线（包含 lookback 期）
            spy_data:  SPY 日线（用于市场过滤），若为 None 则不过滤
        返回: 回测结果摘要 dict
        """
        trading_days = self._get_trading_days(all_data)
        if not trading_days:
            logger.error("[MABacktest] 无交易日")
            return {}

        logger.info(f"[MABacktest-{self.strategy}] {trading_days[0]} ~ {trading_days[-1]} "
                    f"({len(trading_days)} 交易日)")

        prev_equity = self.initial_equity

        for i, today_str in enumerate(trading_days):
            today_ts = pd.Timestamp(today_str)

            # Step 1: 执行待处理订单（T+1 开盘价）
            self._execute_pending_orders(today_str, all_data)

            # Step 2: 盘中止损/止盈检查
            if self.use_intraday_stops:
                self._check_intraday_stops(today_str, all_data)

            # Step 3: 运行信号
            all_signals: dict[str, dict] = {}
            for sym, bars in all_data.items():
                bars_up_to = bars[bars.index <= today_ts]
                if len(bars_up_to) < 30:
                    continue
                sig = self.signal_fn(bars_up_to)
                if sig is not None:
                    all_signals[sym] = sig

            # Step 4: 检查持仓是否触发 SELL 信号（T+1平仓）
            for pos in list(self.positions):
                sig = all_signals.get(pos.symbol)
                if sig and sig["signal"] == "SELL":
                    self._pending_exits.append({"symbol": pos.symbol, "reason": f"{self.strategy} SELL"})

            # Step 5: 大盘过滤，生成新入场订单
            market_ok = self._check_market_filter(today_str, spy_data)
            if market_ok:
                buy_signals = [
                    (sym, sig) for sym, sig in all_signals.items()
                    if sig["signal"] == "BUY"
                ]
                # 信号优先级排序：
                #   1. quality_score（N2M3 突破质量评分，RS1路线）若信号携带此字段
                #   2. 无评分时退化为当日涨幅（原有逻辑，向后兼容 J1/J2）
                def _sort_key(item):
                    sym, sig = item
                    qs = sig.get("quality_score")
                    if qs is not None:
                        return float(qs)
                    bars = all_data.get(sym)
                    if bars is not None and len(bars) >= 2:
                        return float(bars["close"].iloc[-1]) / float(bars["close"].iloc[-2]) - 1
                    return 0.0

                buy_signals.sort(key=_sort_key, reverse=True)
                self._generate_entry_orders(today_str, buy_signals)

            # Step 6: 记录净值
            eq = self._record_equity(today_str, all_data, prev_equity)
            prev_equity = eq.total_equity

            if i % 60 == 0:
                logger.info(f"[MABacktest-{self.strategy}] {today_str}: 净值=${eq.total_equity:,.0f} "
                            f"持仓={eq.num_positions} 日收益={eq.daily_return:+.2%}")

        # 结束平仓
        self._close_all_positions(trading_days[-1], all_data)
        self._record_equity(trading_days[-1] + "_final", all_data, prev_equity)

        result = self._compute_statistics()
        logger.info(f"[MABacktest-{self.strategy}] 完成: 总收益={result['total_return']:.2%} "
                    f"Sharpe={result['sharpe_ratio']:.2f} MDD={result['max_drawdown']:.2%}")
        return result

    def _get_trading_days(self, all_data: dict[str, pd.DataFrame]) -> list[str]:
        spy = all_data.get("SPY")
        ref = spy if spy is not None and not spy.empty else all_data.get(max(all_data, key=lambda s: len(all_data[s])))
        mask = (ref.index >= self.start_date) & (ref.index <= self.end_date)
        return [d.strftime("%Y-%m-%d") for d in ref[mask].index]

    def _execute_pending_orders(self, today: str, all_data: dict[str, pd.DataFrame]):
        today_ts = pd.Timestamp(today)

        for order in self._pending_entries:
            sym = order["symbol"]
            bars = all_data.get(sym)
            if bars is None:
                continue
            bar = bars[bars.index == today_ts]
            if bar.empty:
                continue
            open_price = bar["open"].iloc[0]
            if open_price <= 0 or np.isnan(open_price):
                continue

            sl = order["sl"]
            tp = order["tp"]
            tp2_raw = order.get("tp2", 0.0)
            # 按实际入场价调整止损止盈距离
            orig_entry = order["entry"]
            if orig_entry > 0:
                sl_dist = orig_entry - sl
                tp_dist = tp - orig_entry
                sl = open_price - sl_dist
                tp = open_price + tp_dist
                if tp2_raw > 0:
                    tp2_dist = tp2_raw - orig_entry
                    tp2_raw = open_price + tp2_dist

            shares = self._calc_shares(open_price, sl)
            if shares <= 0:
                continue
            cost = shares * open_price
            if cost > self.cash:
                shares = math.floor(self.cash / open_price)
                if shares <= 0:
                    continue
                cost = shares * open_price

            pos = MAPosition(
                symbol=sym,
                entry_date=today,
                entry_price=open_price,
                shares=shares,
                stop_loss=max(sl, open_price * 0.75),  # 止损不超过25%
                take_profit=tp,
                take_profit_2=tp2_raw,
            )
            self.positions.append(pos)
            self.cash -= cost
            self.trades.append(MATrade(
                date=today, symbol=sym, action="ENTRY",
                price=open_price, shares=shares, reason=f"{self.strategy} BUY",
            ))

        self._pending_entries.clear()

        for order in self._pending_exits:
            sym = order["symbol"]
            bars = all_data.get(sym)
            if bars is None:
                continue
            bar = bars[bars.index == today_ts]
            if bar.empty:
                continue
            open_price = bar["open"].iloc[0]
            self._close_position(sym, today, open_price, order["reason"])

        self._pending_exits.clear()

    def _check_intraday_stops(self, today: str, all_data: dict[str, pd.DataFrame]):
        today_ts = pd.Timestamp(today)
        to_close = []      # (symbol, price, reason) — 全部平仓
        to_partial = []    # (symbol, price, reason) — 半仓止盈（M4 TP1）

        for pos in self.positions:
            bars = all_data.get(pos.symbol)
            if bars is None:
                continue
            bar = bars[bars.index == today_ts]
            if bar.empty:
                continue
            low = bar["low"].iloc[0]
            high = bar["high"].iloc[0]
            if high > pos.highest_since_entry:
                pos.highest_since_entry = high

            if low <= pos.stop_loss:
                to_close.append((pos.symbol, pos.stop_loss, f"止损 ${pos.stop_loss:.2f}"))
            elif pos.take_profit_2 > 0:
                # M4 分段出场逻辑
                if not pos.tp1_hit:
                    if high >= pos.take_profit:
                        # TP1 触发：半仓止盈 + 止损上移至成本
                        to_partial.append((pos.symbol, pos.take_profit,
                                           f"TP1止盈 ${pos.take_profit:.2f}"))
                else:
                    # TP1 已触发，等待 TP2 或止损（止损已挪至成本）
                    if high >= pos.take_profit_2:
                        to_close.append((pos.symbol, pos.take_profit_2,
                                         f"TP2止盈 ${pos.take_profit_2:.2f}"))
            else:
                # 标准出场（M3 等）
                if high >= pos.take_profit:
                    to_close.append((pos.symbol, pos.take_profit,
                                     f"止盈 ${pos.take_profit:.2f}"))

        for sym, price, reason in to_partial:
            self._partial_close_position(sym, today, price, reason)

        for sym, price, reason in to_close:
            self._close_position(sym, today, price, reason)

    def _partial_close_position(self, symbol: str, date: str, price: float, reason: str):
        """M4 TP1：平仓 50% 股数，剩余仓位止损上移至成本（保本）。"""
        pos = next((p for p in self.positions if p.symbol == symbol), None)
        if pos is None:
            return
        close_shares = max(pos.shares // 2, 1)
        pnl = (price - pos.entry_price) * close_shares
        self.cash += close_shares * price
        pos.shares -= close_shares
        pos.tp1_hit = True
        pos.stop_loss = pos.entry_price  # 止损上移至成本（保本止损）
        self.trades.append(MATrade(
            date=date, symbol=symbol, action="EXIT_PARTIAL",
            price=price, shares=close_shares, reason=reason, pnl=pnl,
        ))

    def _check_market_filter(self, today: str, spy_data: pd.DataFrame | None) -> bool:
        if not self.market_filter or spy_data is None:
            return True
        today_ts = pd.Timestamp(today)
        spy_up_to = spy_data[spy_data.index <= today_ts]
        sma_period = self.market_filter_sma
        if len(spy_up_to) < sma_period:
            return True
        sma = spy_up_to["close"].iloc[-sma_period:].mean()
        return spy_up_to["close"].iloc[-1] >= sma

    def _generate_entry_orders(self, today: str, buy_signals: list[tuple[str, dict]]):
        held = {p.symbol for p in self.positions}
        pending = {o["symbol"] for o in self._pending_entries}
        exiting = {o["symbol"] for o in self._pending_exits}
        available = self.max_positions - len(self.positions)
        if available <= 0:
            return

        count = 0
        for sym, sig in buy_signals:
            if count >= min(available, self.max_daily_candidates):
                break
            if sym in held or sym in pending or sym in exiting:
                continue
            entry_order = {
                "symbol": sym,
                "entry": sig["entry"],
                "sl": sig["sl"],
                "tp": sig["tp"],
            }
            if "tp2" in sig:
                entry_order["tp2"] = sig["tp2"]
            self._pending_entries.append(entry_order)
            count += 1

    def _calc_shares(self, entry: float, sl: float) -> int:
        risk_per_share = entry - sl
        if risk_per_share <= 0:
            return 0
        equity = self.cash + sum(p.shares * p.entry_price for p in self.positions)
        risk_budget = equity * self.risk_per_trade
        shares = math.floor(risk_budget / risk_per_share)
        max_value = equity * self.max_position_pct
        if shares * entry > max_value:
            shares = math.floor(max_value / entry)
        return max(shares, 0)

    def _close_position(self, symbol: str, date: str, price: float, reason: str):
        pos = next((p for p in self.positions if p.symbol == symbol), None)
        if pos is None:
            return
        pnl = (price - pos.entry_price) * pos.shares
        self.cash += pos.shares * price
        self.positions.remove(pos)
        self.trades.append(MATrade(
            date=date, symbol=symbol, action="EXIT",
            price=price, shares=pos.shares, reason=reason, pnl=pnl,
        ))

    def _close_all_positions(self, date: str, all_data: dict[str, pd.DataFrame]):
        date_ts = pd.Timestamp(date)
        for pos in list(self.positions):
            bars = all_data.get(pos.symbol)
            if bars is not None:
                bar = bars[bars.index <= date_ts]
                if not bar.empty:
                    price = bar["close"].iloc[-1]
                    self._close_position(pos.symbol, date, price, "回测结束")

    def _record_equity(self, date: str, all_data: dict[str, pd.DataFrame],
                       prev_equity: float) -> MAEquity:
        date_ts = pd.Timestamp(date.replace("_final", ""))
        pos_value = 0.0
        for pos in self.positions:
            bars = all_data.get(pos.symbol)
            if bars is not None:
                bar = bars[bars.index <= date_ts]
                if not bar.empty:
                    pos_value += pos.shares * bar["close"].iloc[-1]
        total = self.cash + pos_value
        daily_ret = (total / prev_equity - 1) if prev_equity > 0 else 0
        rec = MAEquity(
            date=date,
            total_equity=total,
            cash=self.cash,
            positions_value=pos_value,
            num_positions=len(self.positions),
            daily_return=daily_ret,
        )
        self.equity_curve.append(rec)
        return rec

    def _compute_statistics(self) -> dict:
        if not self.equity_curve:
            return {}

        equities = [e.total_equity for e in self.equity_curve]
        returns = [e.daily_return for e in self.equity_curve if not e.date.endswith("_final")]

        total_return = (equities[-1] / self.initial_equity) - 1
        days = len(equities)
        ann_return = (1 + total_return) ** (252 / max(days, 1)) - 1 if total_return > -1 else -1

        # 最大回撤
        peak = equities[0]
        max_dd = 0.0
        max_dd_start = max_dd_end = self.equity_curve[0].date
        dd_start = self.equity_curve[0].date
        for i, eq in enumerate(equities):
            if eq > peak:
                peak = eq
                dd_start = self.equity_curve[i].date
            dd = (peak - eq) / peak
            if dd > max_dd:
                max_dd = dd
                max_dd_start = dd_start
                max_dd_end = self.equity_curve[i].date

        # 夏普
        if returns and len(returns) > 1:
            sharpe = (np.mean(returns) * 252) / (np.std(returns, ddof=1) * np.sqrt(252)) \
                     if np.std(returns, ddof=1) > 0 else 0
        else:
            sharpe = 0

        # 交易统计
        # 以 ENTRY 数为基准计算"总交易次数"
        entry_trades = [t for t in self.trades if t.action == "ENTRY"]
        # 合并同一仓位的 EXIT_PARTIAL + EXIT（按入场配对），得到每笔完整交易的总盈亏
        from collections import defaultdict
        pnl_by_symbol: dict[tuple, float] = defaultdict(float)
        for t in self.trades:
            if t.action in ("EXIT", "EXIT_PARTIAL"):
                pnl_by_symbol[t.symbol] += t.pnl
        # 用 ENTRY 记录作为每笔交易的标准化单元
        trade_pnls = []
        matched = defaultdict(int)  # symbol -> entry count
        for e in entry_trades:
            sym = e.symbol
            matched[sym] += 1
        # 合并 PnL（若同一股票有多次入场，按顺序配对 EXIT 记录）
        # 简化：按 ENTRY 数量重新分配总 PnL（适用于无同一股票多次持仓场景）
        sym_entry_count: dict[str, int] = defaultdict(int)
        for e in entry_trades:
            sym_entry_count[e.symbol] += 1
        for sym, total_pnl in pnl_by_symbol.items():
            n = sym_entry_count.get(sym, 1)
            for _ in range(n):
                trade_pnls.append(total_pnl / n)  # 均分（近似）

        wins = [p for p in trade_pnls if p > 0]
        losses = [p for p in trade_pnls if p <= 0]
        win_rate = len(wins) / len(trade_pnls) if trade_pnls else 0
        avg_win = np.mean(wins) if wins else 0
        avg_loss = np.mean([abs(p) for p in losses]) if losses else 0
        total_gross_loss = sum(abs(p) for p in losses)
        profit_factor = sum(wins) / total_gross_loss if total_gross_loss > 0 else float("inf")

        # 月度收益
        monthly: dict[str, dict] = {}
        for eq in self.equity_curve:
            if eq.date.endswith("_final"):
                continue
            m = eq.date[:7]
            if m not in monthly:
                monthly[m] = {"first": eq.total_equity, "last": eq.total_equity}
            monthly[m]["last"] = eq.total_equity

        monthly_returns: dict[str, float] = {}
        prev = self.initial_equity
        for m in sorted(monthly):
            monthly_returns[m] = monthly[m]["last"] / prev - 1
            prev = monthly[m]["last"]

        return {
            "strategy": self.strategy,
            "initial_equity": self.initial_equity,
            "final_equity": equities[-1],
            "total_return": total_return,
            "annualized_return": ann_return,
            "max_drawdown": max_dd,
            "max_dd_period": f"{max_dd_start} ~ {max_dd_end}",
            "sharpe_ratio": sharpe,
            "total_trades": len(entry_trades),
            "win_rate": win_rate,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "profit_factor": profit_factor,
            "total_pnl": sum(t.pnl for t in self.trades if t.action in ("EXIT", "EXIT_PARTIAL")),
            "trading_days": days,
            "monthly_returns": monthly_returns,
            "equity_curve": self.equity_curve,
            "trades": self.trades,
        }
