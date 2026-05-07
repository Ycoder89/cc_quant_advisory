"""
advisory/backtest/backtester.py — Advisory 系统历史回测引擎

回测流程（无前视偏差）：
  Day T 收盘后: 用截至 T 的数据运行 4 个 Scorer + Ranker → 生成买入候选
  Day T+1 开盘: 以 T+1 开盘价执行买入
  盘中止损/止盈: 若 T 日 Low ≤ 止损 → 以止损价成交; High ≥ 止盈 → 以止盈价成交
  策略信号平仓: Scorer 返回 SELL → 下一日开盘价平仓
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from datetime import datetime, timedelta

import pandas as pd
import numpy as np

logger = logging.getLogger(__name__)


@dataclass
class BacktestPosition:
    """回测持仓"""
    symbol: str
    strategy: str
    sector: str
    entry_date: str
    entry_price: float
    shares: int
    stop_loss: float
    take_profit: float
    initial_shares: int = 0
    # 追踪止损
    highest_since_entry: float = 0.0
    trailing_active: bool = False
    trailing_atr: float = 0.0          # 入场时的 ATR 值
    trailing_activation_mult: float = 2.0   # 盈利 > N×ATR 时激活
    trailing_distance_mult: float = 1.5     # 高点回落 N×ATR 平仓

    def __post_init__(self):
        if self.initial_shares == 0:
            self.initial_shares = self.shares
        if self.highest_since_entry == 0.0:
            self.highest_since_entry = self.entry_price


@dataclass
class BacktestTrade:
    """交易记录"""
    date: str
    symbol: str
    action: str        # ENTRY / EXIT
    price: float
    shares: int
    strategy: str
    reason: str
    pnl: float = 0.0


@dataclass
class DailyEquity:
    """每日净值"""
    date: str
    total_equity: float
    cash: float
    positions_value: float
    num_positions: int
    daily_return: float = 0.0


class AdvisoryBacktester:
    """Advisory 系统回测引擎"""

    def __init__(
        self,
        start_date: str,
        end_date: str,
        initial_equity: float = 1_000_000,
        config: dict | None = None,
        ema_exit_enabled: bool = False,
    ):
        self.start_date = start_date
        self.end_date = end_date
        self.initial_equity = initial_equity
        self.config = config or self._default_config()
        self.ema_exit_enabled = ema_exit_enabled  # R1: EMA8/21 死叉辅助出场

        # 状态
        self.cash = initial_equity
        self.positions: list[BacktestPosition] = []
        self.trades: list[BacktestTrade] = []
        self.equity_curve: list[DailyEquity] = []
        self.daily_scores_log: list[dict] = []

        # 待执行订单（T日生成信号，T+1执行）
        self._pending_entries: list[dict] = []
        self._pending_exits: list[dict] = []

        # 风控参数
        risk_cfg = self.config.get("settings", {}).get("risk", {})
        self.risk_per_trade = risk_cfg.get("risk_per_trade", 0.015)
        self.max_position_pct = risk_cfg.get("max_position_pct", 0.10)
        self.max_positions = risk_cfg.get("max_positions", 15)
        self.max_sector_positions = risk_cfg.get("max_sector_positions", 3)
        self.max_daily_candidates = risk_cfg.get("max_daily_candidates", 5)

        # 交易成本参数
        cost_cfg = self.config.get("settings", {}).get("trading_costs", {})
        self.slippage_pct = cost_cfg.get("slippage_pct", 0.0)         # 滑点百分比
        self.commission_per_share = cost_cfg.get("commission_per_share", 0.0)  # 每股手续费

    @staticmethod
    def _default_config():
        from pathlib import Path
        import yaml
        base = Path(__file__).parent.parent / "config"
        settings = yaml.safe_load((base / "advisory_settings.yaml").read_text(encoding="utf-8"))
        strategies = yaml.safe_load((base / "strategies.yaml").read_text(encoding="utf-8"))
        return {"settings": settings, "strategies": strategies}

    def run(
        self,
        all_data: dict[str, pd.DataFrame],
        sector_map: dict[str, str],
        fundamentals: dict[str, dict] | None = None,
        fundamentals_history: dict[str, list[dict]] | None = None,
        regime_map: dict | None = None,
    ) -> dict:
        """
        运行回测。

        参数:
            all_data:              {symbol: DataFrame} — 完整历史日线（含回测前的 lookback）
            sector_map:            {symbol: sector}
            fundamentals:          {symbol: dict} — 静态基本面数据（向后兼容，回测期间保持不变）
            fundamentals_history:  {symbol: list[dict]} — 历史季度快照（无前视偏差，优先使用）
            regime_map:            市场状态映射（预留，暂未使用）

        返回: 回测结果摘要 dict
        """
        fundamentals = fundamentals or {}

        # 初始化 Scorer
        strat_config = self.config.get("strategies", {})
        from advisory.scorers.trend_momentum import TrendMomentumScorer
        from advisory.scorers.high52w_breakout import High52WBreakoutScorer
        from advisory.scorers.mean_reversion import MeanReversionScorer
        from advisory.scorers.fundamental_tech import FundamentalTechScorer
        from advisory.scorers.ranker import Ranker

        scorers = {
            "trend_momentum": TrendMomentumScorer(strat_config.get("trend_momentum", {})),
            "high52w_breakout": High52WBreakoutScorer(strat_config.get("high52w_breakout", {})),
            "mean_reversion": MeanReversionScorer(strat_config.get("mean_reversion", {})),
            "fundamental_tech": FundamentalTechScorer(strat_config.get("fundamental_tech", {})),
        }

        settings = self.config.get("settings", {})
        ranker = Ranker(
            weights=strat_config.get("weights", {}),
            config={
                "min_composite_score": settings.get("scoring", {}).get("min_composite_score", 60),
                "single_strategy_candidate": settings.get("scoring", {}).get("single_strategy_candidate", 70),
                "strong_recommend_composite": settings.get("scoring", {}).get("strong_recommend_composite", 80),
                "strong_recommend_single": settings.get("scoring", {}).get("strong_recommend_single", 85),
                "max_daily_candidates": self.max_daily_candidates,
                "max_sector_positions": self.max_sector_positions,
                "min_buy_count": settings.get("scoring", {}).get("min_buy_count", 2),
                "regime_weights": settings.get("regime_weights", {}),
            },
        )

        # 获取回测期间的交易日列表
        trading_days = self._get_trading_days(all_data)
        if not trading_days:
            logger.error("[Backtest] 无交易日数据")
            return {}

        logger.info(f"[Backtest] 回测期间: {trading_days[0]} ~ {trading_days[-1]} "
                     f"({len(trading_days)} 个交易日)")

        # 初始化历史基本面提供器（仅在需要时）
        _fhp = None
        if fundamentals_history:
            from advisory.universe.fundamentals import FundamentalsHistoryProvider
            _fhp = FundamentalsHistoryProvider()
            logger.info("[Backtest] 使用历史季度基本面数据（无前视偏差模式）")

        # 主循环
        prev_equity = self.initial_equity
        for i, today_str in enumerate(trading_days):
            today = pd.Timestamp(today_str)

            # ── Step 1: 执行昨日待处理订单（以今日开盘价执行） ──
            self._execute_pending_orders(today_str, all_data)

            # ── Step 2: 盘中止损/止盈检查（用今日 High/Low） ──
            self._check_intraday_stops(today_str, all_data)

            # ── Step 3: 运行评分（用截至今日的数据） ──
            # 从 regime_map 获取当日市场状态（Task 2 接入）
            today_regime = (regime_map or {}).get(today_str)

            all_scores = {}
            symbols_with_data = []
            for symbol, bars in all_data.items():
                # 截取截至今日的数据（无前视偏差）
                bars_up_to_today = bars[bars.index <= today]
                if len(bars_up_to_today) < 210:
                    continue
                symbols_with_data.append(symbol)

                # 基本面数据：优先使用历史快照（无前视偏差），回退到静态 dict
                if _fhp is not None and fundamentals_history and symbol in fundamentals_history:
                    fund = _fhp.get_as_of(symbol, today_str, fundamentals_history[symbol])
                else:
                    fund = fundamentals.get(symbol)

                symbol_scores = {}
                for name, scorer in scorers.items():
                    try:
                        result = scorer.score(symbol, bars_up_to_today, fundamentals=fund,
                                              market_regime=today_regime)
                        symbol_scores[name] = result
                    except Exception:
                        pass

                if symbol_scores:
                    all_scores[symbol] = symbol_scores

            # ── Step 4: Ranker 排序 ──
            candidates = ranker.rank(all_scores, sector_map, market_regime=today_regime)

            # ── Step 5: 检查持仓是否有策略信号平仓（SELL 信号）──
            self._check_scorer_exits(today_str, all_scores)

            # ── Step 5b: EMA8/21 死叉辅助出场（R1，可选）──
            if self.ema_exit_enabled:
                self._check_ema_exits(today_str, all_data)

            # ── Step 6: 生成新的待入场订单（含行业RS过滤和大盘过滤）──
            sector_rs = self._compute_sector_rs(today_str, all_data, sector_map)
            market_ok = self._check_market_filter(today_str, all_data)
            if market_ok:
                self._generate_entry_orders(today_str, candidates, sector_map, sector_rs)
            else:
                logger.debug(f"[Backtest] {today_str}: 大盘过滤，暂停新开仓")

            # ── Step 7: 记录净值 ──
            equity_record = self._record_equity(today_str, all_data, prev_equity)
            prev_equity = equity_record.total_equity

            if i % 20 == 0:
                logger.info(f"[Backtest] {today_str}: 净值=${equity_record.total_equity:,.0f} "
                            f"持仓={equity_record.num_positions} "
                            f"日收益={equity_record.daily_return:+.2%}")

        # 回测结束，平掉所有持仓
        self._close_all_positions(trading_days[-1], all_data)
        final_equity = self._record_equity(trading_days[-1] + "_final", all_data, prev_equity)

        result = self._compute_statistics()
        logger.info(f"[Backtest] 回测完成: 总收益={result['total_return']:.2%} "
                     f"最大回撤={result['max_drawdown']:.2%}")
        return result

    def _get_trading_days(self, all_data: dict[str, pd.DataFrame]) -> list[str]:
        """从数据中提取回测期间的交易日"""
        # 用 SPY 或数据最多的股票确定交易日
        ref_symbol = "SPY"
        if ref_symbol not in all_data:
            ref_symbol = max(all_data.keys(), key=lambda s: len(all_data[s]))

        bars = all_data[ref_symbol]
        mask = (bars.index >= self.start_date) & (bars.index <= self.end_date)
        dates = bars[mask].index
        return [d.strftime("%Y-%m-%d") for d in dates]

    def _execute_pending_orders(self, today: str, all_data: dict[str, pd.DataFrame]):
        """执行昨日挂单，以今日开盘价"""
        today_ts = pd.Timestamp(today)

        # 执行入场
        for order in self._pending_entries:
            symbol = order["symbol"]
            bars = all_data.get(symbol)
            if bars is None:
                continue
            today_bar = bars[bars.index == today_ts]
            if today_bar.empty:
                continue

            raw_open = today_bar["open"].iloc[0]
            if raw_open <= 0 or np.isnan(raw_open):
                continue
            # 滑点：买入价上滑
            open_price = raw_open * (1 + self.slippage_pct)

            # 重新计算止损止盈（基于实际入场价）
            # 保持原始止损/止盈距离的比例
            orig_entry = order["entry_price"]
            orig_sl = order["stop_loss"]
            orig_tp = order["take_profit"]

            if orig_entry > 0:
                sl_pct = (orig_entry - orig_sl) / orig_entry
                tp_pct = (orig_tp - orig_entry) / orig_entry
            else:
                sl_pct = 0.05
                tp_pct = 0.15

            stop_loss = open_price * (1 - sl_pct)
            take_profit = open_price * (1 + tp_pct)

            # 计算仓位（多策略共振加仓 + 波动率缩放）
            shares = self._calc_shares(open_price, stop_loss)
            buy_count = order.get("buy_count", 1)
            resonance_mult = self.config.get("settings", {}).get("risk", {}).get("resonance_multiplier", 1.5)
            if buy_count >= 2:
                shares = math.floor(shares * resonance_mult)

            # 波动率缩放：高波动标的自动缩小仓位
            vol_cfg = self.config.get("settings", {}).get("volatility_scaling", {})
            if vol_cfg.get("enabled", False):
                bars_up_to = bars[bars.index <= today_ts]
                if len(bars_up_to) >= 15:
                    from advisory.scorers import indicators as ind
                    atr_series = ind.atr(bars_up_to, 14)
                    atr_pct = atr_series.iloc[-1] / open_price if open_price > 0 else 0
                    baseline = vol_cfg.get("baseline_atr_pct", 0.02)
                    min_scale = vol_cfg.get("min_scale", 0.3)
                    if atr_pct > baseline:
                        scale = max(baseline / atr_pct, min_scale)
                        shares = math.floor(shares * scale)

            if shares <= 0:
                continue

            cost = shares * open_price
            if cost > self.cash:
                shares = math.floor(self.cash / open_price)
                if shares <= 0:
                    continue
                cost = shares * open_price

            # 读取策略追踪止损配置
            strat_name = order["strategy"]
            strat_cfg = self.config.get("strategies", {}).get(strat_name, {})
            trailing_atr_val = 0.0
            if strat_cfg.get("trailing_stop", False):
                # 从历史数据计算入场时的 ATR
                bars_up_to = bars[bars.index <= today_ts]
                if len(bars_up_to) >= 15:
                    from advisory.scorers import indicators as ind
                    atr_series = ind.atr(bars_up_to, strat_cfg.get("atr_period", 14))
                    trailing_atr_val = atr_series.iloc[-1]

            pos = BacktestPosition(
                symbol=symbol,
                strategy=order["strategy"],
                sector=order.get("sector", ""),
                entry_date=today,
                entry_price=open_price,
                shares=shares,
                stop_loss=stop_loss,
                take_profit=take_profit,
                trailing_atr=trailing_atr_val,
                trailing_activation_mult=strat_cfg.get("trailing_activation_mult", 2.0),
                trailing_distance_mult=strat_cfg.get("trailing_distance_mult", 1.5),
            )
            self.positions.append(pos)
            commission = self.commission_per_share * shares
            self.cash -= cost + commission

            self.trades.append(BacktestTrade(
                date=today, symbol=symbol, action="ENTRY",
                price=open_price, shares=shares,
                strategy=order["strategy"], reason=order.get("reason", "BUY signal"),
            ))
            logger.debug(f"[Backtest] 入场 {symbol}: {shares}股 @ ${open_price:.2f}")

        self._pending_entries.clear()

        # 执行出场
        for order in self._pending_exits:
            symbol = order["symbol"]
            bars = all_data.get(symbol)
            if bars is None:
                continue
            today_bar = bars[bars.index == today_ts]
            if today_bar.empty:
                continue

            open_price = today_bar["open"].iloc[0]
            self._close_position(symbol, today, open_price, order.get("reason", "SELL signal"))

        self._pending_exits.clear()

    def _check_intraday_stops(self, today: str, all_data: dict[str, pd.DataFrame]):
        """盘中止损/止盈检查（含追踪止损）"""
        today_ts = pd.Timestamp(today)
        to_close = []

        for pos in self.positions:
            bars = all_data.get(pos.symbol)
            if bars is None:
                continue
            today_bar = bars[bars.index == today_ts]
            if today_bar.empty:
                continue

            low = today_bar["low"].iloc[0]
            high = today_bar["high"].iloc[0]

            # 更新最高价
            if high > pos.highest_since_entry:
                pos.highest_since_entry = high

            # 追踪止损逻辑（仅对配置了 trailing_atr > 0 的持仓生效）
            if pos.trailing_atr > 0:
                unrealized_atr = (pos.highest_since_entry - pos.entry_price) / pos.trailing_atr
                if unrealized_atr >= pos.trailing_activation_mult:
                    pos.trailing_active = True
                    # 追踪止损位 = 最高点 - N×ATR
                    trailing_stop = pos.highest_since_entry - pos.trailing_distance_mult * pos.trailing_atr
                    # 追踪止损只能上移，取 max(原止损, 追踪止损)
                    if trailing_stop > pos.stop_loss:
                        pos.stop_loss = trailing_stop

            # 止损（含追踪止损）
            if low <= pos.stop_loss:
                reason_prefix = "追踪止损" if pos.trailing_active else "止损"
                to_close.append((pos.symbol, pos.stop_loss, f"{reason_prefix}触发 ${pos.stop_loss:.2f}"))
            # 止盈（追踪止损激活后不再固定止盈，让利润跑）
            elif not pos.trailing_active and high >= pos.take_profit:
                to_close.append((pos.symbol, pos.take_profit, f"止盈触发 ${pos.take_profit:.2f}"))

        for symbol, price, reason in to_close:
            self._close_position(symbol, today, price, reason)

    def _check_scorer_exits(self, today: str, all_scores: dict):
        """检查策略信号平仓：持仓股票被评为 SELL → 下一日平仓"""
        for pos in list(self.positions):
            scores = all_scores.get(pos.symbol, {})
            # 如果主策略给出 SELL 信号
            strat_result = scores.get(pos.strategy)
            if strat_result and strat_result.signal == "SELL":
                # 加入待平仓（下一日开盘执行）
                self._pending_exits.append({
                    "symbol": pos.symbol,
                    "reason": f"策略 {pos.strategy} 发出 SELL: {strat_result.reason}",
                })

    def _check_ema_exits(self, today: str, all_data: dict[str, pd.DataFrame]):
        """
        R1: EMA8/21 死叉辅助出场。
        当天 EMA8 下穿 EMA21（死叉）→ 下一日开盘平仓。
        仅在 self.ema_exit_enabled=True 时生效。
        不重复添加已在待平仓列表中的持仓。
        """
        today_ts = pd.Timestamp(today)
        already_exiting = {o["symbol"] for o in self._pending_exits}

        for pos in list(self.positions):
            if pos.symbol in already_exiting:
                continue
            bars = all_data.get(pos.symbol)
            if bars is None:
                continue
            bars_up = bars[bars.index <= today_ts]
            if len(bars_up) < 25:
                continue
            close = bars_up["close"]
            ema8 = close.ewm(span=8, adjust=False).mean()
            ema21 = close.ewm(span=21, adjust=False).mean()
            # 死叉：今天 EMA8 < EMA21，昨天 EMA8 >= EMA21
            if ema8.iloc[-1] < ema21.iloc[-1] and ema8.iloc[-2] >= ema21.iloc[-2]:
                self._pending_exits.append({
                    "symbol": pos.symbol,
                    "reason": "EMA8/21 死叉辅助出场",
                })
                logger.debug(f"[EMA出场] {pos.symbol} EMA8/21死叉 @ {today}")

    def _check_market_filter(self, today: str, all_data: dict[str, pd.DataFrame]) -> bool:
        """大盘过滤：SPY > SMA50 时允许新开仓"""
        if not self.config.get("settings", {}).get("risk", {}).get("market_filter", False):
            return True

        spy_bars = all_data.get("SPY")
        if spy_bars is None:
            return True

        today_ts = pd.Timestamp(today)
        spy_up_to = spy_bars[spy_bars.index <= today_ts]
        if len(spy_up_to) < 50:
            return True

        sma50 = spy_up_to["close"].iloc[-50:].mean()
        return spy_up_to["close"].iloc[-1] >= sma50

    def _compute_sector_rs(self, today: str, all_data: dict[str, pd.DataFrame],
                           sector_map: dict[str, str]) -> dict[str, float]:
        """计算各行业相对 SPY 的20日相对强度"""
        today_ts = pd.Timestamp(today)
        spy_bars = all_data.get("SPY")
        if spy_bars is None:
            return {}

        spy_up_to = spy_bars[spy_bars.index <= today_ts]
        if len(spy_up_to) < 20:
            return {}
        spy_ret = spy_up_to["close"].iloc[-1] / spy_up_to["close"].iloc[-20] - 1

        # 按行业分组计算平均20日涨幅
        sector_returns: dict[str, list[float]] = {}
        for symbol, sector in sector_map.items():
            bars = all_data.get(symbol)
            if bars is None:
                continue
            bars_up_to = bars[bars.index <= today_ts]
            if len(bars_up_to) < 20:
                continue
            ret = bars_up_to["close"].iloc[-1] / bars_up_to["close"].iloc[-20] - 1
            sector_returns.setdefault(sector, []).append(ret)

        # RS = 行业平均涨幅 - SPY 涨幅
        return {
            sector: (sum(rets) / len(rets)) - spy_ret
            for sector, rets in sector_returns.items()
            if rets
        }

    def _generate_entry_orders(self, today: str, candidates: list[dict],
                               sector_map: dict, sector_rs: dict[str, float] | None = None):
        """根据 Ranker 结果生成入场订单"""
        # 已持有的不重复买入
        held = {pos.symbol for pos in self.positions}
        # 已在待执行列表中的也排除
        pending = {o["symbol"] for o in self._pending_entries}
        # 待平仓的也排除（避免买入又马上卖出）
        exiting = {o["symbol"] for o in self._pending_exits}

        available_slots = self.max_positions - len(self.positions)
        if available_slots <= 0:
            return

        use_sector_rs = self.config.get("settings", {}).get("risk", {}).get("sector_rs_filter", False)

        count = 0
        for cand in candidates:
            if count >= available_slots:
                break
            symbol = cand["symbol"]
            if symbol in held or symbol in pending or symbol in exiting:
                continue
            if cand.get("primary_signal") != "BUY":
                continue

            # 行业限制检查
            sector = sector_map.get(symbol, "unknown")
            sector_count = sum(1 for p in self.positions if p.sector == sector)
            if sector_count >= self.max_sector_positions:
                continue

            # 行业 RS 过滤：只买相对强度 > 0 的行业
            if use_sector_rs and sector_rs:
                rs = sector_rs.get(sector)
                if rs is not None and rs < 0:
                    continue

            self._pending_entries.append({
                "symbol": symbol,
                "strategy": cand.get("primary_strategy", ""),
                "entry_price": cand.get("entry_price", 0),
                "stop_loss": cand.get("stop_loss", 0),
                "take_profit": cand.get("take_profit", 0),
                "sector": sector,
                "buy_count": cand.get("buy_count", 1),
                "reason": f"Ranker composite={cand.get('composite_score', 0):.0f} {cand.get('label', '')}",
            })
            count += 1

    def _calc_shares(self, entry_price: float, stop_loss: float) -> int:
        """计算仓位大小"""
        risk_per_share = entry_price - stop_loss
        if risk_per_share <= 0:
            return 0

        equity = self.cash + sum(p.shares * p.entry_price for p in self.positions)
        risk_budget = equity * self.risk_per_trade
        shares = math.floor(risk_budget / risk_per_share)

        # 限制单仓最大比例
        max_value = equity * self.max_position_pct
        if shares * entry_price > max_value:
            shares = math.floor(max_value / entry_price)

        return max(shares, 0)

    def _close_position(self, symbol: str, date: str, price: float, reason: str):
        """平仓（含滑点和手续费）"""
        pos = next((p for p in self.positions if p.symbol == symbol), None)
        if pos is None:
            return

        # 滑点：卖出价下滑
        exit_price = price * (1 - self.slippage_pct)
        commission = self.commission_per_share * pos.shares
        pnl = (exit_price - pos.entry_price) * pos.shares - commission
        self.cash += pos.shares * exit_price - commission
        self.positions.remove(pos)

        self.trades.append(BacktestTrade(
            date=date, symbol=symbol, action="EXIT",
            price=price, shares=pos.shares,
            strategy=pos.strategy, reason=reason, pnl=pnl,
        ))
        logger.debug(f"[Backtest] 平仓 {symbol}: {pos.shares}股 @ ${price:.2f} PnL=${pnl:+,.0f} ({reason})")

    def _close_all_positions(self, date: str, all_data: dict[str, pd.DataFrame]):
        """回测结束，平掉所有持仓"""
        date_ts = pd.Timestamp(date)
        for pos in list(self.positions):
            bars = all_data.get(pos.symbol)
            if bars is not None:
                bar = bars[bars.index <= date_ts]
                if not bar.empty:
                    price = bar["close"].iloc[-1]
                    self._close_position(pos.symbol, date, price, "回测结束平仓")

    def _record_equity(self, date: str, all_data: dict[str, pd.DataFrame],
                       prev_equity: float) -> DailyEquity:
        """记录每日净值"""
        date_ts = pd.Timestamp(date.replace("_final", ""))
        positions_value = 0
        for pos in self.positions:
            bars = all_data.get(pos.symbol)
            if bars is not None:
                bar = bars[bars.index <= date_ts]
                if not bar.empty:
                    positions_value += pos.shares * bar["close"].iloc[-1]

        total = self.cash + positions_value
        daily_ret = (total / prev_equity - 1) if prev_equity > 0 else 0

        record = DailyEquity(
            date=date,
            total_equity=total,
            cash=self.cash,
            positions_value=positions_value,
            num_positions=len(self.positions),
            daily_return=daily_ret,
        )
        self.equity_curve.append(record)
        return record

    def _compute_statistics(self) -> dict:
        """计算回测统计指标"""
        if not self.equity_curve:
            return {}

        equities = [e.total_equity for e in self.equity_curve]
        returns = [e.daily_return for e in self.equity_curve if e.date.endswith("_final") is False]

        total_return = (equities[-1] / self.initial_equity) - 1

        # 最大回撤
        peak = equities[0]
        max_dd = 0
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

        # 年化收益
        days = len(equities)
        ann_return = (1 + total_return) ** (252 / max(days, 1)) - 1 if total_return > -1 else -1

        # 夏普比率
        if returns and len(returns) > 1:
            avg_ret = np.mean(returns)
            std_ret = np.std(returns, ddof=1)
            sharpe = (avg_ret * 252) / (std_ret * np.sqrt(252)) if std_ret > 0 else 0
        else:
            sharpe = 0

        # 交易统计
        exit_trades = [t for t in self.trades if t.action == "EXIT"]
        wins = [t for t in exit_trades if t.pnl > 0]
        losses = [t for t in exit_trades if t.pnl <= 0]
        win_rate = len(wins) / len(exit_trades) if exit_trades else 0

        avg_win = np.mean([t.pnl for t in wins]) if wins else 0
        avg_loss = np.mean([abs(t.pnl) for t in losses]) if losses else 0
        profit_factor = (sum(t.pnl for t in wins) / sum(abs(t.pnl) for t in losses)
                         if losses and sum(abs(t.pnl) for t in losses) > 0 else float("inf"))

        total_pnl = sum(t.pnl for t in exit_trades)

        # 月度收益
        monthly = {}
        for eq in self.equity_curve:
            if eq.date.endswith("_final"):
                continue
            month = eq.date[:7]
            if month not in monthly:
                monthly[month] = {"first": eq.total_equity, "last": eq.total_equity}
            monthly[month]["last"] = eq.total_equity

        monthly_returns = {}
        prev_month_equity = self.initial_equity
        for month in sorted(monthly.keys()):
            m_ret = monthly[month]["last"] / prev_month_equity - 1
            monthly_returns[month] = m_ret
            prev_month_equity = monthly[month]["last"]

        return {
            "initial_equity": self.initial_equity,
            "final_equity": equities[-1],
            "total_return": total_return,
            "annualized_return": ann_return,
            "max_drawdown": max_dd,
            "max_dd_period": f"{max_dd_start} ~ {max_dd_end}",
            "sharpe_ratio": sharpe,
            "total_trades": len(exit_trades),
            "win_rate": win_rate,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "profit_factor": profit_factor,
            "total_pnl": total_pnl,
            "trading_days": days,
            "monthly_returns": monthly_returns,
            "equity_curve": self.equity_curve,
            "trades": self.trades,
        }
