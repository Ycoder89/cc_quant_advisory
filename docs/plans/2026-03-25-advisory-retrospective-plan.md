# Advisory 回顾反思 + 详细推荐理由 + 周报整合 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 为 Advisory 系统新增"回顾反思"板块（追踪过去3个交易日的未买入候选）、详细推荐理由展示（强烈推荐/共振/普通三类）、以及周报中的股票池变动和评分动量两个新板块。

**Architecture:** 新增独立的 `RetrospectiveAnalyzer` 类（`advisory/reports/retrospective.py`），由 `run_daily.py` 调用并将结果传入 `DailyReporter`。`DailyReporter` 复用已有 `strategy_details` 数据渲染详细理由，无需改动数据流。`WeeklyReporter` 新增两个板块，从 DB 直接获取评分历史和 PoolManager 计算结果。

**Tech Stack:** Python 3.11, pandas (BDay 交易日计算), SQLite (advisory.db), pytest (TDD), Windows 11

---

## 文件清单

| 操作 | 文件 | 职责 |
|------|------|------|
| 新增 | `advisory/reports/retrospective.py` | RetrospectiveItem dataclass + RetrospectiveAnalyzer 类 |
| 新增 | `tests/advisory/test_retrospective.py` | 全部 RetrospectiveAnalyzer 测试 |
| 修改 | `advisory/reports/daily_report.py` | 新增回顾反思板块 + 详细推荐理由渲染 |
| 修改 | `advisory/run_daily.py` | 调用 RetrospectiveAnalyzer，传结果给 DailyReporter |
| 修改 | `advisory/reports/weekly_report.py` | 新增股票池变动+评分动量板块，修复 _get_watchlist() 字段名 |
| 修改 | `advisory/run_weekly.py` | 调用 PoolManager，传 pool_changes 给 WeeklyReporter |
| 修改 | `tests/advisory/test_daily_report.py` | 更新 CANDIDATES fixture（加 strategy_details + buy_count），新增详细理由测试 |
| 修改 | `tests/advisory/test_weekly_report.py` | 新增 pool_changes + 评分动量测试 |

---

## Task 1：RetrospectiveAnalyzer — 交易日计算

**Files:**
- Create: `advisory/reports/retrospective.py`
- Create: `tests/advisory/test_retrospective.py`

- [ ] **Step 1: 写失败测试 — 交易日计算**

```python
# tests/advisory/test_retrospective.py
"""Tests for advisory/reports/retrospective.py"""
import pytest
from advisory.reports.retrospective import RetrospectiveAnalyzer


class TestGetPriorTradingDates:

    def test_returns_3_dates(self):
        analyzer = RetrospectiveAnalyzer(db=None, config={})
        dates = analyzer._get_prior_trading_dates("2026-03-25", 3)
        assert len(dates) == 3

    def test_skips_weekend(self):
        # 2026-03-23 是周一，1 个交易日前应是 2026-03-20（周五），不是 2026-03-22（周日）
        analyzer = RetrospectiveAnalyzer(db=None, config={})
        dates = analyzer._get_prior_trading_dates("2026-03-23", 3)
        assert dates[0] == "2026-03-20"  # days_ago=1
        assert dates[1] == "2026-03-19"  # days_ago=2
        assert dates[2] == "2026-03-18"  # days_ago=3

    def test_returns_descending_days_ago(self):
        # 返回顺序：[1日前, 2日前, 3日前]
        analyzer = RetrospectiveAnalyzer(db=None, config={})
        dates = analyzer._get_prior_trading_dates("2026-03-25", 3)
        assert dates[0] > dates[1] > dates[2]
```

- [ ] **Step 2: 运行测试确认失败**

```bash
cd d:\Python_Projects\cc_quant_horse
conda run -n quant_trading python -m pytest tests/advisory/test_retrospective.py -v 2>&1 | head -30
```
Expected: `ModuleNotFoundError` 或 `ImportError`（文件不存在）

- [ ] **Step 3: 实现 RetrospectiveItem dataclass + _get_prior_trading_dates()**

创建 `advisory/reports/retrospective.py`：

```python
"""
advisory/reports/retrospective.py — 回顾反思分析器

回溯过去 1、2、3 个交易日的未买入候选，判断当前状态。
"""
from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Optional

import pandas as pd
from pandas.tseries.offsets import BDay

logger = logging.getLogger(__name__)

# 状态常量
STATUS_ENTERED  = "ENTERED"
STATUS_FLIPPED  = "FLIPPED"
STATUS_STOPPED  = "STOPPED"
STATUS_WEAKENED = "WEAKENED"
STATUS_MISSED   = "MISSED"
STATUS_CAUTION  = "CAUTION"
STATUS_VALID    = "VALID"

# 图标映射
STATUS_ICONS = {
    STATUS_VALID:    "✓",
    STATUS_CAUTION:  "~",
    STATUS_MISSED:   "⚠",
    STATUS_STOPPED:  "⚠",
    STATUS_WEAKENED: "✗",
    STATUS_FLIPPED:  "⚡",
    STATUS_ENTERED:  "●",
}

STRATEGY_ABBR = {
    "trend_momentum":   "TM",
    "high52w_breakout": "H52W",
    "mean_reversion":   "MR",
    "fundamental_tech": "FT",
}


@dataclass
class RetrospectiveItem:
    symbol: str
    days_ago: int           # 1、2 或 3（交易日）
    prior_date: str         # 实际日期，如 "2026-03-24"
    prior_entry: float      # 当时推荐入场价
    prior_stop: float       # 当时止损价
    prior_score: float      # 当时最高分 BUY 策略分数
    prior_strategy: str     # 当时主推策略缩写
    today_price: float      # 今日收盘价
    today_signal: str       # 今日最高分策略的信号（UNKNOWN 表示无数据）
    today_score: float      # 今日最高分策略的分数
    price_change_pct: float # (today_price - prior_entry) / prior_entry * 100
    status: str             # 状态枚举常量
    verdict: str            # 中文一句话判断


class RetrospectiveAnalyzer:
    """回顾反思分析器"""

    def __init__(self, db, config: dict):
        self.db = db
        self.buy_threshold = config.get("single_strategy_candidate", 70)

    def _get_prior_trading_dates(self, run_date: str, n: int) -> list[str]:
        """返回 run_date 前 n 个交易日的日期列表，[1日前, 2日前, ..., n日前]"""
        ts = pd.Timestamp(run_date)
        return [(ts - BDay(i)).strftime("%Y-%m-%d") for i in range(1, n + 1)]
```

- [ ] **Step 4: 运行测试确认通过**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_retrospective.py::TestGetPriorTradingDates -v
```
Expected: 3 PASSED

- [ ] **Step 5: Commit**

```bash
git add advisory/reports/retrospective.py tests/advisory/test_retrospective.py
git commit -m "feat: add RetrospectiveAnalyzer skeleton with trading day calculation"
```

---

## Task 2：RetrospectiveAnalyzer — 状态判断逻辑

**Files:**
- Modify: `advisory/reports/retrospective.py`
- Modify: `tests/advisory/test_retrospective.py`

- [ ] **Step 1: 写失败测试 — 7 种状态**

```python
# 追加到 tests/advisory/test_retrospective.py

class TestDetermineStatus:

    def _make_analyzer(self):
        return RetrospectiveAnalyzer(db=None, config={"single_strategy_candidate": 70})

    def test_entered_when_in_open_positions(self):
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=100.0, today_signal="BUY", today_score=80.0,
            prior_entry=98.0, prior_stop=90.0,
            is_in_portfolio=True,
        )
        assert status == "ENTERED"
        assert "已持仓" in verdict

    def test_flipped_when_sell_signal(self):
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=95.0, today_signal="SELL", today_score=30.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "FLIPPED"
        assert "翻转" in verdict

    def test_stopped_when_price_below_stop(self):
        # 即使信号仍 BUY，跌破止损 → STOPPED
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=88.0, today_signal="BUY", today_score=70.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "STOPPED"
        assert "止损" in verdict

    def test_weakened_when_neutral_signal(self):
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=101.0, today_signal="NEUTRAL", today_score=50.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "WEAKENED"
        assert "减弱" in verdict

    def test_missed_when_price_up_over_7pct(self):
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=108.0, today_signal="BUY", today_score=80.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "MISSED"
        assert "错过" in verdict

    def test_caution_when_price_up_3_to_7pct(self):
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=105.0, today_signal="BUY", today_score=80.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "CAUTION"
        assert "谨慎" in verdict

    def test_valid_when_price_up_under_3pct(self):
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=102.0, today_signal="BUY", today_score=75.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "VALID"
        assert "可考虑" in verdict

    def test_valid_when_price_down(self):
        # 价格下跌但未触止损 → VALID（更便宜）
        a = self._make_analyzer()
        status, verdict = a._determine_status(
            today_price=95.0, today_signal="BUY", today_score=72.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "VALID"

    def test_unknown_signal_uses_price_only(self):
        # today_signal=UNKNOWN 时不触发 FLIPPED/WEAKENED，只看价格
        a = self._make_analyzer()
        # 价格正常 → VALID（而不是 WEAKENED）
        status, verdict = a._determine_status(
            today_price=101.0, today_signal="UNKNOWN", today_score=0.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "VALID"

    def test_entered_takes_priority_over_flipped(self):
        # 即使 SELL 信号，只要在持仓中，优先返回 ENTERED
        a = self._make_analyzer()
        status, _ = a._determine_status(
            today_price=95.0, today_signal="SELL", today_score=30.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=True,
        )
        assert status == "ENTERED"

    def test_stopped_takes_priority_over_missed(self):
        # 跌破止损，但如果假设涨幅>7%（不可能同时成立，但测试逻辑优先级）
        # 实际测试: STOPPED 优先于 WEAKENED
        a = self._make_analyzer()
        # 价格跌破止损且信号为 NEUTRAL → STOPPED（不是 WEAKENED）
        status, _ = a._determine_status(
            today_price=85.0, today_signal="NEUTRAL", today_score=40.0,
            prior_entry=100.0, prior_stop=90.0,
            is_in_portfolio=False,
        )
        assert status == "STOPPED"
```

- [ ] **Step 2: 运行测试确认失败**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_retrospective.py::TestDetermineStatus -v 2>&1 | head -20
```
Expected: AttributeError（`_determine_status` 不存在）

- [ ] **Step 3: 实现 `_determine_status()`**

追加到 `advisory/reports/retrospective.py` 的 `RetrospectiveAnalyzer` 类：

```python
    def _determine_status(
        self,
        today_price: float,
        today_signal: str,
        today_score: float,
        prior_entry: float,
        prior_stop: float,
        is_in_portfolio: bool,
    ) -> tuple[str, str]:
        """按优先链判断状态，返回 (status, verdict)"""
        pct = (today_price - prior_entry) / prior_entry * 100

        # 1. ENTERED（最优先）
        if is_in_portfolio:
            return STATUS_ENTERED, "已持仓，继续跟踪止盈止损"

        # 2. FLIPPED（仅当信号明确为 SELL，UNKNOWN 跳过）
        if today_signal == "SELL":
            return STATUS_FLIPPED, "信号翻转为SELL，立即放弃"

        # 3. STOPPED
        if today_price < prior_stop:
            return STATUS_STOPPED, f"已跌破当时止损价${prior_stop:.2f}，信号失效"

        # 4. WEAKENED（仅当信号明确为 NEUTRAL，UNKNOWN 跳过）
        if today_signal == "NEUTRAL":
            return STATUS_WEAKENED, "信号减弱至NEUTRAL，放弃等待"

        # 5. MISSED
        if today_price > prior_entry * 1.07:
            return STATUS_MISSED, f"涨幅{pct:.1f}%已超7%，错过最佳入场，放弃"

        # 6. CAUTION
        if today_price > prior_entry * 1.03:
            return STATUS_CAUTION, f"涨幅{pct:.1f}%偏高，追高需谨慎"

        # 7. VALID（兜底）
        abbr = STRATEGY_ABBR.get(today_signal, today_signal) if today_signal not in ("BUY", "SELL", "NEUTRAL", "UNKNOWN") else today_signal
        if pct < 0:
            verdict = f"价格{pct:.1f}%更便宜，信号仍BUY({today_score:.0f}分)，可考虑入场"
        else:
            verdict = f"信号仍BUY({today_score:.0f}分)，价格{pct:+.1f}%，可考虑入场"
        return STATUS_VALID, verdict
```

- [ ] **Step 4: 运行测试确认通过**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_retrospective.py::TestDetermineStatus -v
```
Expected: 11 PASSED

- [ ] **Step 5: Commit**

```bash
git add advisory/reports/retrospective.py tests/advisory/test_retrospective.py
git commit -m "feat: implement RetrospectiveAnalyzer status determination logic"
```

---

## Task 3：RetrospectiveAnalyzer — analyze() 完整流程

**Files:**
- Modify: `advisory/reports/retrospective.py`
- Modify: `tests/advisory/test_retrospective.py`

- [ ] **Step 1: 写失败测试 — analyze() 完整流程**

```python
# 追加到 tests/advisory/test_retrospective.py
import tempfile
from advisory.portfolio.portfolio_db import PortfolioDB


def _make_db_with_scores(tmp_path, scores: list[dict]) -> PortfolioDB:
    """创建测试用 DB，写入评分数据"""
    db = PortfolioDB(str(tmp_path / "test.db"))
    for s in scores:
        db.upsert_daily_score(
            s["date"], s["symbol"], s["strategy"],
            s["score"], s["signal"],
            s.get("entry_price"), s.get("stop_loss"), s.get("take_profit"),
            s.get("confidence", 0.8), s.get("reason", "test reason"),
        )
    return db


class TestRetrospectiveAnalyzerAnalyze:

    def test_returns_valid_item_for_prior_buy(self, tmp_path):
        """1日前的 BUY 候选，今日价格未大幅变动 → VALID"""
        db = _make_db_with_scores(tmp_path, [
            {"date": "2026-03-24", "symbol": "AAPL", "strategy": "trend_momentum",
             "score": 75.0, "signal": "BUY", "entry_price": 170.0, "stop_loss": 160.0,
             "take_profit": 190.0},
        ])
        analyzer = RetrospectiveAnalyzer(db, {"single_strategy_candidate": 70})
        today_scores = {
            "AAPL": {
                "trend_momentum": type("R", (), {"score": 76.0, "signal": "BUY", "reason": ""})()
            }
        }
        items = analyzer.analyze("2026-03-25", {"AAPL": 172.0}, today_scores, [])
        assert len(items) == 1
        assert items[0].symbol == "AAPL"
        assert items[0].status == "VALID"
        assert items[0].days_ago == 1
        db.close()

    def test_deduplication_keeps_most_recent(self, tmp_path):
        """AAPL 在1日前和3日前都推荐过 → 只保留1日前"""
        db = _make_db_with_scores(tmp_path, [
            {"date": "2026-03-24", "symbol": "AAPL", "strategy": "trend_momentum",
             "score": 75.0, "signal": "BUY", "entry_price": 170.0, "stop_loss": 160.0},
            {"date": "2026-03-20", "symbol": "AAPL", "strategy": "trend_momentum",
             "score": 72.0, "signal": "BUY", "entry_price": 165.0, "stop_loss": 155.0},
        ])
        analyzer = RetrospectiveAnalyzer(db, {"single_strategy_candidate": 70})
        today_scores = {
            "AAPL": {"trend_momentum": type("R", (), {"score": 76.0, "signal": "BUY", "reason": ""})()}
        }
        items = analyzer.analyze("2026-03-25", {"AAPL": 172.0}, today_scores, [])
        aapl_items = [i for i in items if i.symbol == "AAPL"]
        assert len(aapl_items) == 1
        assert aapl_items[0].days_ago == 1  # 保留1日前
        db.close()

    def test_entered_when_in_open_positions(self, tmp_path):
        """持仓中的 symbol 标记为 ENTERED"""
        db = _make_db_with_scores(tmp_path, [
            {"date": "2026-03-24", "symbol": "NVDA", "strategy": "trend_momentum",
             "score": 80.0, "signal": "BUY", "entry_price": 890.0, "stop_loss": 850.0},
        ])
        analyzer = RetrospectiveAnalyzer(db, {"single_strategy_candidate": 70})
        open_positions = [{"symbol": "NVDA", "entry_price": 895.0}]
        today_scores = {}
        items = analyzer.analyze("2026-03-25", {"NVDA": 900.0}, today_scores, open_positions)
        assert len(items) == 1
        assert items[0].status == "ENTERED"
        db.close()

    def test_skips_symbol_without_entry_price(self, tmp_path):
        """entry_price 全为 NULL 的 symbol 跳过"""
        db = _make_db_with_scores(tmp_path, [
            {"date": "2026-03-24", "symbol": "TSLA", "strategy": "trend_momentum",
             "score": 75.0, "signal": "BUY", "entry_price": None, "stop_loss": None},
        ])
        analyzer = RetrospectiveAnalyzer(db, {"single_strategy_candidate": 70})
        items = analyzer.analyze("2026-03-25", {"TSLA": 280.0}, {}, [])
        assert len(items) == 0
        db.close()

    def test_unknown_signal_when_not_in_today_scores(self, tmp_path):
        """今日无评分数据 → today_signal=UNKNOWN，不触发 WEAKENED"""
        db = _make_db_with_scores(tmp_path, [
            {"date": "2026-03-24", "symbol": "AMD", "strategy": "trend_momentum",
             "score": 72.0, "signal": "BUY", "entry_price": 150.0, "stop_loss": 140.0},
        ])
        analyzer = RetrospectiveAnalyzer(db, {"single_strategy_candidate": 70})
        # today_scores 不含 AMD
        items = analyzer.analyze("2026-03-25", {"AMD": 152.0}, {}, [])
        assert len(items) == 1
        assert items[0].today_signal == "UNKNOWN"
        assert items[0].status == "VALID"  # 不是 WEAKENED
        db.close()
```

- [ ] **Step 2: 运行测试确认失败**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_retrospective.py::TestRetrospectiveAnalyzerAnalyze -v 2>&1 | head -20
```
Expected: AttributeError（`analyze` 不存在）

- [ ] **Step 3: 实现 `analyze()` 和辅助方法**

追加到 `advisory/reports/retrospective.py` 的 `RetrospectiveAnalyzer` 类：

```python
    def analyze(
        self,
        run_date: str,
        today_prices: dict[str, float],
        today_scores: dict[str, dict],
        open_positions: list[dict],
    ) -> list[RetrospectiveItem]:
        """分析过去 1-3 个交易日的未买入候选，返回 RetrospectiveItem 列表"""
        prior_dates = self._get_prior_trading_dates(run_date, 3)
        in_portfolio = {p["symbol"] for p in open_positions}

        # 收集各日期的候选（symbol -> RetrospectiveItem，days_ago 小的优先）
        seen: dict[str, RetrospectiveItem] = {}

        for days_ago, prior_date in enumerate(prior_dates, start=1):
            raw_scores = self.db.get_daily_scores(prior_date)
            if not raw_scores:
                continue

            candidates = self._reconstruct_prior_candidates(raw_scores)
            for symbol, prior_entry, prior_stop, prior_score, prior_strategy in candidates:
                if symbol in seen:
                    continue  # 已有更近日期的记录，跳过

                today_price = today_prices.get(symbol)
                if today_price is None:
                    continue  # 今日无价格数据，跳过

                # 获取今日信号
                today_signal, today_score = self._get_today_signal(symbol, today_scores)

                price_change_pct = (today_price - prior_entry) / prior_entry * 100
                is_in_portfolio = symbol in in_portfolio

                status, verdict = self._determine_status(
                    today_price=today_price,
                    today_signal=today_signal,
                    today_score=today_score,
                    prior_entry=prior_entry,
                    prior_stop=prior_stop,
                    is_in_portfolio=is_in_portfolio,
                )

                seen[symbol] = RetrospectiveItem(
                    symbol=symbol,
                    days_ago=days_ago,
                    prior_date=prior_date,
                    prior_entry=prior_entry,
                    prior_stop=prior_stop,
                    prior_score=prior_score,
                    prior_strategy=prior_strategy,
                    today_price=today_price,
                    today_signal=today_signal,
                    today_score=today_score,
                    price_change_pct=price_change_pct,
                    status=status,
                    verdict=verdict,
                )

        return list(seen.values())

    def _reconstruct_prior_candidates(
        self, raw_scores: list[dict]
    ) -> list[tuple[str, float, float, float, str]]:
        """从历史评分重建 BUY 候选列表
        返回: [(symbol, entry_price, stop_loss, score, strategy_abbr), ...]
        """
        # 按 symbol 分组，找每个 symbol 分数最高的 BUY 策略
        from collections import defaultdict
        by_symbol: dict[str, list[dict]] = defaultdict(list)
        for row in raw_scores:
            if row.get("signal") == "BUY" and (row.get("score") or 0) >= self.buy_threshold:
                by_symbol[row["symbol"]].append(row)

        results = []
        for symbol, rows in by_symbol.items():
            # 按分数降序排列
            rows.sort(key=lambda r: r.get("score") or 0, reverse=True)

            # 找有 entry_price 的最高分策略
            best = None
            for row in rows:
                if row.get("entry_price") is not None:
                    best = row
                    break

            if best is None:
                continue  # 所有策略均无 entry_price，跳过

            entry_price = best["entry_price"]
            stop_loss = best.get("stop_loss")
            if stop_loss is None:
                stop_loss = entry_price * 0.95  # 兜底止损

            abbr = STRATEGY_ABBR.get(best["strategy"], best["strategy"])
            results.append((symbol, entry_price, stop_loss, best["score"], abbr))

        return results

    def _get_today_signal(
        self, symbol: str, today_scores: dict
    ) -> tuple[str, float]:
        """获取今日最高分策略的信号和分数，无数据时返回 UNKNOWN"""
        sym_scores = today_scores.get(symbol)
        if not sym_scores:
            return "UNKNOWN", 0.0

        best_score = 0.0
        best_signal = "NEUTRAL"
        for result in sym_scores.values():
            if hasattr(result, "score") and result.score > best_score:
                best_score = result.score
                best_signal = result.signal

        return best_signal, best_score
```

- [ ] **Step 4: 运行全部 retrospective 测试**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_retrospective.py -v
```
Expected: 全部 PASSED（约 15 个测试）

- [ ] **Step 5: Commit**

```bash
git add advisory/reports/retrospective.py tests/advisory/test_retrospective.py
git commit -m "feat: implement RetrospectiveAnalyzer.analyze() with full pipeline"
```

---

## Task 4：DailyReporter — 回顾反思板块

**Files:**
- Modify: `advisory/reports/daily_report.py`
- Modify: `tests/advisory/test_daily_report.py`

- [ ] **Step 1: 写失败测试 — 终端回顾反思格式**

```python
# 追加到 tests/advisory/test_daily_report.py
from advisory.reports.retrospective import RetrospectiveItem

RETRO_ITEMS = [
    RetrospectiveItem(
        symbol="NVDA", days_ago=1, prior_date="2026-03-24",
        prior_entry=890.0, prior_stop=850.0, prior_score=88.0, prior_strategy="TM",
        today_price=903.0, today_signal="BUY", today_score=91.0,
        price_change_pct=1.46, status="VALID",
        verdict="信号仍BUY(91分)，价格+1.5%，可考虑入场",
    ),
    RetrospectiveItem(
        symbol="MSFT", days_ago=1, prior_date="2026-03-24",
        prior_entry=420.0, prior_stop=405.0, prior_score=76.0, prior_strategy="TM",
        today_price=452.0, today_signal="BUY", today_score=74.0,
        price_change_pct=7.62, status="MISSED",
        verdict="涨幅7.6%已超7%，错过最佳入场，放弃",
    ),
]


class TestDailyReporterRetrospective:

    def test_retrospective_section_appears(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=RETRO_ITEMS,
        )
        assert "回顾反思" in text
        assert "NVDA" in text
        assert "MSFT" in text

    def test_retro_icons_in_output(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=RETRO_ITEMS,
        )
        assert "✓" in text   # VALID
        assert "⚠" in text   # MISSED

    def test_retro_section_empty_when_no_items(self, reporter):
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=[],
        )
        assert "回顾反思" in text
        assert "无未解决候选" in text

    def test_backward_compat_no_retro_param(self, reporter):
        """不传 retrospective_items 参数时不报错（向后兼容）"""
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "ADVISORY DAILY REPORT" in text

    def test_retro_position_after_action_before_candidates(self, reporter):
        """回顾反思应在 ACTION REQUIRED 之后、NEW CANDIDATES 之前"""
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP", retrospective_items=RETRO_ITEMS,
        )
        pos_action = text.index("ACTION REQUIRED")
        pos_retro = text.index("回顾反思")
        pos_candidates = text.index("NEW CANDIDATES")
        assert pos_action < pos_retro < pos_candidates
```

- [ ] **Step 2: 运行测试确认失败**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_daily_report.py::TestDailyReporterRetrospective -v 2>&1 | head -20
```
Expected: `TypeError`（generate() 不接受 retrospective_items）

- [ ] **Step 3: 修改 `DailyReporter.generate()` 和 `_format_terminal()`**

在 `advisory/reports/daily_report.py` 中：

**① 修改 `generate()` 签名**（在 `market_regime: str = "UNKNOWN"` 后追加）：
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
        retrospective_items: list = None,   # 新增
    ) -> str:
        terminal_text = self._format_terminal(
            date, equity_snapshot, action_items, candidates,
            open_positions, dynamic_discoveries, market_regime,
            retrospective_items or [],
        )
        try:
            self._generate_html(
                date, equity_snapshot, action_items, candidates,
                open_positions, dynamic_discoveries, market_regime,
                retrospective_items or [],
            )
        except Exception as e:
            logger.warning(f"[DailyReport] HTML 生成失败: {e}")
        return terminal_text
```

**② 修改 `_format_terminal()`** 签名（加 `retrospective_items=None`），并在"ACTION REQUIRED"之后插入回顾反思板块：

```python
    def _format_terminal(
        self, date, equity_snapshot, action_items, candidates,
        open_positions, dynamic_discoveries, market_regime,
        retrospective_items=None,
    ) -> str:
        # ... 原有代码 ...
        # [在 ACTION REQUIRED 板块之后、NEW CANDIDATES 之前插入]

        # 回顾反思
        lines.append("")
        lines.append("【回顾反思 — 未买入候选追踪】")
        if retrospective_items:
            _ICONS = {
                "VALID": "✓", "CAUTION": "~", "MISSED": "⚠",
                "STOPPED": "⚠", "WEAKENED": "✗", "FLIPPED": "⚡", "ENTERED": "●",
            }
            for item in retrospective_items:
                icon = _ICONS.get(item.status, "?")
                pct_str = f"{item.price_change_pct:+.1f}%"
                lines.append(
                    f"  {icon} {item.symbol:6s} [{item.days_ago}日前 "
                    f"${item.prior_entry:.0f}→${item.today_price:.0f} {pct_str}] "
                    f"{item.verdict}"
                )
        else:
            lines.append("  （无未解决候选）")
```

**③ 同步修改 `_generate_html()` / `_build_html()` 签名和调用**（加 `retrospective_items=None` 参数，在 HTML 的 ACTION REQUIRED 表格之后插入回顾反思表格）。

HTML 新增板块示例：
```html
<h2>回顾反思 — 未买入候选追踪</h2>
<table>
<tr><th>状态</th><th>股票</th><th>N日前</th><th>推荐价→今日</th><th>变化</th><th>判断</th></tr>
{retro_html}
</table>
```

- [ ] **Step 4: 运行测试确认通过**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_daily_report.py -v
```
Expected: 全部 PASSED（含原有测试）

- [ ] **Step 5: Commit**

```bash
git add advisory/reports/daily_report.py tests/advisory/test_daily_report.py
git commit -m "feat: add retrospective review section to DailyReporter"
```

---

## Task 5：DailyReporter — 详细推荐理由

**Files:**
- Modify: `advisory/reports/daily_report.py`
- Modify: `tests/advisory/test_daily_report.py`

- [ ] **Step 1: 更新 CANDIDATES fixture，加入 strategy_details + buy_count**

在 `tests/advisory/test_daily_report.py` 中，把顶层的 `CANDIDATES` 更新为：

```python
CANDIDATES = [
    {
        "symbol": "AAPL", "composite_score": 93.0, "best_score": 88.0,
        "primary_signal": "BUY", "primary_strategy": "trend_momentum",
        "entry_price": 175.0, "stop_loss": 165.0, "take_profit": 195.0,
        "label": "强烈推荐", "conflict": False, "buy_count": 2,
        "strategy_details": {
            "trend_momentum": {"score": 88.0, "signal": "BUY",
                               "reason": "ADX=32超阈值, 价格突破20日高点"},
            "high52w_breakout": {"score": 75.0, "signal": "BUY",
                                 "reason": "距52周高点1.2%"},
            "mean_reversion": {"score": 40.0, "signal": "NEUTRAL", "reason": ""},
            "fundamental_tech": {"score": 55.0, "signal": "NEUTRAL", "reason": ""},
        },
    },
    {
        "symbol": "MSFT", "composite_score": 72.0, "best_score": 74.0,
        "primary_signal": "BUY", "primary_strategy": "trend_momentum",
        "entry_price": 420.0, "stop_loss": 410.0, "take_profit": 450.0,
        "label": "共振推荐", "conflict": False, "buy_count": 2,
        "strategy_details": {
            "trend_momentum": {"score": 74.0, "signal": "BUY", "reason": "ADX=25, EMA金叉"},
            "mean_reversion": {"score": 68.0, "signal": "BUY", "reason": "RSI(2)=8超卖反弹"},
            "high52w_breakout": {"score": 40.0, "signal": "NEUTRAL", "reason": ""},
            "fundamental_tech": {"score": 50.0, "signal": "NEUTRAL", "reason": ""},
        },
    },
]
```

- [ ] **Step 2: 写失败测试 — 详细理由格式**

```python
# 追加到 tests/advisory/test_daily_report.py

class TestDailyReporterDetailedReasons:

    def test_strong_recommend_shows_trigger_reason(self, reporter):
        """强烈推荐：显示触发条件（综合分≥80 或 单策略≥85）"""
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "强烈推荐" in text
        # 显示触发条件
        assert "≥85" in text or "≥80" in text

    def test_strong_recommend_shows_buy_strategy_reasons(self, reporter):
        """强烈推荐：显示所有 BUY 策略的 reason"""
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "ADX=32超阈值" in text
        assert "距52周高点1.2%" in text

    def test_resonance_candidate_shows_strategies(self, reporter):
        """共振推荐：显示共振策略名称"""
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        assert "共振" in text
        assert "TM" in text

    def test_resonance_label_shows_which_strategies(self, reporter):
        """共振推荐标签应说明哪两个策略共振（如 TM+MR）"""
        text = reporter.generate(
            "2026-03-25", EQUITY, ACTIONS, CANDIDATES, POSITIONS,
            DISCOVERIES, "TRENDING_UP",
        )
        # MSFT 是 TM+MR 共振
        assert "TM" in text
        assert "MR" in text

    def test_candidate_without_strategy_details_still_renders(self, reporter):
        """向后兼容：无 strategy_details 的候选不报错"""
        simple_candidates = [
            {"symbol": "TSLA", "composite_score": 65.0, "best_score": 65.0,
             "primary_signal": "BUY", "primary_strategy": "trend_momentum",
             "entry_price": 280.0, "stop_loss": 265.0, "take_profit": 310.0,
             "label": "候选", "conflict": False, "buy_count": 1,
             "strategy_details": {}},
        ]
        text = reporter.generate(
            "2026-03-25", EQUITY, [], simple_candidates, [], [], "UNKNOWN",
        )
        assert "TSLA" in text
```

- [ ] **Step 3: 运行测试确认失败**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_daily_report.py::TestDailyReporterDetailedReasons -v 2>&1 | head -20
```
Expected: AssertionError（当前报告不显示详细 reason）

- [ ] **Step 4: 实现详细理由渲染**

修改 `advisory/reports/daily_report.py` 的 `_format_terminal()` 中的"NEW CANDIDATES"板块，替换原有的简单渲染逻辑：

```python
        # NEW CANDIDATES
        lines.append("")
        lines.append("【NEW CANDIDATES】")
        if candidates:
            _ABBR = {
                "trend_momentum": "TM", "high52w_breakout": "H52W",
                "mean_reversion": "MR", "fundamental_tech": "FT",
            }
            for c in candidates:
                symbol = c.get("symbol", "?")
                score = c.get("composite_score", 0)
                best_score = c.get("best_score", score)
                label = c.get("label", "候选")
                buy_count = c.get("buy_count", 1)
                conflict = " [信号冲突]" if c.get("conflict") else ""
                details = c.get("strategy_details", {})

                # 第一行：标题行
                if label == "强烈推荐":
                    # 说明触发条件
                    if best_score >= 85:
                        best_strat = c.get("primary_strategy", "")
                        abbr = _ABBR.get(best_strat, best_strat)
                        trigger = f"单策略{abbr}={best_score:.0f}≥85"
                    else:
                        trigger = f"综合分{score:.0f}≥80"
                    lines.append(f"  ★ {symbol}  [综合{score:.0f}分]  强烈推荐 — {trigger}{conflict}")
                elif buy_count >= 2:
                    buy_abbrs = [_ABBR.get(n, n) for n, d in details.items()
                                 if d.get("signal") == "BUY"]
                    lines.append(f"  ◆ {symbol}  [综合{score:.0f}分]  共振推荐 — "
                                 f"{'+'.join(buy_abbrs)} 同时BUY{conflict}")
                else:
                    lines.append(f"  ● {symbol}  [综合{score:.0f}分]  候选{conflict}")

                # 后续行：每个 BUY 策略的 reason
                for strat_name, d in details.items():
                    if d.get("signal") == "BUY":
                        abbr = _ABBR.get(strat_name, strat_name)
                        reason = d.get("reason", "")
                        reason_str = f": {reason}" if reason else ""
                        lines.append(f"    {abbr}({d['score']:.0f}) BUY{reason_str}")

                # 共振提示（强烈推荐且多策略）
                if label == "强烈推荐" and buy_count >= 2:
                    buy_abbrs = [_ABBR.get(n, n) for n, d in details.items()
                                 if d.get("signal") == "BUY"]
                    lines.append(f"    ★★ 共振：{' + '.join(buy_abbrs)} 同时看好")

                # 入场/止损/止盈
                entry = c.get("entry_price")
                sl = c.get("stop_loss")
                tp = c.get("take_profit")
                if entry:
                    lines.append(f"    入场: ${entry:.2f}  止损: ${sl:.2f}  止盈: ${tp:.2f}")
                lines.append("")  # 候选间空行
        else:
            lines.append("  无新候选信号")
```

同步更新 `_build_html()` 中两处：

**① candidates 渲染**：在表格中新增"推荐理由"列，内容为各 BUY 策略 reason 拼接。修改 `candidates_html` 构建逻辑：
```python
# 收集 BUY 策略理由
details = c.get("strategy_details", {})
_ABBR = {"trend_momentum": "TM", "high52w_breakout": "H52W",
         "mean_reversion": "MR", "fundamental_tech": "FT"}
reasons_html = "<br>".join(
    f"{_ABBR.get(n,n)}({d['score']:.0f}): {d.get('reason','')}"
    for n, d in details.items() if d.get("signal") == "BUY"
) or "-"
candidates_html += (
    f'<tr><td>{c.get("symbol","")}</td>'
    f'<td>{c.get("composite_score",0):.0f}</td>'
    f'<td>{c.get("primary_signal","")}{conflict_mark}</td>'
    f'<td>{c.get("label","")}</td>'
    f'<td>{reasons_html}</td>'          # 新增列
    f'<td>{entry}</td><td>{sl}</td><td>{tp}</td></tr>\n'
)
```
同步更新表头：`<tr><th>股票</th><th>综合分</th><th>信号</th><th>标签</th><th>推荐理由</th><th>入场</th><th>止损</th><th>止盈</th></tr>`

**② 回顾反思表格**（新增，位置在 ACTION REQUIRED 表格之后）：
```python
retro_html = ""
if retrospective_items:
    _ICONS = {"VALID":"✓","CAUTION":"~","MISSED":"⚠","STOPPED":"⚠",
              "WEAKENED":"✗","FLIPPED":"⚡","ENTERED":"●"}
    for item in retrospective_items:
        icon = _ICONS.get(item.status, "?")
        pct_str = f"{item.price_change_pct:+.1f}%"
        retro_html += (
            f'<tr><td>{icon} {item.status}</td>'
            f'<td>{item.symbol}</td>'
            f'<td>{item.days_ago}日前 ({item.prior_date})</td>'
            f'<td>${item.prior_entry:.2f}→${item.today_price:.2f}</td>'
            f'<td>{pct_str}</td>'
            f'<td>{item.verdict}</td></tr>\n'
        )
else:
    retro_html = '<tr><td colspan="6">（无未解决候选）</td></tr>'
```
插入位置（在 ACTION REQUIRED 之后）：
```html
<h2>回顾反思 — 未买入候选追踪</h2>
<table>
<tr><th>状态</th><th>股票</th><th>推荐日期</th><th>推荐价→今日</th><th>变化</th><th>判断</th></tr>
{retro_html}
</table>
```

- [ ] **Step 5: 运行全部 daily_report 测试**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_daily_report.py -v
```
Expected: 全部 PASSED

- [ ] **Step 6: Commit**

```bash
git add advisory/reports/daily_report.py tests/advisory/test_daily_report.py
git commit -m "feat: add detailed recommendation reasons to DailyReporter candidates section"
```

---

## Task 6：run_daily.py — 集成 RetrospectiveAnalyzer

**Files:**
- Modify: `advisory/run_daily.py`
- Modify: `tests/advisory/test_run_daily.py`

- [ ] **Step 1: 写失败测试 — 降级不中断主流程**

```python
# 追加到 tests/advisory/test_run_daily.py
from unittest.mock import patch, MagicMock


class TestRunDailyDegradation:

    def test_retrospective_failure_does_not_crash_scan(self, tmp_path):
        """RetrospectiveAnalyzer.analyze() 抛异常时，run_daily_scan 不中断"""
        from advisory.run_daily import load_config
        config = load_config()

        # Mock 所有外部依赖，只让 RetrospectiveAnalyzer.analyze 抛异常
        # 注意：run_daily.py 在 try 块内做 local import，mock 路径需指向模块定义处
        with patch("advisory.run_daily.DataUpdater") as mock_updater, \
             patch("advisory.run_daily.FundamentalsProvider") as mock_fund, \
             patch("advisory.run_daily.yf") as mock_yf, \
             patch("advisory.reports.retrospective.RetrospectiveAnalyzer.analyze",
                   side_effect=Exception("DB error")), \
             patch("advisory.run_daily.DailyReporter") as mock_reporter:

            mock_updater.return_value.update.return_value = {}
            mock_fund.return_value.get_batch.return_value = {}
            mock_yf.download.return_value = MagicMock(empty=True)
            mock_retro.return_value.analyze.side_effect = Exception("DB error")
            mock_reporter.return_value.generate.return_value = "report"

            db_path = str(tmp_path / "test.db")
            from advisory.portfolio.portfolio_db import PortfolioDB
            db = PortfolioDB(db_path)

            # 不应抛出异常
            try:
                from advisory.run_daily import run_daily_scan
                # 注入 mock DB
                with patch("advisory.run_daily.PortfolioDB", return_value=db):
                    run_daily_scan("2026-03-25", config)
            except Exception as e:
                pytest.fail(f"run_daily_scan 不应抛出异常，但抛出了: {e}")
            finally:
                db.close()
```

- [ ] **Step 2: 运行测试确认失败**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_run_daily.py::TestRunDailyDegradation -v 2>&1 | head -30
```

- [ ] **Step 3: 修改 `run_daily.py` — 集成 RetrospectiveAnalyzer**

在 `run_daily_scan()` 中，在步骤 9（清理旧评分）之后、步骤 10（导出评分）之前，插入：

```python
    # 8.5 回顾反思分析（降级保护）
    retrospective_items = []
    try:
        from advisory.reports.retrospective import RetrospectiveAnalyzer
        retro_config = {
            "single_strategy_candidate": settings["scoring"]["single_strategy_candidate"],
        }
        retro_analyzer = RetrospectiveAnalyzer(db, retro_config)
        retrospective_items = retro_analyzer.analyze(
            run_date=run_date,
            today_prices=price_map,
            today_scores=all_scores,
            open_positions=open_positions,
        )
        logger.info(f"[Daily] 回顾反思: {len(retrospective_items)} 条")
    except Exception as e:
        logger.warning(f"[Daily] 回顾反思分析失败（不影响主流程）: {e}")
```

同时更新 `reporter.generate()` 的调用，传入 `retrospective_items`：

```python
    terminal_text = reporter.generate(
        date=run_date,
        equity_snapshot=equity_snapshot,
        action_items=action_items,
        candidates=candidates,
        open_positions=open_positions,
        dynamic_discoveries=discoveries,
        market_regime=current_regime,
        retrospective_items=retrospective_items,   # 新增
    )
```

- [ ] **Step 4: 运行全部 run_daily 测试**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_run_daily.py -v
```
Expected: 全部 PASSED

- [ ] **Step 5: Commit**

```bash
git add advisory/run_daily.py tests/advisory/test_run_daily.py
git commit -m "feat: integrate RetrospectiveAnalyzer into run_daily_scan with graceful degradation"
```

---

## Task 7：WeeklyReporter — 股票池变动 + 评分动量

**Files:**
- Modify: `advisory/reports/weekly_report.py`
- Modify: `tests/advisory/test_weekly_report.py`

- [ ] **Step 1: 写失败测试**

```python
# 追加到 tests/advisory/test_weekly_report.py
import tempfile
from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.reports.weekly_report import WeeklyReporter


def _make_reporter(tmp_path):
    db = PortfolioDB(str(tmp_path / "w.db"))
    return WeeklyReporter(db=db, output_dir=str(tmp_path)), db


class TestWeeklyReporterNewSections:

    def test_pool_changes_section_with_data(self, tmp_path):
        reporter, db = _make_reporter(tmp_path)
        pool_changes = [
            {"symbol": "SQ", "status": "watch", "reason": "连续95天无BUY信号"},
            {"symbol": "CRCL", "status": "candidate_removal", "reason": "连续185天无BUY信号"},
        ]
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=pool_changes)
        assert "股票池变动" in text
        assert "SQ" in text
        assert "CRCL" in text
        db.close()

    def test_pool_changes_section_empty(self, tmp_path):
        reporter, db = _make_reporter(tmp_path)
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=[])
        assert "股票池变动" in text
        assert "暂无" in text
        db.close()

    def test_pool_changes_none_graceful(self, tmp_path):
        """不传 pool_changes 不报错（向后兼容）"""
        reporter, db = _make_reporter(tmp_path)
        text = reporter.generate("2026-03-17", "2026-03-21")
        assert "WEEKLY REPORT" in text
        db.close()

    def test_score_momentum_section_insufficient_data(self, tmp_path):
        """DB 无评分数据时，显示"数据积累中"提示"""
        reporter, db = _make_reporter(tmp_path)
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=[])
        assert "评分动量" in text
        assert "积累" in text or "暂无" in text
        db.close()

    def test_score_momentum_section_with_data(self, tmp_path):
        """有足够评分数据时，显示趋势上升股票"""
        reporter, db = _make_reporter(tmp_path)
        # 插入5天评分数据（AAPL 持续上升）
        for i, score in enumerate([55.0, 60.0, 67.0, 72.0, 80.0]):
            from datetime import date, timedelta
            d = (date(2026, 3, 17) + timedelta(days=i)).isoformat()
            db.upsert_daily_score(d, "AAPL", "trend_momentum", score, "BUY",
                                  170.0, 160.0, 190.0, 0.8, "test")
        text = reporter.generate("2026-03-17", "2026-03-21", pool_changes=[])
        assert "评分动量" in text
        assert "AAPL" in text
        db.close()

    def test_watchlist_bug_fix(self, tmp_path):
        """_get_watchlist() 应使用 score 字段而非 composite_score（修复已有 bug）"""
        reporter, db = _make_reporter(tmp_path)
        # 插入分数在 55-65 区间的股票
        db.upsert_daily_score("2026-03-21", "TSLA", "trend_momentum",
                              60.0, "NEUTRAL", None, None, None, 0.5, "")
        # 查看 _get_watchlist 是否正确返回
        watchlist = reporter._get_watchlist("2026-03-21")
        # 如果 bug 未修复，此处返回空列表；修复后应返回 TSLA
        assert any(w.get("symbol") == "TSLA" for w in watchlist)
        db.close()
```

- [ ] **Step 2: 运行测试确认失败**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_weekly_report.py::TestWeeklyReporterNewSections -v 2>&1 | head -20
```

- [ ] **Step 3: 修改 `weekly_report.py`**

**① 修复 `_get_watchlist()` 字段名 bug**：
```python
    def _get_watchlist(self, end_date: str) -> list[dict]:
        scores = self.db.get_daily_scores(end_date)
        watchlist = []
        for s in scores:
            score = s.get("score", 0) or 0          # 修复：composite_score → score
            if 55 <= score <= 65:
                watchlist.append(s)
        return watchlist
```

**② 修改 `generate()` 签名**，新增 `pool_changes: list = None` 参数。

**③ 新增 `_format_pool_changes()` 方法**：
```python
    def _format_pool_changes(self, pool_changes: list[dict]) -> list[str]:
        lines = ["", "【股票池变动建议】"]
        if not pool_changes:
            lines.append("  （暂无建议）")
            return lines
        for pc in pool_changes:
            status = pc.get("status", "")
            symbol = pc.get("symbol", "?")
            reason = pc.get("reason", "")
            if status == "candidate_removal":
                icon = "⚠"
                label = "候选淘汰"
            elif status == "watch":
                icon = "⚠"
                label = "观察期"
            else:
                icon = "✚"
                label = "建议纳入观察"
            lines.append(f"  {icon} {symbol:6s} → {label}（{reason}）")
        return lines
```

**④ 新增 `_format_score_momentum()` 方法**：
```python
    def _format_score_momentum(self, week_start: str, week_end: str) -> list[str]:
        lines = ["", "【评分动量 — 本周表现】"]
        try:
            from advisory.run_score_analysis import (
                load_scores_df, build_pivot, analyze_rising, analyze_consecutive_buy
            )
            df = load_scores_df(self.db, days=14)
            if df.empty or df["date"].nunique() < 3:
                lines.append("  （数据积累中，需至少3个交易日）")
                return lines

            pivot = build_pivot(df)
            rising = analyze_rising(pivot, min_days=3)
            consecutive = analyze_consecutive_buy(df, min_streak=2)

            if not rising.empty:
                for _, r in rising.head(5).iterrows():
                    lines.append(f"  ▲ {r['symbol']:6s} 斜率{r['slope']:+.1f}/天  "
                                 f"{r['earliest_score']:.0f}→{r['latest_score']:.0f}分"
                                 f"（+{r['change']:.0f}分）")
            else:
                lines.append("  （暂无持续上升股票）")

            if not consecutive.empty:
                consec_str = "  |  ".join(
                    f"{r['symbol']} {r['strategy']}×{r['streak_days']}天"
                    for _, r in consecutive.head(5).iterrows()
                )
                lines.append(f"  连续BUY：{consec_str}")
        except Exception as e:
            lines.append(f"  （评分动量计算失败: {e}）")
        return lines
```

**⑤ 在 `_format_terminal()` 末尾（`lines.append("=" * 60)` 之前）插入两个新板块**：
```python
        # 股票池变动
        lines.extend(self._format_pool_changes(pool_changes or []))

        # 评分动量
        lines.extend(self._format_score_momentum(week_start, week_end))
```

同步更新 HTML `_generate_html()` 加入两个新表格（结构类似现有表格，不赘述）。

- [ ] **Step 4: 运行全部 weekly_report 测试**

```bash
conda run -n quant_trading python -m pytest tests/advisory/test_weekly_report.py -v
```
Expected: 全部 PASSED

- [ ] **Step 5: Commit**

```bash
git add advisory/reports/weekly_report.py tests/advisory/test_weekly_report.py
git commit -m "feat: add pool changes and score momentum sections to WeeklyReporter, fix watchlist field bug"
```

---

## Task 8：run_weekly.py — 集成 PoolManager

**Files:**
- Modify: `advisory/run_weekly.py`

- [ ] **Step 1: 修改 `run_weekly.py`**

在 `main()` 中，`reporter = WeeklyReporter(...)` 之后，`reporter.generate(...)` 之前插入：

```python
    # 计算股票池变动建议
    import pandas as pd
    from advisory.universe.core_pool import load_universe

    pool_changes = []
    try:
        from advisory.universe.pool_manager import PoolManager
        universe_path = str(Path(__file__).parent / "config" / "universe.yaml")
        universe = load_universe(universe_path)
        pool_cfg = settings.get("pool_management", {})
        pm = PoolManager(db, pool_cfg)
        # evaluate_removals 的 spy_data 在当前实现中未使用，传空 DataFrame 安全
        pool_changes = pm.evaluate_removals(universe.symbols, pd.DataFrame()) + pm.evaluate_additions()
        logger.info(f"[Weekly] 股票池变动评估: {len(pool_changes)} 项")
    except Exception as e:
        logger.warning(f"[Weekly] PoolManager 评估失败（不影响周报）: {e}")

    terminal_text = reporter.generate(week_start, week_end, pool_changes=pool_changes)
```

- [ ] **Step 2: 手动验证周报生成**

```bash
conda run -n quant_trading python -m advisory.run_weekly
```
Expected: 正常输出周报，包含"股票池变动建议"和"评分动量"板块（可能显示"数据积累中"）。无 ERROR 日志。

- [ ] **Step 3: Commit**

```bash
git add advisory/run_weekly.py
git commit -m "feat: integrate PoolManager into run_weekly for pool change recommendations"
```

---

## Task 9：全量测试验证

- [ ] **Step 1: 运行全部 advisory 测试**

```bash
conda run -n quant_trading python -m pytest tests/advisory/ -v --tb=short 2>&1 | tail -30
```
Expected: 全部 PASSED，测试数量 ≥ 179（原有）+ 新增约 30 项

- [ ] **Step 2: 运行全量测试（含主系统）**

```bash
conda run -n quant_trading python -m pytest tests/ -v --tb=short -q 2>&1 | tail -20
```
Expected: 全部 PASSED，无回归

- [ ] **Step 3: 手动跑每日扫描验证终端输出**

```bash
conda run -n quant_trading python -m advisory.run_daily
```
Expected:
- 出现"【回顾反思 — 未买入候选追踪】"板块（初次运行可能显示"无未解决候选"）
- 候选区显示详细 reason（如有候选）
- 无 ERROR 级日志

- [ ] **Step 4: 更新 PROGRESS.md**

在 `PROGRESS.md` 的"Advisory 第四天优化"之后追加：

```markdown
#### Advisory 第五天优化（2026-03-25，回顾反思+详细理由+周报整合）

**已完成**：
| # | 改进 | 说明 |
|---|------|------|
| 1 | **回顾反思** | 追踪1-3交易日未买入候选，信号+价格双重判断（7种状态） |
| 2 | **详细推荐理由** | 强烈推荐/共振/普通三类，展示各策略 reason |
| 3 | **周报整合** | 股票池变动建议 + 评分动量（趋势上升/连续BUY）两个新板块 |
| 4 | **修复 _get_watchlist() bug** | composite_score → score 字段名 |

**测试统计**：~209 项 advisory 测试 + 442 项主系统测试 = **~651 项全通过**
```

- [ ] **Step 5: 最终 Commit**

```bash
git add PROGRESS.md
git commit -m "docs: update PROGRESS.md with advisory day 5 improvements"
```
