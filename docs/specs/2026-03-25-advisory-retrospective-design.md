# Advisory 回顾反思 + 详细推荐理由 + 周报整合 — 设计文档

**日期**：2026-03-25
**状态**：待实现
**优先级**：P1（与 Paper Trading 稳定期并行）

---

## 背景与目标

Advisory 系统已完成 4 天核心开发，每日扫描、评分、虚拟持仓均正常运行。当前痛点：

1. **没有回顾反思**：昨天推荐了 NVDA，今天不知道"还要不要买"
2. **推荐理由模糊**："强烈推荐"不知道为什么强烈，"共振"不知道哪几个策略共振
3. **周报信息残缺**：pool_changes、评分动量已计算但未展示在周报中

---

## 范围

本次改动涉及 3 个独立功能，按优先级顺序实现：

| # | 功能 | 文件 |
|---|------|------|
| 1 | 回顾反思（Retrospective Review） | 新增 `advisory/reports/retrospective.py`，改 `daily_report.py`、`run_daily.py` |
| 2 | 详细推荐理由 | 改 `advisory/reports/daily_report.py` |
| 3 | 周报整合 | 改 `advisory/reports/weekly_report.py`、`advisory/run_weekly.py` |

---

## 功能 1：回顾反思

### 设计原则

- **信号 + 价格双重判断**（方案 C）：信号是否仍 BUY + 价格偏离推荐入场价多少
- **时间窗口**：回溯 1、2、3 个交易日（使用美股交易日，跳过周末+假日）
- **去重**：同一股票出现在多天 → 保留最近一天（days_ago=1 优先）

### 新文件：`advisory/reports/retrospective.py`

#### `RetrospectiveItem` 数据类

```python
@dataclass
class RetrospectiveItem:
    symbol: str
    days_ago: int           # 1、2 或 3（交易日）
    prior_date: str         # 实际日期，如 "2026-03-24"
    prior_entry: float      # 当时推荐入场价
    prior_stop: float       # 当时止损价
    prior_score: float      # 当时综合分（best_score of BUY strategy）
    prior_strategy: str     # 当时主推策略
    today_price: float      # 今日收盘价
    today_signal: str       # 今日最高分策略的信号
    today_score: float      # 今日最高分策略的分数
    price_change_pct: float # (today_price - prior_entry) / prior_entry * 100
    status: str             # 见状态枚举
    verdict: str            # 中文一句话判断
```

#### 状态判断优先链（严格按此 if/elif 顺序执行）

```
1. ENTERED  — 最优先：symbol 在 open_positions 中 → 直接标记，跳过所有后续判断
2. FLIPPED  — 今日 today_signal = "SELL"
3. STOPPED  — 今日 today_price < prior_stop（即使信号仍 BUY 也标记失效）
4. WEAKENED — 今日 today_signal = "NEUTRAL"
5. MISSED   — 今日涨幅 > 7%（today_price > prior_entry * 1.07）
6. CAUTION  — 今日涨幅 3%~7%（prior_entry * 1.03 < today_price ≤ prior_entry * 1.07）
7. VALID    — 兜底（含涨幅 < 3%、下跌场景）
```

#### 状态枚举

| status | 触发条件（优先级顺序） | verdict 示例 |
|--------|------|-------------|
| `ENTERED` | 虚拟组合已持仓 | "已持仓，继续跟踪止盈止损" |
| `FLIPPED` | 今日信号 = SELL | "信号翻转为SELL，立即放弃" |
| `STOPPED` | 今日价格 < prior_stop | "已跌破当时止损价，信号失效" |
| `WEAKENED` | 今日信号 = NEUTRAL | "信号减弱至NEUTRAL，放弃等待" |
| `MISSED` | 今日涨幅 > 7% | "涨幅{pct}%已超7%，错过最佳入场，放弃" |
| `CAUTION` | 今日涨幅 3%~7% | "涨幅{pct}%偏高，追高需谨慎" |
| `VALID` | 兜底 | "信号仍{signal}({score}分)，价格{pct}%，可考虑入场" |

**注**：价格下跌 < 5% 属于 `VALID`（更便宜），下跌 ≥ 5% 也属于 `VALID`（仍在止损以上，继续观察），两者 verdict 措辞略有区别。

#### `today_signal` / `today_score` 数据缺失处理

若 symbol 不在 `today_scores` 中（数据获取失败或已移出股票池）：
- `today_signal` = `"UNKNOWN"`，`today_score` = 0
- 状态判断跳过信号相关条件（FLIPPED/WEAKENED 不触发），仅凭价格判断（STOPPED/MISSED/CAUTION/VALID）

#### `RetrospectiveAnalyzer` 类

```python
class RetrospectiveAnalyzer:
    def __init__(self, db: PortfolioDB, config: dict):
        # config 包含 single_strategy_candidate(70)、min_composite_score(60)
        ...

    def analyze(
        self,
        run_date: str,
        today_prices: dict[str, float],
        today_scores: dict[str, dict],   # symbol -> strategy -> ScorerResult
        open_positions: list[dict],       # 虚拟组合当前持仓
    ) -> list[RetrospectiveItem]:
        ...
```

**内部流程**：
1. 计算 1、2、3 个交易日前的日期（`_get_prior_trading_dates(run_date, 3)`）
2. 对每个 prior_date 查 `db.get_daily_scores(prior_date)`
3. 从历史评分重建 BUY 候选：`signal=BUY AND score >= single_strategy_candidate(70)` 的 symbol
4. 取每个 symbol 在该日分数最高的 BUY 策略作为 `prior_strategy`、`prior_entry`、`prior_stop`
   - **NULL 降级**：若最高分 BUY 策略的 `entry_price` 为 NULL，尝试取其他有 `entry_price` 的 BUY 策略
   - 若所有 BUY 策略均无 `entry_price`，该 symbol 跳过（无法计算价格偏离，不纳入回顾列表）
   - `prior_stop` 同理：为 NULL 时设为 `prior_entry * 0.95` 作为兜底止损
5. 按 days_ago 去重（days_ago=1 优先）
6. 将在 `open_positions` 中的 symbol 状态预设为 ENTERED（仍出现在回顾列表，显示 `●` 图标），跳过后续状态判断
7. 对每个候选计算 `price_change_pct` 和 `status`（按优先链顺序）

#### 交易日计算

使用 `pandas.bdate_range` 生成业务日期序列，近似美股交易日（不处理美股节假日，误差极小，可后续扩展）：

```python
from pandas.tseries.offsets import BDay
prior_date = (pd.Timestamp(run_date) - BDay(n)).strftime("%Y-%m-%d")
```

### 展示：终端新增板块（在 ACTION REQUIRED 之后、NEW CANDIDATES 之前）

```
【回顾反思 — 未买入候选追踪】
  ✓ NVDA  [1日前 $890→$903 +1.5%] 仍有效 — 今日TM仍BUY(91分)，可考虑入场
  ⚠ MSFT  [1日前 $420→$452 +7.6%] 已错过 — 涨幅过大，放弃等待
  ✗ AAPL  [2日前 $168→$172 +2.4%] 信号减弱 — 今日变NEUTRAL，放弃
  ⚡ META  [3日前 $580→$545 -6.0%] 信号翻转 — 今日变SELL，立即放弃
  （无未解决候选）                  ← 无数据时的默认提示
```

图标含义：`✓` VALID、`~` CAUTION（谨慎）、`⚠` MISSED/STOPPED、`✗` WEAKENED、`⚡` FLIPPED、`●` ENTERED

### `DailyReporter.generate()` 签名变更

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
    retrospective_items: list = None,   # 新增，默认 None（向后兼容）
) -> str:
```

HTML 报告同步新增"回顾反思"表格，位置在 ACTION REQUIRED 之后。

---

## 功能 2：详细推荐理由

### 改动范围

仅改 `DailyReporter._format_terminal()` 和 `_build_html()` 中候选区渲染逻辑，**不改数据流**（数据已在 `candidates[i]["strategy_details"]` 和 `reason` 字段中）。

### 策略缩写映射

```python
STRATEGY_ABBR = {
    "trend_momentum":   "TM",
    "high52w_breakout": "H52W",
    "mean_reversion":   "MR",
    "fundamental_tech": "FT",
}
```

### 展示规则

**强烈推荐**（composite >= 80 或 best_score >= 85）：
- 第一行：`★ SYMBOL [综合X分] 强烈推荐 — {触发条件说明}`
- 触发条件说明：`"综合分{composite}≥80"` 或 `"单策略{ABBR}={score}≥85"`
- 后续行：所有 BUY 策略各占一行：`  {ABBR}({score}) BUY: {reason}`
- 共振行（buy_count >= 2）：`  ★★ 共振：{策略列表} 同时看好`

**共振候选**（buy_count >= 2，但 composite < 80）：
- 第一行：`◆ SYMBOL [综合X分] 共振推荐 — {ABBR1}+{ABBR2} 同时BUY`
- 后续行：每个 BUY 策略：`  {ABBR}({score}) BUY: {reason}`

**普通候选**（单策略）：
- 第一行：`● SYMBOL [综合X分] 候选`
- 第二行：`  {ABBR}({score}) BUY: {reason}`

**所有候选均追加**：
```
  入场: $X.XX  止损: $X.XX  止盈: $X.XX
```

### 终端示例

```
【NEW CANDIDATES】

★ NVDA  [综合93分]  强烈推荐 — 单策略TM=88≥85
  TM(88) BUY: ADX=32超阈值, 价格突破20日高点, EMA多头排列
  H52W(75) BUY: 距52周高点1.2%
  ★★ 共振：TM + H52W 同时看好
  入场: $890.00  止损: $850.00  止盈: $1050.00

◆ AMD   [综合72分]  共振推荐 — TM+MR 同时BUY
  TM(74) BUY: ADX=25, EMA金叉
  MR(68) BUY: RSI(2)=8超卖反弹
  入场: $155.00  止损: $148.00  止盈: $170.00

● TSLA  [综合65分]  候选
  TM(65) BUY: ADX=22, 价格站上SMA50
  入场: $280.00  止损: $265.00  止盈: $310.00
```

---

## 功能 3：周报整合

### 新增板块

**板块一：股票池变动建议**

数据来源：`pool_changes`（`PoolManager.evaluate_removals/additions()` 返回值），由 `run_weekly.py` 计算后传入。

```python
# weekly_report.py generate() 新增参数
def generate(
    self,
    week_start: str,
    week_end: str,
    pool_changes: list[dict] = None,   # 新增
) -> str:
```

**板块二：评分动量**

数据来源：直接在 `WeeklyReporter` 内调用 `run_score_analysis` 的 `analyze_rising()` 和 `analyze_consecutive_buy()`，用本周日期范围的数据。

### `run_weekly.py` 变更

```python
# 新增 PoolManager 调用（不需要额外下载行情）
from advisory.universe.pool_manager import PoolManager
pool_cfg = settings.get("pool_management", {})
pm = PoolManager(db, pool_cfg)
# evaluate_removals 的 spy_data 参数在当前实现中未使用，传空 DataFrame 安全
pool_changes = pm.evaluate_removals(symbols, pd.DataFrame()) + pm.evaluate_additions()

reporter.generate(week_start, week_end, pool_changes=pool_changes)
```

**注**：`run_weekly.py` 已有 `symbols`（从 `load_universe` 获取），`PoolManager.evaluate_removals()` 当前实现不使用 `spy_data` 参数，因此无需引入数据下载步骤。

### 终端展示示例（新增两节）

```
【股票池变动建议】
  ⚠ SQ     → 观察期（90天无BUY信号）
  ⚠ CRCL   → 候选淘汰（180天无BUY）
  ✚ HOOD   → 建议纳入观察（3次被动态发现）
  （暂无建议）     ← 数据不足时

【评分动量 — 本周表现】
  ▲ NVDA   斜率 +4.2/天  62→83分（+21分）
  ▲ TSM    斜率 +2.1/天  55→66分（+11分）
  连续BUY：AAPL TM×4天  |  AMD H52W×3天
  （数据积累中，需至少3个交易日）  ← 数据不足时
```

---

## 测试计划

| 测试 | 文件 | 覆盖点 |
|------|------|--------|
| `test_retrospective.py` | `tests/advisory/` | 6种status判断、去重逻辑、交易日计算 |
| `test_daily_report_reasons.py` | 扩展现有 | 强烈推荐/共振/普通三种格式化 |
| `test_weekly_report_extended.py` | 扩展现有 | pool_changes为空/有数据两种情况 |
| `test_run_daily_degradation.py` | `tests/advisory/` | mock `RetrospectiveAnalyzer.analyze()` 抛异常时 run_daily_scan 仍正常完成，报告回顾板块显示降级提示 |

---

## 文件变更清单

| 操作 | 文件 |
|------|------|
| **新增** | `advisory/reports/retrospective.py` |
| **新增** | `tests/advisory/test_retrospective.py` |
| **修改** | `advisory/reports/daily_report.py` |
| **修改** | `advisory/run_daily.py` |
| **修改** | `advisory/reports/weekly_report.py`（含修复 `_get_watchlist()` 中 `composite_score` → `score` 字段名错误） |
| **修改** | `advisory/run_weekly.py` |

---

## 约束

- `retrospective.py` 不 import `ib_insync`（符合架构规则）
- `run_daily.py` 调用 `RetrospectiveAnalyzer` 必须在 `run_daily_scan()` 内，错误时优雅降级（try/except，不中断扫描主流程）
- `DailyReporter.generate()` 新增参数用默认值 `None` 保持向后兼容，已有测试不需要改
