# Advisory System 实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 在 `advisory/` 模块中构建一个独立的个股长期策略库，每日批量扫描 150-200 只股票，通过 4 个策略评分，管理虚拟 $1M 组合，生成终端+HTML 报告。

**Architecture:** 批处理流水线：Universe → Data → Scorers → Ranker → VirtualPortfolio → Reports。数据以 pandas DataFrame 流转，SQLite 持久化。与主系统事件驱动架构完全独立，仅复用 `data/market_regime.py` 做市场状态判断。

**Tech Stack:** Python 3.11, pandas, yfinance, SQLAlchemy, jinja2, matplotlib (HTML 内嵌图), pytest

**Spec:** `docs/superpowers/specs/2026-03-23-advisory-system-design.md`

### 与 Spec 的有意偏离

1. **BaseScorer 增加 `__init__(params)`**：Spec 只定义了抽象方法，plan 增加 params 注入以支持从 YAML 读取策略参数。
2. **新增 `data_updater.py`**：Spec 目录结构未列出，但 Section 8.1 step 2 需要数据更新能力，plan 将其独立为模块。
3. **新增 `daily_prices` 表**：Spec Section 9 未定义，但价格数据需要持久化缓存，plan 添加此表到 PortfolioDB。
4. **新增 `ranker.py`**：Spec Section 5 的排序逻辑在 plan 中独立为模块，而非嵌入 run_daily.py。
5. **`BaseScorer.score()` 增加 `market_regime` 参数**：Spec 的签名只有 `daily_bars` + `fundamentals`，plan 增加此参数以支持均值回归策略的市场状态判断。

---

## File Map

| 文件 | 职责 | Task |
|------|------|------|
| `advisory/__init__.py` | 包初始化 | T1 |
| `advisory/config/advisory_settings.yaml` | 系统配置（资金/风控/报告） | T1 |
| `advisory/config/universe.yaml` | 核心股票池定义 | T1 |
| `advisory/config/strategies.yaml` | 策略权重和参数 | T1 |
| `advisory/portfolio/portfolio_db.py` | SQLite 建表/读写 | T2 |
| `advisory/portfolio/position_sizer.py` | 固定风险仓位计算 | T3 |
| `advisory/portfolio/virtual_portfolio.py` | 虚拟持仓管理 | T4 |
| `advisory/portfolio/__init__.py` | 包初始化 | T2 |
| `advisory/universe/__init__.py` | 包初始化 | T5 |
| `advisory/universe/core_pool.py` | 核心池加载+纳指100补全 | T5 |
| `advisory/universe/fundamentals.py` | yfinance 基本面获取缓存 | T6 |
| `advisory/universe/data_updater.py` | yfinance 日线数据批量下载 | T7 |
| `advisory/universe/dynamic_scanner.py` | 动态发现（RS/量/新高） | T8 |
| `advisory/scorers/__init__.py` | 包初始化 | T9 |
| `advisory/scorers/base_scorer.py` | Scorer ABC + ScorerResult | T9 |
| `advisory/scorers/trend_momentum.py` | 策略A：趋势动量 | T10 |
| `advisory/scorers/high52w_breakout.py` | 策略B：52周新高突破 | T11 |
| `advisory/scorers/mean_reversion.py` | 策略C：均值回归 | T12 |
| `advisory/scorers/fundamental_tech.py` | 策略D：基本面+技术复合 | T13 |
| `advisory/scorers/ranker.py` | 综合评分排序+候选输出+冲突处理 | T14 |
| `advisory/reports/__init__.py` | 包初始化 | T15 |
| `advisory/reports/daily_report.py` | 终端摘要+HTML 报告 | T15 |
| `advisory/reports/weekly_report.py` | 每周绩效复盘 | T16 |
| `advisory/run_daily.py` | 每日运行入口（含 CLI） | T17 |
| `advisory/run_weekly.py` | 每周运行入口 | T18 |
| `tests/advisory/conftest.py` | 共享 fixtures | T2 |
| `tests/advisory/test_portfolio_db.py` | DB 层测试 | T2 |
| `tests/advisory/test_position_sizer.py` | 仓位计算测试 | T3 |
| `tests/advisory/test_virtual_portfolio.py` | 虚拟组合测试 | T4 |
| `tests/advisory/test_core_pool.py` | 股票池加载测试 | T5 |
| `tests/advisory/test_fundamentals.py` | 基本面获取测试 | T6 |
| `tests/advisory/test_data_updater.py` | 数据下载测试 | T7 |
| `tests/advisory/test_dynamic_scanner.py` | 动态发现测试 | T8 |
| `tests/advisory/test_trend_momentum.py` | 策略A 测试 | T10 |
| `tests/advisory/test_high52w.py` | 策略B 测试 | T11 |
| `tests/advisory/test_mean_reversion.py` | 策略C 测试 | T12 |
| `tests/advisory/test_fundamental_tech.py` | 策略D 测试 | T13 |
| `tests/advisory/test_ranker.py` | 综合排序测试 | T14 |
| `tests/advisory/test_daily_report.py` | 报告生成测试 | T15 |
| `tests/advisory/test_weekly_report.py` | 周报测试 | T16 |
| `tests/advisory/test_run_daily.py` | 集成测试 | T17 |

---

## Task 1: 项目骨架和配置文件

**Files:**
- Create: `advisory/__init__.py`
- Create: `advisory/config/advisory_settings.yaml`
- Create: `advisory/config/universe.yaml`
- Create: `advisory/config/strategies.yaml`
- Create: `tests/advisory/__init__.py`

- [ ] **Step 1: 创建目录结构**

```bash
mkdir -p advisory/config advisory/universe advisory/scorers advisory/portfolio advisory/reports advisory/output
mkdir -p tests/advisory
touch advisory/__init__.py advisory/universe/__init__.py advisory/scorers/__init__.py advisory/portfolio/__init__.py advisory/reports/__init__.py
touch tests/advisory/__init__.py
```

- [ ] **Step 2: 写 advisory_settings.yaml**

```yaml
# advisory/config/advisory_settings.yaml
account:
  initial_equity: 1000000
  currency: "USD"

risk:
  risk_per_trade: 0.015
  max_position_pct: 0.10
  max_positions: 15
  max_sector_positions: 3
  max_daily_candidates: 5

scoring:
  min_composite_score: 60
  single_strategy_candidate: 70    # 单策略 score>=70 + BUY 即可入选候选
  strong_recommend_composite: 80   # 综合分>=80 标记"强烈推荐"
  strong_recommend_single: 85      # 单策略>=85 也标记"强烈推荐"

report:
  output_dir: "advisory/output"
  terminal_width: 60

data:
  lookback_days: 365
  fundamental_refresh: "weekly"
  score_retention_days: 180
  primary_source: "yfinance"
  ib_fallback: true
```

- [ ] **Step 3: 写 universe.yaml**

完整的多行业核心池（约 100 只手动 + 纳指100补全），参照 spec Section 3.1。每行用逗号分隔。

```yaml
# advisory/config/universe.yaml
core_pool:
  tech:
    - AAPL, MSFT, GOOGL, AMZN, META, NVDA, TSLA, AMD, INTC, AVGO
    - CRM, ADBE, ORCL, NOW, SNOW, PLTR, MU, MRVL, QCOM, AMAT
    - NFLX, UBER, SHOP, SQ, COIN, CRWD, PANW, ZS, DDOG, NET
  semiconductors:
    - ASML, LRCX, KLAC, ON, MPWR, MCHP, TXN, ADI, NXPI, SWKS
  healthcare:
    - UNH, JNJ, LLY, PFE, ABBV, MRK, TMO, ABT, DHR, BMY
    - ISRG, VRTX, REGN, GILD, AMGN, MDT, SYK, BDX, EW, ZTS
  financials:
    - JPM, BAC, GS, MS, V, MA, BRK B, C, WFC, AXP
    - SCHW, BLK, ICE, CME, SPGI, MCO, AON, MMC, TFC, USB
  consumer:
    - COST, WMT, HD, NKE, SBUX, MCD, PG, KO, PEP, DIS
    - LULU, TGT, LOW, AMZN, BKNG, MAR, HLT, CMG, YUM, ABNB
  energy:
    - XOM, CVX, COP, SLB, EOG, PXD, MPC, VLO, OXY, DVN
  industrials:
    - CAT, DE, UNP, HON, GE, BA, RTX, LMT, MMM, UPS
    - FDX, WM, RSG, ETN, ITW, EMR, ROK, CARR, OTIS, GD

nasdaq100_fill: true
```

- [ ] **Step 4: 写 strategies.yaml**

```yaml
# advisory/config/strategies.yaml
weights:
  trend_momentum: 0.30
  high52w_breakout: 0.25
  mean_reversion: 0.20
  fundamental_tech: 0.25

trend_momentum:
  ema_fast: 20
  ema_slow: 50
  ema_trend: 200
  adx_period: 14
  adx_min: 20
  adx_strong: 30
  pullback_pct: 0.03
  atr_period: 14
  tp_atr_mult: 3.0
  sl_atr_mult: 1.0
  max_hold_days: 40

high52w_breakout:
  high_52w_pct: 0.95
  near_high_pct: 0.98
  consolidation_days: 10
  volume_mult: 1.5
  atr_period: 14
  tp_atr_mult: 4.0
  sl_atr_mult: 0.5
  max_hold_days_no_new_high: 30

mean_reversion:
  rsi_period: 14
  rsi_oversold: 30
  rsi_extreme: 20
  bb_period: 20
  bb_std: 2
  sma200_period: 200
  volume_mult: 2.0
  atr_period: 14
  sl_atr_mult: 2.0
  max_hold_days: 10
  rsi_exit: 50

fundamental_tech:
  revenue_growth_min: 0.10
  roe_min: 0.15
  profit_margin_min: 0.10
  pe_max: 30
  market_cap_min: 20_000_000_000
  sma200_period: 200
  macd_fast: 12
  macd_slow: 26
  macd_signal: 9
  atr_period: 14
  tp_atr_mult: 3.0
  sl_atr_mult: 1.0
  max_hold_days: 60
```

- [ ] **Step 5: Commit**

```bash
git add advisory/ tests/advisory/
git commit -m "feat(advisory): scaffold directory structure and config files"
```

---

## Task 2: 数据库层 (portfolio_db.py)

**Files:**
- Create: `advisory/portfolio/portfolio_db.py`
- Create: `tests/advisory/conftest.py`
- Create: `tests/advisory/test_portfolio_db.py`

- [ ] **Step 1: 写 conftest.py（共享 fixtures）**

```python
# tests/advisory/conftest.py
import pytest
import sqlite3
import tempfile
import os

@pytest.fixture
def tmp_db_path(tmp_path):
    """返回临时 SQLite 数据库路径"""
    return str(tmp_path / "test_advisory.db")
```

- [ ] **Step 2: 写 test_portfolio_db.py 失败测试**

测试用例：
1. `test_init_creates_tables` — 初始化后 5 张表存在
2. `test_insert_and_get_position` — 插入一条持仓，查询回来字段正确
3. `test_update_position_shares` — TRIM 后 shares 减少
4. `test_insert_trade_log` — 记录交易日志
5. `test_insert_and_get_daily_equity` — 插入并查询净值
6. `test_insert_daily_scores` — 插入评分快照
7. `test_upsert_fundamentals` — 插入/更新基本面缓存
8. `test_cleanup_old_scores` — 清理超过 retention 天数的旧评分

```python
# tests/advisory/test_portfolio_db.py
from advisory.portfolio.portfolio_db import PortfolioDB

def test_init_creates_tables(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    tables = db.list_tables()
    assert set(tables) == {"positions", "daily_scores", "daily_equity", "trade_log", "fundamentals_cache"}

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
    assert pos["initial_shares"] == 20  # unchanged

def test_insert_trade_log(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.insert_trade_log(
        date="2026-03-20", symbol="AAPL", action="ENTRY",
        price=175.0, shares=100, strategy="trend_momentum", reason="signal"
    )
    logs = db.get_trade_log(symbol="AAPL")
    assert len(logs) == 1
    assert logs[0]["action"] == "ENTRY"

def test_insert_and_get_daily_equity(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.upsert_daily_equity(
        date="2026-03-20", total_equity=1005000,
        cash=800000, positions_value=205000,
        daily_pnl=5000, cumulative_pnl=5000
    )
    eq = db.get_daily_equity("2026-03-20")
    assert eq["total_equity"] == 1005000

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

def test_upsert_fundamentals(tmp_db_path):
    db = PortfolioDB(tmp_db_path)
    db.upsert_fundamentals("AAPL", {
        "market_cap": 2.8e12, "pe_ratio": 28.5, "ps_ratio": 7.2,
        "roe": 0.47, "revenue_growth": 0.08, "profit_margin": 0.26,
        "sector": "Technology", "industry": "Consumer Electronics"
    })
    f = db.get_fundamentals("AAPL")
    assert f["pe_ratio"] == 28.5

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
    scores = db.get_daily_scores("2025-01-01")
    assert len(scores) == 0
    scores = db.get_daily_scores("2026-03-20")
    assert len(scores) == 1
```

- [ ] **Step 3: 运行测试确认失败**

```bash
cd d:/Python_Projects/cc_quant_horse && python -m pytest tests/advisory/test_portfolio_db.py -v
```
Expected: FAIL（模块不存在）

- [ ] **Step 4: 实现 portfolio_db.py**

实现 `PortfolioDB` 类，使用 `sqlite3` 标准库：
- `__init__(self, db_path)` — 建表（IF NOT EXISTS）
- `list_tables()` → list[str]
- `insert_position(...)` → int (position_id)
- `get_open_positions()` → list[dict]
- `get_position(pos_id)` → dict
- `update_position_shares(pos_id, new_shares)`
- `close_position(pos_id, exit_date, exit_price, realized_pnl)`
- `insert_trade_log(...)`
- `get_trade_log(symbol=None, start_date=None, end_date=None)` → list[dict]
- `upsert_daily_equity(...)`
- `get_daily_equity(date)` → dict
- `get_equity_history(start_date=None, end_date=None)` → list[dict]
- `upsert_daily_score(...)`
- `get_daily_scores(date, symbol=None)` → list[dict]
- `cleanup_old_scores(retention_days)`
- `upsert_fundamentals(symbol, data_dict)`
- `get_fundamentals(symbol)` → dict | None
- `get_all_fundamentals()` → dict[str, dict]

所有 SQL 使用参数化查询防注入。建表 SQL 参照 spec Section 9。

- [ ] **Step 5: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_portfolio_db.py -v
```
Expected: 8 passed

- [ ] **Step 6: Commit**

```bash
git add advisory/portfolio/portfolio_db.py tests/advisory/
git commit -m "feat(advisory): implement portfolio database layer with full CRUD"
```

---

## Task 3: 仓位计算 (position_sizer.py)

**Files:**
- Create: `advisory/portfolio/position_sizer.py`
- Create: `tests/advisory/test_position_sizer.py`

- [ ] **Step 1: 写失败测试**

```python
# tests/advisory/test_position_sizer.py
from advisory.portfolio.position_sizer import PositionSizer

def test_basic_sizing():
    """1M账户, 1.5%风险, 入场100, 止损90 → risk=15000, risk/share=10 → shares=1500
       但 value=150000 > max_position(10%)=100000, 所以 cap 到 shares=1000"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=100.0, stop_loss=90.0)
    assert result["shares"] == 1000
    assert result["position_value"] == 100_000
    assert result["capped"] is True

def test_no_cap_needed():
    """1M账户, 1.5%风险, 入场500, 止损480 → risk/share=20 → shares=750
       value=375000 > cap 100000, so capped to 200 shares"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=500.0, stop_loss=480.0)
    assert result["shares"] == 200
    assert result["capped"] is True

def test_small_position_no_cap():
    """100K账户, 1.5%风险, 入场200, 止损190 → risk=1500, risk/share=10 → shares=150
       value=30000 < cap 10000... wait, 10% of 100K = 10000. value=30000 > 10000 → cap to 50"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=100_000, entry_price=200.0, stop_loss=195.0)
    # risk=1500, risk/share=5 → shares=300, value=60000 > 10000 → cap to 50
    assert result["shares"] == 50
    assert result["capped"] is True

def test_zero_risk_per_share():
    """entry == stop 时返回 shares=0"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=100.0, stop_loss=100.0)
    assert result["shares"] == 0

def test_negative_risk():
    """stop > entry 时返回 shares=0（无效信号）"""
    sizer = PositionSizer(risk_pct=0.015, max_position_pct=0.10)
    result = sizer.calculate(equity=1_000_000, entry_price=100.0, stop_loss=105.0)
    assert result["shares"] == 0
```

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_position_sizer.py -v
```

- [ ] **Step 3: 实现 position_sizer.py**

```python
# advisory/portfolio/position_sizer.py
import math

class PositionSizer:
    def __init__(self, risk_pct: float = 0.015, max_position_pct: float = 0.10):
        self.risk_pct = risk_pct
        self.max_position_pct = max_position_pct

    def calculate(self, equity: float, entry_price: float, stop_loss: float) -> dict:
        risk_per_share = entry_price - stop_loss
        if risk_per_share <= 0:
            return {"shares": 0, "position_value": 0, "risk_amount": 0, "capped": False}

        risk_budget = equity * self.risk_pct
        shares = math.floor(risk_budget / risk_per_share)
        position_value = shares * entry_price
        max_value = equity * self.max_position_pct
        capped = False

        if position_value > max_value:
            shares = math.floor(max_value / entry_price)
            position_value = shares * entry_price
            capped = True

        return {
            "shares": shares,
            "position_value": position_value,
            "risk_amount": shares * risk_per_share,
            "capped": capped,
        }
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_position_sizer.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/portfolio/position_sizer.py tests/advisory/test_position_sizer.py
git commit -m "feat(advisory): implement fixed-risk position sizer"
```

---

## Task 4: 虚拟持仓管理 (virtual_portfolio.py)

**Files:**
- Create: `advisory/portfolio/virtual_portfolio.py`
- Create: `tests/advisory/test_virtual_portfolio.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_open_position` — 开仓后 cash 减少，持仓数+1
2. `test_close_position` — 平仓后 cash 增加，realized_pnl 正确
3. `test_trim_position` — 减仓后 shares 减半，部分 PnL 实现
4. `test_max_positions_limit` — 超过 15 只拒绝开仓
5. `test_max_sector_limit` — 同行业超过 3 只拒绝开仓
6. `test_update_prices` — 更新价格后 unrealized_pnl 变化
7. `test_daily_check_stop_loss` — 价格触及止损标记 PENDING_CLOSE
8. `test_daily_check_take_profit` — 价格触及止盈标记 PENDING_CLOSE
9. `test_daily_check_breakeven_stop` — 盈利 > 2×ATR 时建议移动止损到成本价
10. `test_daily_check_trim_suggestion` — 盈利 > 3×ATR 时建议减半持仓
11. `test_daily_check_time_stop` — 持仓超过策略最大天数时提醒复查
12. `test_get_equity_snapshot` — 返回正确的净值快照

`VirtualPortfolio` 构造函数接受 `PortfolioDB` 实例和配置 dict。

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_virtual_portfolio.py -v
```

- [ ] **Step 3: 实现 virtual_portfolio.py**

关键方法：
- `__init__(self, db: PortfolioDB, config: dict)` — 加载配置和现有持仓
- `open_position(symbol, strategy, entry_price, stop_loss, take_profit, shares, sector, notes)` → bool
- `close_position(symbol, exit_price, reason)` → dict (realized_pnl)
- `trim_position(symbol, trim_shares, price)` → dict
- `update_prices(price_map: dict[str, float])` — 批量更新当前价格
- `daily_check()` → list[dict] — 返回需要行动的列表（止损/止盈/减仓建议）
- `get_equity_snapshot()` → dict — 返回 total_equity, cash, positions_value, daily_pnl
- `get_open_positions()` → list[dict]

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_virtual_portfolio.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/portfolio/virtual_portfolio.py tests/advisory/test_virtual_portfolio.py
git commit -m "feat(advisory): implement virtual portfolio with position management"
```

---

## Task 5: 核心股票池加载 (core_pool.py)

**Files:**
- Create: `advisory/universe/core_pool.py`
- Create: `tests/advisory/test_core_pool.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_load_from_yaml` — 从 YAML 加载，解析逗号分隔的符号
2. `test_symbol_normalization` — `BRK B` 转 yfinance 格式 `BRK-B`
3. `test_dedup` — 同一符号出现在多个行业中只保留一次
4. `test_nasdaq100_fill` — mock yfinance 返回 QQQ 持仓，补全后数量增加
5. `test_get_all_symbols` — 返回去重后的完整列表
6. `test_get_sector_map` — 返回 symbol → sector 映射

使用 `unittest.mock.patch` mock yfinance 调用。

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_core_pool.py -v
```

- [ ] **Step 3: 实现 core_pool.py**

关键逻辑：
- `load_universe(yaml_path)` → `UniverseResult(symbols, sector_map, source_map)`
- 解析 YAML 中每行逗号分隔的符号
- 符号规范化：`BRK B` → `BRK-B`（yfinance 格式）
- 若 `nasdaq100_fill: true`，调用 yfinance 获取 QQQ ETF 的持仓列表，合并去重
- 返回 sector_map（symbol → sector）和 source_map（symbol → "manual" | "nasdaq100"）

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_core_pool.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/universe/core_pool.py tests/advisory/test_core_pool.py
git commit -m "feat(advisory): implement core stock pool loader with nasdaq100 fill"
```

---

## Task 6: 基本面数据获取 (fundamentals.py)

**Files:**
- Create: `advisory/universe/fundamentals.py`
- Create: `tests/advisory/test_fundamentals.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_fetch_single` — mock yfinance.Ticker，返回正确字段
2. `test_fetch_batch` — 批量获取多只股票
3. `test_cache_hit` — 缓存未过期时不调用 yfinance
4. `test_cache_expired` — 缓存过期后重新获取
5. `test_fetch_failure_uses_cache` — yfinance 失败时返回缓存数据

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_fundamentals.py -v
```

- [ ] **Step 3: 实现 fundamentals.py**

```python
class FundamentalsProvider:
    def __init__(self, db: PortfolioDB, refresh_interval_days: int = 7):
        ...

    def get(self, symbol: str, force_refresh: bool = False) -> dict | None:
        """获取单只股票基本面，优先缓存"""
        ...

    def get_batch(self, symbols: list[str]) -> dict[str, dict]:
        """批量获取，过期的重新拉取"""
        ...

    def _fetch_from_yfinance(self, symbol: str) -> dict | None:
        """从 yfinance 获取基本面数据"""
        ticker = yf.Ticker(symbol)
        info = ticker.info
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
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_fundamentals.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/universe/fundamentals.py tests/advisory/test_fundamentals.py
git commit -m "feat(advisory): implement fundamentals provider with yfinance + cache"
```

---

## Task 7: 日线数据更新 (data_updater.py)

**Files:**
- Create: `advisory/universe/data_updater.py`
- Create: `tests/advisory/test_data_updater.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_download_single` — mock yfinance.download，返回 DataFrame 格式正确
2. `test_download_batch` — 批量下载 5 只，返回 dict[str, DataFrame]
3. `test_incremental_update` — 只下载缺失日期的数据
4. `test_failure_skips_symbol` — 单只失败不影响其他
5. `test_cache_to_db` — 下载后正确写入 SQLite

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_data_updater.py -v
```

- [ ] **Step 3: 实现 data_updater.py**

```python
class DataUpdater:
    def __init__(self, db_path: str, lookback_days: int = 365):
        ...

    def update(self, symbols: list[str]) -> dict[str, pd.DataFrame]:
        """批量更新日线数据，返回每只股票的 DataFrame"""
        ...

    def get_daily_bars(self, symbol: str, lookback_days: int = None) -> pd.DataFrame:
        """从 SQLite 读取已缓存的日线数据"""
        ...
```

使用 `yfinance.download(symbols, start, end, group_by="ticker")` 批量下载。数据存入 `data/db/advisory.db` 的 `price_{symbol}` 表中（或用统一的 `daily_prices` 表，以 symbol + date 为主键）。

建议使用统一表：
```sql
CREATE TABLE IF NOT EXISTS daily_prices (
    symbol TEXT NOT NULL,
    date TEXT NOT NULL,
    open REAL, high REAL, low REAL, close REAL, volume REAL,
    PRIMARY KEY (symbol, date)
);
```

在 `PortfolioDB.__init__` 中增加此表的建表语句。

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_data_updater.py -v
```

- [ ] **Step 5: 更新 portfolio_db.py 增加 daily_prices 表**

在 `PortfolioDB.__init__` 中增加 `daily_prices` 表的 CREATE TABLE。更新 `test_init_creates_tables` 测试预期表数为 6。

- [ ] **Step 6: 运行全部已有测试确认不 break**

```bash
python -m pytest tests/advisory/ -v
```

- [ ] **Step 7: Commit**

```bash
git add advisory/universe/data_updater.py advisory/portfolio/portfolio_db.py tests/advisory/
git commit -m "feat(advisory): implement yfinance daily data updater with SQLite cache"
```

---

## Task 8: 动态发现 (dynamic_scanner.py)

**Files:**
- Create: `advisory/universe/dynamic_scanner.py`
- Create: `tests/advisory/test_dynamic_scanner.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_rs_strength_detection` — 20日涨幅 > 2×SPY 的股票被发现
2. `test_volume_spike_detection` — 当日量 > 3×20日均量被发现
3. `test_new_high_detection` — 创60日新高且市值>10B被发现
4. `test_excludes_core_pool` — 核心池内的股票不出现在动态发现中
5. `test_marks_source_dynamic` — 结果标记 source="dynamic"

所有测试使用 mock DataFrame，不调用 yfinance。

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_dynamic_scanner.py -v
```

- [ ] **Step 3: 实现 dynamic_scanner.py**

```python
class DynamicScanner:
    def __init__(self, data_updater: DataUpdater):
        ...

    def scan(self, core_symbols: set[str], spy_data: pd.DataFrame) -> list[dict]:
        """扫描 S&P500+Nasdaq100 中非核心池股票，返回发现列表"""
        # 1. 获取扫描范围（yfinance 获取 SPY+QQQ 成分股列表）
        # 2. 排除 core_symbols
        # 3. 批量下载近 60 日日线数据
        # 4. 逐一检查 RS/量/新高条件
        # 5. 返回 [{symbol, reason, source: "dynamic", details}]
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_dynamic_scanner.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/universe/dynamic_scanner.py tests/advisory/test_dynamic_scanner.py
git commit -m "feat(advisory): implement dynamic stock scanner (RS/volume/new high)"
```

---

## Task 9: Scorer 基类 (base_scorer.py)

**Files:**
- Create: `advisory/scorers/base_scorer.py`

- [ ] **Step 1: 实现 base_scorer.py**

```python
# advisory/scorers/base_scorer.py
from __future__ import annotations
from abc import ABC, abstractmethod
from dataclasses import dataclass
import pandas as pd

@dataclass
class ScorerResult:
    symbol: str
    strategy: str
    score: float           # 0-100
    signal: str            # "BUY" | "HOLD" | "SELL" | "NEUTRAL"
    entry_price: float | None
    stop_loss: float | None
    take_profit: float | None
    confidence: float      # 0-1
    reason: str

class BaseScorer(ABC):
    def __init__(self, params: dict):
        self.params = params

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def score(self, symbol: str, daily_bars: pd.DataFrame,
              fundamentals: dict | None = None,
              market_regime: str | None = None) -> ScorerResult:
        """对单只股票评分。daily_bars 需包含 OHLCV 列，按日期升序。
        market_regime: 当前市场状态 (来自 data/market_regime.py)，
        如 "TRENDING_UP"/"RANGING"/"HIGH_VOL"/"PANIC" 等。"""
        ...

    def _neutral_result(self, symbol: str, reason: str = "") -> ScorerResult:
        return ScorerResult(
            symbol=symbol, strategy=self.name, score=0,
            signal="NEUTRAL", entry_price=None, stop_loss=None,
            take_profit=None, confidence=0, reason=reason
        )
```

- [ ] **Step 2: 写基本测试**

```python
# tests/advisory/test_base_scorer.py
import pytest
import pandas as pd
from advisory.scorers.base_scorer import BaseScorer, ScorerResult

def test_scorer_result_creation():
    r = ScorerResult(symbol="AAPL", strategy="test", score=75, signal="BUY",
                     entry_price=175, stop_loss=165, take_profit=195,
                     confidence=0.8, reason="test reason")
    assert r.score == 75
    assert r.signal == "BUY"

def test_cannot_instantiate_base():
    with pytest.raises(TypeError):
        BaseScorer(params={})

def test_neutral_result():
    class DummyScorer(BaseScorer):
        @property
        def name(self): return "dummy"
        def score(self, symbol, daily_bars, fundamentals=None, market_regime=None):
            return self._neutral_result(symbol, "no signal")
    s = DummyScorer(params={})
    r = s.score("AAPL", pd.DataFrame())
    assert r.score == 0
    assert r.signal == "NEUTRAL"
```

- [ ] **Step 3: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_base_scorer.py -v
```

- [ ] **Step 4: Commit**

```bash
git add advisory/scorers/base_scorer.py tests/advisory/test_base_scorer.py
git commit -m "feat(advisory): add BaseScorer ABC and ScorerResult dataclass"
```

---

## Task 10: 策略A — 趋势动量 Scorer

**Files:**
- Create: `advisory/scorers/trend_momentum.py`
- Create: `tests/advisory/test_trend_momentum.py`

- [ ] **Step 1: 写失败测试**

测试用例（使用构造好的 mock DataFrame）：
1. `test_bullish_alignment_scores_high` — EMA20>50>200 + ADX≥20 + 回踩 → score ≥ 60, signal=BUY
2. `test_bearish_scores_zero` — 价格 < EMA200，score 低，signal=NEUTRAL
3. `test_sell_signal_ema_cross` — EMA20 下穿 EMA50 → signal=SELL
4. `test_insufficient_data` — DataFrame < 200 行 → NEUTRAL
5. `test_entry_stop_take_profit` — 验证入场/止损/止盈价格计算正确

辅助函数：`make_trending_df(n_days, trend="up"|"down"|"flat")` 生成带趋势的 mock 日线数据。

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_trend_momentum.py -v
```

- [ ] **Step 3: 实现 trend_momentum.py**

实现 `TrendMomentumScorer(BaseScorer)`，计算逻辑参照 spec Section 4.2：
- 使用 pandas 计算 EMA(20), EMA(50), EMA(200), ADX(14), ATR(14)
- ADX 计算：使用经典 DI+/DI-/ADX 公式（纯 pandas 实现，不依赖 ta-lib）
- 评分规则严格按 spec 表格
- 出场信号检查：EMA20 下穿 EMA50, 价格跌破 EMA50 超 2 日

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_trend_momentum.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/scorers/trend_momentum.py tests/advisory/test_trend_momentum.py
git commit -m "feat(advisory): implement trend momentum scorer (EMA/ADX/pullback)"
```

---

## Task 11: 策略B — 52周新高突破 Scorer

**Files:**
- Create: `advisory/scorers/high52w_breakout.py`
- Create: `tests/advisory/test_high52w.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_near_high_with_consolidation` — 距52w高 <5% + 整理期 → score 高, BUY
2. `test_far_from_high` — 距52w高 >10% → score 低, NEUTRAL
3. `test_breakout_with_volume` — 突破+放量 → 额外加分
4. `test_sell_signal_fall_back` — 跌回整理区间 → SELL
5. `test_consolidation_detection` — 验证整理期（窄幅10日）检测

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_high52w.py -v
```

- [ ] **Step 3: 实现 high52w_breakout.py**

实现 `High52WBreakoutScorer(BaseScorer)`，参照 spec Section 4.3。整理期检测：最近 N 日的 high-low range < ATR × 0.5。

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_high52w.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/scorers/high52w_breakout.py tests/advisory/test_high52w.py
git commit -m "feat(advisory): implement 52-week high breakout scorer"
```

---

## Task 12: 策略C — 均值回归 Scorer

**Files:**
- Create: `advisory/scorers/mean_reversion.py`
- Create: `tests/advisory/test_mean_reversion.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_oversold_with_uptrend` — RSI≤30 + 布林下轨 + SMA200向上 → BUY
2. `test_oversold_in_downtrend` — RSI≤30 但 SMA200 向下 → NEUTRAL（不抄底）
3. `test_sell_signal_rsi_recovery` — RSI 回升到 50 → SELL
4. `test_extreme_oversold_bonus` — RSI≤20 额外加分
5. `test_volume_spike_bonus` — 量 > 2×均量加分
6. `test_crisis_regime_no_bonus` — market_regime="PANIC" 时不获得 +5 市场状态分

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_mean_reversion.py -v
```

- [ ] **Step 3: 实现 mean_reversion.py**

实现 `MeanReversionScorer(BaseScorer)`，参照 spec Section 4.4。RSI/布林带均用 pandas 实现。

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_mean_reversion.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/scorers/mean_reversion.py tests/advisory/test_mean_reversion.py
git commit -m "feat(advisory): implement mean reversion scorer (RSI/BB/SMA200)"
```

---

## Task 13: 策略D — 基本面+技术复合 Scorer

**Files:**
- Create: `advisory/scorers/fundamental_tech.py`
- Create: `tests/advisory/test_fundamental_tech.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_strong_fundamentals_and_tech` — 好基本面+技术面 → 高分 BUY
2. `test_good_fundamentals_bad_tech` — 好基本面但价格<SMA200 → 低技术分, NEUTRAL
3. `test_no_fundamentals` — fundamentals=None 时只算技术面（基本面分=0）
4. `test_macd_golden_cross` — MACD 金叉加分
5. `test_sell_below_sma200` — 持仓跌破 SMA200 超 5 日 → SELL

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_fundamental_tech.py -v
```

- [ ] **Step 3: 实现 fundamental_tech.py**

实现 `FundamentalTechScorer(BaseScorer)`，参照 spec Section 4.5。MACD 金叉检测：MACD线从下方穿越信号线。

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_fundamental_tech.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/scorers/fundamental_tech.py tests/advisory/test_fundamental_tech.py
git commit -m "feat(advisory): implement fundamental+technical composite scorer"
```

---

## Task 14: 综合排序引擎 (ranker.py)

**Files:**
- Create: `advisory/scorers/ranker.py`
- Create: `tests/advisory/test_ranker.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_composite_score_best_first` — `max(best*0.7, weighted_avg)` 计算正确：一只趋势强股（TM=90, others=0）→ composite = max(90*0.7, 90*0.3) = max(63, 27) = 63
2. `test_weighted_avg_wins` — 多策略均匀得分时 weighted_avg > best*0.7
3. `test_candidate_min_score` — composite < 60 且无单策略 BUY → 不入选
4. `test_single_strategy_strong_signal` — 某策略 score=75 + BUY，即使 composite < 60 也入选，标记"单策略推荐"
5. `test_max_5_candidates_per_day` — 超过 5 个候选时只返回 top 5
6. `test_max_3_per_sector` — 同行业超过 3 只时只保留前 3
7. `test_strong_recommend_label` — composite >= 80 或 single >= 85 标记"强烈推荐"
8. `test_signal_conflict_resolution` — 趋势 BUY + 均值回归 NEUTRAL → 以趋势（高分）为主
9. `test_conflict_flagged_in_result` — 冲突时 result 包含 `conflict=True` 标记

```python
# tests/advisory/test_ranker.py
from advisory.scorers.ranker import Ranker
from advisory.scorers.base_scorer import ScorerResult

def test_composite_score_best_first():
    weights = {"trend_momentum": 0.30, "high52w_breakout": 0.25,
               "mean_reversion": 0.20, "fundamental_tech": 0.25}
    ranker = Ranker(weights=weights, config={
        "min_composite_score": 60, "single_strategy_candidate": 70,
        "strong_recommend_composite": 80, "strong_recommend_single": 85,
        "max_daily_candidates": 5, "max_sector_positions": 3,
    })
    scores = {
        "AAPL": {
            "trend_momentum": ScorerResult("AAPL", "trend_momentum", 90, "BUY", 175, 165, 195, 0.9, "strong trend"),
            "high52w_breakout": ScorerResult("AAPL", "high52w_breakout", 0, "NEUTRAL", None, None, None, 0, ""),
            "mean_reversion": ScorerResult("AAPL", "mean_reversion", 0, "NEUTRAL", None, None, None, 0, ""),
            "fundamental_tech": ScorerResult("AAPL", "fundamental_tech", 0, "NEUTRAL", None, None, None, 0, ""),
        }
    }
    results = ranker.rank(scores, sector_map={"AAPL": "tech"})
    assert results[0]["composite_score"] == 63.0  # max(90*0.7, 90*0.3) = 63

def test_signal_conflict_resolution():
    weights = {"trend_momentum": 0.30, "high52w_breakout": 0.25,
               "mean_reversion": 0.20, "fundamental_tech": 0.25}
    ranker = Ranker(weights=weights, config={
        "min_composite_score": 60, "single_strategy_candidate": 70,
        "strong_recommend_composite": 80, "strong_recommend_single": 85,
        "max_daily_candidates": 5, "max_sector_positions": 3,
    })
    scores = {
        "MSFT": {
            "trend_momentum": ScorerResult("MSFT", "trend_momentum", 80, "BUY", 420, 408, 450, 0.8, "trend"),
            "high52w_breakout": ScorerResult("MSFT", "high52w_breakout", 30, "NEUTRAL", None, None, None, 0.2, ""),
            "mean_reversion": ScorerResult("MSFT", "mean_reversion", 10, "SELL", None, 400, None, 0.3, "oversold recovery"),
            "fundamental_tech": ScorerResult("MSFT", "fundamental_tech", 60, "HOLD", None, None, None, 0.5, ""),
        }
    }
    results = ranker.rank(scores, sector_map={"MSFT": "tech"})
    # 最高分策略 (trend_momentum=80) 的信号为主
    assert results[0]["primary_signal"] == "BUY"
    assert results[0]["primary_strategy"] == "trend_momentum"
    assert results[0]["entry_price"] == 420
    assert results[0]["conflict"] is True  # BUY vs SELL 冲突
```

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_ranker.py -v
```

- [ ] **Step 3: 实现 ranker.py**

```python
# advisory/scorers/ranker.py
class Ranker:
    def __init__(self, weights: dict[str, float], config: dict):
        self.weights = weights
        self.config = config

    def rank(self, all_scores: dict[str, dict[str, ScorerResult]],
             sector_map: dict[str, str]) -> list[dict]:
        """
        综合排序。
        all_scores: {symbol: {strategy_name: ScorerResult}}
        返回排序后的候选列表 [{symbol, composite_score, primary_signal, ...}]
        """
        candidates = []
        for symbol, strategy_scores in all_scores.items():
            result = self._compute_composite(symbol, strategy_scores)
            result["sector"] = sector_map.get(symbol, "unknown")
            if self._qualifies(result):
                candidates.append(result)

        # 按 composite_score 降序
        candidates.sort(key=lambda x: x["composite_score"], reverse=True)
        # 同行业最多 N 只
        candidates = self._enforce_sector_limit(candidates)
        # 最多 N 只
        return candidates[:self.config["max_daily_candidates"]]

    def _compute_composite(self, symbol, strategy_scores):
        """spec Section 5.2: max(best*0.7, weighted_avg)"""
        ...

    def _qualifies(self, result):
        """spec Section 5.3: composite>=60+有BUY, 或 单策略>=70+BUY"""
        ...

    def _detect_conflict(self, strategy_scores):
        """spec Section 5.4: 不同策略给出矛盾信号"""
        ...
```

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_ranker.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/scorers/ranker.py tests/advisory/test_ranker.py
git commit -m "feat(advisory): implement composite scoring ranker with conflict handling"
```

---

## Task 15: 每日报告生成 (daily_report.py)

**Files:**
- Create: `advisory/reports/daily_report.py`
- Create: `tests/advisory/test_daily_report.py`

- [ ] **Step 1: 写失败测试**

测试用例：
1. `test_terminal_report_format` — 输出包含 ACTION REQUIRED / NEW CANDIDATES / OPEN POSITIONS 区块
2. `test_html_report_generated` — 生成 HTML 文件到指定目录
3. `test_html_contains_sections` — HTML 包含 6 个必要段落
4. `test_empty_portfolio` — 无持仓时正常输出（不报错）
5. `test_no_candidates` — 无候选时显示"无新信号"

- [ ] **Step 2: 运行测试确认失败**

```bash
python -m pytest tests/advisory/test_daily_report.py -v
```

- [ ] **Step 3: 实现 daily_report.py**

```python
class DailyReporter:
    def __init__(self, output_dir: str):
        ...

    def generate(self, date: str, equity_snapshot: dict,
                 action_items: list[dict], candidates: list[dict],
                 open_positions: list[dict], dynamic_discoveries: list[dict],
                 market_regime: str) -> str:
        """生成终端摘要（返回字符串）+ HTML 文件"""
        terminal_text = self._format_terminal(...)
        self._generate_html(...)
        return terminal_text
```

HTML 使用 jinja2 模板，内嵌 CSS 样式。净值曲线使用 matplotlib 生成 base64 内嵌图片。

- [ ] **Step 4: 运行测试确认通过**

```bash
python -m pytest tests/advisory/test_daily_report.py -v
```

- [ ] **Step 5: Commit**

```bash
git add advisory/reports/daily_report.py tests/advisory/test_daily_report.py
git commit -m "feat(advisory): implement daily terminal + HTML report generator"
```

---

## Task 16: 每周复盘报告 (weekly_report.py)

**Files:**
- Create: `advisory/reports/weekly_report.py`

- [ ] **Step 1: 实现 weekly_report.py**

```python
class WeeklyReporter:
    def __init__(self, db: PortfolioDB, output_dir: str):
        ...

    def generate(self, week_start: str, week_end: str) -> str:
        """生成周报 HTML + 终端摘要"""
        # 1. 查询本周 trade_log (ENTRY/EXIT/TRIM)
        # 2. 计算各策略胜率、盈亏比
        # 3. 计算行业分布
        # 4. 净值 vs SPY 对比
        # 5. 即将触发信号的股票（score 55-65）
```

- [ ] **Step 2: 写测试验证输出格式**

```python
# tests/advisory/test_weekly_report.py
```

测试用例：
1. `test_weekly_with_trades` — 有交易记录时正确汇总
2. `test_weekly_no_trades` — 无交易记录时不报错
3. `test_strategy_performance_section` — 输出包含各策略胜率/盈亏比
4. `test_sector_distribution_section` — 输出包含行业分布
5. `test_watchlist_section` — score 55-65 的股票出现在"下周关注"中

- [ ] **Step 3: 运行测试确认通过**

```bash
python -m pytest tests/advisory/ -v -k "weekly"
```

- [ ] **Step 4: Commit**

```bash
git add advisory/reports/weekly_report.py tests/advisory/
git commit -m "feat(advisory): implement weekly performance review report"
```

---

## Task 17: 每日运行入口 (run_daily.py) — 集成

**Files:**
- Create: `advisory/run_daily.py`
- Create: `tests/advisory/test_run_daily.py`

- [ ] **Step 1: 实现 run_daily.py**

```python
# advisory/run_daily.py
"""
Advisory 每日运行入口

用法：
    python -m advisory.run_daily                              # 标准运行
    python -m advisory.run_daily --date 2026-03-20            # 指定日期
    python -m advisory.run_daily --confirm-entry MSFT --price 420.50
    python -m advisory.run_daily --confirm-close AAPL --price 168.50
    python -m advisory.run_daily --confirm-trim NVDA --shares 50 --price 950.00
"""
import argparse
import logging
import yaml
from datetime import date
from pathlib import Path

# ... 导入所有模块 ...

def setup_logging(run_date: str):
    """配置日志写入 logs/advisory_YYYY-MM-DD.log"""
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="[%(name)s] %(message)s",
        handlers=[
            logging.FileHandler(log_dir / f"advisory_{run_date}.log"),
            logging.StreamHandler(),
        ]
    )

def load_config():
    """加载 advisory 配置"""
    ...

def run_daily_scan(run_date: str, config: dict):
    """执行每日扫描全流程"""
    # 1. 加载股票池
    # 2. 更新价格数据
    # 3. 获取/刷新基本面数据
    # 4. 运行 4 个 Scorer
    # 5. 综合评分排序（spec Section 5.2 公式）
    # 6. 运行动态发现
    # 7. 检查现有持仓
    # 8. 更新净值
    # 9. 保存评分快照
    # 10. 生成报告
    ...

def handle_confirm_entry(symbol, price, config):
    """用户确认入场"""
    ...

def handle_confirm_close(symbol, price, config):
    """用户确认平仓"""
    ...

def handle_confirm_trim(symbol, shares, price, config):
    """用户确认减仓"""
    ...

def main():
    parser = argparse.ArgumentParser(description="Advisory daily scan")
    parser.add_argument("--date", type=str, default=None)
    parser.add_argument("--confirm-entry", type=str, default=None)
    parser.add_argument("--confirm-close", type=str, default=None)
    parser.add_argument("--confirm-trim", type=str, default=None)
    parser.add_argument("--price", type=float, default=None)
    parser.add_argument("--shares", type=int, default=None)
    args = parser.parse_args()

    config = load_config()
    # 路由到对应功能
    ...

if __name__ == "__main__":
    main()
```

- [ ] **Step 2: 写集成测试**

测试用例（全部 mock 外部依赖）：
1. `test_full_pipeline_mock` — mock yfinance + DB，验证全流程不报错，且生成报告
2. `test_confirm_entry` — 确认入场后 DB 中有新持仓
3. `test_confirm_close` — 确认平仓后持仓状态变 CLOSED
4. `test_confirm_trim` — 确认减仓后 shares 减少
5. `test_logging_to_file` — 运行后 `logs/advisory_YYYY-MM-DD.log` 文件存在且有内容
6. `test_single_stock_failure_continues` — 一只股票 yfinance 失败，其余正常完成
7. `test_html_failure_terminal_still_works` — HTML 生成失败时终端摘要仍正常输出
8. `test_dynamic_discovery_integration` — 动态发现结果出现在报告中

- [ ] **Step 3: 运行全量测试**

```bash
python -m pytest tests/advisory/ -v
```

- [ ] **Step 4: Commit**

```bash
git add advisory/run_daily.py tests/advisory/test_run_daily.py
git commit -m "feat(advisory): implement daily run entry point with CLI"
```

---

## Task 18: 每周运行入口 (run_weekly.py)

**Files:**
- Create: `advisory/run_weekly.py`

- [ ] **Step 1: 实现 run_weekly.py**

```python
# advisory/run_weekly.py
"""每周复盘入口"""
import argparse
from advisory.reports.weekly_report import WeeklyReporter
# ...

def main():
    parser = argparse.ArgumentParser(description="Advisory weekly review")
    parser.add_argument("--week", type=str, default=None,
                        help="Week start date (Monday), e.g. 2026-03-17")
    args = parser.parse_args()
    # 计算本周 Mon-Fri 范围，调用 WeeklyReporter
    ...
```

- [ ] **Step 2: 运行全量测试确认无 regression**

```bash
python -m pytest tests/advisory/ -v
```

- [ ] **Step 3: Commit**

```bash
git add advisory/run_weekly.py
git commit -m "feat(advisory): implement weekly review entry point"
```

---

## Task 19: 端到端验证

- [ ] **Step 1: 用少量股票真实运行测试**

```bash
# 先用 5 只股票做 smoke test（不 mock）
python -m advisory.run_daily --date 2026-03-21
```

验证：
- 终端输出格式正确
- HTML 文件生成在 `advisory/output/`
- `data/db/advisory.db` 中有数据

- [ ] **Step 2: 用完整股票池运行**

```bash
python -m advisory.run_daily
```

确认 150-200 只股票全部扫描完成，无异常。

- [ ] **Step 3: 验证 confirm 命令**

```bash
python -m advisory.run_daily --confirm-entry AAPL --price 175.50
python -m advisory.run_daily  # 再次运行，确认 AAPL 出现在持仓中
```

- [ ] **Step 4: 运行完整测试套件**

```bash
python -m pytest tests/advisory/ -v --tb=short
```

- [ ] **Step 5: 最终 Commit**

```bash
git add -A
git commit -m "feat(advisory): complete advisory system - end-to-end verified"
```

---

## 依赖安装提醒

在开始实施前确认以下依赖已安装：

```bash
pip install yfinance jinja2 matplotlib
```

如果 `requirements.txt` 中没有这些包，需要添加。
