# cc_quant_advisory — 个股长线研究投资系统 使用手册

> **系统版本**：迁移版（2026-04-05 从 cc_quant_horse 独立）
> **最后更新**：2026-04-05
> **系统性质**：个股评分推荐系统（非自动交易，人工确认后手动下单）

---

## 目录

1. [系统概述](#1-系统概述)
2. [快速开始](#2-快速开始)
3. [数据下载说明](#3-数据下载说明)
4. [日常使用流程](#4-日常使用流程)
5. [命令参考](#5-命令参考)
6. [报告解读](#6-报告解读)
7. [四个评分策略详解](#7-四个评分策略详解)
8. [配置参数](#8-配置参数)
9. [自动化部署](#9-自动化部署)
10. [回测与验证](#10-回测与验证)
11. [评分历史分析](#11-评分历史分析)
12. [常见问题](#12-常见问题)
13. [文档索引](#13-文档索引)

---

## 1. 系统概述

Advisory 是一个**个股长线研究评分系统**，每个交易日收盘后：

1. 自动下载135只股票的最新日线数据（yfinance）
2. 用四个独立策略对每只股票打分（0-100分）
3. 综合排名后输出前7只 BUY 推荐
4. 生成 HTML 报告（含持仓追踪、回顾反思、周报）
5. 人工查阅报告，手动决策是否在 IB TWS 中下单

**关键特点**：

- 不自动下单，完全依赖人工判断
- 虚拟账户 $1,000,000 追踪推荐绩效
- 多策略共振：≥2个策略 BUY 才入选候选
- Walk-Forward验证：2025全年4/4季度正收益

---

## 2. 快速开始

### 环境准备

```bash
# 1. 激活 conda 环境
conda activate quant_trading

# 2. 进入项目根目录
cd D:\Python_Projects\cc_quant_advisory

# 3. 验证环境
python -c "import advisory; import data.market_regime; print('环境OK')"
```

### 首次运行

```bash
# 运行每日扫描（首次会自动下载历史数据，约需3-10分钟）
python -m advisory.run_daily

# 查看生成的报告
start advisory/output/advisory_2026-XX-XX.html
```

---

## 3. 数据下载说明

### 无需手动下载

系统**完全自动化**，无需预先下载任何数据：

| 数据类型       | 下载方式          | 触发时机               | 存储位置                                     |
| ---------- | ------------- | ------------------ | ---------------------------------------- |
| 个股日线价格     | yfinance 自动下载 | `run_daily.py` 启动时 | `data/db/advisory.db` → `daily_prices` 表 |
| 基本面数据      | yfinance 自动获取 | `run_daily.py` 启动时 | `data/db/advisory.db` → `fundamentals` 表 |
| SPY/VIX 日线 | yfinance 自动下载 | Regime 计算时         | `data/db/advisory.db`                    |

### 数据缓存机制

- **缓存有效期**：当日数据不重复下载（同一天内多次运行，从缓存读取）
- **回溯范围**：最近500个交易日（约2年）
- **数据库**：`data/db/advisory.db`（5.3MB，随时间增长）
- **增量更新**：每日仅下载新增数据，不重复下载历史

### 异常情况处理

| 异常                          | 原因                 | 处理方法                   |
| --------------------------- | ------------------ | ---------------------- |
| 某只股票数据为空                    | yfinance 限流 / 网络问题 | 重新运行，系统会跳过已缓存的         |
| `MarketRegimeClassifier` 报错 | SPY/VIX 数据未下载      | 系统自动回退到 UNKNOWN Regime |
| 数据库锁定                       | 多进程同时访问            | 等待后重试，或检查是否有其他进程       |

### 手动强制刷新（可选）

```bash
# 强制刷新特定股票（删除缓存后重跑）
python -c "
import sqlite3
conn = sqlite3.connect('data/db/advisory.db')
conn.execute(\"DELETE FROM daily_prices WHERE symbol='NVDA'\")
conn.commit()
print('NVDA 缓存已清除')
"
# 然后重新运行
python -m advisory.run_daily
```

---

## 4. 日常使用流程

### 标准工作日流程

```
16:00 EST  美股收盘
    ↓
16:30 EST  Task Scheduler 自动触发 run_daily.py
    ↓
    ├── 下载135只股票最新日线数据（增量，约1-3分钟）
    ├── 计算 Market Regime（SPY+VIX）
    ├── 四个策略分别评分
    ├── Ranker 综合排序（min_buy_count≥2 过滤）
    ├── 虚拟组合更新（止损/止盈检查）
    ├── 回顾反思（追踪1-3日前推荐）
    └── 生成 advisory/output/advisory_YYYY-MM-DD.html
    ↓
17:00 EST  人工查看报告
    ↓
人工决策：是否在 IB TWS 手动下单
```

### 周五额外流程

```
17:00 EST  Task Scheduler 自动触发 run_weekly.py
    ↓
    ├── 汇总本周评分变化
    ├── 股票池变动建议（PoolManager 评估）
    ├── 评分动量（本周涨幅最大/连续BUY）
    └── 生成 advisory/output/advisory_weekly_YYYY-MM-DD.html
```

---

## 5. 命令参考

### 每日扫描

```bash
# 标准运行（当日）
python -m advisory.run_daily

# 指定历史日期
python -m advisory.run_daily --date 2026-03-20

# 确认入场（人工下单后记录）
python -m advisory.run_daily --confirm-entry MSFT --price 420.50

# 确认出场
python -m advisory.run_daily --confirm-close AAPL --price 168.50

# 确认减仓
python -m advisory.run_daily --confirm-trim NVDA --shares 50 --price 950.00
```

### 周报

```bash
# 生成当周周报
python -m advisory.run_weekly

# 指定周
python -m advisory.run_weekly --week-end 2026-03-28
```

### 如何运行历史周报？

命令已经在文件顶部的注释里：

```bash
# 激活环境（如未激活）
conda activate quant_trading

cd D:\Python_Projects\cc_quant_advisory

# 本周周报（自动判断当前周）
python -m advisory.run_weekly

# 历史周报：传入目标周的周一日期
python -m advisory.run_weekly --week 2026-03-30
python -m advisory.run_weekly --week 2026-03-23
python -m advisory.run_weekly --week 2026-03-16
```

 **`--week` 参数说明** ：传入目标周的**周一**日期（`YYYY-MM-DD`）。系统自动计算该周周一到周五（`--week 2026-03-30` → 3月30日~4月3日）。

 **历史周报运行流程** （`run_weekly` 会自动完成）：

1. **步骤0** ：检查该周每个交易日的 DB 数据和 HTML 日报是否完整
2. 若缺失，自动逐日调用 `run_daily_scan(date, config)` 补做（内含 `as_of_date=date`，不会混入未来数据）
3. 补做完成后生成周报

如果只是想生成最近几周的历史报告，按周一日期依次运行即可。

### 历史回测

```bash
# 默认：2025-07-01 ~ 2025-12-31（H2）
python -m advisory.run_backtest

# 自定义区间
python -m advisory.run_backtest --start 2025-01-01 --end 2025-06-30

# 自定义初始资金
python -m advisory.run_backtest --equity 500000

# 跳过基本面数据（更快，测试用）
python -m advisory.run_backtest --no-fundamentals

# Walk-Forward 验证（3个月一段，滚动4段）
python -m advisory.run_backtest --walk-forward 3
```

### 评分历史分析

```bash
# 分析所有历史 CSV 评分（需要 advisory/output/scores_*.csv）
python -m advisory.run_score_analysis

# 分析特定股票
python -m advisory.run_score_analysis --symbol NVDA

# 只分析多策略共振信号
python -m advisory.run_score_analysis --filter resonance
```

### 测试

```bash
# 运行所有 advisory 测试
pytest tests/ -v

# 运行特定测试文件
pytest tests/test_ranker.py -v

# 快速验证（不含慢速测试）
pytest tests/ -v -m "not slow"
```

---

## 6. 报告解读

### 每日报告（advisory_YYYY-MM-DD.html）

```
===== Advisory 日报 2026-04-03 =====

市场状态: TRENDING_DOWN
📊 当日评分摘要: 135只股票，3只BUY候选

--- 🌟 今日推荐 ---
1. NVDA  综合分:82  [TM:88★ / H52W:75★]  ★★共振
   入场: $875.20 (EMA20)  止损: $832.15  止盈: $1,001.50
   理由: EMA多头排列+ADX=28.5，接近52周高点3.2%，窄幅整理确认

2. MSFT  综合分:71  [TM:74★ / FT:69★]  共振
   ...

--- 📋 当前持仓 ---
[持仓列表，含入场价/止损/当前PnL]

--- 🔍 回顾反思（1日前推荐追踪）---
AAPL (2026-04-02 推荐)
  当时: BUY@172.50，综合分78
  今日: VALID（价格175.20，距止损-3.8%）

META (2026-04-01 推荐)
  当时: BUY@520.30，综合分82
  今日: MISSED（价格565.10，上涨+8.6%，已超出止损距离）

--- 📊 股票池健康度 ---
[PoolManager评估：持续无信号的标的提示]
```

### 综合评分说明

| 分数               | 含义         | 是否入选 |
| ---------------- | ---------- | ---- |
| ≥80分 + ≥2策略BUY   | 强烈推荐（★★共振） | ✅    |
| 60-79分 + ≥2策略BUY | 推荐         | ✅    |
| 60-79分 + 1策略BUY  | 弱信号（被过滤）   | ❌    |
| 40-59分           | HOLD（观望）   | ❌    |
| <40分             | NEUTRAL    | ❌    |

### 回顾状态说明

| 状态       | 含义                | 建议操作      |
| -------- | ----------------- | --------- |
| VALID    | 信号仍有效，价格在合理范围     | 可考虑入场     |
| CAUTION  | 接近止损线，需谨慎         | 入场风险提高    |
| MISSED   | 已上涨超过止损距离，入场成本过高  | 观望，等下次回调  |
| STOPPED  | 价格跌破止损线           | 如已入场应已止损  |
| WEAKENED | 评分显著下降            | 重新评估是否持有  |
| FLIPPED  | 信号翻转为SELL/NEUTRAL | 如已入场考虑出场  |
| ENTERED  | 已人工确认入场           | 按持仓管理规则操作 |

---

## 7. 四个评分策略详解

### 策略A：趋势动量（TM，权重30%）

**核心思想**：在已确认的上升趋势中，等待价格回踩EMA20时入场

| 条件                          | 得分  | 说明        |
| --------------------------- | --- | --------- |
| EMA多头排列（EMA20>EMA50>EMA200） | +30 | 三线齐涨，趋势最强 |
| ADX≥20                      | +20 | 趋势有效      |
| ADX≥30（额外）                  | +10 | 趋势非常强劲    |
| 价格回踩EMA20（距离0-3%）           | +25 | 关键买点      |
| 当日量>20日均量                   | +10 | 放量确认      |
| 当前价>50日前价格                  | +5  | 中期方向向上    |

**出场条件**：EMA20死叉EMA50 / 连续2日收在EMA50下方 / 持仓40日时间止损

---

### 策略B：52周新高突破（H52W，权重25%）

**核心思想**：股价接近52周高点时，若有窄幅整理+放量，大概率突破新高

| 条件               | 得分  | 说明      |
| ---------------- | --- | ------- |
| 距52周高点≤5%        | +30 | 高位有突破意愿 |
| 距52周高点≤2%（额外）    | +15 | 非常接近突破  |
| 近10日平均振幅<ATR×0.5 | +20 | 窄幅整理蓄力  |
| 当日量>20日均量×1.5    | +15 | 量价配合    |
| SMA50>SMA200     | +10 | 长期多头排列  |
| 50日涨幅>5%         | +10 | 相对强势    |

> **注意**：yfinance免费版约250天数据，接近52周（262天）下限，H52W触发频率较低

---

### 策略C：均值回归（MR，权重20%）

**核心思想**：长期趋势向上时，利用短期超卖（RSI低+布林下轨）抄底反弹
**核心防护**：SMA200向下时不抄底，避免接飞刀

| 条件                 | 得分  | 说明        |
| ------------------ | --- | --------- |
| RSI(14)≤30         | +25 | 短期超卖      |
| RSI(14)≤20（额外）     | +10 | 恐慌性抛售     |
| 收盘价≤布林下轨           | +25 | 价格偏离均值过大  |
| SMA200当前>5日前（核心防护） | +15 | 长期趋势仍向上   |
| 当日量>20日均量×2        | +10 | 放量急跌=恐慌底部 |
| 距SMA200≤10%        | +10 | 没有跌太远     |
| 市场非PANIC/CRISIS    | +5  | Regime加成  |

**Regime动态权重**（2026-04-05）：TRENDING_DOWN时权重×0.2（减少逆势操作）

---

### 策略D：基本面+技术复合（FT，权重25%，买入阈值55分）

**核心思想**：优秀基本面（ROE>15%+利润增长）+技术面确认（趋势+成交量）

**两步筛选**：

1. 基本面过关（ROE>15% + 净利润增长>10%）→ 进入评分
2. 技术面确认（EMA多头排列+放量）→ 加分

| 条件              | 得分  |
| --------------- | --- |
| ROE > 15%       | +25 |
| 净利润增长 > 10%     | +20 |
| 净利润增长 > 30%（额外） | +10 |
| EMA多头排列         | +20 |
| 当日放量            | +10 |
| 价格>SMA200       | +15 |

**阈值说明**：买入阈值55分（2026-04-05从40上调，减少低质量基本面信号）

---

### 综合排名（Ranker）

**综合公式**（2026-04-05 优化后）：

```
composite_score = best_score × 0.5 + weighted_avg × 0.5
```

**多策略硬门槛**：`min_buy_count ≥ 2`（至少2个策略发出BUY才进入候选）

**Regime动态权重**：

- TRENDING_UP：TM×1.1
- TRENDING_DOWN：MR×0.2 / TM×1.3（减少MR触发，增加TM权重）
- RANGING：MR×1.2 / H52W×0.8
- HIGH_VOL：MR×0.5（高波动期减少均值回归）
- PANIC/CRISIS：MR权重归零

---

## 8. 配置参数

### advisory/config/advisory_settings.yaml（核心参数）

```yaml
portfolio:
  initial_equity: 1_000_000
  max_positions: 20
  max_daily_candidates: 7
  max_sector_positions: 4
  risk_per_trade: 0.015        # 1.5% 单笔风险
  max_position_pct: 0.10       # 单只最大10%

scoring:
  min_score_threshold: 60      # 进入候选的最低综合分
  strong_buy_threshold: 80     # 强烈推荐阈值
  min_buy_count: 2             # 多策略硬门槛

data:
  lookback_days: 500           # 历史回溯天数
  data_source: "yfinance"      # 数据源
```

### advisory/config/strategies.yaml（策略参数）

各策略的信号阈值和评分权重，详见文件注释。

### advisory/config/universe.yaml（股票池）

135只股票的完整列表，按行业分组。

---

## 9. 自动化部署

### 设置 Windows Task Scheduler

```bash
# 从项目根目录运行（需以管理员身份）
advisory\scripts\setup_scheduled_tasks.bat
```

自动注册的任务：

| 任务名            | 触发时间                         | 执行脚本                                   |
| -------------- | ---------------------------- | -------------------------------------- |
| AdvisoryDaily  | 工作日 16:30 EST（00:30 北京时间 次日） | `advisory\scripts\advisory_daily.bat`  |
| AdvisoryWeekly | 周五 17:00 EST（05:00 北京时间 次日）  | `advisory\scripts\advisory_weekly.bat` |

### 验证注册

```
开始菜单 → 任务计划程序 → 任务计划程序库
找到：AdvisoryDaily / AdvisoryWeekly
```

### 手动运行脚本

```cmd
# Windows CMD（以 quant_trading 环境运行）
advisory\scripts\advisory_daily.bat

# 或直接
conda run -n quant_trading python -m advisory.run_daily
```

### 注意（迁移后必做）

如果从旧路径（`cc_quant_horse\advisory`）迁移，需要**重新注册**Task Scheduler：

```bash
# 1. 先修改脚本中的路径（如有需要）
notepad advisory\scripts\advisory_daily.bat

# 2. 重新注册（会覆盖旧任务）
advisory\scripts\setup_scheduled_tasks.bat
```

---

## 10. 回测与验证

### 基本回测

```bash
# H2 2025（6个月，默认）
python -m advisory.run_backtest

# H1 2025（信号质量优化后验证的基准）
python -m advisory.run_backtest --start 2025-01-01 --end 2025-06-30
```

### Walk-Forward 验证（防过拟合）

```bash
# 3个月为一段，滚动验证
python -m advisory.run_backtest --walk-forward 3

# 结果示例（2025全年，4段）：
# Q1: +3.22%, Sharpe=1.22
# Q2: +7.21%, Sharpe=1.88
# Q3: +1.00%, Sharpe=0.32
# Q4: +0.66%, Sharpe=0.67
# 平均: +3.02%, Sharpe=1.02
```

### 回测结果位置

```
advisory/output/backtest_YYYYMMDD_HHMMSS/
├── trades.csv          # 所有交易记录
├── portfolio.csv       # 每日组合净值
├── metrics.csv         # 绩效指标汇总
└── by_strategy/        # 各策略独立统计
```

---

## 11. 评分历史分析

每日扫描后自动生成 CSV 宽表，可使用分析工具挖掘规律：

```bash
# 综合分析（趋势上升/连续BUY/评分突变/共振/动量/翻转）
python -m advisory.run_score_analysis

# 分析特定股票的历史评分趋势
python -m advisory.run_score_analysis --symbol NVDA
```

**CSV 格式**（`advisory/output/scores_YYYY-MM-DD.csv`）：

| 列               | 说明                    |
| --------------- | --------------------- |
| symbol          | 股票代码                  |
| composite_score | 综合评分                  |
| tm_score        | 趋势动量得分                |
| h52w_score      | 52周新高得分               |
| mr_score        | 均值回归得分                |
| ft_score        | 基本面技术得分               |
| signal          | BUY/HOLD/SELL/NEUTRAL |
| buy_count       | 发出BUY的策略数量            |
| regime          | 当日市场状态                |

---

## 12. 常见问题

### Q: 首次运行需要等多久？

A: 首次下载135只股票×500天数据约需 **3-10分钟**（取决于网络速度）。之后每日增量更新约 **1-3分钟**。

### Q: 提示 yfinance 下载失败怎么办？

```bash
# 部分股票可能因 yfinance 限流失败，等待几分钟后重试
# 系统会自动跳过已缓存的股票，只重新下载失败的
python -m advisory.run_daily
```

### Q: 为什么 H52W 策略很少触发？

A: yfinance 免费版约返回250天数据，而H52W需要262天（52周+余量）。大部分时间数据量勉强够用，偶尔会触发"数据不足"跳过。这是yfinance免费版的限制，未来可考虑付费数据源。

### Q: Market Regime 显示 UNKNOWN 怎么处理？

A: 通常发生在节假日后首日。系统会自动回退到前一交易日的Regime。如持续显示UNKNOWN，手动检查：

```bash
python -c "
from data.market_regime import MarketRegimeClassifier
r = MarketRegimeClassifier()
print(r.classify())
"
```

### Q: 如何添加/删除股票池中的股票？

编辑 `advisory/config/universe.yaml`：

```yaml
tech:  # 行业名称
  - AAPL
  - MSFT
  - NVDA  # 添加新股票
  # - SQ  # 注释掉=删除
```

### Q: 虚拟组合的入场/出场如何记录？

系统自动追踪推荐记录（不代表实际下单）。如果你手动下单了某只股票，使用命令记录：

```bash
python -m advisory.run_daily --confirm-entry NVDA --price 875.20
```

### Q: 如何从旧路径（cc_quant_horse/advisory）切换？

1. 新路径已是独立系统，旧路径可继续保留（不影响日线系统）
2. 重新注册 Task Scheduler（新路径）
3. 后续所有操作在 `cc_quant_advisory/` 下进行

---

## 13. 文档索引

> **完整的文档导航见 [`docs/README.md`](docs/README.md)**。下表只列常用入口。

### 根目录入口

| 文档          | 位置            | 说明             |
| ----------- | ------------- | -------------- |
| 使用手册        | `README.md`   | 日常操作参考（本文件）    |
| Claude 工作约束 | `CLAUDE.md`   | 架构规范、风控参数、禁止行为 |
| 进度追踪        | `PROGRESS.md` | 系统开发历史与下一步计划   |

### 策略活文档（`docs/strategies/`）

> 随代码一起演进的 "living documents"，每次修改策略后同步更新。

| 文档                                       | 说明                         |
| ---------------------------------------- | -------------------------- |
| `docs/strategies/策略手册.md`                | 四个评分策略 + ND + J2/N2M3 完整参数 |
| `docs/strategies/策略对比研究.md`              | 所有策略 5 年回测结果与已否决方向         |
| `docs/strategies/日线趋势回调策略（ND文档 V1.0）.md` | ND 系列原始设计稿                 |

### 实施计划（`docs/plans/`，按日期）

| 计划                                            | 主题          |
| --------------------------------------------- | ----------- |
| `2026-03-23-advisory-system-plan.md`          | 系统初建        |
| `2026-03-24-advisory-optimization-plan.md`    | 多策略共振优化     |
| `2026-03-25-advisory-retrospective-plan.md`   | 回顾反思功能      |
| `2026-04-04-advisory-signal-quality-plan.md`  | 信号质量 6 项优化  |
| `2026-04-09-nd-strategy-implementation.md`    | ND 系列实施     |
| `2026-04-10-dynamic-pool-strategy-signals.md` | 动态池 + 信号扫描器 |

### 技术设计（`docs/specs/`，按日期）

| 设计                                                   | 主题         |
| ---------------------------------------------------- | ---------- |
| `2026-03-23-advisory-system-design.md`               | 初版技术架构     |
| `2026-03-24-advisory-optimization-design.md`         | 共振优化技术细节   |
| `2026-03-25-advisory-retrospective-design.md`        | 回顾反思技术细节   |
| `2026-04-09-nd-strategy-design.md`                   | ND 策略设计    |
| `2026-04-10-dynamic-pool-strategy-signals-design.md` | 动态池/信号扫描设计 |

### 历史归档（`docs/archive/`）

| 归档                   | 说明                         |
| -------------------- | -------------------------- |
| `2026-04-05-迁移笔记.md` | 从 cc_quant_horse 独立迁移的现场快照 |

---

## 快速参考卡

```
常用命令：
  每日扫描:  python -m advisory.run_daily
  周  报:  python -m advisory.run_weekly
  回  测:  python -m advisory.run_backtest --walk-forward 3
  评分分析: python -m advisory.run_score_analysis
  运行测试: pytest tests/ -v

输出目录:  advisory/output/
数据库:    data/db/advisory.db
配置文件:  advisory/config/advisory_settings.yaml

评分策略:  TM(30%) + H52W(25%) + MR(20%) + FT(25%)
入选条件:  综合分≥60 且 ≥2个策略BUY
候选数量:  每日最多7只

环境:      conda activate quant_trading
工作目录:  D:\Python_Projects\cc_quant_advisory
```
