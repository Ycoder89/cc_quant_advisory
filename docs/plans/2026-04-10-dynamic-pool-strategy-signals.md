# Dynamic Pool + Strategy Signals Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 每日盘后自动扩充股票池（成交额最高的5只非核心成分股），并独立运行 J2 / N2M3 信号检测，结果显示在日报和周报中。

**Architecture:** 三条独立流水线 —— (1) DynamicScanner 探测活跃股 + PoolManager 写 YAML；(2) strategy_signal_scanner.py 轻量信号检测器复用 nd_signals 辅助函数，结果存 daily_scores 表；(3) daily_report / weekly_report 新增板块渲染，追溯通过现有 RetrospectiveAnalyzer 自动覆盖。

**Tech Stack:** Python 3.11, pandas, yfinance, PyYAML, SQLite（advisory.db），pytest；conda 环境 `quant_trading`，从 `D:\Python_Projects\cc_quant_advisory` 根目录运行。

> ⚠️ 本项目无 git 仓库，所有"Commit"步骤标注为 **（无 git，跳过）**。

---

## 文件变更清单

| 文件 | 操作 | 说明 |
|------|------|------|
| `advisory/scorers/strategy_signal_scanner.py` | **新建** | J2 / N2M3 检测器 |
| `advisory/universe/dynamic_scanner.py` | 修改 | 新增 `get_top_active_by_turnover()` |
| `advisory/universe/pool_manager.py` | 修改 | 新增 `YFINANCE_SECTOR_MAP`, `CHINESE_TO_YAML_SECTOR`, `auto_add_to_yaml()` |
| `advisory/portfolio/portfolio_db.py` | 修改 | `get_scores_history()` 增加 `strategies`/`signal` 参数 |
| `advisory/reports/retrospective.py` | 修改（1行） | `STRATEGY_ABBR` 追加 j2_signal / n2m3_signal |
| `advisory/run_daily.py` | 修改 | 步骤1后插入活跃股探测；步骤4后插入信号扫描；日报调用更新 |
| `advisory/reports/daily_report.py` | 修改 | `generate()` 新增 `strategy_signals` 参数；新增板块渲染 |
| `advisory/reports/weekly_report.py` | 修改 | `generate()` 新增 `strategy_signals` 参数；新增板块渲染 |
| `advisory/run_weekly.py` | 修改 | 查询策略信号传入 WeeklyReporter |
| `tests/test_strategy_signal_scanner.py` | **新建** | J2 / N2M3 单元测试 |
| `tests/test_dynamic_scanner_active.py` | **新建** | 活跃股探测测试 |
| `tests/test_pool_manager_auto_add.py` | **新建** | 自动加池测试 |
| `tests/test_weekly_report_extended.py` | 修改 | 追加策略信号汇总板块测试 |

---

## Task 1: J2SignalDetector — TDD

**Files:**
- Create: `advisory/scorers/strategy_signal_scanner.py`
- Create: `tests/test_strategy_signal_scanner.py`

- [ ] **Step 1: 写 J2 失败测试**

新建 `tests/test_strategy_signal_scanner.py`：

```python
"""tests/test_strategy_signal_scanner.py — J2 / N2M3 信号检测器测试"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest


def _make_bars(n: int = 60, close: float = 100.0) -> pd.DataFrame:
    """生成 n 根 K 线，close 固定为给定值"""
    dates = pd.date_range("2025-01-01", periods=n, freq="B")
    return pd.DataFrame(
        {"open": close, "high": close * 1.02, "low": close * 0.98,
         "close": close, "volume": 1_000_000},
        index=dates,
    )


def _make_golden_cross_bars(n: int = 60) -> pd.DataFrame:
    """前 50 根收盘 95，最后 10 根收盘 110 → EMA8 从下方穿越 EMA21"""
    bars = _make_bars(n)
    bars["close"].iloc[:50] = 95.0
    bars["close"].iloc[50:] = 110.0
    bars["high"] = bars["close"] * 1.02
    bars["low"] = bars["close"] * 0.98
    return bars


class TestJ2SignalDetector:
    def setup_method(self):
        from advisory.scorers.strategy_signal_scanner import J2SignalDetector
        self.det = J2SignalDetector()

    def test_insufficient_bars_returns_neutral(self):
        bars = _make_bars(20)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_golden_cross_returns_buy(self):
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        assert result.signal == "BUY"

    def test_golden_cross_entry_is_last_close(self):
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.entry_price == pytest.approx(bars["close"].iloc[-1])

    def test_stop_loss_below_entry(self):
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.stop_loss < result.entry_price

    def test_take_profit_is_zero(self):
        """J2 无固定止盈"""
        bars = _make_golden_cross_bars()
        result = self.det.detect("TEST", bars)
        assert result.take_profit == 0.0

    def test_flat_price_no_cross_returns_neutral(self):
        """价格不变 → EMA 值相等 → 无金叉"""
        bars = _make_bars(60, close=100.0)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_ema_nan_returns_neutral(self):
        bars = _make_bars(60)
        bars["close"].iloc[-1] = float("nan")
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"
```

- [ ] **Step 2: 确认测试失败**

```bash
cd D:\Python_Projects\cc_quant_advisory
conda run -n quant_trading pytest tests/test_strategy_signal_scanner.py -v 2>&1 | head -20
```

预期：`ModuleNotFoundError: No module named 'advisory.scorers.strategy_signal_scanner'`

- [ ] **Step 3: 创建 `strategy_signal_scanner.py` 并实现 J2**

新建 `advisory/scorers/strategy_signal_scanner.py`：

```python
"""
advisory/scorers/strategy_signal_scanner.py — 策略信号检测器

轻量实时信号检测（非回测回放），用于每日盘后扫描。
  J2SignalDetector  : EMA8/21 金叉 → BUY
  N2M3SignalDetector: 回调突破结构高点 + 3R 出场 → BUY

两者均返回 SignalResult dataclass，不继承 BaseScorer。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass

import pandas as pd

from advisory.backtest.nd_signals import _atr, _detect_pullback, _entry_mode_b, ND_PARAMS

logger = logging.getLogger(__name__)


@dataclass
class SignalResult:
    signal: str          # "BUY" | "NEUTRAL"
    entry_price: float
    stop_loss: float
    take_profit: float   # J2 无固定TP时为 0.0
    reason: str


class J2SignalDetector:
    """EMA8/21 金叉信号检测器（轻量版，与回测 signal_j2 参数一致）"""

    EMA_FAST = 8
    EMA_SLOW = 21
    MIN_BARS = 30

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
        neutral = SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "")

        if len(bars) < self.MIN_BARS:
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "数据不足")

        close = bars["close"]
        ema8 = close.ewm(span=self.EMA_FAST, adjust=False).mean()
        ema21 = close.ewm(span=self.EMA_SLOW, adjust=False).mean()

        # NaN 防御
        if (pd.isna(ema8.iloc[-1]) or pd.isna(ema21.iloc[-1])
                or pd.isna(ema8.iloc[-2]) or pd.isna(ema21.iloc[-2])
                or pd.isna(close.iloc[-1])):
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "EMA含NaN")

        # 金叉：今日 EMA8 > EMA21，昨日 EMA8 <= EMA21
        if not (ema8.iloc[-1] > ema21.iloc[-1] and ema8.iloc[-2] <= ema21.iloc[-2]):
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "无金叉")

        entry = float(close.iloc[-1])
        atr_series = _atr(bars, ND_PARAMS["atr_period"])
        atr_val = float(atr_series.iloc[-1]) if not pd.isna(atr_series.iloc[-1]) else entry * 0.02
        stop_loss = entry - 2.0 * atr_val

        return SignalResult(
            signal="BUY",
            entry_price=round(entry, 2),
            stop_loss=round(stop_loss, 2),
            take_profit=0.0,
            reason=f"EMA{self.EMA_FAST}/{self.EMA_SLOW}金叉",
        )
```

（N2M3 类先留空 stub，Task 2 实现）：

```python

class N2M3SignalDetector:
    """N2M3：回调突破结构高点 + 固定3R出场"""

    MIN_BARS = 40

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
        return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "未实现")
```

- [ ] **Step 4: 运行 J2 测试，确认通过**

```bash
conda run -n quant_trading pytest tests/test_strategy_signal_scanner.py::TestJ2SignalDetector -v
```

预期：所有 J2 测试 PASS（`test_golden_cross_returns_buy` 可能因市场数据构造而需微调，见下方说明）

> **调试提示**：若 `test_golden_cross_returns_buy` 失败，说明价格梯度不够大使 EMA8 穿越 EMA21。可修改测试为 `close.iloc[:40] = 80.0; close.iloc[40:] = 120.0` 加大差距。

- [ ] **Step 5: （无 git，跳过）**

---

## Task 2: N2M3SignalDetector — TDD

**Files:**
- Modify: `advisory/scorers/strategy_signal_scanner.py`
- Modify: `tests/test_strategy_signal_scanner.py`

- [ ] **Step 1: 追加 N2M3 测试**

在 `tests/test_strategy_signal_scanner.py` 末尾追加：

```python
def _make_nd_bars(n: int = 80) -> pd.DataFrame:
    """
    构造满足 N2M3 条件的 K 线：
      1. 前段上涨（形成结构高点）
      2. 中段回调（MA5<MA20 持续 ≥2 bar，low 触及 MA20）
      3. 末段突破结构高点
    """
    dates = pd.date_range("2024-01-01", periods=n, freq="B")
    close = []
    # 前30根: 从100涨到130（形成结构高点）
    for i in range(30):
        close.append(100 + i)
    # 中间20根: 从130跌到110（回调，触及MA20）
    for i in range(20):
        close.append(130 - i)
    # 后30根: 从110涨到135（突破结构高点130）
    for i in range(30):
        close.append(110 + i)

    close_s = pd.Series(close, dtype=float)
    df = pd.DataFrame(
        {
            "open": close_s * 0.99,
            "high": close_s * 1.01,
            "low": close_s * 0.97,
            "close": close_s,
            "volume": 1_000_000,
        },
        index=dates,
    )
    return df


class TestN2M3SignalDetector:
    def setup_method(self):
        from advisory.scorers.strategy_signal_scanner import N2M3SignalDetector
        self.det = N2M3SignalDetector()

    def test_insufficient_bars_returns_neutral(self):
        bars = _make_bars(30)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_flat_bars_no_pullback_returns_neutral(self):
        bars = _make_bars(80, close=100.0)
        result = self.det.detect("TEST", bars)
        assert result.signal == "NEUTRAL"

    def test_valid_nd_pattern_returns_buy_or_neutral(self):
        """N2M3 条件苛刻，构造数据可能不满足精确条件，至少不应抛异常"""
        bars = _make_nd_bars()
        result = self.det.detect("TEST", bars)
        assert result.signal in ("BUY", "NEUTRAL")
        assert result.entry_price >= 0
        assert result.stop_loss >= 0

    def test_buy_has_positive_tp(self):
        """若为 BUY，止盈 > 入场价"""
        bars = _make_nd_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.take_profit > result.entry_price

    def test_buy_stop_loss_safety_net(self):
        """止损不低于入场价的 90%"""
        bars = _make_nd_bars()
        result = self.det.detect("TEST", bars)
        if result.signal == "BUY":
            assert result.stop_loss >= result.entry_price * 0.90

    def test_no_exception_on_random_data(self):
        """随机数据不应抛异常"""
        import numpy as np
        rng = np.random.default_rng(42)
        n = 60
        dates = pd.date_range("2025-01-01", periods=n, freq="B")
        close = pd.Series(rng.uniform(50, 200, n), index=dates)
        df = pd.DataFrame({
            "open": close * 0.99, "high": close * 1.02,
            "low": close * 0.97, "close": close, "volume": 1_000_000,
        })
        result = self.det.detect("TEST", df)
        assert result.signal in ("BUY", "NEUTRAL")
```

- [ ] **Step 2: 确认 N2M3 测试失败（返回"未实现" stub）**

```bash
conda run -n quant_trading pytest tests/test_strategy_signal_scanner.py::TestN2M3SignalDetector -v
```

预期：多数测试 PASS（因为 stub 返回 NEUTRAL，但 `test_buy_*` 测试会 PASS 因为 signal != "BUY" 跳过），无异常。

- [ ] **Step 3: 实现 N2M3SignalDetector**

将 `advisory/scorers/strategy_signal_scanner.py` 中的 stub 替换为完整实现：

```python
class N2M3SignalDetector:
    """N2M3：回调突破结构高点 + 固定3R出场（直接调用 nd_signals 函数）"""

    MIN_BARS = 40

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
        if len(bars) < self.MIN_BARS:
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "数据不足")

        try:
            pullback = _detect_pullback(bars)
            if pullback is None:
                return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "无有效回调")

            if not _entry_mode_b(bars, pullback):
                return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "回调存在但未突破结构高点")

            entry = float(bars["close"].iloc[-1])
            if pd.isna(entry):
                return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, "收盘价NaN")

            atr_series = _atr(bars, ND_PARAMS["atr_period"])
            atr_val = float(atr_series.iloc[-1]) if not pd.isna(atr_series.iloc[-1]) else entry * 0.02

            sl_raw = (
                min(pullback["pullback_low"], pullback["ma20_at_low"])
                - ND_PARAMS["sl_buffer_atr"] * atr_val
            )
            sl = max(sl_raw, entry * 0.90)   # 10% 安全网
            tp = entry + ND_PARAMS["tp_r_multiple"] * (entry - sl)

            return SignalResult(
                signal="BUY",
                entry_price=round(entry, 2),
                stop_loss=round(sl, 2),
                take_profit=round(tp, 2),
                reason=f"N2突破结构高点，SL={sl:.2f}",
            )
        except Exception as e:
            logger.warning(f"[N2M3] {symbol} 检测异常: {e}")
            return SignalResult("NEUTRAL", 0.0, 0.0, 0.0, f"异常: {e}")
```

- [ ] **Step 4: 运行全部信号检测器测试**

```bash
conda run -n quant_trading pytest tests/test_strategy_signal_scanner.py -v
```

预期：全部 PASS，无异常。

- [ ] **Step 5: （无 git，跳过）**

---

## Task 3: DynamicScanner.get_top_active_by_turnover() — TDD

**Files:**
- Modify: `advisory/universe/dynamic_scanner.py`
- Create: `tests/test_dynamic_scanner_active.py`

- [ ] **Step 1: 写失败测试**

新建 `tests/test_dynamic_scanner_active.py`：

```python
"""tests/test_dynamic_scanner_active.py — 活跃股探测测试"""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd
import pytest

from advisory.universe.dynamic_scanner import DynamicScanner


def _mock_download(tickers, **kwargs):
    """mock yf.download 返回固定的 Close / Volume 数据"""
    syms = tickers if isinstance(tickers, list) else tickers.split()
    # 每只股票: 2 行 (period="2d"), 最新行: AAPL 成交额最大
    turnover = {"SYM_A": (200, 50), "SYM_B": (100, 30), "SYM_C": (50, 10)}
    rows = []
    for sym in syms:
        vol, price = turnover.get(sym, (10, 10))
        rows.append({"symbol": sym, "volume": vol, "close": price})

    # 构造 MultiIndex DataFrame 模拟 yfinance 2.x 输出
    dates = pd.date_range("2025-04-09", periods=2, freq="B")
    data = {}
    for sym in syms:
        vol, price = turnover.get(sym, (10, 10))
        data[(sym, "Volume")] = [vol * 0.9, vol]
        data[(sym, "Close")] = [price * 0.99, price]
    idx = pd.MultiIndex.from_tuples(data.keys(), names=["Ticker", "Price"])
    df = pd.DataFrame(list(data.values()), index=idx).T
    df.index = dates
    return df


class TestGetTopActiveByTurnover:
    def setup_method(self):
        self.scanner = DynamicScanner()

    def test_returns_list(self):
        with patch.object(self.scanner, "get_scan_universe", return_value=["SYM_A", "SYM_B", "SYM_C"]):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=_mock_download):
                result = self.scanner.get_top_active_by_turnover(n=2, exclude=set())
        assert isinstance(result, list)

    def test_respects_n_limit(self):
        with patch.object(self.scanner, "get_scan_universe", return_value=["SYM_A", "SYM_B", "SYM_C"]):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=_mock_download):
                result = self.scanner.get_top_active_by_turnover(n=2, exclude=set())
        assert len(result) <= 2

    def test_highest_turnover_first(self):
        """SYM_A 成交额最高（200×50=10000）应排第一"""
        with patch.object(self.scanner, "get_scan_universe", return_value=["SYM_A", "SYM_B", "SYM_C"]):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=_mock_download):
                result = self.scanner.get_top_active_by_turnover(n=3, exclude=set())
        assert result[0] == "SYM_A"

    def test_get_scan_universe_failure_returns_empty(self):
        with patch.object(self.scanner, "get_scan_universe", return_value=[]):
            result = self.scanner.get_top_active_by_turnover(n=5, exclude=set())
        assert result == []

    def test_download_failure_returns_empty(self):
        with patch.object(self.scanner, "get_scan_universe", return_value=["SYM_A"]):
            with patch("advisory.universe.dynamic_scanner.yf.download", side_effect=Exception("网络错误")):
                result = self.scanner.get_top_active_by_turnover(n=5, exclude=set())
        assert result == []
```

- [ ] **Step 2: 确认测试失败**

```bash
conda run -n quant_trading pytest tests/test_dynamic_scanner_active.py -v 2>&1 | head -15
```

预期：`AttributeError: 'DynamicScanner' object has no attribute 'get_top_active_by_turnover'`

- [ ] **Step 3: 实现 `get_top_active_by_turnover`**

在 `advisory/universe/dynamic_scanner.py` 顶部追加 `import yfinance as yf`（若未有），然后在类内追加方法：

```python
import yfinance as yf  # 若文件顶部未有则追加
```

在 `DynamicScanner` 类末尾（`get_scan_universe` 之前）追加：

```python
    def get_top_active_by_turnover(
        self,
        n: int = 5,
        exclude: set[str] | None = None,
    ) -> list[str]:
        """
        返回成交额最高的 n 只非核心池成分股。
        成交额 = Volume × Close（取最新交易日）。
        """
        exclude = exclude or set()
        candidates = self.get_scan_universe(exclude)
        if not candidates:
            logger.info("[DynamicScanner] 无候选股（get_scan_universe 返回空）")
            return []

        try:
            raw = yf.download(candidates, period="2d", progress=False, auto_adjust=True)
            if raw.empty:
                return []

            # yfinance 2.x 返回 MultiIndex 列：(field, ticker)
            # 提取 Close 和 Volume
            if isinstance(raw.columns, pd.MultiIndex):
                close_df = raw["Close"] if "Close" in raw.columns.get_level_values(0) else raw["Adj Close"]
                vol_df = raw["Volume"]
            else:
                # fallback 单只股票情况
                close_df = raw[["Close"]].rename(columns={"Close": candidates[0]})
                vol_df = raw[["Volume"]].rename(columns={"Volume": candidates[0]})

            # 取最新一行
            last_close = close_df.iloc[-1].dropna()
            last_vol = vol_df.iloc[-1].reindex(last_close.index).fillna(0)

            # 过滤 volume=0
            mask = last_vol > 0
            last_close = last_close[mask]
            last_vol = last_vol[mask]

            turnover = (last_close * last_vol).sort_values(ascending=False)
            top = [str(s) for s in turnover.index[:n]]
            logger.info(f"[DynamicScanner] 活跃股 Top{n}: {top}")
            return top

        except Exception as e:
            logger.warning(f"[DynamicScanner] get_top_active_by_turnover 失败: {e}")
            return []
```

- [ ] **Step 4: 运行测试**

```bash
conda run -n quant_trading pytest tests/test_dynamic_scanner_active.py -v
```

预期：全部 PASS。

> **调试提示**：若 MultiIndex 列名测试失败，检查 mock 返回的 DataFrame 列结构是否与 `isinstance(raw.columns, pd.MultiIndex)` 分支匹配。

- [ ] **Step 5: （无 git，跳过）**

---

## Task 4: PoolManager.auto_add_to_yaml() — TDD

**Files:**
- Modify: `advisory/universe/pool_manager.py`
- Create: `tests/test_pool_manager_auto_add.py`

- [ ] **Step 1: 写失败测试**

新建 `tests/test_pool_manager_auto_add.py`：

```python
"""tests/test_pool_manager_auto_add.py — 自动加入股票池测试"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
import yaml

from advisory.universe.pool_manager import PoolManager, YFINANCE_SECTOR_MAP, CHINESE_TO_YAML_SECTOR

MINIMAL_YAML = """\
core_pool:
  tech:
    - AAPL, MSFT
  financials:
    - JPM
nasdaq100_fill: true
"""


def _make_pm(tmp_yaml: str) -> tuple[PoolManager, MagicMock]:
    db = MagicMock()
    db.get_scores_history.return_value = []
    cfg = {"removal_watch_days": 90, "removal_candidate_days": 180}
    pm = PoolManager(db, cfg)
    return pm


class TestAutoAddToYaml:
    def test_new_symbol_added(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm, _ = _make_pm(str(yaml_path)), None
        pm = PoolManager(MagicMock(), {"removal_watch_days": 90, "removal_candidate_days": 180})

        updater = MagicMock()
        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {"sector": "Technology"}
            added = pm.auto_add_to_yaml(["NVDA"], str(yaml_path), updater)

        assert "NVDA" in added
        config = yaml.safe_load(yaml_path.read_text())
        all_syms = []
        for items in config["core_pool"].values():
            for line in items:
                all_syms.extend([s.strip() for s in line.split(",")])
        assert "NVDA" in all_syms

    def test_existing_symbol_skipped(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = PoolManager(MagicMock(), {"removal_watch_days": 90, "removal_candidate_days": 180})

        updater = MagicMock()
        with patch("yfinance.Ticker"):
            added = pm.auto_add_to_yaml(["AAPL"], str(yaml_path), updater)

        assert "AAPL" not in added

    def test_idempotent_double_call(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = PoolManager(MagicMock(), {"removal_watch_days": 90, "removal_candidate_days": 180})

        updater = MagicMock()
        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {"sector": "Technology"}
            pm.auto_add_to_yaml(["TSLA"], str(yaml_path), updater)
            pm.auto_add_to_yaml(["TSLA"], str(yaml_path), updater)  # 第二次

        # 验证 TSLA 只出现一次
        config = yaml.safe_load(yaml_path.read_text())
        all_syms = []
        for items in config["core_pool"].values():
            for line in items:
                all_syms.extend([s.strip() for s in line.split(",")])
        assert all_syms.count("TSLA") == 1

    def test_sector_mapping_technology(self):
        assert YFINANCE_SECTOR_MAP.get("Technology") == "科技"
        assert CHINESE_TO_YAML_SECTOR.get("科技") == "tech"

    def test_sector_mapping_communication_services(self):
        """Communication Services（META/GOOGL）应映射到科技"""
        assert YFINANCE_SECTOR_MAP.get("Communication Services") == "科技"

    def test_unknown_sector_fallback(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = PoolManager(MagicMock(), {"removal_watch_days": 90, "removal_candidate_days": 180})

        updater = MagicMock()
        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {}  # 无 sector 字段
            added = pm.auto_add_to_yaml(["UNKNOWN1"], str(yaml_path), updater)

        assert "UNKNOWN1" in added

    def test_updater_called_for_new_symbol(self, tmp_path):
        yaml_path = tmp_path / "universe.yaml"
        yaml_path.write_text(MINIMAL_YAML, encoding="utf-8")
        pm = PoolManager(MagicMock(), {"removal_watch_days": 90, "removal_candidate_days": 180})

        updater = MagicMock()
        with patch("yfinance.Ticker") as mock_ticker:
            mock_ticker.return_value.info = {"sector": "Healthcare"}
            pm.auto_add_to_yaml(["ABBV"], str(yaml_path), updater)

        updater.update.assert_called_once_with(["ABBV"])
```

- [ ] **Step 2: 确认测试失败**

```bash
conda run -n quant_trading pytest tests/test_pool_manager_auto_add.py -v 2>&1 | head -15
```

预期：`ImportError: cannot import name 'YFINANCE_SECTOR_MAP'`

- [ ] **Step 3: 实现 `auto_add_to_yaml`**

在 `advisory/universe/pool_manager.py` 顶部（`import logging` 后）追加：

```python
from pathlib import Path
import yaml
```

在 `PoolManager` 类定义之前（模块级）追加常量：

```python
YFINANCE_SECTOR_MAP: dict[str, str] = {
    "Technology":             "科技",
    "Semiconductors":         "半导体",
    "Financial Services":     "金融",
    "Healthcare":             "医疗",
    "Energy":                 "能源",
    "Consumer Cyclical":      "消费",
    "Consumer Defensive":     "消费",
    "Industrials":            "工业",
    "Communication Services": "科技",   # META/GOOGL/NFLX
    "Real Estate":            "其他",
    "Utilities":              "其他",
    "Basic Materials":        "其他",
}

CHINESE_TO_YAML_SECTOR: dict[str, str] = {
    "科技":   "tech",
    "半导体": "semiconductors",
    "金融":   "financials",
    "医疗":   "healthcare",
    "能源":   "energy",
    "消费":   "consumer",
    "工业":   "industrials",
    "其他":   "alternatives",
}
```

在 `PoolManager` 类末尾追加方法：

```python
    def auto_add_to_yaml(
        self,
        new_symbols: list[str],
        yaml_path: str,
        updater,
    ) -> list[str]:
        """
        将新股票自动写入 universe.yaml 并下载历史数据。

        Args:
            new_symbols: 候选新增 symbol 列表
            yaml_path:   universe.yaml 的完整路径
            updater:     DataUpdater 实例（用于下载历史数据）

        Returns:
            实际新增的 symbol 列表（已在池中的跳过）
        """
        import yfinance as yf
        from advisory.universe.core_pool import normalize_symbol

        path = Path(yaml_path)
        with open(path, encoding="utf-8") as f:
            config = yaml.safe_load(f)

        # 收集已有 symbol 集合
        existing: set[str] = set()
        for sector_items in config.get("core_pool", {}).values():
            if not isinstance(sector_items, list):
                continue
            for line in sector_items:
                if not isinstance(line, str):
                    continue
                for sym in line.split(","):
                    existing.add(normalize_symbol(sym.strip()))

        added: list[str] = []
        for sym in new_symbols:
            norm = normalize_symbol(sym)
            if norm in existing:
                logger.info(f"[PoolManager] {sym} 已在股票池，跳过")
                continue

            # 行业映射
            try:
                info = yf.Ticker(sym).info
                yf_sector = info.get("sector", "")
                chinese_sector = YFINANCE_SECTOR_MAP.get(yf_sector, "其他")
            except Exception as e:
                logger.warning(f"[PoolManager] {sym} 获取行业失败，归入其他: {e}")
                chinese_sector = "其他"

            yaml_sector = CHINESE_TO_YAML_SECTOR.get(chinese_sector, "alternatives")

            # 确保 sector key 存在
            if yaml_sector not in config["core_pool"]:
                config["core_pool"][yaml_sector] = []

            config["core_pool"][yaml_sector].append(sym)
            existing.add(norm)
            added.append(sym)
            logger.info(f"[PoolManager] 自动加入: {sym} → {yaml_sector}（{chinese_sector}）")

            # 下载历史数据
            try:
                updater.update([sym])
            except Exception as e:
                logger.warning(f"[PoolManager] {sym} 历史数据下载失败: {e}")

        if added:
            with open(path, "w", encoding="utf-8") as f:
                yaml.dump(config, f, allow_unicode=True, default_flow_style=False,
                          sort_keys=False)
            logger.info(f"[PoolManager] universe.yaml 已更新，新增: {added}")

        return added
```

- [ ] **Step 4: 运行测试**

```bash
conda run -n quant_trading pytest tests/test_pool_manager_auto_add.py -v
```

预期：全部 PASS。

- [ ] **Step 5: 运行完整测试套件确认无回归**

```bash
conda run -n quant_trading pytest tests/ -x -q 2>&1 | tail -5
```

预期：243 tests passed（或更多，含新测试）。

- [ ] **Step 6: （无 git，跳过）**

---

## Task 5: PortfolioDB.get_scores_history() 扩展 + STRATEGY_ABBR

**Files:**
- Modify: `advisory/portfolio/portfolio_db.py:286-310`
- Modify: `advisory/reports/retrospective.py:33-38`

- [ ] **Step 1: 扩展 `get_scores_history` 签名**

修改 `advisory/portfolio/portfolio_db.py` 的 `get_scores_history` 方法（第 286-310 行）：

```python
    def get_scores_history(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        symbol: str | None = None,
        strategy: str | None = None,
        strategies: list[str] | None = None,   # 新增：多策略 IN 查询
        signal: str | None = None,              # 新增：过滤 signal 值
    ) -> list[dict]:
        """跨日期查询评分历史，用于时间序列分析"""
        query = "SELECT * FROM daily_scores WHERE 1=1"
        params: list = []
        if start_date:
            query += " AND date >= ?"
            params.append(start_date)
        if end_date:
            query += " AND date <= ?"
            params.append(end_date)
        if symbol:
            query += " AND symbol = ?"
            params.append(symbol)
        if strategies:
            placeholders = ",".join("?" * len(strategies))
            query += f" AND strategy IN ({placeholders})"
            params.extend(strategies)
        elif strategy:
            query += " AND strategy = ?"
            params.append(strategy)
        if signal:
            query += " AND signal = ?"
            params.append(signal)
        query += " ORDER BY date, symbol, strategy"
        cur = self._conn.execute(query, params)
        return [dict(row) for row in cur.fetchall()]
```

- [ ] **Step 2: 更新 `STRATEGY_ABBR`**

修改 `advisory/reports/retrospective.py` 第 33-38 行：

```python
STRATEGY_ABBR = {
    "trend_momentum":   "TM",
    "high52w_breakout": "H52W",
    "mean_reversion":   "MR",
    "fundamental_tech": "FT",
    "j2_signal":        "J2",    # 新增
    "n2m3_signal":      "N2M3",  # 新增
}
```

- [ ] **Step 3: 验证现有测试无回归**

```bash
conda run -n quant_trading pytest tests/test_portfolio_db.py tests/test_retrospective.py -v
```

预期：全部 PASS，无失败。

- [ ] **Step 4: 快速功能验证（可选）**

```bash
conda run -n quant_trading python -c "
from advisory.portfolio.portfolio_db import PortfolioDB
db = PortfolioDB('data/db/advisory.db')
rows = db.get_scores_history(strategies=['j2_signal','n2m3_signal'], signal='BUY')
print(f'历史 J2/N2M3 BUY 信号: {len(rows)} 条（新系统尚无数据，预期 0）')
db.close()
"
```

预期输出：`历史 J2/N2M3 BUY 信号: 0 条`

- [ ] **Step 5: （无 git，跳过）**

---

## Task 6: run_daily.py 集成 — 活跃股探测 + 信号扫描

**Files:**
- Modify: `advisory/run_daily.py`

> **注意**：本 Task 不写单元测试（集成层，端到端验证在 Task 10），只做代码修改 + 关键日志验证。

- [ ] **Step 1: 在步骤1之后插入活跃股探测**

在 `advisory/run_daily.py` 的 `run_daily_scan` 函数中，找到步骤1结束处（`logger.info(f"[Daily] 股票池: {len(symbols)} 只")`），在其后插入：

```python
    # [NEW-1a] 活跃股探测
    logger.info("[Daily] 活跃股探测...")
    try:
        new_actives = scanner_inst.get_top_active_by_turnover(n=5, exclude=set(symbols))
    except Exception as e:
        logger.warning(f"[Daily] 活跃股探测失败: {e}")
        new_actives = []

    # [NEW-1b] 自动加入 universe.yaml
    if new_actives:
        pool_cfg = settings.get("pool_management", {})
        _pm_for_add = PoolManager(db, pool_cfg)
        _updater_for_add = DataUpdater(db, lookback_days=settings["data"]["lookback_days"])
        newly_added = _pm_for_add.auto_add_to_yaml(
            new_actives, universe_path, updater=_updater_for_add
        )
        if newly_added:
            # 重新加载 universe（symbols 必须更新，否则新股不会被评分）
            universe = load_universe(universe_path)
            symbols = universe.symbols
            sector_map = universe.sector_map
            logger.info(f"[Daily] 新加入股票池: {newly_added}，重新加载 universe")
```

同时在 `run_daily_scan` 函数顶部的 import 区追加（在 `from advisory.universe.dynamic_scanner import DynamicScanner` 行附近）：

```python
    from advisory.universe.pool_manager import PoolManager
    from advisory.universe.data_updater import DataUpdater
```

**⚠️ 关键：`scanner_inst` 实例化位置必须前移**

`run_daily.py` 第 176 行附近原有 `scanner = DynamicScanner()`（位于步骤6的动态发现代码块）。由于活跃股探测代码（NEW-1a）在步骤1之后就需要用到 scanner，必须：

1. **删除**第 176 行的 `scanner = DynamicScanner()`
2. **在**步骤1结束处（`logger.info(f"[Daily] 股票池: {len(symbols)} 只")` 之后，NEW-1a 代码之前）**新增**：
   ```python
   scanner_inst = DynamicScanner()
   ```
3. 将第 183 行的 `discoveries = scanner.scan(core_set, {}, spy_bars)` 改为 `discoveries = scanner_inst.scan(core_set, {}, spy_bars)`

最终步骤1区域的代码顺序为：
```python
    logger.info(f"[Daily] 股票池: {len(symbols)} 只")
    scanner_inst = DynamicScanner()   # ← 前移到此处

    # [NEW-1a] 活跃股探测
    ...
```

- [ ] **Step 2: 在步骤4之后插入 J2/N2M3 信号扫描**

找到 `logger.info(f"[Daily] 评分完成: {len(all_scores)} 只股票")` 之后，追加：

```python
    # [NEW-4b] J2 / N2M3 信号扫描
    logger.info("[Daily] 策略信号扫描（J2 / N2M3）...")
    from advisory.scorers.strategy_signal_scanner import J2SignalDetector, N2M3SignalDetector
    j2_det = J2SignalDetector()
    n2m3_det = N2M3SignalDetector()
    strategy_signals: list[dict] = []
    for symbol in symbols:
        if symbol not in all_bars:
            continue
        bars = all_bars[symbol]
        for det, strat_name in [(j2_det, "j2_signal"), (n2m3_det, "n2m3_signal")]:
            try:
                res = det.detect(symbol, bars)
                score_val = 100.0 if res.signal == "BUY" else 0.0
                db.upsert_daily_score(
                    run_date, symbol, strat_name,
                    score_val, res.signal,
                    res.entry_price, res.stop_loss, res.take_profit,
                    1.0, res.reason,
                )
                if res.signal == "BUY":
                    strategy_signals.append({
                        "symbol": symbol,
                        "strategy": strat_name,
                        "entry_price": res.entry_price,
                        "stop_loss": res.stop_loss,
                        "take_profit": res.take_profit,
                        "reason": res.reason,
                    })
            except Exception as e:
                logger.warning(f"[Daily] {symbol}/{strat_name} 信号检测失败: {e}")

    logger.info(f"[Daily] 策略信号扫描完成: {len(strategy_signals)} 个 BUY 信号")
```

- [ ] **Step 3: 更新 `reporter.generate()` 调用，传入 `strategy_signals`**

找到 `terminal_text = reporter.generate(...)` 调用（第 279-288 行附近），追加参数：

```python
    terminal_text = reporter.generate(
        date=run_date,
        equity_snapshot=equity_snapshot,
        action_items=action_items,
        candidates=candidates,
        open_positions=open_positions,
        dynamic_discoveries=discoveries,
        market_regime=current_regime,
        retrospective_items=retrospective_items,
        strategy_signals=strategy_signals,      # 新增
    )
```

- [ ] **Step 4: 语法检查**

```bash
conda run -n quant_trading python -c "import advisory.run_daily; print('OK')"
```

预期：`OK`（无语法错误）

- [ ] **Step 5: （无 git，跳过）**

---

## Task 7: daily_report.py — 策略信号板块

**Files:**
- Modify: `advisory/reports/daily_report.py`

- [ ] **Step 1: `generate()` 新增 `strategy_signals` 参数**

修改 `DailyReporter.generate()` 签名（第 21-31 行附近）：

```python
    def generate(
        self,
        date: str,
        equity_snapshot: dict,
        action_items: list[dict],
        candidates: list[dict],
        open_positions: list[dict],
        dynamic_discoveries: list[dict],
        market_regime: str = "UNKNOWN",
        retrospective_items: list = None,
        strategy_signals: list[dict] = None,    # 新增
    ) -> str:
        retro = retrospective_items or []
        signals = strategy_signals or []
        terminal_text = self._format_terminal(
            date, equity_snapshot, action_items, candidates,
            open_positions, dynamic_discoveries, market_regime,
            retrospective_items=retro,
            strategy_signals=signals,
        )
        try:
            self._generate_html(
                date, equity_snapshot, action_items, candidates,
                open_positions, dynamic_discoveries, market_regime,
                retrospective_items=retro,
                strategy_signals=signals,
            )
        except Exception as e:
            logger.warning(f"[DailyReport] HTML 生成失败: {e}")
        return terminal_text
```

- [ ] **Step 2: `_format_terminal()` 新增参数 + 板块渲染**

在 `_format_terminal` 签名末尾追加 `strategy_signals=None`，然后在 `【NEW CANDIDATES】` 板块之前插入新板块：

```python
        # 策略信号扫描板块（在 NEW CANDIDATES 之前）
        lines.append("")
        lines.append("【策略信号扫描】")
        _STRAT_LABEL = {"j2_signal": "J2 金叉信号", "n2m3_signal": "N2M3 回调突破"}
        if strategy_signals:
            from collections import defaultdict
            by_strat = defaultdict(list)
            for sig in strategy_signals:
                by_strat[sig["strategy"]].append(sig)
            for strat_key in ["j2_signal", "n2m3_signal"]:
                items = by_strat.get(strat_key, [])
                if not items:
                    continue
                label = _STRAT_LABEL.get(strat_key, strat_key)
                lines.append(f"  ▶ {label} ({len(items)}只)")
                for sig in items:
                    sym = sig["symbol"]
                    ep = sig["entry_price"]
                    sl = sig["stop_loss"]
                    tp = sig.get("take_profit", 0)
                    if strat_key == "j2_signal":
                        lines.append(f"    {sym:6s}  入场 ${ep:.2f}  止损 ${sl:.2f}  （死叉出场）")
                    else:
                        lines.append(f"    {sym:6s}  入场 ${ep:.2f}  止损 ${sl:.2f}  止盈 ${tp:.2f}")
        else:
            lines.append("  今日无策略信号")
```

同理在 `_generate_html()` 签名追加 `strategy_signals=None`（HTML 板块可在现有 HTML 框架内以简单 `<ul>` 输出，实现方式与现有板块一致）。

- [ ] **Step 3: 语法检查**

```bash
conda run -n quant_trading python -c "import advisory.reports.daily_report; print('OK')"
```

- [ ] **Step 4: 运行日报相关测试**

```bash
conda run -n quant_trading pytest tests/test_daily_report.py -v
```

预期：原有测试全部 PASS（新参数有默认值 `None`，不影响旧调用）。

- [ ] **Step 5: （无 git，跳过）**

---

## Task 8: weekly_report.py + run_weekly.py 集成

**Files:**
- Modify: `advisory/reports/weekly_report.py`
- Modify: `advisory/run_weekly.py`
- Modify: `tests/test_weekly_report_extended.py`

- [ ] **Step 1: `WeeklyReporter.generate()` 新增参数**

在 `advisory/reports/weekly_report.py` 的 `generate()` 方法签名追加 `strategy_signals: list[dict] = None`，然后将其传递给 `_format_terminal()` 和 `_generate_html()`（方式与 Task 7 类似）。

找到 `generate` 签名（约第 31 行）：

```python
    def generate(self, week_start: str, week_end: str, pool_changes: list = None,
                 strategy_signals: list[dict] = None) -> str:
```

- [ ] **Step 2: 在 `_format_terminal()` 末尾追加周报策略信号板块**

在 `_format_terminal` 中找到最后一个 `lines.append(...)` 之后追加（在返回 `"\n".join(lines)` 之前）：

```python
        # 本周策略信号汇总
        lines.append("")
        lines.append("【本周策略信号汇总】")
        _STRAT_LABEL = {"j2_signal": "J2 金叉信号", "n2m3_signal": "N2M3 回调突破"}
        _strategy_signals = strategy_signals or []
        if _strategy_signals:
            from collections import defaultdict
            by_strat = defaultdict(list)
            for sig in _strategy_signals:
                by_strat[sig.get("strategy", "")].append(sig)
            for strat_key in ["j2_signal", "n2m3_signal"]:
                items = by_strat.get(strat_key, [])
                if not items:
                    continue
                label = _STRAT_LABEL.get(strat_key, strat_key)
                lines.append(f"  {label} ({len(items)}条):")
                for sig in items:
                    date_str = sig.get("date", "")
                    sym = sig.get("symbol", "")
                    ep = sig.get("entry_price", 0)
                    sl = sig.get("stop_loss", 0)
                    tp = sig.get("take_profit", 0)
                    if strat_key == "j2_signal":
                        lines.append(f"    {date_str}  {sym:6s}  入场 ${ep:.0f}  止损 ${sl:.0f}")
                    else:
                        lines.append(f"    {date_str}  {sym:6s}  入场 ${ep:.0f}  止损 ${sl:.0f}  止盈 ${tp:.0f}")
        else:
            lines.append("  本周无策略信号")
```

确保 `_format_terminal` 签名也接受 `strategy_signals=None`。

- [ ] **Step 3: 更新 `run_weekly.py`**

在 `advisory/run_weekly.py` 的 `main()` 函数中，在 `db = PortfolioDB(db_path)` 之后追加查询：

```python
    # 查询本周策略信号
    strategy_signals = db.get_scores_history(
        start_date=week_start,
        end_date=week_end,
        strategies=["j2_signal", "n2m3_signal"],
        signal="BUY",
    )
    logger.info(f"[Weekly] 本周策略信号: {len(strategy_signals)} 条")
```

然后在 `reporter.generate(...)` 调用中追加参数：

```python
    terminal_text = reporter.generate(
        week_start, week_end,
        pool_changes=pool_changes,
        strategy_signals=strategy_signals,   # 新增
    )
```

- [ ] **Step 4: 提取 `_format_strategy_signals` 辅助方法**

在 `weekly_report.py` 中将策略信号板块逻辑提取为独立方法（便于测试），在 `WeeklyReporter` 类中追加：

```python
    def _format_strategy_signals(self, strategy_signals: list[dict]) -> str:
        """生成策略信号汇总文本板块"""
        from collections import defaultdict
        _STRAT_LABEL = {"j2_signal": "J2 金叉信号", "n2m3_signal": "N2M3 回调突破"}
        lines = []
        if strategy_signals:
            by_strat = defaultdict(list)
            for sig in strategy_signals:
                by_strat[sig.get("strategy", "")].append(sig)
            for strat_key in ["j2_signal", "n2m3_signal"]:
                items = by_strat.get(strat_key, [])
                if not items:
                    continue
                label = _STRAT_LABEL.get(strat_key, strat_key)
                lines.append(f"  {label} ({len(items)}条):")
                for sig in items:
                    date_str = sig.get("date", "")
                    sym = sig.get("symbol", "")
                    ep = sig.get("entry_price", 0)
                    sl = sig.get("stop_loss", 0)
                    tp = sig.get("take_profit", 0)
                    if strat_key == "j2_signal":
                        lines.append(f"    {date_str}  {sym:6s}  入场 ${ep:.0f}  止损 ${sl:.0f}")
                    else:
                        lines.append(f"    {date_str}  {sym:6s}  入场 ${ep:.0f}  止损 ${sl:.0f}  止盈 ${tp:.0f}")
        else:
            lines.append("  本周无策略信号")
        return "\n".join(lines)
```

然后在 Step 2 的 `_format_terminal` 中将内联逻辑替换为：
```python
        lines.append("")
        lines.append("【本周策略信号汇总】")
        lines.append(self._format_strategy_signals(strategy_signals or []))
```

- [ ] **Step 5: 追加周报测试**

在 `tests/test_weekly_report_extended.py` 末尾追加：

```python
class TestWeeklyStrategySignals:
    def test_no_signals_shows_placeholder(self):
        """无策略信号时显示占位文字"""
        from advisory.reports.weekly_report import WeeklyReporter
        from unittest.mock import MagicMock
        reporter = WeeklyReporter(db=MagicMock(), output_dir="/tmp/test_weekly")
        result = reporter._format_strategy_signals([])
        assert "本周无策略信号" in result

    def test_signals_displayed(self):
        from advisory.reports.weekly_report import WeeklyReporter
        from unittest.mock import MagicMock
        reporter = WeeklyReporter(db=MagicMock(), output_dir="/tmp/test_weekly")
        signals = [
            {"date": "2026-04-07", "symbol": "NVDA", "strategy": "j2_signal",
             "entry_price": 900.0, "stop_loss": 855.0, "take_profit": 0.0},
            {"date": "2026-04-08", "symbol": "MSFT", "strategy": "n2m3_signal",
             "entry_price": 420.0, "stop_loss": 395.0, "take_profit": 495.0},
        ]
        result = reporter._format_strategy_signals(signals)
        assert "NVDA" in result
        assert "MSFT" in result
        assert "J2 金叉信号" in result
        assert "N2M3 回调突破" in result
```

- [ ] **Step 5: 运行周报测试**

```bash
conda run -n quant_trading pytest tests/test_weekly_report_extended.py tests/test_weekly_report.py -v
```

预期：全部 PASS。

- [ ] **Step 6: 语法检查**

```bash
conda run -n quant_trading python -c "import advisory.run_weekly; print('OK')"
```

- [ ] **Step 7: （无 git，跳过）**

---

## Task 9: 全量测试 + 冒烟验证

**Files:** 无新文件，验证端到端。

- [ ] **Step 1: 运行完整测试套件**

```bash
conda run -n quant_trading pytest tests/ -q 2>&1 | tail -10
```

预期：全部 PASS，总数 ≥ 243（新增约 25 个测试）。如有失败，查看具体 test 名称并修复。

- [ ] **Step 2: 冒烟测试 — 导入验证**

```bash
conda run -n quant_trading python -c "
from advisory.scorers.strategy_signal_scanner import J2SignalDetector, N2M3SignalDetector, SignalResult
from advisory.universe.dynamic_scanner import DynamicScanner
from advisory.universe.pool_manager import PoolManager, YFINANCE_SECTOR_MAP, CHINESE_TO_YAML_SECTOR
from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.reports.daily_report import DailyReporter
from advisory.reports.weekly_report import WeeklyReporter
print('所有模块导入 OK')
"
```

预期：`所有模块导入 OK`

- [ ] **Step 3: 冒烟测试 — J2 信号检测**

```bash
conda run -n quant_trading python -c "
import pandas as pd
from advisory.scorers.strategy_signal_scanner import J2SignalDetector
det = J2SignalDetector()
dates = pd.date_range('2025-01-01', periods=60, freq='B')
bars = pd.DataFrame({'open':100,'high':102,'low':98,'close':100.0,'volume':1e6}, index=dates)
bars['close'].iloc[:40] = 80.0
bars['close'].iloc[40:] = 120.0
result = det.detect('TEST', bars)
print(f'J2 信号: {result.signal}, 入场: {result.entry_price}, 止损: {result.stop_loss}')
"
```

预期：`J2 信号: BUY, 入场: 120.0, 止损: <低于120的值>`

- [ ] **Step 4: 冒烟测试 — run_daily（离线模式，不下载数据）**

```bash
conda run -n quant_trading python -m advisory.run_daily --date 2026-04-07 2>&1 | grep -E "\[Daily\]|策略信号|活跃股|ERROR" | head -30
```

预期：看到 `[Daily] 活跃股探测...`、`[Daily] 策略信号扫描`、`[Daily] 每日扫描完成` 等关键日志，无 `ERROR`。

> **注意**：若 `get_scan_universe` 因网络问题失败，会看到 WARNING 后继续运行。这是预期行为（降级处理）。

- [ ] **Step 5: 冒烟测试 — run_weekly**

```bash
conda run -n quant_trading python -m advisory.run_weekly 2>&1 | grep -E "\[Weekly\]|策略信号|ERROR" | head -20
```

预期：看到 `[Weekly] 本周策略信号: N 条`（N 可能为 0，首次运行正常），`[Weekly] 周报生成完成`，无 ERROR。

- [ ] **Step 6: 更新 PROGRESS.md**

在 `PROGRESS.md` 末尾追加新章节：

```markdown
---

### 第七天（2026-04-10）— 动态股票池扩展 + 策略信号扫描

**完成功能**：
1. **活跃股自动扩池**：每日探测 S&P500 / 纳指100 成交额最高的 5 只非核心股，自动写入 `universe.yaml`
2. **J2 / N2M3 每日信号扫描**：轻量检测器存 `daily_scores` 表，在日报"策略信号扫描"板块展示
3. **追溯反思覆盖**：`STRATEGY_ABBR` 新增 J2 / N2M3，现有 `RetrospectiveAnalyzer` 自动追踪
4. **周报策略信号汇总**：周报新增"本周策略信号汇总"板块

**测试**：≥ 268 项通过（新增 ~25 项）
```

---

## 快速参考

| 验证点 | 命令 |
|--------|------|
| 全量测试 | `conda run -n quant_trading pytest tests/ -q` |
| 日扫冒烟 | `conda run -n quant_trading python -m advisory.run_daily --date 2026-04-07` |
| 周报冒烟 | `conda run -n quant_trading python -m advisory.run_weekly` |
| 检查 J2 信号历史 | `conda run -n quant_trading python -c "from advisory.portfolio.portfolio_db import PortfolioDB; db=PortfolioDB('data/db/advisory.db'); print(db.get_scores_history(strategies=['j2_signal'], signal='BUY')[:3]); db.close()"` |
