# Advisory 模块全面优化设计文档

> 日期：2026-03-24 | 状态：评审通过（v2） | 方案：A（数据基础优先）

## 概述

对 `advisory/` 个股策略建议系统的 7 项优化，按"先夯实数据基础，再逐层推进"顺序执行。

**执行顺序**：基本面回测 → market_regime接入 → MR调优 → 长区间验证 → 动态股票池 → 自动扫描部署 → 趋势分析

---

## 任务 1：基本面数据接入回测

### 问题

- 回测中 `FundamentalTechScorer` 的基本面部分（0-50分）常为空，策略退化为纯技术面评分
- 当前 `--no-fundamentals` 跳过基本面；即使传入基本面数据，也是当前快照（前视偏差）

### 设计

**新增 `FundamentalsHistoryProvider`**（扩展 `advisory/universe/fundamentals.py`）：

```python
class FundamentalsHistoryProvider:
    """历史基本面数据提供器（季度快照）"""

    def fetch_history(self, symbol: str) -> list[dict]:
        """
        用 yfinance ticker.quarterly_financials + quarterly_balance_sheet
        构建历史季报序列。

        yfinance 返回原始财务报表行项目，需手动计算指标：
        - PE = close_price / (Net Income / Shares Outstanding)
          close_price 从同期 OHLCV 获取
        - ROE = Net Income / Total Stockholder Equity（来自 balance_sheet）
        - revenue_growth = (当季 Total Revenue / 去年同季 Total Revenue) - 1
          需要至少 5 个季度数据才能计算
        - profit_margin = Net Income / Total Revenue
        - market_cap = close_price × Shares Outstanding

        yfinance 通常返回最近 4-8 个季度的报表（约 1-2 年）。

        返回: [{report_date, available_date, pe_ratio, roe, revenue_growth, ...}]
        其中 available_date = report_date + 45天（SEC 10-Q 发布滞后）
        """

    def _compute_metrics(self, financials: pd.DataFrame,
                         balance_sheet: pd.DataFrame,
                         price_data: pd.DataFrame) -> list[dict]:
        """
        从原始财务报表计算 FT scorer 需要的指标。
        每项指标缺失时设为 None（FT scorer 已处理 None 值）。
        """

    def get_as_of(self, symbol: str, as_of_date: str, history: list[dict]) -> dict | None:
        """获取截至指定日期最近已发布的基本面快照"""
```

**降级路径**：
- 若 yfinance 季报数据不可用（小市值/非美公司），该标的回退为 `fundamentals=None`
- FT scorer 已有 `if fundamentals: ... else: reasons.append("无基本面数据")` 处理
- 实施前用 3-5 只代表性股票（AAPL/NVDA/BABA/LEU/IBIT）验证数据覆盖度

**回测引擎改造**（`backtester.py`）：
- `run()` 新增参数 `fundamentals_history: dict[str, list[dict]] | None`
- 主循环中根据 `today` 调用 `get_as_of()` 获取当日可用的基本面
- 原 `fundamentals` 参数保留（日常扫描用当前快照）

**`run_backtest.py` 改造**：
- 新增 `--fundamentals-mode` 参数：`historical`（默认）/ `current`（原行为）/ `none`（跳过）
- 移除旧的 `--no-fundamentals`（保留为 `--fundamentals-mode none` 的别名）

### 文件变更

| 文件 | 变更 |
|------|------|
| `advisory/universe/fundamentals.py` | 新增 `FundamentalsHistoryProvider` 类（含 `_compute_metrics`） |
| `advisory/backtest/backtester.py` | `run()` 新增 `fundamentals_history` 参数，主循环按日查询 |
| `advisory/run_backtest.py` | 新增 `--fundamentals-mode` 参数，编排历史基本面获取 |
| `advisory/config/advisory_settings.yaml` | `data` 节新增 `fundamentals_mode: historical` 默认值 |
| `tests/advisory/test_fundamentals_history.py` | 新增测试（含降级路径、指标计算） |
| `tests/advisory/test_backtester.py` | 新增带基本面回测的测试 |

---

## 任务 2：Market Regime 接入

### 问题

- `data/market_regime.py` 已有完整的 5 状态分类器（TRENDING_UP/TRENDING_DOWN/RANGING/HIGH_VOL/PANIC）
- 4 个 Scorer 都接受 `market_regime` 参数，但只有 MR 使用（PANIC 不加分）
- `run_daily.py:213` 硬编码 `market_regime="UNKNOWN"`
- 回测引擎不传 `market_regime`

### 设计

**A. run_daily.py 接入**：
- 导入 `MarketRegimeClassifier`，扫描前计算当日 regime
- 传入各 Scorer 的 `score()` 调用
- 传入报告生成（替换 `"UNKNOWN"`）

**B. 回测引擎接入**：
- 现有 `MarketRegimeClassifier` 从 SQLite 读取 SPY/VIX 数据，但回测引擎使用内存 DataFrame
- **解决方案**：给 `MarketRegimeClassifier` 新增 `compute_from_dataframes(spy_df, vix_df)` 方法，接受 DataFrame 输入而非只读 SQLite（避免不必要的 I/O）
- 回测启动时调用此方法预计算整个区间的 regime 序列
- 主循环每天取 regime，传入 `scorer.score(..., market_regime=regime)`
- Regime 基于截至当日（含当日）的数据计算，无前视偏差

**C. Scorer 增强（保守策略）**：
- TM / H52W / FT 三个 Scorer 暂不改评分逻辑，仅在 `reason` 中记录 regime 供参考
- MR 的 regime 增强在任务 3 中单独处理（MR 已有 regime 相关逻辑，是延续而非新增）
- 后续如需 TM/H52W/FT 利用 regime 调整评分，通过配置开关控制（默认关闭）
- 理由：SPY 大盘过滤已验证 Sharpe 下降，regime 过滤需谨慎

**D. VIX 数据**：
- 日常扫描：yfinance 实时拉取 `^VIX`
- 回测：`run_backtest.py` 数据下载阶段包含 `^VIX`
- 配置化：`advisory_settings.yaml` 新增 `regime_symbols: ["SPY", "^VIX"]`

### 文件变更

| 文件 | 变更 |
|------|------|
| `advisory/run_daily.py` | 导入 MarketRegimeClassifier，替换 `"UNKNOWN"` |
| `data/market_regime.py` | 新增 `compute_from_dataframes()` 方法 |
| `advisory/backtest/backtester.py` | 预计算 regime 序列，传入 scorer |
| `advisory/run_backtest.py` | VIX 数据下载 |
| `advisory/config/advisory_settings.yaml` | 新增 `regime_symbols` 配置 |
| `tests/advisory/test_backtester.py` | 新增 regime 传入测试 |
| `tests/advisory/test_run_daily.py` | mock regime 测试 |

---

## 任务 3：MR 评分器调优

### 问题

MR 触发极少：需 RSI≤30 + 布林下轨 + SMA200向上 + 恐慌量 = 全满才够 BUY≥60 分。

### 设计

**参数调整**（均写入 `strategies.yaml`，回测验证后确定最终值）：

| 调整项 | 当前 | 目标 | 理由 |
|--------|------|------|------|
| BUY 阈值 | 60 | 50 | 降低触发门槛 |
| RSI 超卖分值 | 25 | 30 | 核心信号权重提升 |
| SMA200 向下但价格在其上方 | 0分 | 7分 | 回调不等于趋势反转 |
| **新增** RSI(2) 极端超卖 | — | RSI(2)≤10: +10分 | 捕捉急速下跌反弹 |
| regime 加分 | PANIC/CRISIS不加5分 | TRENDING_UP额外+5 | 趋势中回调更安全 |

**代码变更**：
- `mean_reversion.py`：新增 RSI(2) 计算、SMA200 半分逻辑、regime 增强
- `indicators.py`：RSI 函数已支持自定义 period，无需改动
- `strategies.yaml`：MR 部分新增 `rsi2_period`, `rsi2_extreme`, `buy_threshold` 等参数

### 验证

- 修改后用 2025 H2 回测对比 MR 触发频率和 Sharpe 变化
- 如 Sharpe 下降则回退，记录到 `project_advisory_optimization.md`

### 文件变更

| 文件 | 变更 |
|------|------|
| `advisory/scorers/mean_reversion.py` | RSI(2)、SMA200半分、regime增强、阈值调整 |
| `advisory/config/strategies.yaml` | MR 参数新增 |
| `tests/advisory/test_mean_reversion.py` | 新增调优后的测试用例 |

---

## 任务 4：更长回测区间验证

### 设计

- **数据范围**：2024-01-01 ~ 2025-12-31（2 年），135 只股票 + SPY + VIX
- **使用历史基本面**（任务 1 完成后）
- **Walk-Forward**：`--walk-forward 4`（每 6 个月一段）
- **对比基准**：当前 2025 H2 结果（Sharpe 1.02，4/4 正收益）

**输出**：
- 对比报告 CSV（`advisory/output/backtest_2024_2025_comparison.csv`）
- 关注指标：MR 触发频率、FT 基本面对入场质量的改善、跨年度 Sharpe 稳定性

### 执行方式

```bash
# 下载 2024-2025 数据
python -m advisory.run_backtest --start 2024-01-01 --end 2025-12-31 \
    --fundamentals-mode historical --walk-forward 4
```

### 文件变更

无新代码（使用任务 1-3 的成果）。可能微调参数。

---

## 任务 5：动态股票池管理

### 设计

**新增 `advisory/universe/pool_manager.py`**：

```python
class PoolManager:
    """股票池动态管理"""

    def __init__(self, db: PortfolioDB, config: dict):
        """
        db: PortfolioDB 实例（含 daily_scores 表）
        config: pool_management 配置节
        """

    def evaluate_removals(self, symbols: list[str], spy_data: pd.DataFrame) -> list[dict]:
        """
        淘汰候选评估。

        数据来源：
        - score_history 从 db.get_scores_history(symbol, days=removal_candidate_days) 获取
          返回格式: [{date, symbol, TM_score, TM_signal, H52W_score, ...}]
          （与 run_score_analysis.py 使用的同一数据源）
        - RS 计算：用 spy_data 和 DataUpdater 获取的标的日线计算 20日相对强度

        规则：
        - 连续 90 天无 BUY 信号 + RS < SPY → 标记"观察"
        - 连续 180 天无信号 → 标记"候选淘汰"
        返回: [{symbol, status, reason, last_buy_date}]
        """

    def evaluate_additions(self, discovery_history: list[dict]) -> list[dict]:
        """
        纳入候选评估。

        数据来源：
        - discovery_history 从 db.get_discovery_log() 获取
          需在 PortfolioDB 新增 discovery_log 表记录 DynamicScanner 每次发现

        规则：
        - DynamicScanner 连续 3 次（3周）发现 → "观察池"
        - 观察池 30 天评分后 → "正式池"
        返回: [{symbol, status, reason, first_seen, score_days}]
        """
```

**规则**：
- 淘汰需人工确认（周报中列出候选），不自动删除 `universe.yaml`
- 观察池标的开始评分但不下单
- 回测中不启用（静态池），仅日常扫描生效

**配置**（`advisory_settings.yaml` 新增）：
```yaml
pool_management:
  removal_watch_days: 90
  removal_candidate_days: 180
  addition_discovery_count: 3
  addition_observe_days: 30
```

### 文件变更

| 文件 | 变更 |
|------|------|
| `advisory/universe/pool_manager.py` | **新增** |
| `advisory/portfolio/portfolio_db.py` | 新增 `discovery_log` 表 + `get_discovery_log()` 方法 |
| `advisory/config/advisory_settings.yaml` | 新增 `pool_management` 节 |
| `advisory/run_daily.py` | 扫描后调用 PoolManager 评估，DynamicScanner 结果写入 discovery_log |
| `advisory/reports/weekly_report.py` | 周报新增"股票池变动"板块 |
| `tests/advisory/test_pool_manager.py` | **新增** |

---

## 任务 6：部署每日自动扫描

### 设计

**新增 `scripts/advisory_daily.bat`**：
```bat
@echo off
call C:\Users\wfyan\miniconda3\condabin\conda.bat activate quant_trading
cd /d D:\Python_Projects\cc_quant_horse
python -m advisory.run_daily >> advisory/output/daily_scan.log 2>&1
```

**Windows Task Scheduler 配置**：
- 每日任务：工作日 16:30 EST（美股收盘后 30 分钟）
- 周报任务：每周五 17:00 EST

**错误处理**：
- 写入 `advisory/output/errors.log`（日志文件 + 退出码，不实现邮件告警）
- 周报汇总上周扫描失败次数

### 文件变更

| 文件 | 变更 |
|------|------|
| `scripts/advisory_daily.bat` | **新增** |
| `scripts/advisory_weekly.bat` | **新增** |
| `scripts/setup_scheduled_tasks.bat` | **新增**（一键注册 schtasks） |

---

## 任务 7：评分历史趋势分析增强

### 依赖

自动扫描积累 ≥14 天评分数据后实现。

### 设计

**增强 `run_score_analysis.py`**：

| 新增分析维度 | 说明 |
|-------------|------|
| 评分动量 | 7 日评分斜率（线性回归），识别加速改善标的 |
| 信号翻转追踪 | NEUTRAL→BUY / BUY→SELL 翻转事件记录（收益追踪推迟到积累60天数据后） |
| 策略贡献度 | 按周统计各策略对实际盈利的贡献比例 |

**输出**：
- 周报新增"趋势分析"板块（HTML 表格）
- CSV 导出（`advisory/output/trend_analysis_YYYY-MM-DD.csv`）

### 文件变更

| 文件 | 变更 |
|------|------|
| `advisory/run_score_analysis.py` | 新增 3 个分析方法 |
| `advisory/reports/weekly_report.py` | 新增趋势分析板块 |
| `tests/advisory/test_score_analysis.py` | 新增测试 |

---

## 全局约束

1. **不改动 `core/` 接口** — advisory 是独立模块
2. **所有参数配置外置** — `advisory_settings.yaml` / `strategies.yaml`
3. **已否决的优化不重试** — MR 止损 1.5ATR、TM 追踪止损、行业 RS 过滤、SPY 大盘过滤
4. **回测验证优先** — 任何评分逻辑变更必须回测对比，Sharpe 下降则回退
5. **132+ 测试必须保持全通过** — 每个任务完成后运行全量测试

## 预估工作量

| 任务 | 复杂度 | 新增/改动文件 | 新增测试 |
|------|--------|-------------|---------|
| 1. 基本面回测 | 中-高 | 4 改 + 1 新 | ~12 |
| 2. regime 接入 | 低-中 | 5 改 | ~5 |
| 3. MR 调优 | 低 | 2 改 | ~5 |
| 4. 长区间验证 | 低 | 0（运行回测） | 0 |
| 5. 动态股票池 | 中 | 4 改 + 1 新 | ~8 |
| 6. 自动扫描部署 | 低 | 3 新脚本 | 0 |
| 7. 趋势分析 | 低-中 | 2 改 | ~5 |
| **合计** | | ~15 文件 | ~33 测试 |
