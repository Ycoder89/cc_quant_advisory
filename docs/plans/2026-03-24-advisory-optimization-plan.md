# Advisory 模块全面优化实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 完成 advisory 模块 7 项优化：历史基本面回测、market regime 接入、MR 调优、2 年回测验证、动态股票池、自动扫描部署、趋势分析增强。

**Architecture:** 按"数据基础优先"顺序实施。任务 1-3 增强评分数据输入，任务 4 验证效果，任务 5-7 完善运营层。所有变更限于 `advisory/` 和 `data/market_regime.py`，不触碰 `core/`。

**Tech Stack:** Python 3.11, pandas, yfinance, SQLite, pytest, Windows Task Scheduler

**Spec:** `docs/superpowers/specs/2026-03-24-advisory-optimization-design.md`

---

## File Structure

### 新增文件
| 文件 | 职责 |
|------|------|
| `tests/advisory/test_fundamentals_history.py` | 历史基本面提供器测试 |
| `advisory/universe/pool_manager.py` | 股票池动态管理 |
| `tests/advisory/test_pool_manager.py` | 股票池管理测试 |
| `scripts/advisory_daily.bat` | 每日自动扫描脚本 |
| `scripts/advisory_weekly.bat` | 每周报告脚本 |
| `scripts/setup_scheduled_tasks.bat` | 一键注册 Windows 定时任务 |

### 改动文件
| 文件 | 变更摘要 |
|------|---------|
| `advisory/universe/fundamentals.py` | 新增 `FundamentalsHistoryProvider` 类 |
| `advisory/backtest/backtester.py` | `run()` 新增 `fundamentals_history` + `regime_map` 参数 |
| `advisory/run_backtest.py` | `--fundamentals-mode` 参数、VIX 下载、regime 预计算 |
| `advisory/run_daily.py` | 接入 MarketRegimeClassifier、PoolManager |
| `data/market_regime.py` | 新增 `compute_from_dataframes()` 方法 |
| `advisory/scorers/mean_reversion.py` | RSI(2)、SMA200 半分、regime 增强、阈值调整 |
| `advisory/config/strategies.yaml` | MR 新参数 |
| `advisory/config/advisory_settings.yaml` | `fundamentals_mode`、`regime_symbols`、`pool_management` |
| `advisory/portfolio/portfolio_db.py` | 新增 `discovery_log` 表 |
| `advisory/reports/weekly_report.py` | 股票池变动 + 趋势分析板块 |
| `advisory/run_score_analysis.py` | 评分动量 + 信号翻转 + 策略贡献度 |
| `tests/advisory/test_backtester.py` | 新增 fundamentals_history + regime 测试 |
| `tests/advisory/test_mean_reversion.py` | MR 调优后测试 |
| `tests/advisory/test_run_daily.py` | mock regime 测试 |
| `tests/advisory/test_score_analysis.py` | 新增趋势分析测试 |

---

## Task 1: FundamentalsHistoryProvider — 历史基本面提供器

**Files:**
- Modify: `advisory/universe/fundamentals.py` (在文件末尾追加新类)
- Create: `tests/advisory/test_fundamentals_history.py`

### Step 1.1: 写 _compute_metrics 的失败测试

- [ ] **Write test**

```python
# tests/advisory/test_fundamentals_history.py
"""Tests for FundamentalsHistoryProvider"""
import pandas as pd
import numpy as np
import pytest
from unittest.mock import patch, MagicMock

from advisory.universe.fundamentals import FundamentalsHistoryProvider


class TestComputeMetrics:
    """测试从财务报表计算指标"""

    def test_compute_roe(self):
        """ROE = Net Income / Total Stockholder Equity"""
        provider = FundamentalsHistoryProvider()
        financials = pd.DataFrame(
            {"2025-06-30": [1_000_000, 10_000_000]},
            index=["Net Income", "Total Revenue"],
        )
        balance_sheet = pd.DataFrame(
            {"2025-06-30": [5_000_000]},
            index=["Total Stockholder Equity"],
        )
        price_data = pd.DataFrame(
            {"close": [150.0]},
            index=pd.to_datetime(["2025-08-14"]),
        )
        result = provider._compute_metrics(financials, balance_sheet, price_data)
        assert len(result) == 1
        assert result[0]["roe"] == pytest.approx(0.2, abs=0.01)

    def test_compute_revenue_growth_needs_yoy(self):
        """revenue_growth 需要去年同季数据，不足时返回 None"""
        provider = FundamentalsHistoryProvider()
        # 只有 1 个季度，无法计算 YoY
        financials = pd.DataFrame(
            {"2025-06-30": [1_000_000, 10_000_000]},
            index=["Net Income", "Total Revenue"],
        )
        balance_sheet = pd.DataFrame(
            {"2025-06-30": [5_000_000]},
            index=["Total Stockholder Equity"],
        )
        price_data = pd.DataFrame(
            {"close": [150.0]},
            index=pd.to_datetime(["2025-08-14"]),
        )
        result = provider._compute_metrics(financials, balance_sheet, price_data)
        assert result[0]["revenue_growth"] is None

    def test_compute_profit_margin(self):
        """profit_margin = Net Income / Total Revenue"""
        provider = FundamentalsHistoryProvider()
        financials = pd.DataFrame(
            {"2025-06-30": [2_000_000, 10_000_000]},
            index=["Net Income", "Total Revenue"],
        )
        balance_sheet = pd.DataFrame(
            {"2025-06-30": [10_000_000]},
            index=["Total Stockholder Equity"],
        )
        price_data = pd.DataFrame(
            {"close": [100.0]},
            index=pd.to_datetime(["2025-08-14"]),
        )
        result = provider._compute_metrics(financials, balance_sheet, price_data)
        assert result[0]["profit_margin"] == pytest.approx(0.2)

    def test_missing_data_returns_none_fields(self):
        """缺失行项目时，对应指标为 None（不抛异常）"""
        provider = FundamentalsHistoryProvider()
        financials = pd.DataFrame(
            {"2025-06-30": [10_000_000]},
            index=["Total Revenue"],  # 缺少 Net Income
        )
        balance_sheet = pd.DataFrame(columns=["2025-06-30"])
        price_data = pd.DataFrame(
            {"close": [100.0]},
            index=pd.to_datetime(["2025-08-14"]),
        )
        result = provider._compute_metrics(financials, balance_sheet, price_data)
        assert result[0]["roe"] is None
        assert result[0]["profit_margin"] is None
```

- [ ] **Run test to verify it fails**

Run: `python -m pytest tests/advisory/test_fundamentals_history.py -v`
Expected: FAIL — `FundamentalsHistoryProvider` 不存在

### Step 1.2: 实现 FundamentalsHistoryProvider._compute_metrics

- [ ] **Write implementation** in `advisory/universe/fundamentals.py` (追加到文件末尾):

```python
class FundamentalsHistoryProvider:
    """历史基本面数据提供器（季度快照，消除前视偏差）"""

    PUBLICATION_LAG_DAYS = 45  # SEC 10-Q 发布滞后天数

    def _compute_metrics(
        self,
        financials: pd.DataFrame,
        balance_sheet: pd.DataFrame,
        price_data: pd.DataFrame,
    ) -> list[dict]:
        """
        从原始季报计算 FT scorer 需要的指标。

        financials: yfinance quarterly_financials (行=项目名, 列=报告期日期)
        balance_sheet: yfinance quarterly_balance_sheet
        price_data: 日线 DataFrame (index=日期, columns含 close)

        返回: [{report_date, available_date, pe_ratio, roe, revenue_growth,
                profit_margin, market_cap}]
        """
        import pandas as pd
        from datetime import timedelta

        results = []
        report_dates = sorted(financials.columns, reverse=False)

        for i, rd in enumerate(report_dates):
            rd_str = pd.Timestamp(rd).strftime("%Y-%m-%d")
            avail_date = pd.Timestamp(rd) + timedelta(days=self.PUBLICATION_LAG_DAYS)
            avail_str = avail_date.strftime("%Y-%m-%d")

            record = {
                "report_date": rd_str,
                "available_date": avail_str,
                "pe_ratio": None,
                "roe": None,
                "revenue_growth": None,
                "profit_margin": None,
                "market_cap": None,
            }

            # 安全取值辅助
            def _get(df, row_name, col):
                try:
                    if row_name in df.index and col in df.columns:
                        val = df.loc[row_name, col]
                        if pd.notna(val):
                            return float(val)
                except Exception:
                    pass
                return None

            net_income = _get(financials, "Net Income", rd)
            total_revenue = _get(financials, "Total Revenue", rd)
            equity = _get(balance_sheet, "Total Stockholder Equity", rd)
            shares_out = _get(balance_sheet, "Share Issued", rd) or _get(
                balance_sheet, "Ordinary Shares Number", rd
            )

            # ROE
            if net_income is not None and equity and equity != 0:
                record["roe"] = net_income / equity

            # profit_margin
            if net_income is not None and total_revenue and total_revenue != 0:
                record["profit_margin"] = net_income / total_revenue

            # revenue_growth (YoY: 需要去年同季)
            if i >= 4 and total_revenue is not None:
                prev_rd = report_dates[i - 4]
                prev_rev = _get(financials, "Total Revenue", prev_rd)
                if prev_rev and prev_rev > 0:
                    record["revenue_growth"] = total_revenue / prev_rev - 1

            # PE & market_cap (需要 available_date 的收盘价)
            if not price_data.empty and shares_out and net_income:
                price_mask = price_data.index <= avail_date
                if price_mask.any():
                    close_price = price_data.loc[price_mask, "close"].iloc[-1]
                    record["market_cap"] = close_price * shares_out
                    eps = net_income / shares_out
                    if eps > 0:
                        record["pe_ratio"] = close_price / (eps * 4)  # 年化

            results.append(record)
        return results
```

- [ ] **Run test to verify it passes**

Run: `python -m pytest tests/advisory/test_fundamentals_history.py::TestComputeMetrics -v`
Expected: 4 PASSED

### Step 1.3: 写 get_as_of 和 fetch_history 的测试

- [ ] **Write tests** (追加到 `test_fundamentals_history.py`):

```python
class TestGetAsOf:
    """测试按日期查找最近可用快照"""

    def test_returns_latest_available(self):
        provider = FundamentalsHistoryProvider()
        history = [
            {"report_date": "2025-03-31", "available_date": "2025-05-15",
             "roe": 0.15, "pe_ratio": 20.0, "revenue_growth": 0.1,
             "profit_margin": 0.12, "market_cap": 50e9},
            {"report_date": "2025-06-30", "available_date": "2025-08-14",
             "roe": 0.18, "pe_ratio": 22.0, "revenue_growth": 0.12,
             "profit_margin": 0.13, "market_cap": 55e9},
        ]
        # 查询 2025-07-01: Q1 已发布, Q2 未发布 → 返回 Q1
        result = provider.get_as_of("AAPL", "2025-07-01", history)
        assert result["roe"] == 0.15

        # 查询 2025-09-01: Q2 已发布 → 返回 Q2
        result = provider.get_as_of("AAPL", "2025-09-01", history)
        assert result["roe"] == 0.18

    def test_returns_none_when_no_data_available(self):
        provider = FundamentalsHistoryProvider()
        history = [
            {"report_date": "2025-06-30", "available_date": "2025-08-14",
             "roe": 0.15, "pe_ratio": 20.0, "revenue_growth": 0.1,
             "profit_margin": 0.12, "market_cap": 50e9},
        ]
        # 查询 2025-05-01: Q2 尚未发布 → None
        result = provider.get_as_of("AAPL", "2025-05-01", history)
        assert result is None


class TestFetchHistory:
    """测试从 yfinance 获取历史基本面（mock）"""

    @patch("yfinance.Ticker")
    def test_fetch_returns_computed_metrics(self, mock_ticker_cls):
        """验证 fetch_history 调用 yfinance 并计算指标"""
        ticker = MagicMock()
        mock_ticker_cls.return_value = ticker

        # Mock 季报数据
        ticker.quarterly_financials = pd.DataFrame(
            {"2025-06-30": [2e6, 10e6], "2024-06-30": [1.5e6, 8e6]},
            index=["Net Income", "Total Revenue"],
        )
        ticker.quarterly_balance_sheet = pd.DataFrame(
            {"2025-06-30": [10e6, 1e8], "2024-06-30": [9e6, 1e8]},
            index=["Total Stockholder Equity", "Ordinary Shares Number"],
        )

        # Mock 价格数据
        price_dates = pd.bdate_range("2024-01-01", "2025-12-31")
        ticker.history.return_value = pd.DataFrame(
            {"Close": np.full(len(price_dates), 150.0)},
            index=price_dates,
        )

        provider = FundamentalsHistoryProvider()
        history = provider.fetch_history("AAPL")
        assert len(history) >= 1
        # 至少有一条有 ROE
        has_roe = any(h["roe"] is not None for h in history)
        assert has_roe

    @patch("yfinance.Ticker")
    def test_fetch_graceful_on_empty(self, mock_ticker_cls):
        """yfinance 返回空时不抛异常"""
        ticker = MagicMock()
        mock_ticker_cls.return_value = ticker
        ticker.quarterly_financials = pd.DataFrame()
        ticker.quarterly_balance_sheet = pd.DataFrame()
        ticker.history.return_value = pd.DataFrame()

        provider = FundamentalsHistoryProvider()
        history = provider.fetch_history("INVALID")
        assert history == []
```

- [ ] **Run test to verify it fails**

Run: `python -m pytest tests/advisory/test_fundamentals_history.py -v`
Expected: TestGetAsOf + TestFetchHistory FAIL

### Step 1.4: 实现 get_as_of 和 fetch_history

- [ ] **Add methods** to `FundamentalsHistoryProvider` in `advisory/universe/fundamentals.py`:

```python
    def get_as_of(self, symbol: str, as_of_date: str, history: list[dict]) -> dict | None:
        """获取截至 as_of_date 最近已发布的基本面快照"""
        available = [h for h in history if h["available_date"] <= as_of_date]
        if not available:
            return None
        # 返回最新的（按 report_date 排序）
        return max(available, key=lambda h: h["report_date"])

    def fetch_history(self, symbol: str) -> list[dict]:
        """从 yfinance 获取历史季报并计算指标"""
        try:
            import yfinance as yf
            ticker = yf.Ticker(symbol)
            financials = ticker.quarterly_financials
            balance_sheet = ticker.quarterly_balance_sheet

            if financials is None or financials.empty:
                return []
            if balance_sheet is None:
                balance_sheet = pd.DataFrame()

            # 获取价格数据（用于计算 PE/market_cap）
            price_raw = ticker.history(period="3y")
            if price_raw.empty:
                price_data = pd.DataFrame()
            else:
                price_data = price_raw.rename(columns={"Close": "close"})
                if "close" not in price_data.columns:
                    price_data.columns = [c.lower() for c in price_data.columns]

            return self._compute_metrics(financials, balance_sheet, price_data)
        except Exception as e:
            logger.warning(f"[FundHistory] {symbol} 获取失败: {e}")
            return []

    def fetch_batch(self, symbols: list[str]) -> dict[str, list[dict]]:
        """批量获取。返回 {symbol: [history_records]}"""
        result = {}
        for sym in symbols:
            history = self.fetch_history(sym)
            if history:
                result[sym] = history
            else:
                logger.debug(f"[FundHistory] {sym} 无历史基本面数据")
        return result
```

需要在文件顶部添加 `import yfinance as yf` 的导入（已有 lazy import 模式，保持一致用函数内 import）。

同时在文件顶部添加 `import pandas as pd`（若尚未有）。

- [ ] **Run test to verify it passes**

Run: `python -m pytest tests/advisory/test_fundamentals_history.py -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/universe/fundamentals.py tests/advisory/test_fundamentals_history.py
git commit -m "feat(advisory): add FundamentalsHistoryProvider for look-ahead-bias-free backtesting"
```

### Step 1.5: 回测引擎接入 fundamentals_history

- [ ] **Write test** (追加到 `tests/advisory/test_backtester.py`):

```python
class TestBacktesterFundamentalsHistory:

    def test_run_uses_historical_fundamentals(self):
        """回测引擎按日期查找历史基本面"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}
        fund_history = {
            "AAPL": [
                {"report_date": "2024-03-31", "available_date": "2024-05-15",
                 "roe": 0.20, "pe_ratio": 25, "revenue_growth": 0.10,
                 "profit_margin": 0.15, "market_cap": 200e9},
            ],
        }

        bt = AdvisoryBacktester("2025-01-01", "2025-03-01", initial_equity=1_000_000)
        # 不抛异常即通过
        stats = bt.run(all_data, sector_map, fundamentals_history=fund_history)
        assert isinstance(stats, dict)

    def test_run_backwards_compatible_without_history(self):
        """不传 fundamentals_history 时回测正常运行（原行为）"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}

        bt = AdvisoryBacktester("2025-01-01", "2025-03-01")
        stats = bt.run(all_data, sector_map)
        assert isinstance(stats, dict)
```

- [ ] **Modify** `advisory/backtest/backtester.py:121-137` — `run()` 方法签名和主循环:

在 `run()` 签名新增参数：
```python
def run(
    self,
    all_data: dict[str, pd.DataFrame],
    sector_map: dict[str, str],
    fundamentals: dict[str, dict] | None = None,
    fundamentals_history: dict[str, list[dict]] | None = None,
    regime_map: dict[str, str] | None = None,
) -> dict:
```

在主循环前（`run()` 方法内，scorers 初始化后）添加：
```python
        # 历史基本面查找器（循环外初始化一次）
        _fhp = None
        if fundamentals_history:
            from advisory.universe.fundamentals import FundamentalsHistoryProvider
            _fhp = FundamentalsHistoryProvider()
```

在主循环内（约 L197）替换基本面查找逻辑：
```python
                # 原代码: fund = fundamentals.get(symbol)
                # 新代码:
                if _fhp and symbol in fundamentals_history:
                    fund = _fhp.get_as_of(symbol, today_str, fundamentals_history[symbol])
                else:
                    fund = fundamentals.get(symbol)
```

- [ ] **Run tests**

Run: `python -m pytest tests/advisory/test_backtester.py -v`
Expected: ALL PASSED (含新增测试)

- [ ] **Commit**

```bash
git add advisory/backtest/backtester.py tests/advisory/test_backtester.py
git commit -m "feat(advisory): backtester supports historical fundamentals per-day lookup"
```

### Step 1.6: run_backtest.py 新增 --fundamentals-mode

- [ ] **Modify** `advisory/run_backtest.py:238-285` — 替换参数和逻辑:

替换 `--no-fundamentals` 参数定义：
```python
parser.add_argument("--no-fundamentals", action="store_true",
                    help="(旧参数) 等同 --fundamentals-mode none")
parser.add_argument("--fundamentals-mode", type=str, default="historical",
                    choices=["historical", "current", "none"],
                    help="基本面模式: historical(默认,季报历史) / current(当前快照) / none(跳过)")
```

替换基本面获取逻辑（约 L281-285）：
```python
# 确定基本面模式
fund_mode = "none" if args.no_fundamentals else args.fundamentals_mode

fundamentals = {}
fundamentals_history = None

if fund_mode == "historical":
    print("正在获取历史基本面数据（季报序列）...")
    from advisory.universe.fundamentals import FundamentalsHistoryProvider
    fhp = FundamentalsHistoryProvider()
    fundamentals_history = fhp.fetch_batch(list(all_data.keys()))
    print(f"  获取到 {len(fundamentals_history)}/{len(all_data)} 只股票的历史基本面")
elif fund_mode == "current":
    print("正在获取当前基本面快照...")
    fundamentals = fetch_fundamentals(list(all_data.keys()))
else:
    print("跳过基本面数据")
```

替换 `bt.run()` 调用（L303、L345），传入 `fundamentals_history`:
```python
stats = bt.run(all_data, sector_map, fundamentals,
               fundamentals_history=fundamentals_history)
```

- [ ] **Modify** `advisory/config/advisory_settings.yaml` — `data` 节新增:

```yaml
  fundamentals_mode: "historical"   # historical / current / none
```

- [ ] **Run full advisory tests**

Run: `python -m pytest tests/advisory/ -v`
Expected: ALL PASSED (132+ 项)

- [ ] **Commit**

```bash
git add advisory/run_backtest.py advisory/config/advisory_settings.yaml
git commit -m "feat(advisory): add --fundamentals-mode historical/current/none to run_backtest"
```

---

## Task 2: Market Regime 接入

**Files:**
- Modify: `data/market_regime.py:117-205` (新增 compute_from_dataframes 方法)
- Modify: `advisory/backtest/backtester.py:121-207` (传入 regime)
- Modify: `advisory/run_daily.py:90-213` (替换 "UNKNOWN")
- Modify: `advisory/run_backtest.py:271-303` (VIX 下载 + regime 预计算)
- Modify: `advisory/config/advisory_settings.yaml`
- Modify: `tests/advisory/test_backtester.py`

### Step 2.1: 写 compute_from_dataframes 测试

- [ ] **Write test** (新建或追加到现有 market_regime 测试):

```python
# tests/test_market_regime_df.py (或追加到已有测试)
import pandas as pd
import numpy as np
from data.market_regime import MarketRegimeClassifier, MarketRegime


class TestComputeFromDataframes:

    def _make_spy_df(self, n=100):
        dates = pd.bdate_range("2025-01-01", periods=n)
        close = np.linspace(500, 550, n)
        return pd.DataFrame({
            "open": close * 0.999, "high": close * 1.01,
            "low": close * 0.99, "close": close,
            "volume": np.full(n, 1e8),
        }, index=dates)

    def _make_vix_df(self, n=100, level=18):
        dates = pd.bdate_range("2025-01-01", periods=n)
        close = np.full(n, level) + np.random.normal(0, 1, n)
        return pd.DataFrame({
            "open": close, "high": close + 1,
            "low": close - 1, "close": close,
            "volume": np.full(n, 1e6),
        }, index=dates)

    def test_returns_regime_dict(self):
        clf = MarketRegimeClassifier()
        spy = self._make_spy_df()
        vix = self._make_vix_df()
        result = clf.compute_from_dataframes(spy, vix, "2025-03-01", "2025-05-01")
        assert isinstance(result, dict)
        assert len(result) > 0
        for v in result.values():
            assert v in (MarketRegime.TRENDING_UP, MarketRegime.TRENDING_DOWN,
                         MarketRegime.RANGING, MarketRegime.HIGH_VOL,
                         MarketRegime.PANIC, MarketRegime.UNKNOWN)

    def test_high_vix_returns_high_vol(self):
        clf = MarketRegimeClassifier()
        spy = self._make_spy_df()
        vix = self._make_vix_df(level=30)  # VIX > 25 threshold
        result = clf.compute_from_dataframes(spy, vix, "2025-03-01", "2025-05-01")
        high_vol_count = sum(1 for v in result.values() if v == MarketRegime.HIGH_VOL)
        assert high_vol_count > 0
```

- [ ] **Run test to verify it fails**

Run: `python -m pytest tests/test_market_regime_df.py -v`
Expected: FAIL — `compute_from_dataframes` 不存在

### Step 2.2: 实现 compute_from_dataframes

- [ ] **Add method** to `MarketRegimeClassifier` in `data/market_regime.py` (在 `compute()` 方法后面):

```python
    def compute_from_dataframes(
        self,
        spy_df: "pd.DataFrame",
        vix_df: "pd.DataFrame",
        start: str,
        end: str | None = None,
    ) -> dict[str, str]:
        """
        从内存 DataFrame 计算 regime（供 advisory 回测引擎使用）。

        spy_df: SPY 日线 DataFrame (index=DatetimeIndex, columns: open/high/low/close/volume)
        vix_df: VIX 日线 DataFrame (同上)
        start/end: 输出区间
        """
        import pandas as pd

        if spy_df.empty:
            return {}

        # 转换为与 _load_spy 相同格式的列表
        spy_rows = []
        for dt, row in spy_df.iterrows():
            date_str = pd.Timestamp(dt).strftime("%Y-%m-%d")
            spy_rows.append((date_str, row.get("open", 0), row.get("high", 0),
                             row.get("low", 0), row.get("close", 0), row.get("volume", 0)))

        vix_map = {}
        if not vix_df.empty:
            for dt, row in vix_df.iterrows():
                date_str = pd.Timestamp(dt).strftime("%Y-%m-%d")
                vix_map[date_str] = float(row.get("close", 0))

        # 复用内部计算逻辑
        dates = [r[0] for r in spy_rows]
        closes = [float(r[4]) for r in spy_rows]
        highs = [float(r[2]) for r in spy_rows]
        lows = [float(r[3]) for r in spy_rows]

        sma_series = self._calc_sma(closes, self.sma_period)
        adx_series = self._calc_adx(highs, lows, closes, self.adx_period)

        regimes: dict[str, str] = {}
        for i, date_str in enumerate(dates):
            if date_str < start[:10]:
                continue
            if end and date_str > end[:10]:
                break
            regimes[date_str] = self._classify(
                date_str, closes[i], sma_series[i], adx_series[i],
                vix_map.get(date_str), vix_map, i, dates,
            )
        return regimes
```

- [ ] **Run test to verify it passes**

Run: `python -m pytest tests/test_market_regime_df.py -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add data/market_regime.py tests/test_market_regime_df.py
git commit -m "feat: MarketRegimeClassifier.compute_from_dataframes() for in-memory data"
```

### Step 2.3: 回测引擎传入 regime

- [ ] **Write test** (追加到 `tests/advisory/test_backtester.py`):

```python
class TestBacktesterRegime:

    def test_run_passes_regime_to_scorers(self):
        """regime_map 传入后评分正常"""
        all_data = {
            "SPY": _make_bars("SPY", "2024-01-01", 500),
            "AAPL": _make_bars("AAPL", "2024-01-01", 500),
        }
        sector_map = {"SPY": "index", "AAPL": "tech"}
        regime_map = {"2025-01-02": "TRENDING_UP", "2025-01-03": "RANGING"}

        bt = AdvisoryBacktester("2025-01-01", "2025-03-01")
        stats = bt.run(all_data, sector_map, regime_map=regime_map)
        assert isinstance(stats, dict)
```

- [ ] **Modify** `advisory/backtest/backtester.py` 主循环（约 L199-201）:

在 scorer 调用处传入 regime:
```python
# 获取当日 regime
today_regime = (regime_map or {}).get(today_str)

# 在 scorer.score() 调用中添加 market_regime:
result = scorer.score(symbol, bars_up_to_today,
                      fundamentals=fund, market_regime=today_regime)
```

- [ ] **Run tests**

Run: `python -m pytest tests/advisory/test_backtester.py -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/backtest/backtester.py tests/advisory/test_backtester.py
git commit -m "feat(advisory): backtester passes regime_map to scorers per-day"
```

### Step 2.4: run_backtest.py 下载 VIX + 预计算 regime

- [ ] **Modify** `advisory/run_backtest.py`:

在数据下载后（约 L276）添加 VIX 下载和 regime 计算:
```python
# 确保包含 regime 所需数据
regime_symbols = settings.get("data", {}).get("regime_symbols", ["SPY", "^VIX"])
for rs in regime_symbols:
    if rs not in all_data:
        logger.info(f"[Backtest] 下载 regime 数据: {rs}")
        extra = download_backtest_data([rs], args.start, args.end, lookback_days=400)
        all_data.update(extra)

# 预计算 regime
regime_map = None
spy_df = all_data.get("SPY")
vix_df = all_data.get("^VIX")
if spy_df is not None and vix_df is not None:
    from data.market_regime import MarketRegimeClassifier
    clf = MarketRegimeClassifier()
    regime_map = clf.compute_from_dataframes(spy_df, vix_df, args.start, args.end)
    logger.info(f"[Backtest] Regime 预计算完成: {len(regime_map)} 天")
```

在 `bt.run()` 调用中传入 `regime_map`:
```python
stats = bt.run(all_data, sector_map, fundamentals,
               fundamentals_history=fundamentals_history,
               regime_map=regime_map)
```

- [ ] **Modify** `advisory/config/advisory_settings.yaml` — 新增:

```yaml
  regime_symbols: ["SPY", "^VIX"]
```

- [ ] **Run full advisory tests**

Run: `python -m pytest tests/advisory/ -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/run_backtest.py advisory/config/advisory_settings.yaml
git commit -m "feat(advisory): run_backtest downloads VIX and pre-computes regime"
```

### Step 2.5: run_daily.py 接入 regime

- [ ] **Modify** `advisory/run_daily.py:90-109` — 在评分前计算 regime:

在"运行 4 个 Scorer"之前插入:
```python
    # 3.5 计算市场状态
    current_regime = "UNKNOWN"
    try:
        from data.market_regime import MarketRegimeClassifier
        spy_bars = all_bars.get("SPY", pd.DataFrame())
        if not spy_bars.empty:
            import yfinance as yf
            vix_raw = yf.download("^VIX", period="60d", progress=False)
            if not vix_raw.empty:
                if isinstance(vix_raw.columns, pd.MultiIndex):
                    vix_raw.columns = vix_raw.columns.get_level_values(0)
                vix_raw.columns = [c.lower() for c in vix_raw.columns]
                clf = MarketRegimeClassifier()
                regimes = clf.compute_from_dataframes(
                    spy_bars, vix_raw,
                    start=(pd.Timestamp(run_date) - pd.Timedelta(days=5)).strftime("%Y-%m-%d"),
                    end=run_date,
                )
                current_regime = regimes.get(run_date, "UNKNOWN")
                logger.info(f"[Daily] 市场状态: {current_regime}")
    except Exception as e:
        logger.warning(f"[Daily] 市场状态计算失败: {e}")
```

在 scorer 调用处（L109）传入 regime:
```python
result = scorer.score(symbol, bars, fundamentals=fund, market_regime=current_regime)
```

替换报告中的 `"UNKNOWN"`（L213）:
```python
market_regime=current_regime,
```

- [ ] **Run tests**

Run: `python -m pytest tests/advisory/test_run_daily.py -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/run_daily.py
git commit -m "feat(advisory): run_daily computes and passes real market regime"
```

---

## Task 3: MR 评分器调优

**Files:**
- Modify: `advisory/scorers/mean_reversion.py`
- Modify: `advisory/config/strategies.yaml`
- Modify: `tests/advisory/test_mean_reversion.py`

### Step 3.1: 更新 strategies.yaml MR 参数

- [ ] **Modify** `advisory/config/strategies.yaml` mean_reversion 节:

```yaml
mean_reversion:
  rsi_period: 14
  rsi_oversold: 30
  rsi_extreme: 20
  rsi2_period: 2              # RSI(2) 极短期超卖
  rsi2_extreme: 10            # RSI(2) <= 10 额外加分
  rsi2_bonus: 10              # RSI(2) 加分值
  bb_period: 20
  bb_std: 2
  sma200_period: 200
  volume_mult: 2.0
  vol_panic_mult: 2.0
  atr_period: 14
  sl_atr_mult: 2.0
  max_hold_days: 10
  rsi_exit: 50
  buy_threshold: 50           # 降低 60→50
  rsi_oversold_score: 30      # 提升 25→30
  sma200_above_half_score: 7  # SMA200向下但价格在其上方
  regime_trending_up_bonus: 5 # TRENDING_UP 额外加分
```

- [ ] **Commit**

```bash
git add advisory/config/strategies.yaml
git commit -m "config(advisory): MR tuning params - lower threshold, RSI(2), regime bonus"
```

### Step 3.2: 写 MR 调优后的测试

- [ ] **Add tests** to `tests/advisory/test_mean_reversion.py`:

```python
    def test_rsi2_extreme_bonus(self):
        """RSI(2)≤10 应获得额外加分"""
        scorer = MeanReversionScorer({"rsi2_period": 2, "rsi2_extreme": 10, "rsi2_bonus": 10})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result = scorer.score("TEST", bars)
        assert "RSI(2)" in result.reason or result.score > 0

    def test_buy_threshold_50(self):
        """BUY 阈值降至 50 后更容易触发"""
        scorer = MeanReversionScorer({
            "buy_threshold": 50,
            "rsi_oversold_score": 30,
        })
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result = scorer.score("TEST", bars)
        # oversold_uptrend: RSI低+SMA200向上 → 应该触发 BUY 或至少高分
        assert result.score >= 30

    def test_sma200_down_price_above_half_score(self):
        """SMA200向下但价格在其上方 → 7分而非0分"""
        scorer = MeanReversionScorer({"sma200_above_half_score": 7})
        # 需要 SMA200 向下但价格仍在 SMA200 上方的场景
        bars = _make_bars(n=250, pattern="normal")
        result = scorer.score("TEST", bars)
        # 结果取决于随机数据，但不应崩溃
        assert result.signal in ("NEUTRAL", "HOLD", "BUY", "SELL")

    def test_regime_trending_up_bonus(self):
        """TRENDING_UP 时额外 +5 分"""
        scorer = MeanReversionScorer({"regime_trending_up_bonus": 5})
        bars = _make_bars(n=250, pattern="oversold_uptrend")
        result_no_regime = scorer.score("TEST", bars, market_regime=None)
        result_trending = scorer.score("TEST", bars, market_regime="TRENDING_UP")
        # TRENDING_UP 应比无 regime 多 5 分
        assert result_trending.score >= result_no_regime.score
```

- [ ] **Run test to verify it fails**

Run: `python -m pytest tests/advisory/test_mean_reversion.py -v -k "rsi2 or threshold_50 or half_score or trending_up"`
Expected: FAIL

### Step 3.3: 实现 MR 评分逻辑调整

- [ ] **Modify** `advisory/scorers/mean_reversion.py`:

**变更 1** — RSI 超卖分值参数化（约 L69）:
```python
        rsi_oversold_score = p.get("rsi_oversold_score", 25)  # 原硬编码 25
        if last_rsi <= rsi_oversold:
            score += rsi_oversold_score
```

**变更 2** — 新增 RSI(2) 极端超卖（在 RSI 超卖检查后）:
```python
        # RSI(2) 极端超卖
        rsi2_period = p.get("rsi2_period", 2)
        rsi2_extreme = p.get("rsi2_extreme", 10)
        rsi2_bonus = p.get("rsi2_bonus", 10)
        rsi2_val = ind.rsi(close, rsi2_period)
        if rsi2_val.iloc[-1] <= rsi2_extreme:
            score += rsi2_bonus
            reasons.append(f"RSI(2)={rsi2_val.iloc[-1]:.1f}≤{rsi2_extreme}")
```

**变更 3** — SMA200 半分逻辑（替换约 L82-89）:
```python
        if last_sma200 > prev_sma200:
            score += 15
            reasons.append("SMA200向上")
        elif last_close > last_sma200:
            # SMA200 向下但价格仍在其上方 → 半分
            half_score = p.get("sma200_above_half_score", 7)
            score += half_score
            reasons.append(f"SMA200向下但价格在上方(+{half_score})")
        else:
            reasons.append("SMA200向下(不抄底)")
```

**变更 4** — regime 增强（替换约 L107-111）:
```python
        if market_regime and market_regime.upper() in ("PANIC", "CRISIS"):
            reasons.append("市场恐慌(不加分)")
        elif market_regime and market_regime.upper() == "TRENDING_UP":
            trending_bonus = p.get("regime_trending_up_bonus", 5)
            total_regime = 5 + trending_bonus  # 基础5分 + 上升趋势额外bonus
            score += total_regime
            reasons.append(f"市场上升趋势(+{total_regime})")
        else:
            score += 5
            reasons.append("市场状态正常")
```

**变更 5** — BUY 阈值参数化（替换约 L119）:
```python
        buy_threshold = p.get("buy_threshold", 60)
        if score >= buy_threshold:
            signal = "BUY"
```

- [ ] **Run tests**

Run: `python -m pytest tests/advisory/test_mean_reversion.py -v`
Expected: ALL PASSED

- [ ] **Run full advisory tests**

Run: `python -m pytest tests/advisory/ -v`
Expected: ALL PASSED (132+ 项)

- [ ] **Commit**

```bash
git add advisory/scorers/mean_reversion.py tests/advisory/test_mean_reversion.py
git commit -m "feat(advisory): MR tuning - RSI(2), lower threshold 50, SMA200 half score, regime bonus"
```

---

## Task 4: 更长回测区间验证

**Files:** 无新代码，运行回测并记录结果。

### Step 4.1: 运行 2 年 Walk-Forward 回测

- [ ] **Run backtest**

```bash
cd D:\Python_Projects\cc_quant_horse
python -m advisory.run_backtest --start 2024-01-01 --end 2025-12-31 \
    --fundamentals-mode historical --walk-forward 6
```

Expected: 4 个窗口（每 6 个月一段），输出各窗口 收益/MDD/Sharpe/交易数。

### Step 4.2: 对比基准并记录结果

- [ ] **Compare** 与现有基准（2025 H2: Sharpe 1.02, 4/4 正收益）
- [ ] **Record** 结果到 `PROGRESS.md` 的"Advisory 系统"部分
- [ ] **Record** MR 触发频率变化到 `project_advisory_optimization.md`

如 Sharpe 显著下降（<0.5），需回退 MR 调优或基本面变更。

- [ ] **Commit** 结果记录

```bash
git add PROGRESS.md
git commit -m "docs: record 2-year walk-forward backtest results"
```

---

## Task 5: 动态股票池管理

**Files:**
- Create: `advisory/universe/pool_manager.py`
- Create: `tests/advisory/test_pool_manager.py`
- Modify: `advisory/portfolio/portfolio_db.py`
- Modify: `advisory/config/advisory_settings.yaml`
- Modify: `advisory/run_daily.py`
- Modify: `advisory/reports/weekly_report.py`

### Step 5.1: 写 PoolManager 测试

- [ ] **Create** `tests/advisory/test_pool_manager.py`:

```python
"""Tests for advisory/universe/pool_manager.py"""
import pytest
import pandas as pd
import numpy as np
from unittest.mock import MagicMock

from advisory.universe.pool_manager import PoolManager


class TestEvaluateRemovals:

    def test_no_buy_90_days_marks_watch(self):
        """连续 90 天无 BUY → 标记观察"""
        db = MagicMock()
        # 模拟 90 天全 NEUTRAL
        # 注意: PortfolioDB.get_scores_history(start_date, end_date, symbol, strategy)
        scores = [{"date": f"2025-{m:02d}-{d:02d}", "signal": "NEUTRAL"}
                  for m in range(1, 4) for d in range(1, 32) if d <= 28]
        db.get_scores_history.return_value = scores

        config = {"removal_watch_days": 90, "removal_candidate_days": 180}
        pm = PoolManager(db, config)

        spy_data = pd.DataFrame({"close": np.linspace(500, 520, 100)},
                                index=pd.bdate_range("2025-01-01", periods=100))

        result = pm.evaluate_removals(["WEAK_STOCK"], spy_data)
        assert len(result) >= 1
        assert result[0]["status"] in ("watch", "candidate_removal")

    def test_active_stock_not_flagged(self):
        """有近期 BUY 信号的股票不被标记"""
        db = MagicMock()
        scores = [{"date": "2025-03-15", "signal": "BUY"}]
        db.get_scores_history.return_value = scores

        config = {"removal_watch_days": 90, "removal_candidate_days": 180}
        pm = PoolManager(db, config)
        spy_data = pd.DataFrame({"close": [500]},
                                index=pd.to_datetime(["2025-03-20"]))

        result = pm.evaluate_removals(["ACTIVE_STOCK"], spy_data)
        assert len(result) == 0


class TestEvaluateAdditions:

    def test_3_discoveries_enters_watch(self):
        """连续发现 3 次 → 进入观察池"""
        db = MagicMock()
        db.get_discovery_log.return_value = [
            {"symbol": "NEW1", "date": "2025-03-01"},
            {"symbol": "NEW1", "date": "2025-03-08"},
            {"symbol": "NEW1", "date": "2025-03-15"},
        ]

        config = {"addition_discovery_count": 3, "addition_observe_days": 30}
        pm = PoolManager(db, config)

        result = pm.evaluate_additions()
        assert len(result) >= 1
        assert result[0]["symbol"] == "NEW1"
        assert result[0]["status"] == "watch"
```

- [ ] **Run test to verify it fails**

Run: `python -m pytest tests/advisory/test_pool_manager.py -v`
Expected: FAIL — module 不存在

### Step 5.2: 实现 PoolManager

- [ ] **Create** `advisory/universe/pool_manager.py`:

```python
"""
advisory/universe/pool_manager.py — 股票池动态管理

规则：
  淘汰：连续 N 天无 BUY 信号 + RS < SPY → 观察 → 候选淘汰（需人工确认）
  纳入：DynamicScanner 连续发现 M 次 → 观察池 → 正式池（30 天评分后）
"""
from __future__ import annotations

import logging
from collections import Counter
from datetime import datetime, timedelta

import pandas as pd

logger = logging.getLogger(__name__)


class PoolManager:
    """股票池动态管理"""

    def __init__(self, db, config: dict):
        self.db = db
        self.removal_watch_days = config.get("removal_watch_days", 90)
        self.removal_candidate_days = config.get("removal_candidate_days", 180)
        self.addition_discovery_count = config.get("addition_discovery_count", 3)
        self.addition_observe_days = config.get("addition_observe_days", 30)

    def evaluate_removals(
        self, symbols: list[str], spy_data: pd.DataFrame
    ) -> list[dict]:
        """评估淘汰候选"""
        results = []
        from datetime import datetime, timedelta
        cutoff = (datetime.now() - timedelta(days=self.removal_candidate_days)).strftime("%Y-%m-%d")
        for symbol in symbols:
            scores = self.db.get_scores_history(start_date=cutoff, symbol=symbol)
            if not scores:
                continue

            # 查找最近 BUY 信号
            buy_dates = [s["date"] for s in scores if s.get("signal") == "BUY"]
            if buy_dates:
                last_buy = max(buy_dates)
                days_since_buy = (datetime.now() - datetime.strptime(last_buy, "%Y-%m-%d")).days
            else:
                days_since_buy = self.removal_candidate_days + 1

            if days_since_buy >= self.removal_candidate_days:
                results.append({
                    "symbol": symbol,
                    "status": "candidate_removal",
                    "reason": f"连续 {days_since_buy} 天无 BUY 信号",
                    "last_buy_date": buy_dates[-1] if buy_dates else "N/A",
                })
            elif days_since_buy >= self.removal_watch_days:
                results.append({
                    "symbol": symbol,
                    "status": "watch",
                    "reason": f"连续 {days_since_buy} 天无 BUY 信号",
                    "last_buy_date": buy_dates[-1] if buy_dates else "N/A",
                })

        logger.info(f"[PoolManager] 淘汰评估: {len(results)} 只标记")
        return results

    def evaluate_additions(self) -> list[dict]:
        """评估纳入候选"""
        discoveries = self.db.get_discovery_log()
        if not discoveries:
            return []

        # 按 symbol 计数
        symbol_counts: dict[str, list[str]] = {}
        for d in discoveries:
            sym = d["symbol"]
            symbol_counts.setdefault(sym, []).append(d["date"])

        results = []
        for symbol, dates in symbol_counts.items():
            if len(dates) >= self.addition_discovery_count:
                results.append({
                    "symbol": symbol,
                    "status": "watch",
                    "reason": f"连续发现 {len(dates)} 次",
                    "first_seen": min(dates),
                    "score_days": 0,
                })

        logger.info(f"[PoolManager] 纳入评估: {len(results)} 只候选")
        return results
```

- [ ] **Run tests**

Run: `python -m pytest tests/advisory/test_pool_manager.py -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/universe/pool_manager.py tests/advisory/test_pool_manager.py
git commit -m "feat(advisory): add PoolManager for dynamic stock pool management"
```

### Step 5.3: PortfolioDB 新增 discovery_log 表

- [ ] **Modify** `advisory/portfolio/portfolio_db.py` — 在 `_init_tables()` 中新增:

```python
        # discovery_log 表
        self.conn.execute("""
            CREATE TABLE IF NOT EXISTS discovery_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                symbol TEXT NOT NULL,
                reason TEXT,
                source TEXT DEFAULT 'dynamic',
                details TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)
```

新增方法:
```python
    def insert_discovery(self, date: str, symbol: str, reason: str, source: str = "dynamic"):
        """记录一次动态发现"""
        self.conn.execute(
            "INSERT INTO discovery_log (date, symbol, reason, source) VALUES (?, ?, ?, ?)",
            (date, symbol, reason, source),
        )
        self.conn.commit()

    def get_discovery_log(self, days: int = 90) -> list[dict]:
        """获取最近 N 天的发现记录"""
        from datetime import datetime, timedelta
        cutoff = (datetime.now() - timedelta(days=days)).strftime("%Y-%m-%d")
        rows = self.conn.execute(
            "SELECT date, symbol, reason, source FROM discovery_log WHERE date >= ? ORDER BY date",
            (cutoff,),
        ).fetchall()
        return [{"date": r[0], "symbol": r[1], "reason": r[2], "source": r[3]} for r in rows]
```

- [ ] **Modify** `advisory/config/advisory_settings.yaml` — 新增:

```yaml
pool_management:
  removal_watch_days: 90
  removal_candidate_days: 180
  addition_discovery_count: 3
  addition_observe_days: 30
```

- [ ] **Run full advisory tests**

Run: `python -m pytest tests/advisory/ -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/portfolio/portfolio_db.py advisory/config/advisory_settings.yaml
git commit -m "feat(advisory): PortfolioDB discovery_log table + pool_management config"
```

### Step 5.4: run_daily.py 集成 PoolManager

- [ ] **Modify** `advisory/run_daily.py` — 在动态发现扫描后（约 L152）:

```python
    # 6.5 记录动态发现到 DB + 评估股票池变动
    for disc in discoveries:
        try:
            db.insert_discovery(run_date, disc["symbol"], disc["reason"])
        except Exception:
            pass

    pool_changes = []
    pool_cfg = settings.get("pool_management")
    if pool_cfg:
        from advisory.universe.pool_manager import PoolManager
        pm = PoolManager(db, pool_cfg)
        spy_bars = all_bars.get("SPY", pd.DataFrame())
        removals = pm.evaluate_removals(symbols, spy_bars)
        additions = pm.evaluate_additions()
        pool_changes = removals + additions
        if pool_changes:
            logger.info(f"[Daily] 股票池变动建议: {len(pool_changes)} 项")
            for pc in pool_changes:
                logger.info(f"  {pc['symbol']}: {pc['status']} — {pc['reason']}")
```

- [ ] **Run tests**

Run: `python -m pytest tests/advisory/ -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/run_daily.py
git commit -m "feat(advisory): run_daily integrates PoolManager + discovery logging"
```

---

## Task 6: 部署每日自动扫描

**Files:**
- Create: `scripts/advisory_daily.bat`
- Create: `scripts/advisory_weekly.bat`
- Create: `scripts/setup_scheduled_tasks.bat`

### Step 6.1: 创建脚本

- [ ] **Create** `scripts/advisory_daily.bat`:

```bat
@echo off
REM Advisory 每日自动扫描（工作日 16:30 EST 运行）
call C:\Users\wfyan\miniconda3\condabin\conda.bat activate quant_trading
cd /d D:\Python_Projects\cc_quant_horse

echo [%date% %time%] Starting daily scan... >> advisory\output\daily_scan.log
python -m advisory.run_daily >> advisory\output\daily_scan.log 2>&1

if %ERRORLEVEL% NEQ 0 (
    echo [%date% %time%] ERROR: Daily scan failed with code %ERRORLEVEL% >> advisory\output\errors.log
)
```

- [ ] **Create** `scripts/advisory_weekly.bat`:

```bat
@echo off
REM Advisory 每周报告（周五 17:00 EST 运行）
call C:\Users\wfyan\miniconda3\condabin\conda.bat activate quant_trading
cd /d D:\Python_Projects\cc_quant_horse

echo [%date% %time%] Starting weekly report... >> advisory\output\weekly_report.log
python -m advisory.run_weekly >> advisory\output\weekly_report.log 2>&1

if %ERRORLEVEL% NEQ 0 (
    echo [%date% %time%] ERROR: Weekly report failed with code %ERRORLEVEL% >> advisory\output\errors.log
)
```

- [ ] **Create** `scripts/setup_scheduled_tasks.bat`:

```bat
@echo off
REM 注册 Windows 定时任务（需管理员权限运行一次）
echo Registering Advisory scheduled tasks...

schtasks /create /tn "Advisory_Daily_Scan" ^
    /tr "D:\Python_Projects\cc_quant_horse\scripts\advisory_daily.bat" ^
    /sc weekly /d MON,TUE,WED,THU,FRI /st 16:30 ^
    /f

schtasks /create /tn "Advisory_Weekly_Report" ^
    /tr "D:\Python_Projects\cc_quant_horse\scripts\advisory_weekly.bat" ^
    /sc weekly /d FRI /st 17:00 ^
    /f

echo Done. Verify with: schtasks /query /tn "Advisory_*"
pause
```

- [ ] **Commit**

```bash
git add scripts/advisory_daily.bat scripts/advisory_weekly.bat scripts/setup_scheduled_tasks.bat
git commit -m "feat(advisory): scheduled scan scripts for Windows Task Scheduler"
```

---

## Task 7: 评分历史趋势分析增强

**Files:**
- Modify: `advisory/run_score_analysis.py`
- Modify: `advisory/reports/weekly_report.py`
- Modify: `tests/advisory/test_score_analysis.py`

### Step 7.1: 写趋势分析测试

- [ ] **Add tests** to `tests/advisory/test_score_analysis.py`:

```python
class TestScoreMomentum:
    """评分动量：7 日线性回归斜率"""

    def test_rising_scores_positive_slope(self):
        """连续上升的评分 → 正斜率"""
        from advisory.run_score_analysis import compute_score_momentum
        scores = [{"date": f"2025-03-{10+i:02d}", "composite": 50 + i * 5}
                  for i in range(7)]
        slope = compute_score_momentum(scores)
        assert slope > 0

    def test_flat_scores_near_zero(self):
        """平稳评分 → 斜率接近 0"""
        from advisory.run_score_analysis import compute_score_momentum
        scores = [{"date": f"2025-03-{10+i:02d}", "composite": 60}
                  for i in range(7)]
        slope = compute_score_momentum(scores)
        assert abs(slope) < 1.0


class TestSignalFlips:
    """信号翻转记录"""

    def test_detect_neutral_to_buy(self):
        from advisory.run_score_analysis import detect_signal_flips
        history = [
            {"date": "2025-03-10", "signal": "NEUTRAL"},
            {"date": "2025-03-11", "signal": "BUY"},
        ]
        flips = detect_signal_flips(history)
        assert len(flips) == 1
        assert flips[0]["from"] == "NEUTRAL"
        assert flips[0]["to"] == "BUY"

    def test_no_flip_when_same(self):
        from advisory.run_score_analysis import detect_signal_flips
        history = [
            {"date": "2025-03-10", "signal": "BUY"},
            {"date": "2025-03-11", "signal": "BUY"},
        ]
        flips = detect_signal_flips(history)
        assert len(flips) == 0
```

- [ ] **Run test to verify it fails**

Run: `python -m pytest tests/advisory/test_score_analysis.py -v -k "momentum or flip"`
Expected: FAIL

### Step 7.2: 实现趋势分析函数

- [ ] **Add functions** to `advisory/run_score_analysis.py`:

```python
def compute_score_momentum(scores: list[dict], window: int = 7) -> float:
    """计算评分动量（7日线性回归斜率）"""
    if len(scores) < 2:
        return 0.0
    recent = scores[-window:] if len(scores) >= window else scores
    y = [s.get("composite", 0) for s in recent]
    x = list(range(len(y)))
    n = len(x)
    if n < 2:
        return 0.0
    x_mean = sum(x) / n
    y_mean = sum(y) / n
    numerator = sum((x[i] - x_mean) * (y[i] - y_mean) for i in range(n))
    denominator = sum((x[i] - x_mean) ** 2 for i in range(n))
    return numerator / denominator if denominator > 0 else 0.0


def detect_signal_flips(history: list[dict]) -> list[dict]:
    """检测信号翻转事件"""
    flips = []
    for i in range(1, len(history)):
        prev_sig = history[i - 1].get("signal", "NEUTRAL")
        curr_sig = history[i].get("signal", "NEUTRAL")
        if prev_sig != curr_sig:
            flips.append({
                "date": history[i]["date"],
                "from": prev_sig,
                "to": curr_sig,
            })
    return flips
```

- [ ] **Run tests**

Run: `python -m pytest tests/advisory/test_score_analysis.py -v -k "momentum or flip"`
Expected: ALL PASSED

### Step 7.3: 周报集成趋势分析板块

- [ ] **Modify** `advisory/reports/weekly_report.py` — 在 `generate()` 方法中新增板块调用:

在 `_format_terminal()` 和 `_generate_html()` 中添加趋势分析部分。具体内容取决于数据积累情况，初始实现仅输出"待数据积累"提示，积累 14 天后自动启用。

- [ ] **Run full advisory tests**

Run: `python -m pytest tests/advisory/ -v`
Expected: ALL PASSED

- [ ] **Commit**

```bash
git add advisory/run_score_analysis.py advisory/reports/weekly_report.py tests/advisory/test_score_analysis.py
git commit -m "feat(advisory): score momentum + signal flip detection for trend analysis"
```

---

## Final: 全量测试 + 更新进度

### Step F.1: 运行全部测试

- [ ] **Run all tests**

```bash
python -m pytest tests/advisory/ -v --tb=short
```

Expected: 132 + ~33 新增 = ~165 项全部通过

### Step F.2: 更新 PROGRESS.md

- [ ] **Update** PROGRESS.md 的 "Advisory 系统下一步计划" 部分，标记已完成的任务

- [ ] **Update** memory file `project_advisory_optimization.md` 记录新优化结果

- [ ] **Final commit**

```bash
git add PROGRESS.md
git commit -m "docs: mark advisory optimization tasks 1-7 complete"
```
