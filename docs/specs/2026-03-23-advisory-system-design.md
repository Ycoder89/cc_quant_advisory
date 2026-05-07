# Advisory System — 个股长期策略库设计文档

> 日期：2026-03-23
> 状态：待审批

---

## 1. 目标与约束

### 目标

建立一个独立的个股长期策略库，每日收盘后运行一次，从 150-200 只候选股中筛选合格标的，提供：

- 新开仓建议（含建议价位和止损位）
- 现有持仓管理信号（减仓/止损/止盈）
- 每周自动绩效复盘

### 约束

- **不连接 IB 下单**：纯建议系统，指导用户的手工账户
- **虚拟账户**：$1,000,000 USD，用于仓位计算和绩效追踪
- **项目位置**：`advisory/` 模块，位于现有 `cc_quant_horse` 项目内
- **数据源**：yfinance 日线数据（主要）+ IB 行情（可选补充）+ yfinance 基本面。日线级别数据优先使用 yfinance（无频率限制、无需 IB 连接），仅在需要盘中数据或更精确的 OHLCV 时才通过 IB 获取。
- **IB 降级方案**：若 IB 不可用，系统使用 yfinance 获取全部价格数据，功能不受影响。IB 仅作为可选的数据质量增强。
- **运行频率**：每日收盘后（ET 16:30+）批量运行，每周生成周报

---

## 2. 目录结构

```
advisory/
├── __init__.py
├── config/
│   ├── universe.yaml            # 核心股票池定义
│   ├── strategies.yaml          # 4策略参数
│   └── advisory_settings.yaml   # 系统配置
├── universe/
│   ├── __init__.py
│   ├── core_pool.py             # 核心池加载 + 纳指100补全
│   ├── dynamic_scanner.py       # 动态发现（RS/量/新高）
│   └── fundamentals.py          # yfinance 基本面获取与缓存
├── scorers/
│   ├── __init__.py
│   ├── base_scorer.py           # Scorer 抽象基类
│   ├── trend_momentum.py        # 策略A：趋势动量
│   ├── high52w_breakout.py      # 策略B：52周新高突破
│   ├── mean_reversion.py        # 策略C：均值回归
│   └── fundamental_tech.py      # 策略D：基本面+技术复合
├── portfolio/
│   ├── __init__.py
│   ├── virtual_portfolio.py     # 虚拟持仓管理
│   ├── position_sizer.py        # 固定风险仓位计算
│   └── portfolio_db.py          # SQLite 持久化
├── reports/
│   ├── __init__.py
│   ├── daily_report.py          # 每日终端摘要 + HTML
│   └── weekly_report.py         # 每周绩效周报
├── run_daily.py                 # 每日运行入口
└── run_weekly.py                # 每周复盘入口
```

### 复用现有模块（只读引用）

- `data/market_regime.py` — 市场状态判断
- `core/events.py` — `Bar` 数据结构（仅做参考，advisory 内部使用 DataFrame 批量计算）
- `config/settings.yaml` — IB 连接配置（可选，仅 IB 数据源启用时需要）

### 设计偏离说明

Advisory 系统是批处理模块，策略评分基于 `pd.DataFrame` 批量计算，不使用 `core/events.py` 中的 `Bar` 逐条传递。这与主系统"禁止直接传递 DataFrame"的规则不同，但此处 DataFrame 批量操作比逐 Bar 遍历效率高数十倍，且 advisory 完全独立于实时事件流。

---

## 3. 股票池管理 (universe/)

### 3.1 核心池 (core_pool.py + universe.yaml)

手动维护约 150-200 只候选股，按行业分组：

```yaml
# advisory/config/universe.yaml
core_pool:
  tech:
    - AAPL, MSFT, GOOGL, AMZN, META, NVDA, TSLA, AMD, INTC, AVGO
    - CRM, ADBE, ORCL, NOW, SNOW, PLTR, MU, MRVL, QCOM, AMAT
  healthcare:
    - UNH, JNJ, LLY, PFE, ABBV, MRK, TMO, ABT, DHR, BMY
  financials:
    - JPM, BAC, GS, MS, V, MA, BRK B, C, WFC, AXP
  consumer:
    - COST, WMT, HD, NKE, SBUX, MCD, PG, KO, PEP, DIS
  energy:
    - XOM, CVX, COP, SLB, EOG, PXD, MPC, VLO, OXY, DVN
  industrials:
    - CAT, DE, UNP, HON, GE, BA, RTX, LMT, MMM, UPS

nasdaq100_fill: true  # 自动补全纳指100中未列入的成分股
```

`core_pool.py` 在启动时：

1. 读取 `universe.yaml` 中所有手动股票
2. 处理特殊符号（如 `BRK B` → IB 格式 / yfinance 格式 `BRK-B` 自动映射）
3. 若 `nasdaq100_fill: true`，通过 yfinance 获取 QQQ 持仓列表
4. 合并去重，返回最终候选池

### 3.2 动态发现 (dynamic_scanner.py)

每日额外扫描核心池外的机会。

**扫描范围**：S&P 500 + 纳指 100 成分股中不在核心池内的股票（约 300-400 只增量）。通过 yfinance 批量获取日线数据，不依赖 IB。

**发现条件**（满足任一）：

1. **RS 相对强度**：过去 20 日涨幅 > SPY 涨幅 × 2
2. **成交量异动**：当日成交量 > 20 日均量 × 3
3. **新高突破**：创 60 日新高，且市值 > $10B

动态发现的股票标记 `source: "dynamic"`，仅在报告中展示提醒，不自动纳入持仓。用户手动确认后才加入核心池。

### 3.3 基本面数据 (fundamentals.py)

通过 yfinance 获取并缓存到 `data/db/advisory.db`：

| 字段                | 说明     | 更新频率 |
| ----------------- | ------ | ---- |
| market_cap        | 市值     | 每周   |
| pe_ratio          | 市盈率    | 每周   |
| ps_ratio          | 市销率    | 每周   |
| roe               | 净资产收益率 | 每周   |
| revenue_growth    | 营收增速   | 每周   |
| profit_margin     | 利润率    | 每周   |
| sector / industry | 行业分类   | 首次获取 |

价格数据（日线 OHLCV）每日更新。

---

## 4. 策略评分系统 (scorers/)

### 4.1 Scorer 基类

```python
class BaseScorer(ABC):
    """策略评分基类"""

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    def score(self, symbol: str, daily_bars: pd.DataFrame,
              fundamentals: dict | None = None) -> ScorerResult: ...

@dataclass
class ScorerResult:
    symbol: str
    strategy: str          # scorer name
    score: float           # 0-100, 越高越好
    signal: str            # "BUY" | "HOLD" | "SELL" | "NEUTRAL"
    entry_price: float | None    # 建议入场价
    stop_loss: float | None      # 建议止损价
    take_profit: float | None    # 建议止盈价
    confidence: float      # 0-1, 信号置信度
    reason: str            # 可读的理由说明
```

每个 Scorer 接收一只股票的日线 DataFrame + 基本面数据，返回评分结果。所有计算基于 pandas 批量操作。

### 4.2 策略A：趋势动量 (trend_momentum.py)

**逻辑**（日线级别，借鉴现有 TrendMomentum 思路）：

- EMA(20) > EMA(50) > EMA(200)：多头排列
- ADX(14) ≥ 20：趋势存在
- 价格回踩 EMA(20) 附近（距 EMA20 在 0-3% 内）：入场时机

**评分规则**：
| 条件 | 分数 |
|------|------|
| EMA 多头排列 | +30 |
| ADX ≥ 20 | +20 |
| ADX ≥ 30（强趋势） | +10（额外） |
| 回踩 EMA20 (0-3%) | +25 |
| 成交量 > 20日均量 | +10 |
| 50日涨幅 > 0 | +5 |

**入场价**：当前 EMA(20) 附近
**止损**：EMA(50) 下方 1×ATR(14)
**止盈**：入场价 + 3×ATR(14)

**持仓出场信号**：

- EMA(20) 下穿 EMA(50) → SELL
- 价格跌破 EMA(50) 超过 2 日 → SELL
- 持仓超过 40 个交易日 → 时间止损 SELL

### 4.3 策略B：52周新高突破 (high52w_breakout.py)

**逻辑**：

- 价格在 52 周高点的 95-100% 区间
- 突破前整理期 ≥ 10 个交易日（窄幅整理）
- 突破日成交量 > 20 日均量 × 1.5

**评分规则**：
| 条件 | 分数 |
|------|------|
| 距52周高点 ≤ 5% | +30 |
| 距52周高点 ≤ 2%（即将突破）| +15（额外） |
| 整理期 ≥ 10日 | +20 |
| 突破量 > 1.5×均量 | +15 |
| 50日均线 > 200日均线 | +10 |
| RS vs SPY > 1.0 | +10 |

**入场价**：52 周高点（突破确认）
**止损**：整理区间低点下方 0.5×ATR
**止盈**：入场价 + 4×ATR

**持仓出场信号**：

- 跌回整理区间下方 → SELL
- 持仓超过 30 个交易日无新高 → 时间止损 SELL

### 4.4 策略C：均值回归 (mean_reversion.py)

**逻辑**：

- RSI(14) ≤ 30：超卖
- 价格触及或低于布林带下轨 (20,2)
- 200日均线仍向上（不抄底下跌趋势）
- 成交量放大（恐慌抛售特征）

**评分规则**：
| 条件 | 分数 |
|------|------|
| RSI ≤ 30 | +25 |
| RSI ≤ 20（极度超卖）| +10（额外） |
| 价格 ≤ 布林带下轨 | +25 |
| 200日均线向上 | +15 |
| 当日量 > 2×均量 | +10 |
| 距200日均线 ≤ 10% | +10 |
| 市场状态非 CRISIS | +5 |

**入场价**：布林带下轨附近
**止损**：入场价下方 2×ATR
**止盈**：布林带中轨（20日均线）

**持仓出场信号**：

- RSI 回升至 50 以上 → SELL（获利）
- 价格回到布林带中轨 → SELL（获利）
- 持仓超过 10 个交易日未反弹 → 时间止损 SELL

### 4.5 策略D：基本面+技术复合 (fundamental_tech.py)

**逻辑**（两步）：

**第一步 — 基本面筛选**（分数 0-50）：
| 条件 | 分数 |
|------|------|
| 营收增速 > 10% | +15 |
| ROE > 15% | +10 |
| 利润率 > 10% | +10 |
| PE < 30（合理估值）| +10 |
| 市值 > $20B | +5 |

**第二步 — 技术面择时**（分数 0-50）：
| 条件 | 分数 |
|------|------|
| 价格 > 200日均线 | +15 |
| MACD 金叉（或即将金叉）| +15 |
| 成交量趋势向上 | +10 |
| 近20日相对强度 > SPY | +10 |

**入场价**：当前价格（基本面+技术面双重确认时直接入场）
**止损**：200 日均线下方 1×ATR
**止盈**：入场价 + 3×ATR

**持仓出场信号**：

- 价格跌破 200 日均线超过 5 日 → SELL
- 季度财报后基本面恶化（营收增速转负）→ 标记复查
- 持仓超过 60 个交易日 → 触发复查（不自动卖出，但在报告中提醒）

---

## 5. 综合排序与候选输出

每日运行后，所有股票在 4 个策略下各获得一个分数。综合排序规则：

### 5.1 策略权重

```yaml
# advisory/config/strategies.yaml
weights:
  trend_momentum: 0.30
  high52w_breakout: 0.25
  mean_reversion: 0.20
  fundamental_tech: 0.25
```

### 5.2 综合评分

采用**最佳策略优先**模式，而非简单加权平均（避免互斥策略相互稀释）：

```
best_score = max(各策略得分)
weighted_avg = Σ (strategy_weight × strategy_score)
composite_score = max(best_score × 0.7, weighted_avg)
```

这样一只强趋势股不会因为均值回归评分低而被拉低总分。

### 5.3 候选输出规则

1. **新开仓候选**：`composite_score ≥ 60` 且至少有一个策略给出 `signal=BUY`
2. **强烈推荐**：`composite_score ≥ 80` 或任一策略 `score ≥ 85`
3. **单策略强信号**：任一策略 `score ≥ 70` 且 `signal=BUY`，即使 composite < 60 也纳入候选（标记为"单策略推荐"）
4. **每日最多推荐 5 只新标的**（按 composite_score 降序）
5. **同行业最多 3 只**（避免过度集中）

### 5.4 信号冲突处理

当同一股票在不同策略中给出矛盾信号（如趋势动量 BUY，均值回归 NEUTRAL）：

- 以得分最高的策略信号为主，该策略的 entry/stop/target 作为建议值
- 在报告中标注冲突，供用户自行判断

---

## 6. 虚拟持仓管理 (portfolio/)

### 6.1 VirtualPortfolio

管理虚拟持仓状态，不连接任何经纪商：

```python
@dataclass
class VirtualPosition:
    symbol: str
    strategy: str           # 哪个策略触发的
    entry_date: date
    entry_price: float
    initial_shares: int     # 原始仓位（不变，用于绩效计算）
    shares: int             # 当前剩余仓位（TRIM后减少）
    stop_loss: float
    take_profit: float
    current_price: float    # 每日更新
    unrealized_pnl: float
    status: str             # "OPEN" | "PENDING_CLOSE" | "CLOSED"
    notes: str              # 开仓理由
```

### 6.2 仓位计算 (position_sizer.py)

固定风险模型：

```
risk_per_trade = account_equity × risk_pct  (默认 1.5%)
risk_per_share = entry_price - stop_loss
shares = floor(risk_per_trade / risk_per_share)
position_value = shares × entry_price
max_position_pct = 10%  (单只最大占比)
```

如果 `position_value > account_equity × max_position_pct`，则缩减 shares。

### 6.3 每日持仓检查

每日运行时对所有 OPEN 持仓进行检查：

| 检查项          | 动作                       |
| ------------ | ------------------------ |
| 价格触及止损       | 标记 PENDING_CLOSE，报告中高亮提醒 |
| 价格触及止盈       | 标记 PENDING_CLOSE，建议减半或全平 |
| 策略给出 SELL 信号 | 标记 PENDING_CLOSE         |
| 持仓达到时间止损     | 报告中提醒复查                  |
| 盈利 > 2×ATR   | 建议移动止损到成本价（保本）           |
| 盈利 > 3×ATR   | 建议减半持仓                   |

**TRIM（减仓）处理**：执行 TRIM 时，修改 `shares` 字段（减半），同时在 `trade_log` 表记录一条 `action=TRIM` 记录。`initial_shares` 保持不变，用于最终绩效计算。

注意：系统只给出建议和提醒，标记为 PENDING_CLOSE。实际平仓需要用户在手工账户操作后，通过命令确认：

```bash
python advisory/run_daily.py --confirm-close AAPL --price 168.50
python advisory/run_daily.py --confirm-entry MSFT --price 420.50
python advisory/run_daily.py --confirm-trim NVDA --shares 50 --price 950.00
```

### 6.4 持久化 (portfolio_db.py)

SQLite 数据库：`data/db/advisory.db`

| 表名                 | 内容        |
| ------------------ | --------- |
| positions          | 当前和历史持仓记录 |
| daily_scores       | 每日策略评分快照  |
| daily_equity       | 每日净值曲线    |
| trade_log          | 所有开仓/平仓记录 |
| fundamentals_cache | 基本面数据缓存   |

---

## 7. 报告系统 (reports/)

### 7.1 每日终端摘要

运行后在终端输出：

```
═══════════════════════════════════════════════════════════
  Advisory Daily Report — 2026-03-24 (Mon)
  Account: $1,012,340 (+1.23%)  Positions: 8/15
═══════════════════════════════════════════════════════════

⚠ ACTION REQUIRED:
  SELL  AAPL   触及止损 $168.50 (损 -$1,240)    [TrendMomentum]
  TRIM  NVDA   盈利 > 3×ATR, 建议减半           [High52W]

★ NEW CANDIDATES (Top 5):
  #1  MSFT   Score: 87  Entry: $422  Stop: $408  [FundTech+Trend]
  #2  COST   Score: 82  Entry: $915  Stop: $890  [TrendMomentum]
  #3  LLY    Score: 78  Entry: $780  Stop: $752  [High52W]

📊 OPEN POSITIONS:
  NVDA   +12.3%  42d  ↑ 移动止损至 $920       [High52W]
  AMD    +5.1%   18d  正常持有                 [TrendMomentum]
  META   -1.2%   3d   观察中                   [FundTech]
  ...

🔍 DYNAMIC DISCOVERIES:
  DASH   RS突破, 量3.2×  (非核心池, 仅提醒)

═══════════════════════════════════════════════════════════
  HTML详细报告: reports/2026-03-24_daily.html
═══════════════════════════════════════════════════════════
```

### 7.2 HTML 每日报告

生成到 `advisory/output/YYYY-MM-DD_daily.html`，内容包含：

1. **账户总览**：净值曲线图（最近30日）、当日盈亏
2. **需要行动的持仓**：止损/止盈/减仓的详细说明和理由
3. **新候选标的**：完整评分明细（4策略各自得分）、技术图形描述
4. **现有持仓状态**：每只持仓的盈亏、持仓天数、当前策略信号
5. **动态发现**：核心池外的异动股票
6. **市场状态**：大盘（SPY）趋势、VIX 水平、市场 regime

使用 Python 内置 `string.Template` 或 `jinja2` 生成 HTML，内嵌简单 CSS，无需 JavaScript 框架。

### 7.3 每周复盘报告

每周五收盘后（或周末手动运行 `run_weekly.py`）生成：

1. **本周交易汇总**：新开仓/平仓列表、每笔盈亏
2. **策略绩效对比**：4 个策略各自的胜率、盈亏比、贡献
3. **持仓组合分析**：行业分布、单只集中度、总风险敞口
4. **净值曲线**：周度净值 vs SPY 对比
5. **下周关注**：即将触发信号的股票（score 在 55-65 区间）

---

## 8. 运行入口

### 8.1 每日运行 (run_daily.py)

```bash
# 标准每日运行（收盘后）
python advisory/run_daily.py

# 指定日期回补（补跑某天）
python advisory/run_daily.py --date 2026-03-20

# 确认操作
python advisory/run_daily.py --confirm-entry MSFT --price 420.50
python advisory/run_daily.py --confirm-close AAPL --price 168.50
```

**运行流程**：

1. 加载股票池（核心池 + 纳指100补全）
2. 更新价格数据（优先 yfinance 批量下载，失败时回退 IB）
3. 运行 4 个 Scorer 对所有候选股评分
4. 运行动态发现扫描
5. 检查现有持仓状态
6. 更新虚拟组合净值
7. 生成终端摘要 + HTML 报告

### 8.2 每周运行 (run_weekly.py)

```bash
# 生成本周周报
python advisory/run_weekly.py

# 指定周区间
python advisory/run_weekly.py --week 2026-03-17
```

### 8.3 配置文件

```yaml
# advisory/config/advisory_settings.yaml
account:
  initial_equity: 1000000
  currency: "USD"

risk:
  risk_per_trade: 0.015      # 1.5% 每笔风险（高于主系统的0.5%/1.0%，因长期持仓止损更宽，且为虚拟组合）
  max_position_pct: 0.10     # 单只最大 10%
  max_positions: 15           # 最多 15 只
  max_sector_positions: 3     # 同行业最多 3 只
  max_daily_candidates: 5     # 每日最多推荐 5 只

scoring:
  min_composite_score: 60     # 最低综合分
  strong_recommend_threshold: 85  # 单策略"强烈推荐"标签阈值（区别于候选入选阈值70）

report:
  output_dir: "advisory/output"
  terminal_width: 60

data:
  lookback_days: 365          # 日线回溯天数
  fundamental_refresh: "weekly"
  score_retention_days: 180   # 评分数据保留天数
  primary_source: "yfinance"  # 主数据源（yfinance | ib）
  ib_fallback: true           # yfinance 失败时尝试 IB
```

---

## 9. 数据库 Schema

所有数据存储在 `data/db/advisory.db`：

```sql
-- 持仓记录
CREATE TABLE positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    strategy TEXT NOT NULL,
    entry_date TEXT NOT NULL,
    entry_price REAL NOT NULL,
    initial_shares INTEGER NOT NULL,
    shares INTEGER NOT NULL,
    stop_loss REAL NOT NULL,
    take_profit REAL NOT NULL,
    exit_date TEXT,
    exit_price REAL,
    realized_pnl REAL,
    status TEXT DEFAULT 'OPEN',   -- OPEN / PENDING_CLOSE / CLOSED
    notes TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 每日评分快照
CREATE TABLE daily_scores (
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    strategy TEXT NOT NULL,
    score REAL,
    signal TEXT,
    entry_price REAL,
    stop_loss REAL,
    take_profit REAL,
    confidence REAL,
    reason TEXT,
    PRIMARY KEY (date, symbol, strategy)
);

-- 每日净值
CREATE TABLE daily_equity (
    date TEXT PRIMARY KEY,
    total_equity REAL,
    cash REAL,
    positions_value REAL,
    daily_pnl REAL,
    cumulative_pnl REAL
);

-- 交易日志
CREATE TABLE trade_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    date TEXT NOT NULL,
    symbol TEXT NOT NULL,
    action TEXT NOT NULL,          -- ENTRY / EXIT / TRIM
    price REAL NOT NULL,
    shares INTEGER NOT NULL,
    strategy TEXT,
    reason TEXT,
    created_at TEXT DEFAULT CURRENT_TIMESTAMP
);

-- 基本面缓存
CREATE TABLE fundamentals_cache (
    symbol TEXT PRIMARY KEY,
    market_cap REAL,
    pe_ratio REAL,
    ps_ratio REAL,
    roe REAL,
    revenue_growth REAL,
    profit_margin REAL,
    sector TEXT,
    industry TEXT,
    updated_at TEXT
);
```

---

## 10. 错误处理策略

| 环节    | 失败场景                | 处理方式                                        |
| ----- | ------------------- | ------------------------------------------- |
| 数据下载  | yfinance 单只股票失败     | 跳过该股票，日志警告，继续处理其余                           |
| 数据下载  | yfinance 全部失败       | 尝试 IB 回退；若 IB 也不可用，使用昨日缓存数据运行（报告中标注"数据非最新"） |
| 基本面获取 | yfinance 基本面 API 失败 | 使用缓存数据（每周更新，最多容忍 2 周过期）                     |
| 策略评分  | 单只股票评分异常            | 跳过该股票，日志记录异常，不影响其他股票                        |
| 虚拟组合  | 数据库锁定/损坏            | 报错退出，不产出报告（避免错误数据覆盖）                        |
| 报告生成  | HTML 生成失败           | 终端摘要仍正常输出，日志记录 HTML 错误                      |

**日志**：写入 `logs/advisory_YYYY-MM-DD.log`，格式与主系统一致：`[模块名] 事件描述: 关键数据`

---

## 11. 测试策略

- 所有 Scorer 使用固定的 mock DataFrame 测试，不依赖 IB 连接
- VirtualPortfolio 使用内存 SQLite 测试（含 ENTRY/TRIM/CLOSE 全流程）
- 报告生成使用 mock 数据验证格式
- 每个 Scorer 至少测试：多头排列、空头排列、边界条件（score 恰好 60）
- 测试目录：`tests/advisory/`
