"""
Tests for hypo_trades — DB 层方法 + _manage_hypo_trades 业务逻辑

覆盖：
  DB 层：create / duplicate-ignored / close-profit / close-stop / supersede /
          get_closed_excludes_superseded
  逻辑层：新建仓 / 跳过非新进候选 / 入场当日不平仓 / 历史重跑跳过未来持仓 /
           次日止盈 / 次日止损 / 重新出现时 supersede 旧仓
"""
from __future__ import annotations

import pandas as pd
import pytest

from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.run_daily import _manage_hypo_trades, _add_consecutive_days


# ── 测试辅助 ──────────────────────────────────────────────────────

def _make_bars(
    date: str,
    open_: float = 100.0,
    high: float = 110.0,
    low: float = 90.0,
    close: float = 105.0,
) -> pd.DataFrame:
    """构造单日 OHLCV DataFrame，index 为 DatetimeIndex。"""
    return pd.DataFrame(
        {"open": [open_], "high": [high], "low": [low],
         "close": [close], "volume": [1_000_000]},
        index=pd.DatetimeIndex([date]),
    )


def _candidate(
    symbol: str = "AAPL",
    consec: int = 1,
    ep: float = 100.0,
    sl: float = 90.0,
    tp: float = 130.0,
) -> dict:
    return {
        "symbol": symbol, "sector": "tech",
        "consecutive_days": consec,
        "entry_price": ep, "stop_loss": sl, "take_profit": tp,
        "composite_score": 75.0, "label": "BUY",
    }


# ── DB 层：基础 CRUD ───────────────────────────────────────────────

def test_create_hypo_trade_basic(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    created = db.create_hypo_trade(
        "2026-04-22", "AAPL", "tech", 100.0, 90.0, 130.0,
    )
    assert created is True
    trades = db.get_hypo_trades(status="OPEN")
    assert len(trades) == 1
    assert trades[0]["symbol"] == "AAPL"
    assert trades[0]["status"] == "OPEN"
    db.close()


def test_create_hypo_trade_same_date_duplicate_ignored(tmp_db_path):
    """同日同股票的 INSERT OR IGNORE 不新增记录，返回 False。"""
    db = PortfolioDB(tmp_db_path)
    db.create_hypo_trade("2026-04-22", "AAPL", "tech", 100.0, 90.0, 130.0)
    created_again = db.create_hypo_trade(
        "2026-04-22", "AAPL", "tech", 105.0, 92.0, 135.0,
    )
    assert created_again is False
    assert len(db.get_hypo_trades()) == 1
    db.close()


def test_close_hypo_trade_profit(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.create_hypo_trade("2026-04-22", "AAPL", "tech", 100.0, 90.0, 130.0)
    trade_id = db.get_hypo_trades()[0]["id"]
    db.close_hypo_trade(trade_id, "2026-04-24", 130.0, "PROFIT", 3.0)
    trade = db.get_hypo_trades()[0]
    assert trade["status"] == "PROFIT_TAKEN"
    assert trade["exit_date"] == "2026-04-24"
    assert trade["r_multiple"] == 3.0
    db.close()


def test_close_hypo_trade_stop(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.create_hypo_trade("2026-04-22", "AAPL", "tech", 100.0, 90.0, 130.0)
    trade_id = db.get_hypo_trades()[0]["id"]
    db.close_hypo_trade(trade_id, "2026-04-24", 90.0, "STOP", -1.0)
    trade = db.get_hypo_trades()[0]
    assert trade["status"] == "STOPPED"
    assert trade["r_multiple"] == -1.0
    db.close()


def test_supersede_hypo_trade(tmp_db_path):
    """supersede_hypo_trade 将 OPEN 改为 SUPERSEDED，不再出现在 OPEN 查询中。"""
    db = PortfolioDB(tmp_db_path)
    db.create_hypo_trade("2026-04-20", "AAPL", "tech", 95.0, 85.0, 123.5)
    trade_id = db.get_hypo_trades(status="OPEN")[0]["id"]
    db.supersede_hypo_trade(trade_id)
    assert len(db.get_hypo_trades(status="OPEN")) == 0
    all_trades = db.get_hypo_trades()
    assert all_trades[0]["status"] == "SUPERSEDED"
    db.close()


def test_get_closed_hypo_trades_excludes_superseded(tmp_db_path):
    """get_closed_hypo_trades 不返回 SUPERSEDED 记录，只返回真实平仓记录。"""
    db = PortfolioDB(tmp_db_path)
    # 正常止盈
    db.create_hypo_trade("2026-04-22", "AAPL", "tech", 100.0, 90.0, 130.0)
    aapl_id = db.get_hypo_trades(status="OPEN")[0]["id"]
    db.close_hypo_trade(aapl_id, "2026-04-25", 130.0, "PROFIT", 3.0)
    # 被取代
    db.create_hypo_trade("2026-04-22", "MSFT", "tech", 200.0, 185.0, 245.0)
    msft_id = db.get_hypo_trades(status="OPEN")[0]["id"]
    db.supersede_hypo_trade(msft_id)

    closed = db.get_closed_hypo_trades()
    assert len(closed) == 1
    assert closed[0]["symbol"] == "AAPL"
    db.close()


# ── 逻辑层：_manage_hypo_trades ───────────────────────────────────

def test_manage_creates_new_trade_for_new_candidate(tmp_db_path):
    """consecutive_days==1 的候选应自动创建假设入场记录。"""
    db = PortfolioDB(tmp_db_path)
    bars = {"AAPL": _make_bars("2026-04-22")}
    candidates = [_candidate("AAPL", consec=1)]

    _manage_hypo_trades(db, candidates, "2026-04-22", {"AAPL": 105.0}, bars)

    open_trades = db.get_hypo_trades(status="OPEN")
    assert len(open_trades) == 1
    assert open_trades[0]["symbol"] == "AAPL"
    assert open_trades[0]["entry_date"] == "2026-04-22"
    db.close()


def test_manage_skips_non_new_candidate(tmp_db_path):
    """consecutive_days > 1 的候选不创建新持仓。"""
    db = PortfolioDB(tmp_db_path)
    bars = {"AAPL": _make_bars("2026-04-22")}
    candidates = [_candidate("AAPL", consec=3)]

    _manage_hypo_trades(db, candidates, "2026-04-22", {"AAPL": 105.0}, bars)

    assert len(db.get_hypo_trades()) == 0
    db.close()


def test_manage_no_same_day_close(tmp_db_path):
    """入场当天即使 high >= take_profit，也不触发平仓。"""
    db = PortfolioDB(tmp_db_path)
    # 当日 high=135 已超过 tp=130
    bars = {"AAPL": _make_bars("2026-04-22", high=135.0, low=88.0, close=132.0)}
    candidates = [_candidate("AAPL", consec=1, ep=100.0, sl=90.0, tp=130.0)]

    _manage_hypo_trades(db, candidates, "2026-04-22", {"AAPL": 132.0}, bars)

    trade = db.get_hypo_trades()[0]
    assert trade["status"] == "OPEN"
    assert trade["exit_date"] is None
    db.close()


def test_manage_historical_rescan_skips_future_trade(tmp_db_path):
    """历史重跑（run_date < entry_date）时，不关闭未来建立的持仓。"""
    db = PortfolioDB(tmp_db_path)
    # 预建 4/25 的持仓（模拟未来已建）
    db.create_hypo_trade("2026-04-25", "AAPL", "tech", 100.0, 90.0, 130.0)

    # 重跑 4/21：stop level 触达
    bars = {"AAPL": _make_bars("2026-04-21", high=92.0, low=85.0, close=87.0)}
    _manage_hypo_trades(db, [], "2026-04-21", {"AAPL": 87.0}, bars)

    trade = db.get_hypo_trades()[0]
    assert trade["status"] == "OPEN"
    assert trade["exit_date"] is None
    db.close()


def test_manage_profit_taken_next_day(tmp_db_path):
    """入场次日 high >= take_profit → PROFIT_TAKEN，r_multiple 正确。"""
    db = PortfolioDB(tmp_db_path)
    # ep=100, sl=90, tp=130 → r = (130-100)/(100-90) = 3.0
    db.create_hypo_trade("2026-04-22", "AAPL", "tech", 100.0, 90.0, 130.0)

    bars = {"AAPL": _make_bars("2026-04-23", high=135.0, low=98.0, close=132.0)}
    _manage_hypo_trades(db, [], "2026-04-23", {"AAPL": 132.0}, bars)

    trade = db.get_hypo_trades()[0]
    assert trade["status"] == "PROFIT_TAKEN"
    assert trade["exit_date"] == "2026-04-23"
    assert abs(trade["r_multiple"] - 3.0) < 0.01
    db.close()


def test_manage_stop_loss_next_day(tmp_db_path):
    """入场次日 low <= stop_loss → STOPPED，r_multiple = -1.0。"""
    db = PortfolioDB(tmp_db_path)
    db.create_hypo_trade("2026-04-22", "AAPL", "tech", 100.0, 90.0, 130.0)

    bars = {"AAPL": _make_bars("2026-04-23", high=102.0, low=88.0, close=89.0)}
    _manage_hypo_trades(db, [], "2026-04-23", {"AAPL": 89.0}, bars)

    trade = db.get_hypo_trades()[0]
    assert trade["status"] == "STOPPED"
    assert trade["exit_date"] == "2026-04-23"
    assert abs(trade["r_multiple"] - (-1.0)) < 0.01
    db.close()


def test_manage_supersedes_existing_open_on_re_entry(tmp_db_path):
    """同一 symbol 重新出现为新候选（consecutive_days==1）时，旧持仓 → SUPERSEDED，新仓创建。"""
    db = PortfolioDB(tmp_db_path)
    # 旧持仓 4/20
    db.create_hypo_trade("2026-04-20", "AAPL", "tech", 95.0, 85.0, 123.5)
    old_id = db.get_hypo_trades()[0]["id"]

    bars = {"AAPL": _make_bars("2026-04-25")}
    candidates = [_candidate("AAPL", consec=1, ep=100.0, sl=90.0, tp=130.0)]
    _manage_hypo_trades(db, candidates, "2026-04-25", {"AAPL": 100.0}, bars)

    all_trades = db.get_hypo_trades()
    assert len(all_trades) == 2
    old = next(t for t in all_trades if t["id"] == old_id)
    new = next(t for t in all_trades if t["id"] != old_id)
    assert old["status"] == "SUPERSEDED"
    assert new["status"] == "OPEN"
    assert new["entry_date"] == "2026-04-25"
    assert new["entry_price"] == 100.0
    db.close()


def test_manage_no_negative_holding_days_on_historical_rescan(tmp_db_path):
    """历史重跑时，未来持仓不出现在 remaining（避免负持仓天数）。"""
    db = PortfolioDB(tmp_db_path)
    # 模拟 4/25 daily 已跑，建立了 AAPL(4/25) OPEN
    db.create_hypo_trade("2026-04-25", "AAPL", "tech", 100.0, 90.0, 130.0)

    # 重跑 4/24（historical rescan），AAPL 不在候选中
    bars = {"AAPL": _make_bars("2026-04-24")}
    remaining, _ = _manage_hypo_trades(db, [], "2026-04-24", {"AAPL": 98.0}, bars)

    # 4/25 持仓不应出现在 4/24 的 remaining 中（避免 holding_days=-1）
    assert len(remaining) == 0
    # 4/25 持仓应保持 OPEN 不受影响
    assert db.get_hypo_trades(status="OPEN")[0]["entry_date"] == "2026-04-25"
    db.close()


def test_manage_same_date_open_not_superseded_on_rescan(tmp_db_path):
    """同日重跑时，同日已有 OPEN 持仓不会因 UNIQUE 冲突而消失。"""
    db = PortfolioDB(tmp_db_path)
    # 模拟 4/25 daily 已建立 AAPL(4/25) OPEN
    db.create_hypo_trade("2026-04-25", "AAPL", "tech", 100.0, 90.0, 130.0)
    original_id = db.get_hypo_trades()[0]["id"]

    # 4/25 rescan，AAPL 再次出现为新候选（consecutive_days==1）
    bars = {"AAPL": _make_bars("2026-04-25")}
    candidates = [_candidate("AAPL", consec=1, ep=101.0, sl=91.0, tp=131.0)]
    remaining, _ = _manage_hypo_trades(db, candidates, "2026-04-25", {"AAPL": 101.0}, bars)

    # 同日持仓应保留（不因 UNIQUE 冲突消失），且仍为 OPEN
    open_trades = db.get_hypo_trades(status="OPEN")
    assert len(open_trades) == 1
    assert open_trades[0]["id"] == original_id  # 原持仓保留，未被替换
    assert len(remaining) == 1
    db.close()


# ── _add_consecutive_days 单元测试 ───────────────────────────────────

def _seed_scores(db, symbol: str, date_signals: dict[str, list[str]]) -> None:
    """向 DB 写入指定日期的主策略 BUY 信号（用于 consecutive_days 测试）。"""
    strats = ["trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"]
    for date, buy_strats in date_signals.items():
        for s in strats:
            sig = "BUY" if s in buy_strats else "HOLD"
            db.upsert_daily_score(date, symbol, s, 75.0 if sig == "BUY" else 30.0,
                                  sig, 100.0, 90.0, 130.0, 0.8, "test")


def test_add_consecutive_days_first_appearance(tmp_db_path):
    """第一次出现（无历史 BUY 记录）→ consecutive_days=1。"""
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db, "AAPL", {"2026-04-22": ["trend_momentum", "fundamental_tech"]})
    candidates = [_candidate("AAPL")]
    _add_consecutive_days(db, candidates, "2026-04-22")
    assert candidates[0]["consecutive_days"] == 1
    db.close()


def test_add_consecutive_days_second_day(tmp_db_path):
    """前一日也满足门槛 → consecutive_days=2（非新信号）。"""
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db, "AAPL", {
        "2026-04-21": ["trend_momentum", "fundamental_tech"],
        "2026-04-22": ["trend_momentum", "fundamental_tech"],
    })
    candidates = [_candidate("AAPL")]
    _add_consecutive_days(db, candidates, "2026-04-22")
    assert candidates[0]["consecutive_days"] == 2
    db.close()


def test_add_consecutive_days_today_only_1buy_does_not_reset_streak(tmp_db_path):
    """昨天有 2 个 BUY，今天只有 1 个 BUY（当天评分弱）→ 不重置连续 streak，
    consecutive_days 应为 2（=昨天连续1天 +1），而非 1（即不应触发 supersede）。"""
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db, "AAPL", {
        "2026-04-21": ["trend_momentum", "fundamental_tech"],   # 2 BUY 满足门槛
        "2026-04-22": ["trend_momentum"],                        # 仅 1 BUY，低于门槛 2
    })
    candidates = [_candidate("AAPL")]
    _add_consecutive_days(db, candidates, "2026-04-22")
    # 关键：不因为今天只有 1 BUY 就把连续天数清零
    assert candidates[0]["consecutive_days"] == 2
    db.close()


def test_add_consecutive_days_gap_breaks_streak(tmp_db_path):
    """昨天（4/21）不满足门槛 → 今天（4/22）是新信号，consecutive_days=1。"""
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db, "AAPL", {
        "2026-04-21": ["trend_momentum"],                        # 1 BUY，不满足
        "2026-04-22": ["trend_momentum", "fundamental_tech"],   # 2 BUY
    })
    candidates = [_candidate("AAPL")]
    _add_consecutive_days(db, candidates, "2026-04-22")
    assert candidates[0]["consecutive_days"] == 1
    db.close()


def test_add_consecutive_consecutive_does_not_supersede_existing_open(tmp_db_path):
    """昨天有持仓的股票今天仅 1 BUY 不应触发 supersede（consecutive_days≥2）。"""
    db = PortfolioDB(tmp_db_path)
    # 建立昨日持仓
    db.create_hypo_trade("2026-04-21", "AAPL", "tech", 100.0, 90.0, 130.0)
    old_id = db.get_hypo_trades()[0]["id"]

    # 评分：昨天 2 BUY，今天 1 BUY
    _seed_scores(db, "AAPL", {
        "2026-04-21": ["trend_momentum", "fundamental_tech"],
        "2026-04-22": ["trend_momentum"],
    })

    # low=95 避免触发 stop_loss=90；high=105 不触达 take_profit=130
    bars = {"AAPL": _make_bars("2026-04-22", high=105.0, low=95.0, close=102.0)}
    candidates = [_candidate("AAPL", consec=99)]  # 占位，由 _add_consecutive_days 覆盖
    _add_consecutive_days(db, candidates, "2026-04-22")
    assert candidates[0]["consecutive_days"] == 2  # 昨天满足门槛 → 不是新信号
    _manage_hypo_trades(db, candidates, "2026-04-22", {"AAPL": 102.0}, bars)

    # 旧持仓不应被 supersede
    trade = db.get_hypo_trades(status="OPEN")[0]
    assert trade["id"] == old_id
    assert trade["status"] == "OPEN"
    db.close()
