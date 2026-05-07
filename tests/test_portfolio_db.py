"""Tests for advisory/portfolio/portfolio_db.py"""
from advisory.portfolio.portfolio_db import PortfolioDB


def test_init_creates_tables(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    tables = db.list_tables()
    expected = {
        "positions", "daily_scores", "daily_equity",
        "trade_log", "fundamentals_cache", "daily_prices"
    }
    assert expected.issubset(set(tables))
    db.close()


def test_insert_and_get_position(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.insert_position(
        symbol="AAPL", strategy="trend_momentum",
        entry_date="2026-03-20", entry_price=175.0,
        initial_shares=100, shares=100,
        stop_loss=165.0, take_profit=195.0,
        notes="EMA bullish alignment"
    )
    positions = db.get_open_positions()
    assert len(positions) == 1
    assert positions[0]["symbol"] == "AAPL"
    assert positions[0]["initial_shares"] == 100
    assert positions[0]["status"] == "OPEN"
    db.close()


def test_update_position_shares(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    pos_id = db.insert_position(
        symbol="NVDA", strategy="high52w_breakout",
        entry_date="2026-03-15", entry_price=900.0,
        initial_shares=20, shares=20,
        stop_loss=870.0, take_profit=960.0, notes="breakout"
    )
    db.update_position_shares(pos_id, new_shares=10)
    pos = db.get_position(pos_id)
    assert pos["shares"] == 10
    assert pos["initial_shares"] == 20
    db.close()


def test_close_position(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    pos_id = db.insert_position(
        symbol="MSFT", strategy="fundamental_tech",
        entry_date="2026-03-10", entry_price=420.0,
        initial_shares=50, shares=50,
        stop_loss=400.0, take_profit=460.0
    )
    db.close_position(pos_id, "2026-03-20", 450.0, 1500.0)
    pos = db.get_position(pos_id)
    assert pos["status"] == "CLOSED"
    assert pos["exit_price"] == 450.0
    assert pos["realized_pnl"] == 1500.0
    db.close()


def test_insert_trade_log(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.insert_trade_log(
        date="2026-03-20", symbol="AAPL", action="ENTRY",
        price=175.0, shares=100, strategy="trend_momentum", reason="signal"
    )
    logs = db.get_trade_log(symbol="AAPL")
    assert len(logs) == 1
    assert logs[0]["action"] == "ENTRY"
    db.close()


def test_insert_and_get_daily_equity(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.upsert_daily_equity(
        date="2026-03-20", total_equity=1005000,
        cash=800000, positions_value=205000,
        daily_pnl=5000, cumulative_pnl=5000
    )
    eq = db.get_daily_equity("2026-03-20")
    assert eq["total_equity"] == 1005000
    db.close()


def test_insert_daily_scores(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.upsert_daily_score(
        date="2026-03-20", symbol="AAPL", strategy="trend_momentum",
        score=85.0, signal="BUY", entry_price=175.0,
        stop_loss=165.0, take_profit=195.0,
        confidence=0.8, reason="EMA aligned"
    )
    scores = db.get_daily_scores("2026-03-20")
    assert len(scores) == 1
    assert scores[0]["score"] == 85.0
    db.close()


def test_upsert_fundamentals(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.upsert_fundamentals("AAPL", {
        "market_cap": 2.8e12, "pe_ratio": 28.5, "ps_ratio": 7.2,
        "roe": 0.47, "revenue_growth": 0.08, "profit_margin": 0.26,
        "sector": "Technology", "industry": "Consumer Electronics"
    })
    f = db.get_fundamentals("AAPL")
    assert f["pe_ratio"] == 28.5
    assert f["sector"] == "Technology"
    db.close()


def test_cleanup_old_scores(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.upsert_daily_score(
        date="2025-01-01", symbol="AAPL", strategy="trend_momentum",
        score=50, signal="NEUTRAL", entry_price=None,
        stop_loss=None, take_profit=None, confidence=0.3, reason="old"
    )
    db.upsert_daily_score(
        date="2026-03-20", symbol="AAPL", strategy="trend_momentum",
        score=85, signal="BUY", entry_price=175, stop_loss=165,
        take_profit=195, confidence=0.8, reason="new"
    )
    db.cleanup_old_scores(retention_days=180)
    assert len(db.get_daily_scores("2025-01-01")) == 0
    assert len(db.get_daily_scores("2026-03-20")) == 1
    db.close()


def test_daily_prices_batch(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    rows = [
        ("AAPL", "2026-03-20", 174.0, 176.0, 173.0, 175.0, 1000000),
        ("AAPL", "2026-03-21", 175.0, 178.0, 174.5, 177.0, 1200000),
    ]
    db.upsert_daily_prices_batch(rows)
    prices = db.get_daily_prices("AAPL")
    assert len(prices) == 2
    assert prices[0]["close"] == 175.0
    db.close()


# ── get_scores_history 扩展参数测试 ──────────────────────────────


def _seed_scores(db):
    """写入 4 条评分记录用于测试"""
    rows = [
        ("2026-04-01", "AAPL", "j2_signal",   80.0, "BUY",     150.0, 145.0, 0.0,   0.9, "J2 buy"),
        ("2026-04-01", "NVDA", "n2m3_signal",  75.0, "BUY",     900.0, 855.0, 981.0, 0.8, "N2M3 buy"),
        ("2026-04-01", "MSFT", "trend_momentum", 60.0, "NEUTRAL", None, None, None, 0.5, "no signal"),
        ("2026-04-02", "AAPL", "j2_signal",   45.0, "NEUTRAL", None, None, None, 0.4, "J2 neutral"),
    ]
    for date, sym, strat, score, signal, ep, sl, tp, conf, reason in rows:
        db.upsert_daily_score(
            date=date, symbol=sym, strategy=strat,
            score=score, signal=signal, entry_price=ep,
            stop_loss=sl, take_profit=tp, confidence=conf, reason=reason,
        )


def test_get_scores_history_strategies_filter(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db)
    results = db.get_scores_history(strategies=["j2_signal", "n2m3_signal"])
    strategies_found = {r["strategy"] for r in results}
    assert strategies_found == {"j2_signal", "n2m3_signal"}
    assert len(results) == 3   # 2 j2 + 1 n2m3
    db.close()


def test_get_scores_history_signal_filter(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db)
    results = db.get_scores_history(signal="BUY")
    assert all(r["signal"] == "BUY" for r in results)
    assert len(results) == 2
    db.close()


def test_get_scores_history_strategies_and_signal(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db)
    results = db.get_scores_history(
        strategies=["j2_signal", "n2m3_signal"],
        signal="BUY",
    )
    assert len(results) == 2
    assert all(r["signal"] == "BUY" for r in results)
    assert all(r["strategy"] in ("j2_signal", "n2m3_signal") for r in results)
    db.close()


def test_get_scores_history_strategies_overrides_strategy(tmp_db_path):
    """strategies 参数优先于 strategy 单参数"""
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db)
    results = db.get_scores_history(
        strategies=["j2_signal"],
        strategy="trend_momentum",  # 应被忽略
    )
    assert all(r["strategy"] == "j2_signal" for r in results)
    db.close()


def test_get_scores_history_backward_compatible(tmp_db_path):
    """无新参数时行为与原接口一致"""
    db = PortfolioDB(tmp_db_path)
    _seed_scores(db)
    results = db.get_scores_history(start_date="2026-04-01", end_date="2026-04-01")
    assert len(results) == 3  # 2026-04-01 共3条
    db.close()
