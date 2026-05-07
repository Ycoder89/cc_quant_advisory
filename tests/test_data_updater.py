"""
tests/test_data_updater.py — DataUpdater.as_of_date 隔离测试

覆盖范围：
  1. get_daily_bars — as_of_date 截止过滤（核心隔离逻辑）
  2. get_daily_bars — close=0 脏行过滤
  3. update() — 数据已存在且足够时跳过 yfinance 下载
  4. update() — as_of_date 决定 end_date（mock yfinance 验证参数）
"""
from __future__ import annotations

import unittest.mock as mock
from datetime import date, timedelta

import pandas as pd
import pytest

from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.universe.data_updater import DataUpdater


# ── helpers ────────────────────────────────────────────────────────────────

def _make_db(tmp_path) -> PortfolioDB:
    return PortfolioDB(str(tmp_path / "test_du.db"))


def _insert_prices(db: PortfolioDB, symbol: str, date_close_pairs: list[tuple[str, float]]):
    """向 DB 写入一组 (date, close) 行，open/high/low/volume 用固定值。"""
    rows = [
        (symbol, d, 10.0, 12.0, 9.0, c, 1_000_000.0)
        for d, c in date_close_pairs
    ]
    db.upsert_daily_prices_batch(rows)


def _make_updater(db: PortfolioDB, lookback_days: int = 400) -> DataUpdater:
    return DataUpdater(db=db, lookback_days=lookback_days)


def _date_str(days_offset: int) -> str:
    """今天 + days_offset 天，格式 YYYY-MM-DD"""
    return (date.today() + timedelta(days=days_offset)).strftime("%Y-%m-%d")


# ── TestGetDailyBars_AsOfDate ──────────────────────────────────────────────

class TestGetDailyBarsAsOfDate:
    """get_daily_bars(as_of_date=...) 的隔离边界测试"""

    def test_no_as_of_date_returns_all_rows(self, tmp_path):
        """不传 as_of_date 时，返回所有日期的数据。"""
        db = _make_db(tmp_path)
        pairs = [("2026-01-01", 100.0), ("2026-02-01", 110.0), ("2026-03-01", 120.0)]
        _insert_prices(db, "AAPL", pairs)
        du = _make_updater(db)

        df = du.get_daily_bars("AAPL")
        assert len(df) == 3

    def test_as_of_date_excludes_later_rows(self, tmp_path):
        """as_of_date='2026-02-01' 时，2026-03-01 的行不应出现。"""
        db = _make_db(tmp_path)
        pairs = [("2026-01-01", 100.0), ("2026-02-01", 110.0), ("2026-03-01", 120.0)]
        _insert_prices(db, "AAPL", pairs)
        du = _make_updater(db)

        df = du.get_daily_bars("AAPL", as_of_date="2026-02-01")
        assert len(df) == 2
        assert df.index.max() == pd.Timestamp("2026-02-01")

    def test_as_of_date_is_inclusive(self, tmp_path):
        """as_of_date 当天的数据应被包含（边界含）。"""
        db = _make_db(tmp_path)
        _insert_prices(db, "AAPL", [("2026-04-10", 200.0)])
        du = _make_updater(db)

        df = du.get_daily_bars("AAPL", as_of_date="2026-04-10")
        assert len(df) == 1
        assert df["close"].iloc[0] == 200.0

    def test_as_of_date_before_all_data_returns_empty(self, tmp_path):
        """as_of_date 早于所有数据时，返回空 DataFrame。"""
        db = _make_db(tmp_path)
        _insert_prices(db, "AAPL", [("2026-04-10", 200.0), ("2026-04-11", 201.0)])
        du = _make_updater(db)

        df = du.get_daily_bars("AAPL", as_of_date="2026-01-01")
        assert df.empty

    def test_historical_rerun_does_not_see_future_data(self, tmp_path):
        """
        历史重跑核心场景：DB 中已有 4 月 10 日数据，
        以 as_of_date='2026-04-06' 读取时不应看到 4 月 10 日的行。
        （防止历史报告用未来 EMA 计算入场价）
        """
        db = _make_db(tmp_path)
        pairs = [
            ("2026-04-04", 400.0),
            ("2026-04-05", 402.0),  # 周六，写入但不影响逻辑
            ("2026-04-07", 405.0),
            ("2026-04-10", 420.0),  # "未来"数据
        ]
        _insert_prices(db, "TPL", pairs)
        du = _make_updater(db)

        df = du.get_daily_bars("TPL", as_of_date="2026-04-07")
        dates = df.index.strftime("%Y-%m-%d").tolist()
        assert "2026-04-10" not in dates, "as_of_date 隔离失败：4月10日数据泄露到历史重跑"
        assert "2026-04-07" in dates

    def test_two_symbols_isolated_independently(self, tmp_path):
        """两只股票的 as_of_date 过滤相互独立，不互相干扰。"""
        db = _make_db(tmp_path)
        _insert_prices(db, "AAPL", [("2026-01-01", 100.0), ("2026-03-01", 110.0)])
        _insert_prices(db, "MSFT", [("2026-01-01", 200.0), ("2026-03-01", 210.0)])
        du = _make_updater(db)

        df_aapl = du.get_daily_bars("AAPL", as_of_date="2026-01-31")
        df_msft = du.get_daily_bars("MSFT", as_of_date="2026-03-31")
        assert len(df_aapl) == 1   # 只有 Jan 行
        assert len(df_msft) == 2   # Jan + Mar 都在


# ── TestGetDailyBars_CleanData ─────────────────────────────────────────────

class TestGetDailyBarsCleanData:
    """get_daily_bars 对 close=0 脏行的过滤测试"""

    def test_close_zero_rows_filtered(self, tmp_path):
        """DB 中 close=0 的行应被过滤，不出现在返回 DataFrame 中。"""
        db = _make_db(tmp_path)
        rows = [
            ("NVDA", "2026-01-01", 10.0, 12.0, 9.0, 0.0,   1_000_000.0),  # 脏行
            ("NVDA", "2026-01-02", 10.0, 12.0, 9.0, 500.0, 1_000_000.0),  # 正常行
        ]
        db.upsert_daily_prices_batch(rows)
        du = _make_updater(db)

        df = du.get_daily_bars("NVDA")
        assert len(df) == 1
        assert df["close"].iloc[0] == 500.0

    def test_all_clean_rows_preserved(self, tmp_path):
        """无脏行时返回全部数据，不丢行。"""
        db = _make_db(tmp_path)
        pairs = [(f"2026-01-0{i}", float(100 + i)) for i in range(1, 6)]
        _insert_prices(db, "TSLA", pairs)
        du = _make_updater(db)

        df = du.get_daily_bars("TSLA")
        assert len(df) == 5

    def test_mixed_dirty_and_clean_with_as_of_date(self, tmp_path):
        """as_of_date 过滤 + close=0 过滤同时生效时，结果应取交集。"""
        db = _make_db(tmp_path)
        rows = [
            ("AMD", "2026-01-01", 10.0, 12.0, 9.0, 100.0, 500.0),  # 正常，在范围内
            ("AMD", "2026-01-02", 10.0, 12.0, 9.0, 0.0,   500.0),  # 脏行，在范围内
            ("AMD", "2026-01-03", 10.0, 12.0, 9.0, 105.0, 500.0),  # 正常，超出范围
        ]
        db.upsert_daily_prices_batch(rows)
        du = _make_updater(db)

        df = du.get_daily_bars("AMD", as_of_date="2026-01-02")
        # close=0 被过滤，2026-01-03 被 as_of_date 过滤 → 只剩 2026-01-01
        assert len(df) == 1
        assert df.index[0] == pd.Timestamp("2026-01-01")


# ── TestUpdate_SkipsDownload ──────────────────────────────────────────────

class TestUpdateSkipsDownload:
    """update() 当 DB 数据已足够时，不调用 yfinance。"""

    def _insert_many_bars(self, db: PortfolioDB, symbol: str, n: int, as_of: str):
        """写入 n 条有效 bar，最新一条 = as_of 当天，向前倒推 n-1 个交易日。
        这样 get_latest_price_date 返回 as_of，满足"数据已是最新"的判断。
        """
        as_of_dt = pd.Timestamp(as_of)
        pairs = []
        for i in range(n - 1, -1, -1):  # i=0 → as_of 当天
            d = (as_of_dt - pd.tseries.offsets.BDay(i)).strftime("%Y-%m-%d")
            pairs.append((d, 100.0 + i))
        _insert_prices(db, symbol, pairs)

    def test_skips_yfinance_when_data_current_and_sufficient(self, tmp_path):
        """
        DB 已有截止日当天数据且 bars >= 210 时，update() 不应调用 yfinance.download。
        """
        as_of = "2026-04-10"
        db = _make_db(tmp_path)
        self._insert_many_bars(db, "AAPL", 250, as_of)  # 250 bars，足够
        du = _make_updater(db)

        with mock.patch("yfinance.download") as mock_dl:
            du.update(["AAPL"], as_of_date=as_of)
            mock_dl.assert_not_called()

    def test_calls_yfinance_when_data_missing(self, tmp_path):
        """
        DB 中没有该 symbol 数据时，update() 应尝试调用 yfinance.download。
        """
        as_of = "2026-04-10"
        db = _make_db(tmp_path)  # 空 DB
        du = _make_updater(db)

        empty_df = pd.DataFrame()
        with mock.patch("yfinance.download", return_value=empty_df) as mock_dl:
            du.update(["AAPL"], as_of_date=as_of)
            mock_dl.assert_called_once()


# ── TestUpdate_EndDateCalculation ────────────────────────────────────────

class TestUpdateEndDateCalculation:
    """update() 传入 as_of_date 时，yfinance 的 end 参数应为 as_of_date 次日。"""

    def test_end_date_is_day_after_as_of_date(self, tmp_path):
        """
        as_of_date='2026-04-06'（历史重跑）→ yfinance end='2026-04-07'，
        而非今天日期。这是 as_of_date 隔离的关键：防止下载超出截止日的数据。
        """
        as_of = "2026-04-06"
        expected_end = "2026-04-07"
        db = _make_db(tmp_path)
        du = _make_updater(db)

        captured_kwargs: dict = {}

        def fake_download(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return pd.DataFrame()  # 空返回，避免后续处理报错

        with mock.patch("yfinance.download", side_effect=fake_download):
            du.update(["AAPL"], as_of_date=as_of)

        assert "end" in captured_kwargs, "yfinance.download 未收到 end 参数"
        assert captured_kwargs["end"] == expected_end, (
            f"end 应为 {expected_end}（as_of_date 次日），实际为 {captured_kwargs['end']} — "
            "历史重跑将引入未来数据"
        )

    def test_end_date_differs_from_today_for_historical_run(self, tmp_path):
        """
        历史重跑时 end_date 必须不等于今天（否则 as_of_date 隔离无效）。
        """
        as_of = "2026-01-15"   # 明确的历史日期
        today_str = date.today().strftime("%Y-%m-%d")
        db = _make_db(tmp_path)
        du = _make_updater(db)

        captured_kwargs: dict = {}

        def fake_download(*args, **kwargs):
            captured_kwargs.update(kwargs)
            return pd.DataFrame()

        with mock.patch("yfinance.download", side_effect=fake_download):
            du.update(["AAPL"], as_of_date=as_of)

        end = captured_kwargs.get("end", "")
        assert end != today_str, (
            f"历史重跑（as_of={as_of}）的 end_date 不应是今天({today_str})，"
            "否则会引入未来数据"
        )
