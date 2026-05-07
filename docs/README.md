# 文档导航

> Advisory 系统所有文档的统一入口。根目录的 `README.md` / `CLAUDE.md` / `PROGRESS.md` 是系统总纲，本目录保存所有策略文档、计划与设计。

---

## 结构速览

```
docs/
├── README.md          ← 本文件（导航）
├── strategies/        ← 活文档：随代码演进，改代码必须同步更新
├── plans/             ← 实施计划（按日期命名，追加不覆盖）
├── specs/             ← 技术设计（按日期命名，追加不覆盖）
└── archive/           ← 历史快照（不再维护的过程文档）
```

**维护原则**：
- 活文档（`strategies/`）是单一事实来源，修改代码 → 立刻更新对应章节。
- 计划与设计（`plans/` / `specs/`）按日期冻结，新一轮工作另起新文件而非改旧文件。
- 归档（`archive/`）里的文档只读，仅作历史参考。

---

## 按主题速查

### 我想了解当前策略怎么跑
→ [`strategies/策略手册.md`](strategies/策略手册.md) — 四评分策略 + ND + 三策略信号扫描器（J2/N2M3-Final/N5M3-Final★）完整参数与阈值

### 我想查每日/每周操作命令或数据维护方法
→ [`strategies/策略手册.md §15`](strategies/策略手册.md#15-每日每周操作手册-2026-04-19-新增) — 每日扫描、每周报告、历史数据下载、信号分析回测的所有命令速查

### 我想看某个策略的回测表现 / 为什么这个方向被否决
→ [`strategies/策略对比研究.md`](strategies/策略对比研究.md) — 5 年回测总表、已否决方向清单、待测试方向

### 我想了解 ND（日线趋势回调）系列的原始设计
→ [`strategies/日线趋势回调策略（ND文档 V1.0）.md`](strategies/日线趋势回调策略（ND文档%20V1.0）.md) — 用户 brainstorm 原稿，ND 家族的理念出处

### 我想了解系统是怎么一步步长出来的
→ 根目录 [`PROGRESS.md`](../PROGRESS.md)（开发历史、关键决策、下一步计划）
→ 时间线详见 `plans/` 与 `specs/` 按日期的文件

### 我想了解日报/周报展示逻辑

→ `advisory/reports/daily_report.py` — 日报 HTML 生成，含回顾反思颜色逻辑  
→ `advisory/reports/retrospective.py` — 回顾反思分析器（5天回溯，综合得分）  
→ `advisory/reports/weekly_report.py` — 周报，含"全周综合分高位"评分动量和按策略分组信号

### 我想新增一个研究方向

> **⚠ 策略研究阶段已于 2026-04-18 正式结束。** 所有入场/出场/大盘过滤/基本面/N2内部参数维度均已穷举。**禁止重新提议**已否决方向（详见 `PROGRESS.md` 永久关闭清单）。  
> 当前进入**运营成熟化**阶段，新工作围绕报告质量、自动化运营、实盘流程展开。

若确有新方向需要研究（极少情况）：
1. 在 `specs/YYYY-MM-DD-xxx-design.md` 写设计（为什么要做、接口、验收）
2. 在 `plans/YYYY-MM-DD-xxx-implementation.md` 写任务拆解
3. 实现与验证完成后：
   - 结果追加到 `strategies/策略对比研究.md`
   - 若被采纳为日常策略，更新 `strategies/策略手册.md`
   - 若被否决，在 `PROGRESS.md` 的"已否决方向"汇总记录一行

---

## 文件清单

### strategies/（活文档）

| 文件 | 说明 | 更新频率 |
|---|---|---|
| [`策略手册.md`](strategies/策略手册.md) | 四评分策略 + ND + 实时信号扫描器，所有阈值/权重参数 | 随策略调参同步 |
| [`策略对比研究.md`](strategies/策略对比研究.md) | 所有策略 5 年回测记录、已否决方向、待测试方向 | 每轮回测后追加 |
| [`日线趋势回调策略（ND文档 V1.0）.md`](strategies/日线趋势回调策略（ND文档%20V1.0）.md) | ND 系列最早的理念与设计 | 历史定版，很少改 |

### plans/（实施计划，冻结）

| 日期 | 文件 | 主题 |
|---|---|---|
| 2026-03-23 | [`2026-03-23-advisory-system-plan.md`](plans/2026-03-23-advisory-system-plan.md) | 系统初建（四策略 + Ranker + 虚拟组合） |
| 2026-03-24 | [`2026-03-24-advisory-optimization-plan.md`](plans/2026-03-24-advisory-optimization-plan.md) | 多策略共振 + 扩展股票池 |
| 2026-03-25 | [`2026-03-25-advisory-retrospective-plan.md`](plans/2026-03-25-advisory-retrospective-plan.md) | 回顾反思功能 |
| 2026-04-04 | [`2026-04-04-advisory-signal-quality-plan.md`](plans/2026-04-04-advisory-signal-quality-plan.md) | 信号质量 6 项优化 |
| 2026-04-09 | [`2026-04-09-nd-strategy-implementation.md`](plans/2026-04-09-nd-strategy-implementation.md) | ND 6 变体实施与 5 年回测 |
| 2026-04-10 | [`2026-04-10-dynamic-pool-strategy-signals.md`](plans/2026-04-10-dynamic-pool-strategy-signals.md) | 动态股票池 + J2/N2M3 实时扫描 |

### specs/（技术设计，冻结）

| 日期 | 文件 | 主题 |
|---|---|---|
| 2026-03-23 | [`2026-03-23-advisory-system-design.md`](specs/2026-03-23-advisory-system-design.md) | 初版架构设计 |
| 2026-03-24 | [`2026-03-24-advisory-optimization-design.md`](specs/2026-03-24-advisory-optimization-design.md) | 共振优化的技术细节 |
| 2026-03-25 | [`2026-03-25-advisory-retrospective-design.md`](specs/2026-03-25-advisory-retrospective-design.md) | 回顾反思技术细节 |
| 2026-04-09 | [`2026-04-09-nd-strategy-design.md`](specs/2026-04-09-nd-strategy-design.md) | ND 策略家族技术设计 |
| 2026-04-10 | [`2026-04-10-dynamic-pool-strategy-signals-design.md`](specs/2026-04-10-dynamic-pool-strategy-signals-design.md) | 动态池/信号扫描技术设计 |

### archive/（历史归档）

| 文件 | 说明 |
|---|---|
| [`2026-04-05-迁移笔记.md`](archive/2026-04-05-迁移笔记.md) | 从 cc_quant_horse 独立迁移时的现场笔记 |

---

## 与代码的对应

| 活文档 | 代码位置 |
|---|---|
| `strategies/策略手册.md` §2-§5（TM/H52W/MR/FT） | `advisory/scorers/` |
| `strategies/策略手册.md` §6（Ranker） | `advisory/scorers/ranker.py` |
| `strategies/策略手册.md` §11（ND） | `advisory/backtest/nd_signals.py` |
| `strategies/策略手册.md` §12（三策略扫描器 J2/N2M3-Final/N5M3-Final★） | `advisory/scorers/strategy_signal_scanner.py` |
| `strategies/策略手册.md` §13（动态池） | `advisory/universe/dynamic_scanner.py` + `pool_manager.py` |
| `strategies/策略对比研究.md` 回测方法 | `advisory/backtest/strategy_comparison.py`（`DOCS_DIR` 常量指向本目录） |

任何改动上述代码后，**必须**更新对应文档段落；反之修改活文档前先确认代码事实，避免文档漂移。
