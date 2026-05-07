# cc_quant_advisory — Claude Code 工作约束文件

请始终用中文（或中英双语）回复，包括所有提示、确认对话框的描述文字、以及操作说明。

**严禁使用中文和英文以外的任何语言**（包括日语、法语、西班牙语等）。

Claude Code 每次启动时会自动读取这个文件。

## 权限

本项目已授权 Claude 自动执行文件读写和命令操作，无需逐步确认。

---

> **重要**：每次开始新任务前，先完整阅读本文件，再读 `PROGRESS.md`。

---

## 项目概况

- **系统名称**：Advisory 个股长线研究投资系统
- **类型**：个股评分与推荐（非自动下单，人工确认后手动下单）
- **账户**：虚拟 $1,000,000 USD（研究用途，不连接 IB）
- **标的**：美股个股（135只核心池：科技/半导体/金融/医疗/能源/消费/工业/替代资产 8个行业）
- **数据源**：yfinance（免费，日线，SQLite缓存，lookback 500天）
- **平台**：Windows 11，conda 环境 `quant_trading`，Python 3.11
- **数据库**：SQLite（`data/db/advisory.db`）
- **分离时间**：2026-04-05 从 `cc_quant_horse/advisory/` 迁移至独立目录

---

## 与日线系统的关系

本系统 2026-04-05 从 `D:\Python_Projects\cc_quant_horse\advisory\` 独立迁移至此。

- **单向依赖**：Advisory 依赖 `data/market_regime.py`（已复制到本目录）
- **日线系统无依赖**：`cc_quant_horse` 不引用 Advisory 任何模块
- **数据库独立**：`data/db/advisory.db` 与日线系统完全分离
- **互不干扰**：两个系统可独立修改、独立运行

---

## 系统架构

```
cc_quant_advisory/
├── advisory/                  ← 核心包（勿改目录名）
│   ├── config/                ← YAML 配置（advisory_settings.yaml / strategies.yaml / universe.yaml）
│   ├── backtest/              ← 回测引擎（AdvisoryBacktester）
│   ├── portfolio/             ← 虚拟组合管理（PortfolioDB / VirtualPortfolio / PositionSizer）
│   ├── reports/               ← 报告生成（DailyReporter / WeeklyReporter / 回顾反思）
│   ├── scorers/               ← 四个评分器（TM / H52W / MR / FT）+ Ranker
│   ├── universe/              ← 股票池管理（CorePool / DataUpdater / PoolManager）
│   └── output/                ← 生成的报告、CSV、日志
├── data/
│   ├── market_regime.py       ← 市场状态分类器（从 cc_quant_horse 独立复制）
│   └── db/
│       └── advisory.db        ← 持久化数据库（价格缓存+虚拟组合+评分历史）
├── docs/                      ← 全部文档（单一来源）
│   ├── README.md              ← 文档索引与导航
│   ├── strategies/            ← 活文档（策略手册 / 对比研究 / ND 设计）
│   ├── plans/                 ← 实施计划（按日期）
│   ├── specs/                 ← 技术设计（按日期）
│   └── archive/               ← 历史笔记（迁移快照等）
├── tests/                     ← 完整测试套件（310项）
├── CLAUDE.md                  ← 本文件
├── PROGRESS.md                ← 进度追踪
└── README.md                  ← 使用手册
```

> **文档入口**：`docs/README.md`（按主题导航），任何新增 plan/spec 都放入 `docs/plans/` 或 `docs/specs/`，策略活文档放入 `docs/strategies/`。`advisory/` 下不再存放文档。

---

## 运行方式（从本目录根执行）

```bash
# 激活环境
conda activate quant_trading

# 切换到本目录
cd D:\Python_Projects\cc_quant_advisory

# 日常扫描（工作日收盘后 16:30 EST）
python -m advisory.run_daily

# 周报（周五收盘后 17:00 EST）
python -m advisory.run_weekly

# 历史回测
python -m advisory.run_backtest

# 评分历史分析
python -m advisory.run_score_analysis

# 运行测试
pytest tests/ -v
```

---

## 四个评分策略

| 策略 | 权重 | 核心思想 |
|------|------|---------|
| TrendMomentum (TM) | 30% | 上升趋势中回踩 EMA20 买入 |
| High52WBreakout (H52W) | 25% | 接近52周高点蓄力突破 |
| MeanReversion (MR) | 20% | 长期趋势向上时超卖反弹 |
| FundamentalTech (FT) | 25% | 业绩好+技术确认（阈值55分） |

**综合公式（2026-04-05 优化后）**：
```
composite = best_score × 0.5 + weighted_avg × 0.5
```
- 多策略硬门槛：min_buy_count ≥ 2（单策略 BUY 不入选）
- FT 阈值：buy_threshold = 55（从40上调，减少噪声）
- Regime 动态权重：TRENDING_DOWN 时 MR×0.2 / TM×1.3

---

## 信号阈值

| 信号 | 含义 | 触发条件 |
|------|------|---------|
| BUY | 建议入场 | 综合分 ≥ 60 且 ≥2个策略发出 BUY |
| HOLD | 观望/持有 | 综合分 40-59 |
| SELL | 建议出场 | 触发死叉/破位/时间止损等出场条件 |
| NEUTRAL | 无信号 | 综合分 < 40 或数据不足 |

---

## 风控参数（修改前必须明确告知用户）

| 参数 | 当前值 | 说明 |
|------|--------|------|
| 初始资金 | $1,000,000 | 虚拟账户 |
| 单笔风险 | 1.5% | 每笔建议仓位的最大风险 |
| 单只最大仓位 | 10% | 单只股票不超总资金10% |
| 最大持仓数 | 20 只 | 同时持有最多20只 |
| 每日最多候选 | 7 只 | Ranker 输出前7 |
| 同行业上限 | 4 只 | 同一行业最多4只 |
| 最低综合评分 | 60 分 | 进入候选的最低门槛 |

---

## 代码规范

- **配置外置**：所有参数从 `advisory/config/*.yaml` 读取，禁止硬编码
- **路径相对化**：所有路径相对于项目根目录（`cc_quant_advisory/`）
- **数据库路径**：`data/db/advisory.db`（相对路径，从根目录运行时自动生效）
- **market_regime 导入**：`from data.market_regime import MarketRegimeClassifier`（本地 data/ 目录）
- **禁止修改** `advisory/config/` 中的 YAML 文件名（脚本硬引用文件名）
- **测试覆盖**：修改任何 Scorer 后必须运行 `pytest tests/` 确认 243 项通过

---

## 数据下载说明

**无需手动下载**，yfinance 在首次运行时自动下载并缓存至 SQLite。

例外情况：
- `data/market_regime.py` 需要 SPY / VIX 日线数据（第一次运行需联网）
- 历史回测超过 500 天回溯范围时，需扩大 `lookback_days` 配置

---

## 每日运营流程

1. **收盘后（16:30 EST）**：自动任务调用 `run_daily.py`，生成日报
2. **周五（17:00 EST）**：自动任务调用 `run_weekly.py`，生成周报
3. **人工确认**：查看 `advisory/output/advisory_YYYY-MM-DD.html`，核对 BUY 推荐
4. **手动下单**（可选）：在 IB TWS 中手动下单，Advisory 不自动下单

---

## 禁止的行为

1. 禁止在 Advisory 中引用 `cc_quant_horse` 的任何模块（除已独立复制的 `data/market_regime.py`）
2. 禁止 Advisory 系统自动向 IB 下单（仅人工确认后手动执行）
3. 禁止修改 `data/market_regime.py` 以避免与 `cc_quant_horse` 的版本出现分歧（如需升级，两边同步更新）
4. 禁止在 Scorer 代码中硬编码股票代码（统一从 `universe/` 管理）
5. 禁止在评分计算中使用未来数据（前视偏差）—— 每日仅使用截至当日收盘的数据

---

## 工作规范

- 新对话开始时，先读取 `PROGRESS.md` 了解当前进度
- 每次完成功能模块后，更新 `PROGRESS.md`
- 修改任何评分逻辑后，运行 `pytest tests/` 验证
- 重要的设计决策和优化结果记录到 `PROGRESS.md`

---

## 策略研究已否决方向（禁止重复提议）

以下方向已经过充分回测验证，结论明确，**不要再提议**：

| 否决方向 | 否决日期 | 核心原因 |
|---------|---------|---------|
| 量比硬门槛（R12，绝对量比） | 2026-04-11 | Sharpe 1.01→0.62，越高越差 |
| 科威夫价量过滤（R8，相对量比，6变体） | 2026-04-15 | 全线 Sharpe<1.0，N2M3价格条件已内含Wyckoff逻辑 |
| RS(6M) 相对强度过滤（RF1） | 2026-04-15 | Sharpe 0.97，N2M3已内含近期动量信息 |
| EMA8/21死叉辅助出场（R1） | 2026-04-11 | MDD未降反升，年化-1.5% |
| 追踪止损 | 2026-03-24 | 多数交易不超3ATR，截断利润 |
| 行业RS过滤 | 2026-03-24 | 阻断行业暂弱但个股强势信号 |
| MA8/MA21 均线变体（N4M3） | 2026-04-19 | Sharpe 0.69 < N2M3 0.80，明确劣于MA5/MA20 |
| BELOW股票黑名单过滤（N6M3） | 2026-04-19 | Sharpe 0.76，移除坏股同时丢失多元化收益 |
| ADV>$100M 最低流动性门槛 | 2026-04-19 | 扩展池全大市值(P25=$250M)，ADV与胜率无单调关系 |

**当前已验证有效方向（生产版本）**：
- **N2M3-Final**：ROE>15% + VIX≤19（扩展池Sharpe 0.80，实盘扫描已集成）
- **N5M3-Final**：N2M3 + trend_age≥4 + 52W距离<7.5% + RSI>55（Sharpe 0.85/MDD 13.52%，当前最优）
