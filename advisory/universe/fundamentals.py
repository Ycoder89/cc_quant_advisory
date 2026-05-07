"""
advisory/universe/fundamentals.py — yfinance 基本面数据获取与缓存

获取 PE/ROE/营收增速等基本面数据，缓存在 SQLite 中，每周刷新。
FundamentalsHistoryProvider 提供历史季度快照，用于无前视偏差回测。
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta

import pandas as pd

from advisory.portfolio.portfolio_db import PortfolioDB

logger = logging.getLogger(__name__)


class FundamentalsProvider:
    """基本面数据提供器"""

    def __init__(self, db: PortfolioDB, refresh_interval_days: int = 7):
        self.db = db
        self.refresh_days = refresh_interval_days

    def get(self, symbol: str, force_refresh: bool = False) -> dict | None:
        """获取单只股票基本面，优先缓存"""
        if not force_refresh:
            cached = self.db.get_fundamentals(symbol)
            if cached and self._is_fresh(cached):
                return cached

        data = self._fetch_from_yfinance(symbol)
        if data:
            self.db.upsert_fundamentals(symbol, data)
            return data

        # yfinance 失败时返回缓存
        cached = self.db.get_fundamentals(symbol)
        if cached:
            logger.warning(f"[Fundamentals] {symbol} yfinance 失败，使用缓存数据")
            return cached
        return None

    def get_batch(self, symbols: list[str]) -> dict[str, dict]:
        """批量获取。过期的重新拉取。"""
        result = {}
        to_refresh = []

        for sym in symbols:
            cached = self.db.get_fundamentals(sym)
            if cached and self._is_fresh(cached):
                result[sym] = cached
            else:
                to_refresh.append(sym)

        for sym in to_refresh:
            data = self._fetch_from_yfinance(sym)
            if data:
                self.db.upsert_fundamentals(sym, data)
                result[sym] = data
            elif sym in (self.db.get_all_fundamentals()):
                result[sym] = self.db.get_fundamentals(sym)
                logger.warning(f"[Fundamentals] {sym} 刷新失败，使用旧缓存")

        logger.info(f"[Fundamentals] 获取完成: {len(result)}/{len(symbols)} 只，"
                     f"刷新 {len(to_refresh)} 只")
        return result

    def _is_fresh(self, cached: dict) -> bool:
        """检查缓存是否在 refresh 期限内"""
        updated = cached.get("updated_at")
        if not updated:
            return False
        try:
            updated_dt = datetime.strptime(updated, "%Y-%m-%d %H:%M:%S")
            return (datetime.now() - updated_dt).days < self.refresh_days
        except (ValueError, TypeError):
            return False

    def _fetch_from_yfinance(self, symbol: str) -> dict | None:
        """从 yfinance 获取基本面数据"""
        try:
            import yfinance as yf
            ticker = yf.Ticker(symbol)
            info = ticker.info
            if not info or info.get("symbol") is None:
                return None
            return {
                "market_cap": info.get("marketCap"),
                "pe_ratio": info.get("trailingPE"),
                "ps_ratio": info.get("priceToSalesTrailing12Months"),
                "roe": info.get("returnOnEquity"),
                "revenue_growth": info.get("revenueGrowth"),
                "profit_margin": info.get("profitMargins"),
                "sector": info.get("sector"),
                "industry": info.get("industry"),
            }
        except Exception as e:
            logger.warning(f"[Fundamentals] {symbol} yfinance 获取失败: {e}")
            return None


class FundamentalsHistoryProvider:
    """
    历史季度基本面数据提供器（用于无前视偏差回测）。

    逻辑：
    - 从 yfinance 拉取季报（quarterly_financials / quarterly_balance_sheet）和 3 年价格历史
    - 每个季报加上 45 天 SEC 延迟，得到 available_date
    - get_as_of(symbol, date, history) 只返回 available_date <= date 的最新快照
    """

    # SEC 10-Q 典型披露延迟（天）
    _SEC_LAG_DAYS: int = 45

    # ──────────────────────────────────────────────────
    # 核心计算
    # ──────────────────────────────────────────────────

    def _compute_metrics(
        self,
        financials: pd.DataFrame,
        balance_sheet: pd.DataFrame,
        price_data: pd.DataFrame,
    ) -> list[dict]:
        """
        根据 yfinance 季报原始数据计算基本面指标。

        参数:
            financials:    quarterly_financials（列为 pd.Timestamp 季报日期，行为指标名）
            balance_sheet: quarterly_balance_sheet（同上）
            price_data:    日线价格 DataFrame（含 close 列）

        返回:
            list[dict] — 每个季度一条记录，包含 report_date / available_date / 各指标
        """
        if financials.empty or balance_sheet.empty:
            return []

        result = []

        # 统一列为 pd.Timestamp（yfinance 有时返回字符串）
        def _ts_cols(df: pd.DataFrame) -> pd.DataFrame:
            df = df.copy()
            df.columns = [pd.Timestamp(c) if not isinstance(c, pd.Timestamp) else c
                          for c in df.columns]
            return df

        financials = _ts_cols(financials)
        balance_sheet = _ts_cols(balance_sheet)

        # 对齐季报日期（取两张表共有的）
        fin_dates = sorted(financials.columns.tolist())
        bs_dates = sorted(balance_sheet.columns.tolist())
        common_dates = sorted(set(fin_dates) & set(bs_dates))

        if not common_dates:
            return []

        # 按时间排序（升序），用于同比计算
        for idx, report_ts in enumerate(common_dates):
            report_date_str = report_ts.strftime("%Y-%m-%d")
            available_ts = report_ts + timedelta(days=self._SEC_LAG_DAYS)
            available_date_str = available_ts.strftime("%Y-%m-%d")

            fin_col = financials[report_ts] if report_ts in financials.columns else None
            bs_col = balance_sheet[report_ts] if report_ts in balance_sheet.columns else None

            net_income = self._safe_get(fin_col, "Net Income")
            total_revenue = self._safe_get(fin_col, "Total Revenue")
            equity = self._safe_get(bs_col, "Total Stockholder Equity")

            # 股数：尝试两种 yfinance 行名
            shares = self._safe_get(bs_col, "Share Issued")
            if shares is None:
                shares = self._safe_get(bs_col, "Ordinary Shares Number")

            # 报告日对应的收盘价（取前一个可用交易日）
            close_price = self._get_price_on(price_data, report_ts)

            # ── 各指标计算 ──
            roe = self._div(net_income, equity)
            profit_margin = self._div(net_income, total_revenue)

            # PE = 价格 / 年化每股收益
            pe_ratio = None
            if close_price is not None and net_income is not None and shares and shares > 0:
                eps_annual = (net_income / shares) * 4
                pe_ratio = self._div(close_price, eps_annual)

            # 同比营收增速：与 4 个季度前（同季度）对比
            revenue_growth = None
            if idx >= 4 and total_revenue is not None:
                prev_ts = common_dates[idx - 4]
                prev_fin = financials[prev_ts] if prev_ts in financials.columns else None
                prev_revenue = self._safe_get(prev_fin, "Total Revenue")
                if prev_revenue and prev_revenue != 0:
                    revenue_growth = (total_revenue / prev_revenue) - 1

            # market_cap
            market_cap = None
            if close_price is not None and shares and shares > 0:
                market_cap = close_price * shares

            result.append({
                "report_date": report_date_str,
                "available_date": available_date_str,
                "roe": roe,
                "pe_ratio": pe_ratio,
                "revenue_growth": revenue_growth,
                "profit_margin": profit_margin,
                "market_cap": market_cap,
            })

        return result

    # ──────────────────────────────────────────────────
    # 查询接口
    # ──────────────────────────────────────────────────

    def get_as_of(
        self,
        symbol: str,
        as_of_date: str,
        history: list[dict],
    ) -> dict | None:
        """
        返回截至 as_of_date（含）最新已公布的基本面快照。

        参数:
            symbol:      股票代码（仅用于日志）
            as_of_date:  查询日期，格式 'YYYY-MM-DD'
            history:     fetch_history 返回的快照列表

        返回:
            dict | None — 匹配的快照，或 None（尚无数据）
        """
        if not history:
            return None

        as_of_ts = pd.Timestamp(as_of_date)

        # 过滤出 available_date <= as_of_date 的所有快照，取最新的
        valid = [
            m for m in history
            if pd.Timestamp(m["available_date"]) <= as_of_ts
        ]
        if not valid:
            return None

        return max(valid, key=lambda m: m["available_date"])

    # ──────────────────────────────────────────────────
    # 数据获取
    # ──────────────────────────────────────────────────

    def fetch_history(self, symbol: str) -> list[dict]:
        """
        从 yfinance 获取单只股票的历史季度基本面快照。

        返回:
            list[dict] — 每个季度一条，失败时返回 []
        """
        try:
            import yfinance as yf
            ticker = yf.Ticker(symbol)
            financials = ticker.quarterly_financials
            balance_sheet = ticker.quarterly_balance_sheet
            # 3 年价格历史（用于 PE / market_cap 计算）
            price_data = ticker.history(period="3y")

            # 标准化列名为小写（yfinance 返回 Title Case；2.x 可能返回 MultiIndex）
            if isinstance(price_data.columns, pd.MultiIndex):
                price_data.columns = price_data.columns.get_level_values(0)
            price_data.columns = [c.lower() for c in price_data.columns]

            if financials is None or financials.empty:
                logger.debug(f"[FundamentalsHistory] {symbol} 季报为空，跳过")
                return []

            return self._compute_metrics(financials, balance_sheet, price_data)

        except Exception as e:
            logger.warning(f"[FundamentalsHistory] {symbol} 获取失败: {e}")
            return []

    def fetch_batch(self, symbols: list[str]) -> dict[str, list[dict]]:
        """
        批量获取多只股票的历史季度基本面快照。

        返回:
            {symbol: list[dict]}
        """
        result: dict[str, list[dict]] = {}
        for sym in symbols:
            result[sym] = self.fetch_history(sym)
        logger.info(
            f"[FundamentalsHistory] 批量获取完成: "
            f"{sum(1 for v in result.values() if v)}/{len(symbols)} 只有数据"
        )
        return result

    # ──────────────────────────────────────────────────
    # 私有工具方法
    # ──────────────────────────────────────────────────

    @staticmethod
    def _safe_get(series: pd.Series | None, key: str):
        """安全地从 Series 取值，缺失时返回 None"""
        if series is None:
            return None
        try:
            val = series.get(key)
            if val is None or (isinstance(val, float) and pd.isna(val)):
                return None
            return float(val)
        except Exception:
            return None

    @staticmethod
    def _div(numerator, denominator):
        """安全除法，分母为 0 或 None 时返回 None"""
        if numerator is None or denominator is None:
            return None
        try:
            if denominator == 0:
                return None
            return float(numerator) / float(denominator)
        except Exception:
            return None

    @staticmethod
    def _get_price_on(price_data: pd.DataFrame, target_date: pd.Timestamp):
        """获取 target_date 当日或前一个可用交易日的收盘价"""
        if price_data is None or price_data.empty or "close" not in price_data.columns:
            return None
        try:
            # 取截至 target_date 的最后一个收盘价
            subset = price_data[price_data.index <= target_date]["close"]
            if subset.empty:
                return None
            return float(subset.iloc[-1])
        except Exception:
            return None
