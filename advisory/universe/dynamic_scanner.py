"""
advisory/universe/dynamic_scanner.py — 动态发现扫描

扫描核心池外的股票，寻找 RS 强度/成交量异动/新高突破。
扫描范围：S&P500 + 纳指100 中不在核心池内的股票。
"""
from __future__ import annotations

import logging

import pandas as pd
import yfinance as yf

logger = logging.getLogger(__name__)


class DynamicScanner:
    """动态股票发现扫描器"""

    def __init__(self):
        pass

    def scan(
        self,
        core_symbols: set[str],
        scan_data: dict[str, pd.DataFrame],
        spy_data: pd.DataFrame,
    ) -> list[dict]:
        """
        扫描核心池外股票。

        Args:
            core_symbols: 核心池符号集合
            scan_data: {symbol: DataFrame} 待扫描股票的日线数据
            spy_data: SPY 的日线数据（用于计算相对强度）

        Returns:
            [{symbol, reason, source, details}]
        """
        discoveries = []

        if spy_data.empty or len(spy_data) < 20:
            return discoveries

        spy_return_20d = (spy_data["close"].iloc[-1] / spy_data["close"].iloc[-20] - 1) if len(spy_data) >= 20 else 0

        for symbol, df in scan_data.items():
            if symbol in core_symbols:
                continue
            if df.empty or len(df) < 20:
                continue

            reasons = []

            # 1. RS 相对强度：20日涨幅 > SPY × 2
            stock_return_20d = df["close"].iloc[-1] / df["close"].iloc[-20] - 1
            if spy_return_20d != 0 and stock_return_20d > spy_return_20d * 2:
                reasons.append(f"RS强度: {stock_return_20d:.1%} vs SPY {spy_return_20d:.1%}")

            # 2. 成交量异动：当日量 > 20日均量 × 3
            avg_vol_20 = df["volume"].iloc[-20:].mean()
            if avg_vol_20 > 0 and df["volume"].iloc[-1] > avg_vol_20 * 3:
                ratio = df["volume"].iloc[-1] / avg_vol_20
                reasons.append(f"成交量异动: {ratio:.1f}×均量")

            # 3. 新高突破：创60日新高
            if len(df) >= 60:
                high_60d = df["high"].iloc[-60:].max()
                if df["close"].iloc[-1] >= high_60d * 0.99:  # 接近或突破
                    reasons.append(f"60日新高: ${df['close'].iloc[-1]:.2f}")

            if reasons:
                discoveries.append({
                    "symbol": symbol,
                    "reason": " | ".join(reasons),
                    "source": "dynamic",
                    "details": {
                        "return_20d": stock_return_20d,
                        "volume_ratio": df["volume"].iloc[-1] / avg_vol_20 if avg_vol_20 > 0 else 0,
                        "close": df["close"].iloc[-1],
                    },
                })

        discoveries.sort(key=lambda x: x["details"].get("return_20d", 0), reverse=True)
        logger.info(f"[DynamicScanner] 发现 {len(discoveries)} 只动态候选")
        return discoveries

    def get_top_active_by_volume(
        self,
        n: int = 5,
        pool: set[str] | None = None,
        as_of_date: str | None = None,
    ) -> list[str]:
        """
        返回全市场（S&P500+NDX100）成交量最大的 Top-N 中，尚未在 pool 里的股票。

        关键设计：
          1. 先对全量成分股（含池内）按纯成交量（股数）降序排名
          2. 再过滤掉已在 pool 里的
          3. 取前 n 只返回

        这样保证：若全市场 Top-N 都已在池里 → 返回 [] → 不会每次运行日报
        都无限追加新股。旧逻辑（先排除池再找 Top-N）会导致每次运行必然
        找到 n 只池外股票，造成股票池持续膨胀。

        Args:
            n:           最多返回多少只待新增股票
            pool:        当前核心池股票集合（已有的不再重复加入）
            as_of_date:  数据截止日（即 run_date）。默认为今天。
                         历史重跑时避免使用未来的成交量数据。
        """
        from datetime import datetime, timedelta
        pool = pool or set()

        # 计算下载窗口：as_of_date 前 2 天（含当天）
        if as_of_date:
            _end_dt = datetime.strptime(as_of_date, "%Y-%m-%d") + timedelta(days=1)
            _start_dt = _end_dt - timedelta(days=5)  # 多取几天保证至少有 1 个交易日
            dl_kwargs = {
                "start": _start_dt.strftime("%Y-%m-%d"),
                "end": _end_dt.strftime("%Y-%m-%d"),
            }
        else:
            dl_kwargs = {"period": "2d"}

        # 获取全量成分股（不排除任何，用于全局成交量排名）
        all_candidates = self.get_scan_universe(set())
        if not all_candidates:
            logger.info("[DynamicScanner] 无候选股（get_scan_universe 返回空）")
            return []

        try:
            raw = yf.download(all_candidates, progress=False, auto_adjust=True, **dl_kwargs)
            if raw is None or (hasattr(raw, 'empty') and raw.empty):
                return []

            # yfinance 2.x 返回 MultiIndex 列：(field, ticker)
            if isinstance(raw.columns, pd.MultiIndex):
                fields = raw.columns.get_level_values(0).unique().tolist()
                if "Volume" not in fields:
                    return []
                vol_df = raw["Volume"]
            else:
                # 单只股票 fallback
                if len(all_candidates) == 1:
                    vol_df = raw[["Volume"]].rename(columns={"Volume": all_candidates[0]})
                else:
                    return []

            # 取最新一行，过滤零成交量
            last_vol = vol_df.iloc[-1].dropna()
            last_vol = last_vol[last_vol > 0]

            if last_vol.empty:
                return []

            # 先确定全市场成交量 Top-N（不过滤池内），再找其中不在池里的
            # 正确语义：只有真正进入全市场 Top-N 的股票才有资格被加入
            vol_sorted = last_vol.sort_values(ascending=False)
            global_top_n = [str(s) for s in vol_sorted.index[:n]]
            result = [s for s in global_top_n if s not in pool]
            if result:
                logger.info(
                    f"[DynamicScanner] 全市场成交量 Top-{n}: {global_top_n}，"
                    f"其中待新增 {len(result)} 只: {result}"
                )
            else:
                logger.info(
                    f"[DynamicScanner] 全市场成交量 Top-{n} ({global_top_n}) 均已在池中，无需新增"
                )
            return result

        except Exception as e:
            logger.warning(f"[DynamicScanner] get_top_active_by_volume 失败: {e}")
            return []

    def get_top_active_by_turnover(
        self,
        n: int = 5,
        exclude: set[str] | None = None,
        as_of_date: str | None = None,
    ) -> list[str]:
        """已废弃，保留向后兼容。请使用 get_top_active_by_volume。"""
        return self.get_top_active_by_volume(n=n, pool=exclude, as_of_date=as_of_date)

    @staticmethod
    def get_scan_universe(core_symbols: set[str]) -> list[str]:
        """获取扫描范围（S&P500 + Nasdaq100 完整成分股，非核心池）"""
        sp500_symbols: set[str] = set()
        ndx_symbols: set[str] = set()

        _headers = {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/124.0 Safari/537.36"
            )
        }

        import requests
        from io import StringIO

        # S&P500 完整成分股（~503只）
        try:
            resp = requests.get(
                "https://en.wikipedia.org/wiki/List_of_S%26P_500_companies",
                headers=_headers, timeout=15,
            )
            resp.raise_for_status()
            tables = pd.read_html(StringIO(resp.text))
            sp500_df = tables[0]
            if "Symbol" in sp500_df.columns:
                sp500_symbols = set(
                    sp500_df["Symbol"].astype(str)
                    .str.replace(".", "-", regex=False)
                    .tolist()
                )
        except Exception as e:
            logger.warning(f"[DynamicScanner] S&P500 Wiki 获取失败: {e}")

        # Nasdaq-100 完整成分股（~101只）
        try:
            resp = requests.get(
                "https://en.wikipedia.org/wiki/Nasdaq-100",
                headers=_headers, timeout=15,
            )
            resp.raise_for_status()
            tables = pd.read_html(StringIO(resp.text))
            for t in tables:
                str_cols = {str(c).lower(): c for c in t.columns}
                if "ticker" in str_cols:
                    col = str_cols["ticker"]
                    ndx_symbols = set(t[col].dropna().astype(str).tolist())
                    break
        except Exception as e:
            logger.warning(f"[DynamicScanner] Nasdaq100 Wiki 获取失败: {e}")

        all_symbols = sp500_symbols | ndx_symbols
        if not all_symbols:
            logger.warning("[DynamicScanner] 无法获取指数成分股，扫描范围为空")
            return []

        scan_symbols = [s for s in all_symbols if s not in core_symbols]
        logger.info(
            f"[DynamicScanner] 扫描范围: 总{len(all_symbols)}只 → 过滤核心池后{len(scan_symbols)}只候选"
        )
        return scan_symbols
