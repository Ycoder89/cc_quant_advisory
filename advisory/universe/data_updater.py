"""
advisory/universe/data_updater.py — yfinance 日线数据批量下载与缓存

优先使用 yfinance 下载日线数据，存入 advisory.db 的 daily_prices 表。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pandas as pd

from advisory.portfolio.portfolio_db import PortfolioDB

logger = logging.getLogger(__name__)


class DataUpdater:
    """日线数据更新器"""

    def __init__(self, db: PortfolioDB, lookback_days: int = 365):
        self.db = db
        self.lookback_days = lookback_days

    def update(self, symbols: list[str], as_of_date: str | None = None) -> dict[str, pd.DataFrame]:
        """
        批量更新日线数据。增量下载（只下载缺失日期）。

        as_of_date: 数据截止日（含当天，即 run_date）。默认为今天。
                    设置此参数可防止历史重跑时引入未来数据。

        返回: {symbol: DataFrame} 包含完整回溯期数据
        """
        import yfinance as yf

        # 下载截止：as_of_date 的次日（yfinance end 为不含），默认今天次日
        if as_of_date:
            _as_of = datetime.strptime(as_of_date, "%Y-%m-%d")
        else:
            _as_of = datetime.now()
        end_date = (_as_of + timedelta(days=1)).strftime("%Y-%m-%d")
        start_date = (_as_of - timedelta(days=self.lookback_days)).strftime("%Y-%m-%d")

        # 找出需要下载的符号和起始日期
        # 最低有效 bar 数：评分器需要至少 210 根（EMA200 + 预热）
        MIN_VALID_BARS = 210
        # 将 end_date 转为日期字符串（不含日）用于比较：yfinance end 为不含，故比较时用前一天
        cutoff_date = _as_of.strftime("%Y-%m-%d")  # 即 as_of_date（含）
        to_download = {}
        for sym in symbols:
            latest = self.db.get_latest_price_date(sym)
            if latest and latest >= cutoff_date:
                # 已是最新（DB 已有截止日的数据），但仍要检查有效 bar 数是否足够
                valid_bars = self.get_daily_bars(sym, as_of_date=as_of_date)
                if len(valid_bars) >= MIN_VALID_BARS:
                    continue  # 数据完整，跳过
                # 有效数据不足（可能历史有大量 close=0 脏行），强制从头重下
                logger.warning(
                    f"[DataUpdater] {sym} 有效 bar 数 {len(valid_bars)} < {MIN_VALID_BARS}，"
                    f"强制从头重新下载（DB 可能含脏数据）"
                )
                dl_start = start_date
            else:
                dl_start = latest if latest else start_date
            to_download[sym] = dl_start

        if to_download:
            # 批量下载
            dl_symbols = list(to_download.keys())
            logger.info(f"[DataUpdater] 下载 {len(dl_symbols)} 只股票日线数据...")
            try:
                data = yf.download(
                    dl_symbols,
                    start=min(to_download.values()),
                    end=end_date,
                    group_by="ticker" if len(dl_symbols) > 1 else None,
                    progress=False,
                    threads=True,
                )
                self._save_to_db(data, dl_symbols)
            except Exception as e:
                logger.error(f"[DataUpdater] yfinance 批量下载失败: {e}")
                # 逐只下载作为 fallback
                for sym in dl_symbols:
                    try:
                        single = yf.download(sym, start=to_download[sym],
                                             end=end_date, progress=False)
                        if not single.empty:
                            self._save_single(sym, single)
                    except Exception as e2:
                        logger.warning(f"[DataUpdater] {sym} 下载失败: {e2}")

        # 从 DB 读取并返回（限制到 as_of_date，防止读到未来数据）
        result = {}
        for sym in symbols:
            df = self.get_daily_bars(sym, as_of_date=as_of_date)
            if not df.empty:
                result[sym] = df
        return result

    def get_daily_bars(
        self, symbol: str, lookback_days: int | None = None,
        as_of_date: str | None = None,
    ) -> pd.DataFrame:
        """从 SQLite 读取日线数据，返回 DataFrame（自动过滤 close=0 脏行）

        as_of_date: 若指定，则只返回该日期及之前的数据，防止历史重跑读到未来行情。
        """
        days = lookback_days or self.lookback_days
        start = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = self.db.get_daily_prices(symbol, start_date=start)
        if not rows:
            return pd.DataFrame()
        df = pd.DataFrame(rows)
        df["date"] = pd.to_datetime(df["date"])
        df = df.set_index("date").sort_index()
        df = df[df["close"] > 0]   # 过滤掉因批量下载失败写入的 close=0 脏行
        if as_of_date:
            df = df[df.index <= pd.Timestamp(as_of_date)]
        return df[["open", "high", "low", "close", "volume"]]

    def _save_to_db(self, data: pd.DataFrame, symbols: list[str]):
        """将 yfinance 返回的数据写入 DB"""
        if len(symbols) == 1:
            self._save_single(symbols[0], data)
            return

        for sym in symbols:
            try:
                if sym in data.columns.get_level_values(0):
                    df = data[sym].dropna(how="all")
                    self._save_single(sym, df)
            except Exception as e:
                logger.warning(f"[DataUpdater] 保存 {sym} 数据失败: {e}")

    def _save_single(self, symbol: str, df: pd.DataFrame):
        """保存单只股票数据到 DB（自动过滤 close=0/NaN 的无效行）"""
        if df.empty:
            return
        rows = []
        for idx, row in df.iterrows():
            date_str = idx.strftime("%Y-%m-%d") if hasattr(idx, "strftime") else str(idx)[:10]
            try:
                close_raw = row.get("Close", row.get("close", None))
                if close_raw is None:
                    continue
                import math
                close_f = float(close_raw)
                if math.isnan(close_f) or close_f <= 0:
                    continue  # 跳过无效收盘价，防止脏数据污染 DB
                rows.append((
                    symbol, date_str,
                    float(row.get("Open", row.get("open", 0))),
                    float(row.get("High", row.get("high", 0))),
                    float(row.get("Low", row.get("low", 0))),
                    close_f,
                    float(row.get("Volume", row.get("volume", 0))),
                ))
            except (ValueError, TypeError):
                continue
        if rows:
            self.db.upsert_daily_prices_batch(rows)
            logger.info(f"[DataUpdater] {symbol}: 保存 {len(rows)} 条日线数据")
