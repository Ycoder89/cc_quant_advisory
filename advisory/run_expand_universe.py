"""
advisory/run_expand_universe.py — 阶段1：扩展股票池数据下载

目标：把股票池从当前 ~200 只扩展到 DOW30 + SP500前300 + NQ100 完整覆盖
下载策略：只下载数据库中尚不存在的新股票，已有股票跳过。

用法：
  python -m advisory.run_expand_universe
  python -m advisory.run_expand_universe --dry-run     # 仅显示需要下载的股票
  python -m advisory.run_expand_universe --batch 20    # 每批20只，避免限速
"""
from __future__ import annotations

import argparse
import logging
import sqlite3
import time
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                    datefmt="%H:%M:%S")
logger = logging.getLogger(__name__)

ADVISORY_DB = ROOT / "data" / "db" / "advisory.db"

# ─── 目标股票池定义 ────────────────────────────────────────────────────────────

DOW30 = [
    'AAPL', 'AMGN', 'AMZN', 'AXP', 'BA', 'CAT', 'CRM', 'CSCO', 'CVX', 'DIS',
    'GS', 'HD', 'HON', 'IBM', 'JNJ', 'JPM', 'KO', 'MCD', 'MMM', 'MRK',
    'MSFT', 'NKE', 'NVDA', 'PG', 'SHW', 'TRV', 'UNH', 'V', 'VZ', 'WMT',
]

NQ100 = [
    'AAPL', 'MSFT', 'NVDA', 'AMZN', 'META', 'GOOGL', 'GOOG', 'AVGO', 'TSLA',
    'COST', 'NFLX', 'TMUS', 'AMD', 'CSCO', 'ADBE', 'PEP', 'INTC', 'INTU',
    'AZN', 'QCOM', 'TXN', 'ISRG', 'HON', 'AMGN', 'SBUX', 'LRCX', 'MDLZ',
    'GILD', 'MU', 'REGN', 'ADI', 'KDP', 'KLAC', 'SNPS', 'CDNS', 'AMAT',
    'PYPL', 'MAR', 'PCAR', 'EXC', 'FTNT', 'CSGP', 'CHTR', 'ORLY', 'NXPI',
    'FAST', 'DDOG', 'CTSH', 'DLTR', 'ZS', 'MRVL', 'KHC', 'CCEP', 'TEAM',
    'BIIB', 'ODFL', 'ROP', 'ANSS', 'CPRT', 'IDXX', 'VRSK', 'GEHC', 'FANG',
    'WBD', 'ON', 'MCHP', 'PAYX', 'MNST', 'MDB', 'CRWD', 'CEG', 'AEP',
]

SP500_LARGE_CAP = [
    # Financials
    'BRK-B', 'BAC', 'WFC', 'MS', 'C', 'SCHW', 'BLK', 'TFC', 'USB', 'PNC',
    'CB', 'AFL', 'MET', 'PRU', 'HIG', 'ALL', 'TRV', 'MMC', 'AON', 'NDAQ',
    'BX', 'ACGL', 'AIG',
    # Healthcare
    'LLY', 'TMO', 'DHR', 'HCA', 'CI', 'CNC', 'MOH', 'ZTS', 'EW', 'GEHC',
    'BIIB', 'IDXX', 'VRTX',
    # Technology
    'ORCL', 'NOW', 'WDAY', 'SNOW', 'MDB', 'TEAM', 'GDDY', 'NET', 'PANW',
    'CRWD', 'APP', 'ARM', 'PLTR', 'SMCI', 'VRT',
    # Industrials
    'PH', 'ROK', 'DOV', 'GWW', 'NSC', 'AXON', 'PWR', 'LHX', 'MLM', 'IR',
    'ODFL', 'KEYS', 'MSI', 'FAST', 'ROP',
    # Consumer
    'ORLY', 'DLTR', 'CPRT', 'RCL', 'YUM', 'MNST', 'KDP', 'MDLZ', 'MO',
    'PM', 'STZ', 'KHC', 'CCEP', 'CHTR', 'WBD',
    # Energy
    'PSX', 'HES',
    # Utilities
    'NEE', 'DUK', 'SO', 'D', 'AEP', 'XEL', 'WEC', 'PCG', 'EXC', 'CEG',
    # Materials
    'APD', 'ECL', 'SHW', 'PPG', 'NUE', 'LIN',
    # REITs
    'WELL', 'PSA', 'AVB', 'COR',
    # Other
    'VRSK', 'PAYX', 'TROW', 'SYY', 'FI', 'CTSH', 'ANSS', 'CSGP',
]

TARGET_POOL = sorted(set(DOW30 + NQ100 + SP500_LARGE_CAP))


# ─── 核心功能 ────────────────────────────────────────────────────────────────

def get_existing_symbols() -> set[str]:
    conn = sqlite3.connect(str(ADVISORY_DB))
    try:
        cur = conn.execute("SELECT DISTINCT symbol FROM daily_prices")
        return {r[0] for r in cur.fetchall()}
    finally:
        conn.close()


def download_price_data(symbol: str, lookback_days: int = 2000) -> int:
    """
    下载单只股票日线数据并存入 advisory.db。
    返回写入行数；失败返回 -1。
    """
    import yfinance as yf
    import pandas as pd

    try:
        ticker = yf.Ticker(symbol)
        df = ticker.history(period=f"{lookback_days}d", auto_adjust=True)

        if df is None or df.empty:
            logger.warning(f"  {symbol}: yfinance 返回空数据，跳过")
            return -1

        # 标准化列名
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = df.columns.get_level_values(0)
        df.columns = [c.lower() for c in df.columns]

        # 需要的列
        needed = ["open", "high", "low", "close", "volume"]
        missing = [c for c in needed if c not in df.columns]
        if missing:
            logger.warning(f"  {symbol}: 缺列 {missing}，跳过")
            return -1

        df = df[needed].copy()
        df.index = pd.to_datetime(df.index).tz_localize(None)
        df.index.name = "date"
        df = df.reset_index()
        df["symbol"] = symbol
        df = df[df["close"] > 0].dropna(subset=["close"])

        if df.empty:
            logger.warning(f"  {symbol}: 清洗后无有效行，跳过")
            return -1

        conn = sqlite3.connect(str(ADVISORY_DB))
        try:
            # 检查表结构（首次创建如需要）
            conn.execute("""
                CREATE TABLE IF NOT EXISTS daily_prices (
                    symbol TEXT, date TEXT, open REAL, high REAL, low REAL,
                    close REAL, volume REAL,
                    PRIMARY KEY (symbol, date)
                )
            """)
            # INSERT OR REPLACE 避免重复
            df["date"] = df["date"].astype(str).str[:10]
            rows = df[["symbol", "date", "open", "high", "low", "close", "volume"]].values.tolist()
            conn.executemany(
                "INSERT OR REPLACE INTO daily_prices "
                "(symbol, date, open, high, low, close, volume) VALUES (?,?,?,?,?,?,?)",
                rows,
            )
            conn.commit()
            return len(rows)
        finally:
            conn.close()

    except Exception as e:
        logger.warning(f"  {symbol}: 下载失败 — {e}")
        return -1


def main():
    parser = argparse.ArgumentParser(description="扩展股票池数据下载")
    parser.add_argument("--dry-run", action="store_true", help="仅显示需要下载的股票，不实际下载")
    parser.add_argument("--batch", type=int, default=10, help="每批下载数量（避免限速）")
    parser.add_argument("--sleep", type=float, default=1.0, help="每只股票间隔秒数")
    args = parser.parse_args()

    existing = get_existing_symbols()
    to_download = [s for s in TARGET_POOL if s not in existing]

    print(f"\n目标池: {len(TARGET_POOL)} 只 = DOW30({len(DOW30)}) + NQ100({len(NQ100)}) "
          f"+ SP500大市值({len(SP500_LARGE_CAP)}) 去重后")
    print(f"已有数据: {len(existing)} 只")
    print(f"需要下载: {len(to_download)} 只")

    if not to_download:
        print("✅ 全部股票数据已存在，无需下载")
        return

    print(f"\n待下载: {', '.join(to_download)}\n")

    if args.dry_run:
        print("[Dry-run] 不执行实际下载")
        return

    success, fail = 0, 0
    for i, sym in enumerate(to_download, 1):
        print(f"[{i}/{len(to_download)}] 下载 {sym}...", end=" ", flush=True)
        rows = download_price_data(sym)
        if rows > 0:
            print(f"✅ {rows} 行")
            success += 1
        else:
            print("❌ 失败")
            fail += 1

        if i % args.batch == 0:
            print(f"  [进度 {i}/{len(to_download)}] 暂停 {args.sleep*3:.0f}s 避免限速...")
            time.sleep(args.sleep * 3)
        else:
            time.sleep(args.sleep)

    total_after = len(get_existing_symbols())
    print(f"\n下载完成: ✅{success} ❌{fail}")
    print(f"数据库股票数: {len(existing)} → {total_after} 只")


if __name__ == "__main__":
    main()
