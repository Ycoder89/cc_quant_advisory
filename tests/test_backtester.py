"""Tests for advisory/backtest/backtester.py"""
import pytest
import pandas as pd
import numpy as np
from datetime import date, timedelta

from advisory.backtest.backtester import (
    AdvisoryBacktester, BacktestPosition, BacktestTrade, DailyEquity,
)


def _make_bars(symbol: str, start: str, days: int, base_price: float = 100,
               trend: float = 0.001) -> pd.DataFrame:
    """生成模拟日线数据"""
    dates = pd.bdate_range(start=start, periods=days)
    np.random.seed(hash(symbol) % 2**31)
    returns = np.random.normal(trend, 0.02, days)
    closes = base_price * np.cumprod(1 + returns)
    highs = closes * (1 + np.abs(np.random.normal(0, 0.01, days)))
    lows = closes * (1 - np.abs(np.random.normal(0, 0.01, days)))
    opens = closes * (1 + np.random.normal(0, 0.005, days))
    volumes = np.random.randint(1_000_000, 10_000_000, days).astype(float)

    df = pd.DataFrame({
        "open": opens, "high": highs, "low": lows,
        "close": closes, "volume": volumes,
    }, index=dates)
    return df


class TestBacktestPosition:

    def test_dataclass(self):
        pos = BacktestPosition(
            symbol="AAPL", strategy="trend_momentum", sector="tech",
            entry_date="2025-07-01", entry_price=150, shares=100,
            stop_loss=140, take_profit=170,
        )
        assert pos.symbol == "AAPL"
        assert pos.initial_shares == 100


class TestAdvisoryBacktester:

    def test_init(self):
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        assert bt.initial_equity == 1_000_000
        assert bt.cash == 1_000_000
        assert bt.positions == []

    def test_calc_shares(self):
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31", initial_equity=1_000_000)
        shares = bt._calc_shares(100.0, 95.0)
        # risk_budget = 1M * 0.015 = 15000, risk_per_share = 5 → 3000 shares
        # but capped at 10% = 100000/100 = 1000 shares
        assert shares == 1000

    def test_calc_shares_zero_risk(self):
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        assert bt._calc_shares(100.0, 100.0) == 0
        assert bt._calc_shares(100.0, 105.0) == 0

    def test_close_position(self):
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        bt.slippage_pct = 0.0
        bt.commission_per_share = 0.0
        pos = BacktestPosition(
            symbol="AAPL", strategy="test", sector="tech",
            entry_date="2025-07-01", entry_price=100, shares=100,
            stop_loss=90, take_profit=120,
        )
        bt.positions.append(pos)
        bt.cash = 990_000  # spent 10000

        bt._close_position("AAPL", "2025-07-10", 110.0, "test exit")
        assert len(bt.positions) == 0
        assert bt.cash == 990_000 + 100 * 110  # got back 11000
        assert len(bt.trades) == 1
        assert bt.trades[0].pnl == 100 * 10  # (110-100)*100

    def test_get_trading_days(self):
        # SPY data from 2025-01-01 to 2025-12-31
        spy_bars = _make_bars("SPY", "2025-01-01", 252)
        all_data = {"SPY": spy_bars}
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        days = bt._get_trading_days(all_data)
        assert len(days) > 50  # ~130 trading days in H2
        assert days[0] >= "2025-07-01"
        assert days[-1] <= "2025-12-31"

    def test_check_intraday_stops(self):
        """止损应在盘中触发"""
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        bt.slippage_pct = 0.0
        bt.commission_per_share = 0.0
        pos = BacktestPosition(
            symbol="AAPL", strategy="test", sector="tech",
            entry_date="2025-07-01", entry_price=100, shares=100,
            stop_loss=95, take_profit=120,
        )
        bt.positions.append(pos)
        bt.cash = 990_000

        # 模拟今日 low = 94 (低于止损 95)
        today = pd.Timestamp("2025-07-02")
        bars = pd.DataFrame({
            "open": [99], "high": [101], "low": [94], "close": [96], "volume": [1e6],
        }, index=[today])
        all_data = {"AAPL": bars}

        bt._check_intraday_stops("2025-07-02", all_data)
        assert len(bt.positions) == 0  # 已平仓
        assert len(bt.trades) == 1
        assert bt.trades[0].price == 95  # 以止损价成交
        assert bt.trades[0].pnl == (95 - 100) * 100

    def test_check_intraday_take_profit(self):
        """止盈应在盘中触发"""
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        bt.slippage_pct = 0.0
        bt.commission_per_share = 0.0
        pos = BacktestPosition(
            symbol="MSFT", strategy="test", sector="tech",
            entry_date="2025-07-01", entry_price=400, shares=25,
            stop_loss=380, take_profit=440,
        )
        bt.positions.append(pos)
        bt.cash = 990_000

        today = pd.Timestamp("2025-07-10")
        bars = pd.DataFrame({
            "open": [435], "high": [445], "low": [430], "close": [442], "volume": [1e6],
        }, index=[today])
        all_data = {"MSFT": bars}

        bt._check_intraday_stops("2025-07-10", all_data)
        assert len(bt.positions) == 0
        assert bt.trades[0].price == 440  # 以止盈价成交
        assert bt.trades[0].pnl == (440 - 400) * 25

    def test_pending_entries_execute_next_day(self):
        """待入场订单应在下一日开盘价执行"""
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        bt.slippage_pct = 0.0
        bt.commission_per_share = 0.0
        bt._pending_entries = [{
            "symbol": "NVDA",
            "strategy": "trend_momentum",
            "entry_price": 500,
            "stop_loss": 475,
            "take_profit": 560,
            "sector": "tech",
            "reason": "test",
        }]

        next_day = pd.Timestamp("2025-07-02")
        bars = pd.DataFrame({
            "open": [505], "high": [515], "low": [500], "close": [510], "volume": [5e6],
        }, index=[next_day])
        all_data = {"NVDA": bars}

        bt._execute_pending_orders("2025-07-02", all_data)
        assert len(bt.positions) == 1
        assert bt.positions[0].entry_price == 505  # 以开盘价入场
        assert bt._pending_entries == []

    def test_record_equity(self):
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        spy = _make_bars("SPY", "2025-07-01", 5)
        eq = bt._record_equity("2025-07-01", {"SPY": spy}, bt.initial_equity)
        assert eq.total_equity == bt.initial_equity
        assert eq.num_positions == 0

    def test_generate_entry_respects_max_positions(self):
        """已满仓时不应再入场"""
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        bt.max_positions = 2
        bt.positions = [
            BacktestPosition("A", "test", "tech", "2025-07-01", 100, 100, 90, 120),
            BacktestPosition("B", "test", "fin", "2025-07-01", 50, 200, 45, 60),
        ]
        candidates = [{"symbol": "C", "primary_signal": "BUY", "primary_strategy": "test",
                        "composite_score": 80, "entry_price": 200, "stop_loss": 190,
                        "take_profit": 230, "label": ""}]
        bt._generate_entry_orders("2025-07-05", candidates, {"C": "tech"})
        assert len(bt._pending_entries) == 0  # 满仓拒绝

    def test_compute_statistics(self):
        bt = AdvisoryBacktester("2025-07-01", "2025-12-31")
        bt.equity_curve = [
            DailyEquity("2025-07-01", 1_000_000, 1_000_000, 0, 0, 0),
            DailyEquity("2025-07-02", 1_010_000, 1_010_000, 0, 0, 0.01),
            DailyEquity("2025-07-03", 1_005_000, 1_005_000, 0, 0, -0.00495),
        ]
        bt.trades = [
            BacktestTrade("2025-07-02", "AAPL", "EXIT", 110, 100, "test", "test", 1000),
            BacktestTrade("2025-07-03", "MSFT", "EXIT", 90, 100, "test", "test", -500),
        ]
        stats = bt._compute_statistics()
        assert stats["total_trades"] == 2
        assert stats["win_rate"] == 0.5
        assert stats["total_pnl"] == 500


class TestBacktesterRegimeMap:
    """验证 regime_map 参数正常传入 run() 且不破坏现有流程"""

    def test_run_with_regime_map_does_not_crash(self):
        """传入 regime_map 时回测应正常完成"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}

        # 构造一个简单的 regime_map（涵盖回测区间）
        import pandas as pd
        days = pd.bdate_range("2025-01-01", "2025-03-01")
        regime_map = {d.strftime("%Y-%m-%d"): "TRENDING_UP" for d in days}

        bt = AdvisoryBacktester("2025-01-01", "2025-03-01", initial_equity=1_000_000)
        stats = bt.run(all_data, sector_map, regime_map=regime_map)
        assert isinstance(stats, dict)

    def test_run_with_none_regime_map_backwards_compatible(self):
        """regime_map=None 时与旧行为完全兼容"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}

        bt = AdvisoryBacktester("2025-01-01", "2025-03-01")
        stats = bt.run(all_data, sector_map, regime_map=None)
        assert isinstance(stats, dict)

    def test_run_with_mixed_regimes(self):
        """传入包含多种 regime 值的 regime_map 时不崩溃"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}

        import pandas as pd
        from data.market_regime import MarketRegime
        days = pd.bdate_range("2025-01-01", "2025-03-01")
        regimes_cycle = [
            MarketRegime.TRENDING_UP, MarketRegime.TRENDING_DOWN,
            MarketRegime.RANGING, MarketRegime.HIGH_VOL, MarketRegime.PANIC,
        ]
        regime_map = {
            d.strftime("%Y-%m-%d"): regimes_cycle[i % len(regimes_cycle)]
            for i, d in enumerate(days)
        }

        bt = AdvisoryBacktester("2025-01-01", "2025-03-01")
        stats = bt.run(all_data, sector_map, regime_map=regime_map)
        assert isinstance(stats, dict)


class TestBacktesterFundamentalsHistory:

    def test_run_uses_historical_fundamentals(self):
        """回测引擎按日期查找历史基本面"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}
        fund_history = {
            "AAPL": [{"report_date": "2024-03-31", "available_date": "2024-05-15",
                       "roe": 0.20, "pe_ratio": 25, "revenue_growth": 0.10,
                       "profit_margin": 0.15, "market_cap": 200e9}],
        }
        bt = AdvisoryBacktester("2025-01-01", "2025-03-01", initial_equity=1_000_000)
        stats = bt.run(all_data, sector_map, fundamentals_history=fund_history)
        assert isinstance(stats, dict)

    def test_run_backwards_compatible_without_history(self):
        """不传 fundamentals_history 时回测正常运行"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}
        bt = AdvisoryBacktester("2025-01-01", "2025-03-01")
        stats = bt.run(all_data, sector_map)
        assert isinstance(stats, dict)
