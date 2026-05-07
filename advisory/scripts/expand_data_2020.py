"""
advisory/scripts/expand_data_2020.py — 将 advisory daily_prices 数据扩展到 2020-01-01

数据源优先级：
  1. cc_quant_horse stocks_data.db（30 只股票已有，直接复用）
  2. yfinance 下载（其余 105 只）

运行方法：
    cd D:/Python_Projects/cc_quant_advisory
    python -m advisory.scripts.expand_data_2020
"""
from __future__ import annotations

import logging
import sqlite3
import time
from datetime import datetime, timedelta
from pathlib import Path

import pandas as pd

logger = logging.getLogger(__name__)

ADVISORY_DB = Path("D:/Python_Projects/cc_quant_advisory/data/db/advisory.db")
HORSE_DB    = Path("D:/Python_Projects/cc_quant_horse/data/db/stocks_data.db")

DATA_START  = "2020-01-01"       # 目标起始日期
DATA_END    = "2026-04-05"       # 对齐当前数据

# 30 只可从 cc_quant_horse 获取
HORSE_SYMBOLS = [
    "AAPL", "AMD", "AMZN", "AVGO", "BA", "BABA", "COIN", "COST", "CRCL",
    "CRWD", "DDOG", "GOOG", "IBIT", "INTC", "LULU", "META", "MRVL", "MSFT",
    "MU", "NET", "NOW", "NVDA", "ORCL", "PLTR", "QCOM", "SNOW", "TSLA",
    "UNH", "WMT", "ZS",
]

# 其余 105 只需从 yfinance 下载
YFINANCE_SYMBOLS = [
    "ABBV", "ABNB", "ABT", "ADBE", "ADI", "AMAT", "AMGN", "AON", "ASML",
    "AXP", "BAC", "BDX", "BKNG", "BLK", "BMY", "BRK-B", "C", "CARR", "CAT",
    "CME", "CMG", "COP", "CRM", "CVX", "DE", "DHR", "DIS", "DVN", "EMR",
    "EOG", "ETN", "EW", "FDX", "GD", "GDX", "GE", "GILD", "GOOGL", "GS",
    "HD", "HLT", "HON", "ICE", "ISRG", "ITW", "JNJ", "JPM", "KLAC", "KO",
    "LEU", "LITE", "LLY", "LMT", "LOW", "LRCX", "MA", "MAR", "MCD", "MCHP",
    "MCO", "MDT", "MMM", "MPC", "MPWR", "MRK", "MS", "NFLX", "NKE", "NXPI",
    "ON", "OTIS", "OXY", "PANW", "PEP", "PFE", "PG", "REGN", "ROK", "RSG",
    "RTX", "SBUX", "SCHW", "SHOP", "SLB", "SNDK", "SPGI", "SWKS", "SYK",
    "TFC", "TGT", "TMO", "TXN", "UBER", "UNP", "UPS", "USB", "V", "VLO",
    "VRT", "VRTX", "WFC", "WM", "XOM", "YUM", "ZTS",
]

ALL_SYMBOLS = HORSE_SYMBOLS + YFINANCE_SYMBOLS


def load_from_horse(symbols: list[str]) -> dict[str, pd.DataFrame]:
    """从 cc_quant_horse stocks_data.db 加载日线数据"""
    result: dict[str, pd.DataFrame] = {}
    conn = sqlite3.connect(str(HORSE_DB))
    for sym in symbols:
        table = f"{sym}_1_day"
        try:
            df = pd.read_sql_query(
                f'SELECT date, open, high, low, close, volume FROM "{table}" '
                f'WHERE date >= "{DATA_START}" ORDER BY date',
                conn,
            )
            if df.empty:
                logger.warning(f"[horse] {sym}: 无数据")
                continue
            df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
            df = df.dropna(subset=["open", "close"]).reset_index(drop=True)
            result[sym] = df
            logger.info(f"[horse] {sym}: {len(df)} 行 ({df['date'].iloc[0]} ~ {df['date'].iloc[-1]})")
        except Exception as e:
            logger.warning(f"[horse] {sym}: 读取失败 {e}")
    conn.close()
    return result


def load_from_yfinance(symbols: list[str]) -> dict[str, pd.DataFrame]:
    """从 yfinance 下载日线数据"""
    import yfinance as yf

    result: dict[str, pd.DataFrame] = {}
    batch_size = 20
    yf_end = (datetime.strptime(DATA_END, "%Y-%m-%d") + timedelta(days=3)).strftime("%Y-%m-%d")

    for i in range(0, len(symbols), batch_size):
        batch = symbols[i:i + batch_size]
        logger.info(f"[yfinance] 下载批次 {i // batch_size + 1}/{(len(symbols) - 1) // batch_size + 1}: {batch}")
        try:
            if len(batch) == 1:
                raw = yf.download(batch[0], start=DATA_START, end=yf_end, progress=False, auto_adjust=True)
                if not raw.empty:
                    if isinstance(raw.columns, pd.MultiIndex):
                        raw.columns = raw.columns.get_level_values(0)
                    raw.columns = [c.lower() for c in raw.columns]
                    raw = raw.reset_index()
                    raw.rename(columns={"Date": "date", "index": "date"}, inplace=True)
                    raw["date"] = pd.to_datetime(raw["date"]).dt.strftime("%Y-%m-%d")
                    raw = raw[["date", "open", "high", "low", "close", "volume"]].dropna()
                    if len(raw) > 50:
                        result[batch[0]] = raw.reset_index(drop=True)
                        logger.info(f"[yfinance] {batch[0]}: {len(raw)} 行")
            else:
                raw = yf.download(
                    batch, start=DATA_START, end=yf_end,
                    group_by="ticker", progress=False, threads=True, auto_adjust=True
                )
                for sym in batch:
                    try:
                        if isinstance(raw.columns, pd.MultiIndex) and sym in raw.columns.get_level_values(0):
                            df = raw[sym].dropna(how="all").copy()
                        elif sym in raw.columns:
                            df = raw[[sym]].dropna(how="all").copy()
                        else:
                            continue
                        df.columns = [c.lower() for c in df.columns]
                        df = df.reset_index()
                        df.rename(columns={"Date": "date", "index": "date"}, inplace=True)
                        df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
                        df = df[["date", "open", "high", "low", "close", "volume"]].dropna()
                        if len(df) > 50:
                            result[sym] = df.reset_index(drop=True)
                            logger.info(f"[yfinance] {sym}: {len(df)} 行")
                    except Exception as ex:
                        logger.debug(f"[yfinance] {sym}: 解析失败 {ex}")
        except Exception as e:
            logger.warning(f"[yfinance] 批次下载失败 {e}，逐只重试")
            for sym in batch:
                try:
                    df = yf.download(sym, start=DATA_START, end=yf_end, progress=False, auto_adjust=True)
                    if df.empty:
                        continue
                    if isinstance(df.columns, pd.MultiIndex):
                        df.columns = df.columns.get_level_values(0)
                    df.columns = [c.lower() for c in df.columns]
                    df = df.reset_index()
                    df.rename(columns={"Date": "date", "index": "date"}, inplace=True)
                    df["date"] = pd.to_datetime(df["date"]).dt.strftime("%Y-%m-%d")
                    df = df[["date", "open", "high", "low", "close", "volume"]].dropna()
                    if len(df) > 50:
                        result[sym] = df.reset_index(drop=True)
                        logger.info(f"[yfinance] {sym}: {len(df)} 行")
                except Exception as ex2:
                    logger.warning(f"[yfinance] {sym}: 下载失败 {ex2}")
        if i + batch_size < len(symbols):
            time.sleep(1)

    return result


def insert_to_advisory_db(all_data: dict[str, pd.DataFrame]):
    """将数据写入 advisory daily_prices 表（跳过已存在的记录）"""
    conn = sqlite3.connect(str(ADVISORY_DB))
    cursor = conn.cursor()

    total_new = 0
    for sym, df in all_data.items():
        rows = [
            (sym, row["date"], row["open"], row["high"], row["low"], row["close"], row["volume"])
            for _, row in df.iterrows()
        ]
        cursor.executemany(
            """
            INSERT OR IGNORE INTO daily_prices (symbol, date, open, high, low, close, volume)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            rows,
        )
        new = cursor.rowcount if cursor.rowcount > 0 else 0
        # rowcount 对 executemany INSERT OR IGNORE 不可靠，改用 changes
        conn.commit()

    # 验证
    cursor.execute("SELECT MIN(date), MAX(date), COUNT(DISTINCT symbol), COUNT(*) FROM daily_prices")
    row = cursor.fetchone()
    logger.info(f"[DB] daily_prices: 日期 {row[0]}~{row[1]}, {row[2]} 只股票, {row[3]} 行")
    conn.close()


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(message)s",
        handlers=[logging.StreamHandler()],
    )

    logger.info("=" * 60)
    logger.info(f"扩展 advisory daily_prices 至 {DATA_START}")
    logger.info("=" * 60)

    # Step 1: 从 cc_quant_horse 加载
    logger.info(f"\n[1/3] 从 cc_quant_horse 加载 {len(HORSE_SYMBOLS)} 只...")
    horse_data = load_from_horse(HORSE_SYMBOLS)
    logger.info(f"      已获取: {len(horse_data)}/{len(HORSE_SYMBOLS)} 只")

    # Step 2: 从 yfinance 下载
    logger.info(f"\n[2/3] 从 yfinance 下载 {len(YFINANCE_SYMBOLS)} 只...")
    yf_data = load_from_yfinance(YFINANCE_SYMBOLS)
    logger.info(f"      已获取: {len(yf_data)}/{len(YFINANCE_SYMBOLS)} 只")

    all_data = {**horse_data, **yf_data}
    logger.info(f"\n      合计: {len(all_data)}/{len(ALL_SYMBOLS)} 只股票有效数据")

    # Step 3: 写入 DB
    logger.info("\n[3/3] 写入 advisory.db daily_prices 表...")
    insert_to_advisory_db(all_data)

    # 汇总
    logger.info("\n完成！")
    for sym in sorted(ALL_SYMBOLS):
        if sym in all_data:
            df = all_data[sym]
            logger.info(f"  {sym:8s}: {len(df):4d} 行, {df['date'].iloc[0]} ~ {df['date'].iloc[-1]}")
        else:
            logger.warning(f"  {sym:8s}: 无数据")


if __name__ == "__main__":
    main()
