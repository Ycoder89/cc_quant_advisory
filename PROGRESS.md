# cc_quant_advisory — Advisory 系统进度追踪

> **最后更新**：2026-04-26（streak-reset bug 修复 + DB 手动修复 + 354项测试全通过）
> **迁移说明**：2026-04-05 从 `cc_quant_horse/advisory/` 独立迁移至 `cc_quant_advisory/`，与日线系统完全分离

---

## 一、系统当前状态

```
Advisory 系统构建  [██████████] 100% ✅ 四策略评分器 + Ranker + 虚拟组合
数据管理          [██████████] 100% ✅ yfinance缓存 + 500天回溯 + SQLite
报告系统          [██████████] 100% ✅ 每日HTML报告 + 周报 + 回顾反思（2026-04-24最新优化）
回测引擎          [██████████] 100% ✅ 含交易成本 + Market Regime + Walk-Forward
信号质量优化      [██████████] 100% ✅ 6项优化完成（2026-04-05）
策略研究          [██████████] 100% ✅ 所有维度穷举完毕，R5/N5M3-Final为最终最优解
系统独立化        [██████████] 100% ✅ 从日线系统迁移完成（2026-04-05）
动态股票池扩充    [██████████] 100% ✅ 活跃股自动扩池 + J2/N2M3/N5M3信号扫描（2026-04-10）
数据完整性        [██████████] 100% ✅ as_of_date隔离 + 零价格脏数据清理（2026-04-11）
日常自动化        [████░░░░░░]  40% 🔄 Task Scheduler已有脚本，新路径下需重新注册
```

**当前最新状态（2026-04-25）**：

- **347项** advisory 测试全部通过
- 2025H1 回测验证：年化+33.6%、夏普2.27、胜率54.8%
- Walk-Forward 验证：4/4季度全部正收益，平均Sharpe 1.02
- **股票池扩展到 273 只**（DOW30+SP500前300+NQ100，2026-04-19下载）
- **策略研究正式结束**（2026-04-18）：入场/出场/大盘过滤/基本面/内部参数所有维度穷举完毕，R5（N2M3+ROE>15%，Sharpe 1.03）是唯一最优解
- **2026-04-25 P1+P2 全部完成**：Market Pulse 门控（P1-A）、策略信号连续天数（P1-B）、周报回顾反思统计（P1-C）、实盘SOP文档（P2-A）、行业轮动（P2-B）、Market Pulse 周趋势（P2-C）、假设入场追踪（P2-D）
- **2026-04-25 hypo_trades 三类 Bug 修复**：负持仓天数、同日平仓、周报字段全零；数据库脏记录修复（ARM/C 重置为 OPEN）
- **2026-04-25 P3-A 完成**：13 项 hypo_trades 单元测试（DB 层 6 + 逻辑层 7）；持仓去重改用 SUPERSEDED 状态（保留历史记录）
- **2026-04-25 P3-B 完成**：日报 hypo_trades 按入场天数升序排列（B-1）；周报累计历史胜率统计（B-2）；行业轮动 ASCII 柱状图+百分比（B-3）；Market Pulse 4 周复盘（B-4，按周分布+RED 次日 SPY 命中率）
- **2026-04-26 streak-reset bug 修复**：`_add_consecutive_days` 当天仅 1 BUY 会把连续 streak 清零 → 误触发 supersede，导致全周持仓归零。修复：`past_dates = [d for d in date_buy if d < run_date]`，streak 只看历史，consecutive_days=streak+1；新增 5 项单元测试（test_add_consecutive_days_*），354 项全通过
- **2026-04-26 DB 手动修复（streak-reset 事后处理）**：bug 已将 10 条 OPEN 记录全部标为 SUPERSEDED。根据 4/21-4/25 OHLC 逐条核查：ARM（ep=157.88，tp=185.67）于 4/23 高点 210.80 触达止盈 → 关仓 PROFIT（R=1.5）；ASML/BAC/C/INTC/LITE(4/23)/MRK/MU/ROK 共 8 条未触发止损/止盈 → 恢复 OPEN；LITE(4/21) 保持 SUPERSEDED（被 4/23 LITE 合法取代）。修复后运行 `--date 2026-04-25` 完成正式 OHLC 检查。周报恢复正常：8 笔持仓在途，累计胜率 100%，均 R=+1.50。

---

## 二、最新优化结果（2026-04-05 信号质量优化6项）

### 优化内容

| #   | 优化项          | 旧值                    | 新值                           | 效果          |
| --- | ------------ | --------------------- | ---------------------------- | ----------- |
| 1   | Composite 公式 | `max(best×0.7, wavg)` | `best×0.5 + wavg×0.5`        | 多策略共振可突破80分 |
| 2   | 多策略硬门槛       | 无                     | `min_buy_count=2`            | 单策略BUY不再入选  |
| 3   | FT 买入阈值      | 40分                   | 55分                          | 减少FT噪声信号    |
| 4   | Regime 动态权重  | 静态                    | TRENDING_DOWN: MR×0.2/TM×1.3 | 趋势下跌期减少逆势操作 |
| 5   | CAUTION 阈值   | 固定3%                  | 基于止损距离比                      | 更精确的警示判断    |
| 6   | MISSED 阈值    | 固定7%                  | 基于止损距离比                      | 更精确的回顾追踪    |

### 回测对比（2025H1，6个月验证）

| 指标    | 优化前    | 优化后    | 变化      |
| ----- | ------ | ------ | ------- |
| 年化收益率 | +24.4% | +33.6% | +9.2pp  |
| 夏普比率  | 1.77   | 2.27   | +0.50   |
| 最大回撤  | 5.76%  | 6.03%  | +0.27pp |
| 胜率    | 52.1%  | 54.8%  | +2.7pp  |

---

## 三、系统构建历史

### 第一天（2026-03-23）— 系统初建

**完成内容**：

- 四个评分策略（TM / H52W / MR / FT）基础实现
- Ranker 综合排序（`max(best×0.7, weighted_avg)`公式）
- 虚拟投资组合管理（PortfolioDB + VirtualPortfolio + PositionSizer）
- 每日/每周报告（终端 + HTML 双模式）
- 评分导出 CSV（`advisory/output/scores_YYYY-MM-DD.csv`）
- 135只核心股票池（8行业）
- 基础测试套件

**回测基准（2025 H2，127只，含交易成本）**：
| 指标 | 值 |
|------|-----|
| 总收益率 | +3.20% |
| 年化收益率 | +6.35% |
| 最大回撤 | 7.53% |
| 夏普比率 | 0.52 |
| 交易笔数 | 129 |
| 胜率 | 41.1% |

---

### 第二天（2026-03-24）— 第三天优化（多策略共振 + 扩展池）

**已采纳的改进**：
| # | 改进 | 效果 |
|---|------|------|
| 1 | H52W lookback 365→500天 | 解锁 H52W 数据源（日常扫描可用） |
| 3 | 退市股清理（SQ/MMC/PXD） | 消除日志噪音 |
| 4 | FT buy_threshold 60→40 | 技术面满足3/4条件可独立触发 |
| **6** | **多策略共振加仓（1.5×）** | **Sharpe 0.52→0.90（+73%）** |
| 9 | 滑点+手续费模拟 | 真实成本评估（0.05%+$0.005/股） |
| 10 | Walk-Forward 滚动验证 | 防过拟合工具 |

**已否决的改进**（回测验证后 Sharpe 下降）：

- MR 止损 2.0→1.5 ATR：Sharpe 0.52→0.31
- TM 追踪止损：收益 +3.20%→-5.05%
- 行业 RS 过滤：Sharpe 0.90→0.34（阻断个股强势）
- SPY 大盘过滤：Sharpe 0.90→0.34

**股票池扩展**：

- 新增8只：BABA/VRT/IBIT/GDX/CRCL/SNDK/LITE/LEU
- 删除3只退市：SQ/MMC/PXD
- 总计：127→135只，8个行业
- 参数调整：max_positions 15→20，max_daily_candidates 5→7，max_sector_positions 3→4
- 新增波动率缩放：高ATR%标的自动缩减仓位

**Walk-Forward 验证（2025全年，135只）**：
| 窗口 | 收益 | MDD | Sharpe | 交易 |
|------|------|-----|--------|------|
| Q1 2025 | +3.22% | 5.85% | 1.22 | 82 |
| Q2 2025 | +7.21% | 3.91% | 1.88 | 78 |
| Q3 2025 | +1.00% | 6.12% | 0.32 | 74 |
| Q4 2025 | +0.66% | 4.80% | 0.67 | 70 |
| **平均** | **+3.02%** | — | **1.02** | — |

**关键发现**：4/4季度全部正收益，消除了Q4亏损

---

### 第三天（2026-03-25）— 第四天优化（Regime接入 + 动态池）

**已完成的优化**：
| # | 改进 | 说明 |
|---|------|------|
| 1 | **历史基本面回测** | `FundamentalsHistoryProvider` 消除前视偏差（45天发布延迟） |
| 2 | **Market Regime 接入** | `MarketRegimeClassifier` → 回测+日常均接入5种市场状态 |
| 3 | **MR 评分器调优** | RSI(2)极端超卖+10、SMA200半分+7、BUY阈值60→50、Regime加成 |
| 5 | **动态股票池管理** | PoolManager：90天无BUY→观察、180天→候选淘汰 |
| 6 | **自动扫描部署** | `scripts/advisory_daily.bat`（工作日16:30）+ Task Scheduler |
| 7 | **评分趋势分析增强** | `compute_score_momentum()`（7日线性回归斜率）+ 信号翻转检测 |

**延后的优化**：

- 2年Walk-Forward回测验证（需联网下载2024全年数据）

**测试统计**：179 项 advisory 测试 + 442 项主系统测试 = 621 项全通过

---

### 第四天（2026-03-25）— 回顾反思功能

**回顾反思**：每日报告新增"未买入候选追踪"板块，追溯1-3交易日前BUY推荐的当前状态：

- VALID（仍有效）/ CAUTION（接近止损）/ MISSED（上涨超过止损距离）
- STOPPED（触发止损）/ WEAKENED（评分下降）/ FLIPPED（信号翻转）/ ENTERED（已入场）
- 基于止损距离比（非固定百分比）动态计算阈值（2026-04-05 优化）

---

### 第五天（2026-04-04）— Bug修复4项

| Bug           | 说明             | 修复方法     |
| ------------- | -------------- | -------- |
| H52W止损兜底      | 止损价格计算可能缺失约束   | 添加兜底约束逻辑 |
| PoolManager天数 | 实际天数计算错误       | 修复日历天数计算 |
| Regime假日回退    | 假日无法正确获取Regime | 添加假日回退逻辑 |
| 周报动量过滤        | 周报按周过滤动量逻辑错误   | 修复过滤条件   |

**测试**：829项通过（主系统596 + advisory 233）

---

### 第六天（2026-04-05）— 信号质量优化6项 + 系统迁移

**信号质量优化**（见"二、最新优化结果"章节）

**系统迁移**：

- 从 `cc_quant_horse/advisory/` 完整迁移至 `cc_quant_advisory/`
- 复制 `data/market_regime.py`（唯一外部依赖）
- 独立 `data/db/advisory.db`（5.3MB历史数据）
- 完整测试套件（24个测试文件，243项）
- 验证所有 imports 正常

**测试**：839项通过（主系统596 + advisory 243）

---

---

## 三-B、均线系统对比研究（2026-04-06）

### 数据扩展

将 `daily_prices` 从 2024-11-11 扩展至 **2020-01-01**（202,300行，135只股票）：

- 30只：来自 `cc_quant_horse/data/db/stocks_data.db`（直接复用，零网络请求）
- 105只：通过 yfinance 下载（约15秒完成）

```bash
python -m advisory.scripts.expand_data_2020
```

### 均线系统设计与5年回测结果

测试了两种纯均线系统，与综合评分系统进行对比：

| 策略             | 进出场逻辑                 | 年化         | 总收益     | MDD        | Sharpe   | 胜率        | 交易数  |
| -------------- | --------------------- | ---------- | ------- | ---------- | -------- | --------- | ---- |
| **综合评分（基准）**   | 4策略复合评分 + Ranker      | **+7.25%** | +41.76% | 21.14%     | **0.62** | **47.9%** | 1195 |
| J2 EMA8/21     | 金叉入场，死叉出场             | +6.44%     | +36.47% | **18.78%** | 0.52     | 39.0%     | 1148 |
| J1 MA Envelope | 上穿SMA20±3.5%上轨，跌破中线出场 | +4.40%     | +23.93% | 26.94%     | 0.38     | 39.4%     | 1299 |

**关键结论**：

- 综合评分在收益和Sharpe上整体领先，信号质量过滤（胜率47.9% vs 39%）是核心优势
- J2（EMA8/21）MDD最低（18.78%），可作为辅助出场或趋势方向过滤器
- J1（MA Envelope突破版）追高效应明显，5年表现最弱，不推荐单独使用

**详细研究文档**：`docs/strategies/策略对比研究.md`（含待测试方向）

---

### 第七天（2026-04-10）— 动态股票池扩充 + J2/N2M3 策略信号

**新增功能（3项）**：

#### 1. 动态股票池自动扩充

- `DynamicScanner.get_top_active_by_turnover(n=5)` — 每日盘后扫描成交额最高的5只S&P500/Nasdaq100成分股
- `PoolManager.auto_add_to_yaml()` — 如果不在核心池，自动写入 `universe.yaml` + 下载历史数据 + 重载池
- 行业映射：`YFINANCE_SECTOR_MAP` + `CHINESE_TO_YAML_SECTOR` 常量，未知行业归入 "alternatives"
- 集成到 `run_daily.py` 步骤1b（在加载股票池之后、更新价格数据之前）

#### 2. J2 / N2M3 策略信号扫描

- `advisory/scorers/strategy_signal_scanner.py`（新文件）：
  - `J2SignalDetector`：EMA8/21 金叉入场，止损 = 入场价 - 2×ATR14，无固定止盈
  - `N2M3SignalDetector`：复用 `_detect_pullback()` + `_entry_mode_b()`，止盈 = 3R
- 每日对全量核心池扫描，结果写入 `daily_scores`（strategy = `j2_signal` / `n2m3_signal`）
- 集成到 `run_daily.py` 步骤4b（独立于4个评分器，并行保存）

#### 3. 报告集成

- **日报**（`daily_report.py`）：新增"【策略信号扫描 — J2 / N2M3】"板块，列出当日BUY信号
- **周报**（`weekly_report.py`）：新增"【本周策略信号 — J2 / N2M3】"板块，汇总本周BUY信号
- `run_weekly.py`：从DB查询 `get_scores_history(strategies=[...], signal="BUY")` — 不重新扫描
- `STRATEGY_ABBR` 新增 `j2_signal→"J2"`、`n2m3_signal→"N2M3"`（回顾反思兼容）

**数据库扩展**：

- `get_scores_history()` 新增 `strategies: list[str]` 和 `signal: str` 可选参数（IN查询，向后兼容）

**测试**：310项全部通过（较之前296项增加14项）

| 新增测试文件                                                | 测试数 |
| ----------------------------------------------------- | --- |
| `test_dynamic_scanner_active.py`                      | 5   |
| `test_strategy_signal_scanner.py`                     | 14  |
| `test_pool_manager_auto_add.py`                       | 8   |
| `test_portfolio_db.py` 新增（get_scores_history扩展）       | 5   |
| `test_daily_report.py` 新增（strategy_signals）           | 4   |
| `test_weekly_report_extended.py` 新增（strategy_signals） | 5   |

---

### 第八天（2026-04-11）— 数据完整性修复 + 报告优化 + 信号质量改进

#### 1. 数据完整性：as_of_date 历史隔离

**根因**：`DataUpdater.update()` 的 `end_date` 固定写为 `datetime.now()`，与 `run_date` 完全无关。  
用 `--date 2026-04-06` 在 4月10日重跑时，数据下载截止到4月10日，评分用4月10日的EMA20作为入场价，却存入 `date="2026-04-06"` 的 DB 记录。

**修复**（`advisory/universe/data_updater.py`）：

- `update(symbols, as_of_date=run_date)`：下载截止 = `as_of_date + 1天`（yfinance end 不含）
- `get_daily_bars(symbol, as_of_date=run_date)`：读取时过滤 `index <= as_of_date`
- 存量有效 bar 数检查也改用 `as_of_date` 过滤

**修复**（`advisory/run_daily.py`）：

- `updater.update(symbols, as_of_date=run_date)` — 传入报告日期

#### 2. 动态扫描数据隔离

**根因**：`DynamicScanner.get_top_active_by_volume()` 用 `period="2d"` 获取实时成交量，历史重跑时使用未来数据。

**修复**（`advisory/universe/dynamic_scanner.py`）：

- 新增 `as_of_date` 参数，传入时改用 `start/end` 精确日期窗口（取 as_of_date 前5天保证至少1个交易日）
- `run_daily.py` 传入 `as_of_date=run_date`

#### 3. 日报展示优化（4项）

**修改文件**：`advisory/reports/daily_report.py`、`advisory/config/advisory_settings.yaml`

| 改动                  | 旧值      | 新值                                               |
| ------------------- | ------- | ------------------------------------------------ |
| J2/N2M3 每类最多展示      | 5条      | **10条**（`max_strategy_signals: 10`）              |
| NEW CANDIDATES 每日最多 | 7只      | **10只**（`max_daily_candidates: 10`）              |
| 市场状态 UNKNOWN        | 显示原始字符串 | **中文说明**（`_REGIME_CN` 映射，如"未能判断（SPY/VIX 数据不足…）"） |
| 回顾反思日期格式            | "X日前"   | **"4月X日"**（从 `prior_date` 解析），总量上限30条            |

#### 4. N2M3 排序改用量比 + RSI

**根因**：`rank_score = r_multiple` 固定为3.0，所有信号等分无法区分质量。

**修复**（`advisory/scorers/strategy_signal_scanner.py`）：

- `rank_score = vol_ratio`（突破日成交量 / 20日均量），量比越高排名越靠前
- RSI(14) 写入 reason 字符串（50-70 健康区间，>70 追高风险，<50 动能偏弱）
- 新引入：`from advisory.scorers.indicators import rsi as _rsi`
- reason 格式：`"N2回调突破结构高点(近5日内) 量比2.3x RSI=58 SL=242.23"`

#### 5. 回顾反思资格判断修复（Bug Fix）

**根因**：`_reconstruct_prior_candidates` 用 `score >= 70` 同时作为资格门槛和入场价挑选依据。  
导致：TM(65分BUY) + FT(75分BUY) → Ranker认为 buy_count=2，进入候选；Retrospective只有FT通过70门槛，count=1<2，被漏掉。

**修复**（`advisory/reports/retrospective.py`）：

- **资格判断**：计数所有主策略 `signal="BUY"`（无分数门槛，对齐 Ranker 的 `buy_count` 逻辑）
- **入场价选取**：在所有 BUY 策略中按分数降序选最高分且有 `entry_price` 的行
- 效果：消除回顾反思与日报推荐之间的遗漏股票

#### 历史周报运行方式（新增说明）

```bash
# 历史周报：传入目标周的周一日期
python -m advisory.run_weekly --week 2026-04-07
python -m advisory.run_weekly --week 2026-03-30
```

`run_weekly` 自动检查该周每日扫描完整性，缺失天会调用 `run_daily_scan(date, config)` 补做（内含 `as_of_date=date`，数据不会引入未来价格）。

---

### 第十三天（2026-04-24）— 日报/周报展示全面优化

> 策略研究阶段已于 2026-04-18 彻底关闭。本次进入**运营成熟化**阶段，专注报告质量与实用性。

#### 1. 日报：回顾反思 3 项改进

| 改动 | 旧值 | 新值 | 目的 |
| --- | --- | --- | --- |
| 回溯交易日数 | 3天 | **5天** | 捕捉更长时间窗口内未买入的机会 |
| 原因栏评分来源 | 策略分（最高单策略分）| **综合得分（Ranker composite）** | 与 NEW CANDIDATES 栏的分数口径一致，消除混淆 |
| HTML 颜色 | 无 | **VALID 绿 / CAUTION 红 / MISSED 紫** | 视觉快速识别候选状态 |

**实现**：
- `retrospective.py`：`RetrospectiveItem` 新增 `today_composite` 字段；`analyze()` 新增 `today_composite_scores` 参数；`_determine_status()` 优先使用 Ranker composite 构建 verdict
- `run_daily.py`：调用前构建 `today_composite_scores = {c["symbol"]: c["composite_score"] for c in candidates}` 并传入
- `daily_report.py`：HTML 行增加 `_RETRO_ROW_STYLE` / `_RETRO_ICON_STYLE` 映射

#### 2. 周报：评分动量栏目重设计

| 问题 | 旧设计 | 新设计 |
| --- | --- | --- |
| 斜率无门槛（低分也上榜） | 无过滤 | **周五综合分 ≥ 60 才上榜** |
| 斜率数据天数不固定 | `min_days=3` | **本周实际交易日数（通常5天）** |
| "连续BUY"按策略维度统计（FT常年不变） | FT×5天 之类 | **"全周综合分高位"**：按最低分排名，展示日序分值（颜色编码：70+绿/55-69橙/低红） |

**实现**：
- `run_score_analysis.py`：`analyze_rising` 新增 `min_last_day_score` 参数；新增 `analyze_weekly_high_floor(pivot, week_dates, top_n=10)` 函数
- `weekly_report.py`：`_get_score_momentum` 返回三元组 `(rising, high_floor, week_dates_list)`；`_format_score_momentum` / `_build_score_momentum_html` 全面重写

#### 3. 周报：策略信号栏目重设计

| 问题 | 旧设计 | 新设计 |
| --- | --- | --- |
| J2/N2M3/N5M3 混在一张表，无法区分 | 单表按时间排 | **三个独立栏目，按策略分段** |
| 无法看某只股票本周持续性 | 每条信号独立行 | **按股票聚合**：显示出现天数、所有日期、周五是否在榜（✓绿/✗红） |

**实现**：`weekly_report.py` 新增 `_build_strategy_signals_html(signals, week_end)`；`_format_strategy_signals(signals, week_end)` 重写

#### 4. 测试状态

- 334项全部通过（0新增测试；修复1个已有 bug：`test_strategy_signals_empty_shows_no_signal` 断言串过时）
- 2个测试文件同步更新：`test_daily_report.py`（`RetrospectiveItem` 新字段）、`test_weekly_report_extended.py`（mock 数据格式 + 断言）

---

## 四、下一步工作计划（2026-04-25 更新）

> **策略研究阶段已关闭**（2026-04-18）。当前进入**运营成熟化**阶段。

### P1+P2 已完成（2026-04-25）

| 功能 | 文件 | 说明 |
| --- | --- | --- |
| **P1-A** Market Pulse 硬门控 | `daily_report.py` | RED 时 NEW CANDIDATES 上方显示红色警示横幅（终端+HTML） |
| **P1-B** 策略信号连续天数 | `daily_report.py`, `run_daily.py` | 日报策略信号旁标注"连续第N天"（终端+HTML） |
| **P1-C** 回顾反思周统计 | `weekly_report.py`, `run_weekly.py` | 周报新增 VALID/CAUTION/MISSED 汇总 + 明细表 |
| **P2-A** 实盘SOP文档 | `docs/plans/实盘SOP.md` | 从 Advisory 信号到 IB 下单完整操作手册 |
| **P2-B** 行业轮动分析 | `weekly_report.py` | 周报新增候选+N2M3/N5M3 行业分布 + 共振行业标注 |
| **P2-C** Market Pulse 周度趋势 | `weekly_report.py` | 周报新增每日 GREEN/YELLOW/RED 汇总 + 详情 |
| **P2-D** 假设入场绩效追踪 | `portfolio_db.py`, `run_daily.py`, `daily_report.py`, `weekly_report.py` | 每次新进候选自动建假设入场，追踪 stop/profit，日报展示开仓状态，周报展示胜率/均R |

**DB 新增四张表**（`portfolio_db.py`）：
- `retro_log`：每日回顾反思结果持久化（供周报查询）
- `market_pulse_log`：每日 Market Pulse 信号持久化（供周报查询）
- `daily_candidates_log`：每日候选持久化（供周报行业轮动，含 entry_price/stop_loss/take_profit）
- `hypo_trades`：假设入场追踪记录（每次新进候选自动建仓，追踪至 stop/profit/expired）

### hypo_trades Bug修复（2026-04-25）

首次运行周报时发现三类数据质量问题，全部修复：

| Bug | 现象 | 根因 | 修复 |
| --- | --- | --- | --- |
| **负持仓天数** | C 显示 -3天 | 历史补跑时 `run_date=4/21` 检查 `entry_date=4/24` 的持仓并关闭 | `_manage_hypo_trades` 检查循环加守卫：`entry_date > run_date` 则跳过 |
| **同日平仓** | ARM 显示 0天 | 新建仓后立即进入 OHLC 检查，入场当天 high≥tp 触发止盈 | OHLC 检查前加守卫：`entry_date == run_date` 则跳过 |
| **周报字段全零** | OPEN 持仓 0.0%/0.00R/0天 | `run_weekly.py` 从 DB 取 raw 行，缺少运行时计算字段 | 获取 `hypo_open` 后即时补算 `holding_days`（week_end - entry_date）+ 从 `daily_prices` 读最近收盘价 |
| **同 symbol 重复建仓** | LITE 有两笔 OPEN | consecutive_days 重置为1时未检查是否已有 OPEN 持仓 | 建仓前查 `existing_open_symbols`，已有 OPEN 则跳过 |

**DB 数据修复**：
- ARM（id=9）：exit_date=entry_date=4/22，重置为 OPEN
- C（id=3）：exit_date=4/21 < entry_date=4/24，重置为 OPEN
- LITE 重复：删除多余的 4/21 记录

---

### 下一步优化方向（P3，按优先级排序）

#### P0 — 运营保障（最优先，仍未完成）

| # | 任务 | 文件 | 说明 |
| --- | --- | --- | --- |
| 1 | **重新注册 Task Scheduler** | `advisory\scripts\setup_scheduled_tasks.bat` | 迁移后从未注册，16:30/17:00 自动扫描均未运行 |

#### P3-A — hypo_trades 质量强化（高价值）

| # | 任务 | 说明 |
| --- | --- | --- |
| 1 | **部分止盈规则** | 到达 2R 时平一半仓（锁定利润），剩余半仓以止损追踪；当前全仓一次 3R |
| 2 | **止损追踪（Trailing Stop）** | 到达 1R 后将止损上移至成本价（保本止损）；避免盈利回吐 |
| 3 | **持仓上限去重** | 同一 symbol 只保留最新一笔，历史笔标记 SUPERSEDED（而非删除，保留历史记录） |
| 4 | **单元测试补充** | 为 `_manage_hypo_trades` 的4种情形各写1个测试（新建/历史跳过/同日跳过/止盈） |

#### P3-B — 报告体验优化（中等价值）

| # | 任务 | 说明 |
| --- | --- | --- |
| 1 | **日报：hypo_trades 持仓按天数排序** | 当前按 DB id 顺序，改为按 entry_date 升序（最老的持仓在前，提醒到期风险） |
| 2 | **周报：hypo_trades 胜率累计统计** | 除本周外，额外显示历史所有已平仓的累计胜率/均R（`get_closed_hypo_trades` 无日期过滤） |
| 3 | **周报：sector rotation 图表化** | 当前为文字表格，可改为简易 ASCII 柱状图或 HTML 进度条显示行业集中度 |
| 4 | **Market Pulse 阈值复盘** | 回顾过去4周的 RED/YELLOW 触发是否与实际大盘走势吻合，必要时调整 VIX/SPY 阈值 |

#### P3-C — 系统健壮性（低优先级）

| # | 任务 | 说明 |
| --- | --- | --- |
| 1 | **as_of_date 隔离测试** | 补充单测验证历史重跑不引入未来数据 |
| 2 | **Retrospective 资格逻辑测试** | 补充边界用例：TM(65)+FT(75) 共振场景 |
| 3 | **N2M3 量比排序测试** | 验证量比越高排名越靠前 |
| 4 | **hypo_trades 完整测试套件** | 新建/历史跳过/同日跳过/止盈/止损/到期/周报补算 共7个测试 |

---

### 执行优先级总结（2026-04-25）

```
立刻 P0:
  Task Scheduler 重新注册（最长拖延项，每日扫描靠手动运行）

近期 P3-A: ✅ 已完成（2026-04-25）
  hypo_trades 单元测试（13个，覆盖 DB 层+逻辑层7种场景）
  持仓去重改为 SUPERSEDED 状态（保留历史记录，不计入绩效统计）

中期 P3-B:
  周报累计胜率统计
  Market Pulse 阈值复盘

永久关闭（禁止重新提议）:
  量过滤（R12/R8/RF1）、利润率（RF2）、评分排序v1（RS1/RS2）
  出场优化（R2分段锁利）、大盘过滤（R3 SMA200）
  N2内部参数（A1动态窗口/B1回调完成）
```

---

### 第十天（2026-04-15）— 因子研究 RF1/R8，量过滤方向全面否决

#### 1. 回测框架扩展（基础设施）

**`make_nd_signal` 新增参数**（`advisory/backtest/nd_signals.py`）：

- `rs_min` + `spy_close`：RS(6M) 相对强度过滤，动态计算（每信号日实时 vs 截至当日SPY）
- `wyckoff_theta`：科威夫需求激活——突破日量 / 回调窗口均量 ≥ θ
- `wyckoff_no_supply`：科威夫无供给——回调后半段均量 < 前半段均量

**`MABacktester` 新增 `signal_fn_override`**（`advisory/backtest/ma_backtester.py`）：
允许外部直接传入信号函数，不必注册全局 SIGNAL_REGISTRY。

#### 2. RF1 回测结果（N2M3 + RS(6M) > 1.0）

| 策略         | 年化      | Sharpe   | MDD        | 胜率    | 交易数 |
| ---------- | ------- | -------- | ---------- | ----- | --- |
| N2M3 基线    | +15.16% | 1.01     | 15.53%     | 38.7% | 256 |
| R5 ROE>15% | +15.04% | **1.03** | **15.33%** | 38.3% | 240 |
| RF1 RS>1.0 | +15.52% | 0.97     | 15.49%     | 35.1% | 251 |

**结论**：RS 过滤降低 Sharpe，改变收益结构为"低胜率×大盈利"的趋势追踪型；N2M3 已内含近期动量信息，RS 重复过滤同维度。**RF1 否决。**

#### 3. R8 科威夫系列回测结果（6变体）

| 策略            | 年化      | Sharpe | MDD    | 说明       |
| ------------- | ------- | ------ | ------ | -------- |
| R8_b10（θ=1.0） | +14.36% | 0.88   | 25.81% | MDD 反向扩大 |
| R8_b12（θ=1.2） | +13.75% | 0.89   | 19.60% | —        |
| R8_b15（θ=1.5） | +10.83% | 0.77   | 19.22% | —        |
| R8_b20（θ=2.0） | +12.50% | 0.94   | 15.28% | 最接近基线但仍低 |
| R8_ns（无供给）    | +9.77%  | 0.69   | 23.24% | —        |
| R8_full（双条件）  | +9.28%  | 0.69   | 17.39% | —        |

**结论**：全线无效，最高 Sharpe 0.94 < 基线 1.01。R8_b10 交易数反而多（264笔），θ=1.0几乎恒成立。根因：N2M3 价格条件（突破结构高点）已内含 Wyckoff 逻辑，量过滤信息冗余。**R8 全系否决。**

**量过滤统一结论**：R12（绝对量比）、R8（相对量比）、RF1（动量RS）三系列全部失败。**量和动量维度对 N2M3 入场过滤无效，不再探索。**

#### 4. 架构升级（第一轮回测后）

**`compute_breakout_score(bars, pullback)` 新增**（`advisory/backtest/nd_signals.py`）：

- 4维度复合评分（0-10分）：close_location（收盘位置）、upper_shadow（上影线比例）、vol_contraction（回调缩量程度）、vol_expansion（突破日放量程度）
- 每维度 0-2.5 分，总分 0-10

**`make_nd_signal` 新增质量评分参数**：

- `include_quality_score=True`：BUY 信号 extra_data 携带 quality_score
- `quality_score_min=N`：设硬门槛（用于 RS2 系列）

**`MABacktester` 排序逻辑升级**：同日多信号按 quality_score 降序排（替代原"当日涨幅"排序）

**新注册策略**：RF2、RF2b、RS1、RS2_t40、RS2_t50、RS2_t60

#### 5. 第二轮回测结果（质量因子系列）

| 策略                | 年化      | Sharpe   | MDD    | 交易数 | 结论        |
| ----------------- | ------- | -------- | ------ | --- | --------- |
| R5 基线（ROE>15%）    | +15.04% | **1.03** | 15.33% | 240 | ✅ 最优，基准不变 |
| RF2（ROE + 利润率>8%） | —       | 0.82     | 20.86% | —   | ❌ 否决      |
| RS1（评分排序，无门槛）     | —       | 0.90     | 17.29% | —   | ❌ 否决      |

**RF2 否决根因**：profit_margin>8% 过滤掉金融/工业板块高ROE个股，这些恰是 N2M3 强信号来源；收益降低 + MDD 反升双杀。ROE 已代表真正资本效率，利润率信息冗余。

**RS1 否决根因**：原"当日涨幅"排序本身有效（强突破延续性）；close_location/upper_shadow 与涨幅高度相关，替换后信息损失而非增益。评分公式需要结构性独立特征（回调深度、趋势年龄、突破幅度 vs ATR）。

**RS2 系列跳过**：RS1 已失败，评分门控系列跳过，等待 v2 评分公式。

**质量因子统一结论**：第二轮三方向（RF2/RS1/RS2）全部否决，R5 仍为最优（Sharpe 1.03）。**下阶段转向出场优化（R2 分段锁利）+ R5 稳健性年度分层验证。**

---

### 第十一天（2026-04-16）— 出场/大盘维度穷举，R5 定为最终最优

**R2 分段出场（2R/4R）**：Sharpe 0.75，MDD 23.20%。TP2=4R 极难触达，TP1 后 SL 移到成本造成浮盈大幅回撤计入 MDD；固定 3R 反而是最优出场形态。**R2 否决。**

**R3 SPY>SMA200 严格大盘门控**：5 年 Sharpe 0.688，2022 反而更差（-4.35% vs N2M3 的 -3.82%），2023 恢复期延迟入场损失 -9pp。SMA50 已是最优大盘过滤参数。**R3 否决。**

**R5 年度稳健性验证**：4/5 年正收益，2022 熊市仅亏 -3.82%（SPY -19%），防御性突出。R5 实盘可行性确认。

**结论**：入场（量/动量/质量因子全部失败）、出场（MA5 跟踪 / 固定 3R / 分段出场，3R 最优）、大盘过滤（SMA50/SMA200，SMA50 最优）三个维度全面穷举，**R5 = N2M3 + ROE>15% + 固定 3R + SPY>SMA50 是最终最优组合**。策略研究阶段结束。

---

### 第十二天（2026-04-18）— N2 内部参数研究，最后两条线索关闭

> **背景**：此前所有研究都是 N2 **外部**叠加过滤（量/动量/质量/出场/大盘）。本轮首次也是最后一次测试 N2 **内部**参数。

#### A1 — 动态 structure_high 窗口（❌ 严重恶化）

**假设**：N2 入场判定中固定的"前 10 K"窗口不合理，应当与"距离上一次趋势启动有多远"动态相关。

**实现**（`advisory/backtest/nd_signals.py`）：

- 新增 `_find_last_ma5_cross_up_pos`：从当前位置往前搜索最近一次 MA5 上穿 MA20 的位置（max_lookback=50）
- `_entry_mode_b` 新增 `dynamic_structure: bool` 参数，True 时用 cross-up 锚点替代固定 10K 窗口
- `make_nd_signal` 新增 `dynamic_structure_high: bool` 参数

**结果**：年化 +15.16%→+7.16%、Sharpe 1.01→0.57、MDD 15.53%→26.24%、胜率 55.9%→42.1%、盈亏比 2.48→1.63。**全维度恶化**。

**根因**：MA cross-up 与"前期趋势高点"语义不一致。锚点找到的位置过早 → structure_high 抬升 → 过滤掉大量有效信号；过晚 → structure_high 与近期高点重合 → 假突破未被过滤。MDD 区间提前到 2021-11 持续 12 个月。**A1 否决。**

#### B1 — 回调完成确认（❌ 无效约束）

**假设**：baseline `_detect_pullback` 只验证"出现过回调"，未验证"完成"。理论上完整 N2 形态需要 MA5 重新追上 MA20 后才算回调结束。

**实现**：`_detect_pullback` 新增 `require_complete: bool` 参数。True 时要求 pullback_low 之后存在至少一根 K 线满足 MA5 ≥ MA20。

**结果**：年化/Sharpe/MDD/胜率/盈亏比/交易数与 N2M3 baseline **小数后两位完全一致**。

**根因**：N2 入场条件（close > structure_high + MA5 > MA20）已经隐式包含"回调完成" —— 强突破 + 金叉是回调走出去的必要伴生现象。B1 几乎从未真正过滤掉任何信号。**B1 否决（无效约束）。**

#### N2 内部参数最终结论

| 维度                    | 假设               | 实测               | 结论           |
| --------------------- | ---------------- | ---------------- | ------------ |
| structure_high 窗口（A1） | 固定 10K 截断长趋势真实高点 | Sharpe 1.01→0.57 | 方向错误，永久关闭    |
| 回调完成确认（B1）            | 仅检测"发生回调"未检测"完成" | 与 baseline 完全一致  | 入场条件已隐含完成，无效 |

**研究价值**：本轮首次确认 N2 入场逻辑是**自洽的最小完整体** —— 既不能松（R7/A1），也不需要更紧（B1）。N2M3 内部参数永久关闭。

**总体结论**：入场（外部因子全否+内部参数全否）、出场（穷举完成）、大盘（穷举完成），**所有可调维度已全面穷举，R5 是唯一最优解。策略研究正式结束。**

---

## 五、关键设计决策记录

### 2026-03-24 多策略共振加仓

- **结论**：对同一只股票同时获得2个以上BUY信号的，仓位乘以1.5×
- **效果**：Sharpe 0.52→0.90（+73%）
- **原因**：多策略共振是最有效的噪声过滤机制

### 2026-03-24 已否决方向

- **追踪止损（TM）**：收益 +3.20%→-5.05%，多数交易不超3ATR，追踪反而截断利润
- **行业RS过滤**：Sharpe 0.90→0.34，阻断了"行业暂弱但个股强势"的有效信号
- **SPY大盘过滤**：Sharpe 0.90→0.34，SPY<SMA50期间仍有个股机会
- **MR方向放弃**：美股MR Sharpe天花板<1.0，美股长期牛市结构性压制均值回归

### 2026-04-05 Composite公式调整

- **旧公式**：`max(best×0.7, weighted_avg)` — 单强策略可主导
- **新公式**：`best×0.5 + weighted_avg×0.5` — 多策略共振效果更显著
- **配套**：`min_buy_count=2` 硬门槛，避免单策略假信号

### 2026-04-11 数据完整性三层隔离

- **问题**：`run_date ≠ today` 时（历史重跑、周末运行），DataUpdater 和 DynamicScanner 均使用 `datetime.now()` 下载数据，导致报告标签为4月6日但价格为4月10日
- **修复**：`as_of_date = run_date` 参数贯穿 DataUpdater.update → get_daily_bars → DynamicScanner.get_top_active_by_volume 三层
- **原则**：以 run_date 为数据时间边界，下载不超过，读取不越过

### 2026-04-11 Retrospective资格逻辑修复

- **问题**：资格判断（是否有≥2策略BUY）和入场价挑选均用 `score>=70` 过滤，比 Ranker 更严格，导致低分BUY策略被漏计，部分候选股票从回顾反思中消失
- **修复**：资格判断改为"所有 signal=BUY 的主策略计数"（无分数门槛），入场价挑选仍选最高分
- **影响**：彻底对齐 Ranker 的 buy_count 逻辑，回顾反思不再遗漏任何被推荐的股票

### 2026-04-11 N2M3 排序指标改进

- **问题**：`rank_score = r_multiple = 3.0`（固定），所有 N2M3 信号等分，无法区分质量
- **修复**：`rank_score = vol_ratio`（突破日量/20日均量），量比越高 → 突破越有共识 → 排名越靠前
- **新增**：RSI(14) 写入 reason 字符串，供人工参考动能强弱（50-70健康，>70追高风险）

---

## 六、输出文件说明

| 文件      | 位置                                                | 说明           |
| ------- | ------------------------------------------------- | ------------ |
| 日报 HTML | `advisory/output/advisory_YYYY-MM-DD.html`        | 每日推荐报告，含回顾反思 |
| 周报 HTML | `advisory/output/advisory_weekly_YYYY-MM-DD.html` | 每周汇总         |
| 评分 CSV  | `advisory/output/scores_YYYY-MM-DD.csv`           | 135只股票评分宽表   |
| 回测结果    | `advisory/output/backtest_*/`                     | 回测各策略详细CSV   |
| 日志      | `advisory/output/daily_scan.log`                  | 每日扫描日志       |
| 数据库     | `data/db/advisory.db`                             | 价格缓存+组合+评分历史 |

---

## 七、测试统计

| 时间                  | 测试数                            | 说明         |
| ------------------- | ------------------------------ | ---------- |
| 2026-03-25（第三天）     | 179项 advisory                  | 基础测试套件     |
| 2026-03-25（第四天）     | 179项 advisory + 442项主系统 = 621项 | 接入主系统测试    |
| 2026-04-04（第五天）     | 233项 advisory + 596项主系统 = 829项 | Bug修复后     |
| 2026-04-05（第六天）     | 243项 advisory + 596项主系统 = 839项 | 信号质量优化6项后  |
| 2026-04-10（第七天）     | 310项 advisory（新增J2/N2M3/动态池测试） | 动态池+信号扫描   |
| **2026-04-11（第八天）** | **310项（本次未新增测试，待补充）**          | 数据完整性+报告优化 |
| **2026-04-25（第十四天）** | **334项（P1+P2 功能实现，无新增测试）**   | P1-A/B/C + P2-A/B/C/D |
| **2026-04-25（第十四天，续）** | **347项（+13 hypo_trades 测试）**   | P3-A 单测 + SUPERSEDED 逻辑 |

> ⚠️ **测试缺口**：`as_of_date` 隔离逻辑、Retrospective 资格修复、N2M3量比排序均无单元测试，需在后续阶段补充
