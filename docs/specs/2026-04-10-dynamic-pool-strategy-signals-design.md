# 设计文档：动态股票池扩展 + 策略信号扫描

**日期**：2026-04-10  
**状态**：待实施  
**优先级**：P1

---

## 1. 背景与目标

cc_quant_advisory 当前有 135 只固定核心股票池，每日综合评分系统（TM/H52W/MR/FT）对其打分并推荐。本次扩展三个方向：

1. **动态扩池**：每日盘后自动探测 S&P500 / 纳指100 成分中成交额最高的 5 只非核心股，若不在池中则永久加入 `universe.yaml`
2. **策略信号扫描**：在综合评分之外，单独运行 J2（EMA8/21金叉）和 N2M3（回调突破+3R出场）信号检测，结果存 DB 并在日报中单独展示，同时接入现有追溯反思系统
3. **周报集成**：周报汇总本周所有 J2 / N2M3 BUY 信号（依赖每日扫描已存入 DB 的数据，不重新计算）

---

## 2. 范围

### 2.1 包含

- `DynamicScanner.get_top_active_by_turnover(n, exclude)` — 成交额排名（复用 `get_scan_universe()`）
- `PoolManager.auto_add_to_yaml(symbols, yaml_path)` — 自动写入 universe.yaml + 行业映射
- 新文件 `advisory/scorers/strategy_signal_scanner.py` — J2 / N2M3 轻量检测器
- `PortfolioDB.get_scores_history()` — 扩展现有方法，新增 `strategies` 和 `signal` 可选过滤参数
- `retrospective.py` — `STRATEGY_ABBR` 字典追加 j2_signal / n2m3_signal 映射（一行修改）
- `run_daily.py` 集成：活跃股探测 + J2/N2M3 扫描
- `daily_report.py` 新板块：策略信号扫描
- `weekly_report.py` 新板块：本周策略信号汇总
- 测试覆盖：3 个新测试文件 + 现有周报测试更新

### 2.2 排除

- N2M3 / J2 不纳入 Ranker 综合评分（不改变现有 composite 逻辑）
- 不修改 `nd_signals.py` 的回测信号函数（只 import 复用辅助函数）
- 不自动删除自动加入的股票（删除仍走现有 PoolManager 淘汰建议流程）
- 不修改 DB schema（复用现有 `daily_scores` 表）
- 不连接 IB 下单

---

## 3. 架构

### 3.1 每日扫描流程（更新后）

```
[1] 加载股票池（universe.yaml）→ symbols, sector_map
[NEW-1a] 活跃股探测：get_top_active_by_turnover(n=5, exclude=set(symbols))
[NEW-1b] 新股自动加入：auto_add_to_yaml() → symbols = load_universe(universe_path).symbols  ← 必须重新赋值
[2] 更新价格数据（含新加入股票，symbols 已更新）
[3] 获取基本面数据
[3b] 市场状态计算
[4] 四策略评分（TM/H52W/MR/FT）
[NEW-4b] J2 / N2M3 信号扫描 → db.upsert_daily_score()
[5] 综合排序（不含 J2/N2M3）
[6] 动态发现（保留现有逻辑）
[7-11] 持仓检查 / 净值更新 / 评分导出（不变）
[11.5] 回顾反思（自动覆盖 j2_signal / n2m3_signal，因 score=100 > buy_threshold=70）
[12] 生成报告（含新板块）
```

**关键时序约束**：步骤 NEW-1b 完成后必须用 `load_universe()` 重新赋值 `symbols`，否则步骤 [2] 的 `updater.update(symbols)` 不会包含新加入的股票。

### 3.2 模块关系

```
run_daily.py
  ├── DynamicScanner.get_top_active_by_turnover()   # 新方法
  │     └── 内部调用 self.get_scan_universe()        # 复用现有方法
  ├── PoolManager.auto_add_to_yaml()                 # 新方法
  ├── strategy_signal_scanner.py                     # 新文件
  │     ├── J2SignalDetector（import nd_signals._atr）
  │     └── N2M3SignalDetector（import _detect_pullback, _entry_mode_b）
  ├── PortfolioDB.get_scores_history()               # 扩展现有方法（加 strategies/signal 参数）
  ├── retrospective.py → STRATEGY_ABBR 追加两条      # 一行修改
  ├── daily_report.py  → 新板块：策略信号扫描
  └── weekly_report.py → 新板块：本周策略信号汇总
```

---

## 4. 详细设计

### 4.1 活跃股探测（DynamicScanner）

**方法签名**：
```python
def get_top_active_by_turnover(self, n: int = 5, exclude: set[str] = None) -> list[str]:
```

**实现步骤**：
1. 调用 `self.get_scan_universe(exclude or set())` 获取候选范围（S&P500 + Nasdaq100 非核心股）
   - `get_scan_universe()` 已有网络失败处理，失败返回 `[]`，本方法直接返回空列表
2. 用 `yf.download(candidates, period="2d", progress=False)` 批量下载近2日数据
   - period="2d" 防止盘前/假日时 period="1d" 拿不到数据
   - 取最新交易日行数据（dropna 后取 `.iloc[-1]`）
3. 计算成交额：`turnover = volume × close`
4. 降序排列，取前 N 只（过滤掉 volume 为 0 或 NaN 的行）
5. 返回 symbol 列表

**错误处理**：`get_scan_universe()` 失败或 yfinance 下载失败时，记日志 WARNING，返回空列表，主流程不中断。

---

### 4.2 自动加入股票池（PoolManager）

**方法签名**：
```python
def auto_add_to_yaml(
    self,
    new_symbols: list[str],
    yaml_path: str,
    updater: "DataUpdater",
) -> list[str]:
    """返回实际新增的 symbol 列表（已在池中的跳过）"""
```

**行业映射表**（在 `pool_manager.py` 中定义为模块级常量）：
```python
YFINANCE_SECTOR_MAP = {
    "Technology":             "科技",
    "Semiconductors":         "半导体",
    "Financial Services":     "金融",
    "Healthcare":             "医疗",
    "Energy":                 "能源",
    "Consumer Cyclical":      "消费",
    "Consumer Defensive":     "消费",
    "Industrials":            "工业",
    "Communication Services": "科技",   # META/GOOGL/NFLX 归入科技
    "Real Estate":            "其他",
    "Utilities":              "其他",
    "Basic Materials":        "其他",
    # 其余 → "其他"
}
```

**实现步骤**：
1. 读取 universe.yaml，提取现有 symbol 集合
2. 过滤出真正新增的 symbol（已在 YAML 中的静默跳过，幂等）
3. 对每个新 symbol：`yf.Ticker(sym).info.get('sector', '') ` → 映射，fallback `"其他"`
4. 追加到 YAML 对应行业列表：
   - 优先用 `ruamel.yaml` 保留注释和格式
   - fallback 到 `PyYAML`（格式注释可能丢失，但功能正常）
5. **立即下载历史数据**：`updater.update([sym])` — 注意 `lookback_days` 在 DataUpdater 构造时已设，无需额外参数
6. 返回实际新增列表，并记日志（新增哪些股票、行业分配）

**`run_daily.py` 中的调用顺序**：
```python
# [NEW-1a] 探测活跃股
new_candidates = scanner.get_top_active_by_turnover(n=5, exclude=set(symbols))

# [NEW-1b] 自动写入 YAML 并下载历史数据
if new_candidates:
    updater_for_new = DataUpdater(db, lookback_days=settings["data"]["lookback_days"])
    pm.auto_add_to_yaml(new_candidates, universe_path, updater=updater_for_new)
    # 重新加载 universe（symbols 必须更新，后续 updater.update(symbols) 才会包含新股）
    universe = load_universe(universe_path)
    symbols = universe.symbols
    sector_map = universe.sector_map
```

---

### 4.3 策略信号检测器（strategy_signal_scanner.py）

**统一返回结构**：
```python
@dataclass
class SignalResult:
    signal: str          # "BUY" | "NEUTRAL"
    entry_price: float
    stop_loss: float
    take_profit: float   # J2 无固定TP时为 0.0
    reason: str
```

#### J2SignalDetector

```python
class J2SignalDetector:
    EMA_FAST = 8
    EMA_SLOW = 21
    MIN_BARS = 30

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
```

- EMA 用 `bars['close'].ewm(span=N, adjust=False).mean()`
- 数据不足（< MIN_BARS）或 EMA 含 NaN → 返回 NEUTRAL
- BUY 条件：`ema8[-1] > ema21[-1]` 且 `ema8[-2] <= ema21[-2]`（今日金叉）
- **止损**：`entry - 2 × atr[-1]`（ATR14，与 `signal_j2()` 回测一致，复用 `nd_signals._atr()`）
- 止盈：`0.0`（J2 设计为死叉出场，无固定目标价）

#### N2M3SignalDetector

```python
class N2M3SignalDetector:
    MIN_BARS = 40   # 与 ND_PARAMS["min_bars"] 一致

    def detect(self, symbol: str, bars: pd.DataFrame) -> SignalResult:
```

**直接调用 `nd_signals.py` 中的函数**（import，不重新实现逻辑）：

```python
from advisory.backtest.nd_signals import _detect_pullback, _entry_mode_b, _atr, ND_PARAMS

def detect(self, symbol, bars):
    if len(bars) < self.MIN_BARS:
        return SignalResult("NEUTRAL", ...)

    pullback = _detect_pullback(bars)         # 返回 dict 或 None
    if pullback is None:
        return SignalResult("NEUTRAL", ..., reason="无有效回调")

    if not _entry_mode_b(bars, pullback):     # N2 突破条件
        return SignalResult("NEUTRAL", ..., reason="回调存在但未突破结构高点")

    # BUY — 计算止损/止盈（与 nd_signals.py make_nd_signal M3 出场一致）
    entry = bars["close"].iloc[-1]
    atr = _atr(bars, ND_PARAMS["atr_period"]).iloc[-1]
    sl_raw = min(pullback["pullback_low"], pullback["ma20_at_low"]) - ND_PARAMS["sl_buffer_atr"] * atr
    sl = max(sl_raw, entry * 0.90)            # 10% 安全网
    tp = entry + ND_PARAMS["tp_r_multiple"] * (entry - sl)

    return SignalResult("BUY", entry_price=entry, stop_loss=sl, take_profit=tp,
                        reason=f"N2突破结构高点，SL={sl:.2f}")
```

**DB 存储**（在 `run_daily.py` 中调用）：
```python
score_val = 100.0 if result.signal == "BUY" else 0.0
db.upsert_daily_score(
    run_date, symbol, "j2_signal",   # 或 "n2m3_signal"
    score_val, result.signal,
    result.entry_price, result.stop_loss, result.take_profit,
    1.0, result.reason,
)
```

---

### 4.4 日报新板块（daily_report.py）

在"综合推荐候选"之后、"回顾反思"之前，新增板块：

```
【策略信号扫描】
  ▶ J2 金叉信号 (2只)
    NVDA   入场 $900.00  止损 $855.00  （死叉出场）
    AMZN   入场 $185.00  止损 $175.00  （死叉出场）

  ▶ N2M3 回调突破 (1只)
    MSFT   入场 $420.00  止损 $395.00  止盈 $495.00
```

无信号时显示"  今日无策略信号"。

---

### 4.5 PortfolioDB.get_scores_history() 扩展

在现有方法签名基础上增加两个可选参数（**向后兼容**，现有调用方不受影响）：

```python
def get_scores_history(
    self,
    start_date: str = None,
    end_date: str = None,
    symbol: str = None,
    strategy: str = None,          # 现有参数
    strategies: list[str] = None,  # 新增：多策略 IN 查询
    signal: str = None,            # 新增：过滤特定 signal 值（如 "BUY"）
) -> list[dict]:
```

SQL 逻辑：若 `strategies` 非空，使用 `strategy IN (?, ?, ...)`；若同时传 `strategy` 和 `strategies`，`strategies` 优先。

**周报调用示例**：
```python
signals = db.get_scores_history(
    start_date=week_start, end_date=week_end,
    strategies=["j2_signal", "n2m3_signal"],
    signal="BUY"
)
```

---

### 4.6 retrospective.py — STRATEGY_ABBR 追加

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

这是唯一需要修改 `retrospective.py` 的地方，其余追溯逻辑（状态分类、VALID/MISSED 等）对 j2_signal / n2m3_signal 自动生效（因为追溯逻辑按 signal="BUY" 通用查询，不按策略名过滤）。

---

### 4.7 周报新板块（weekly_report.py）

`WeeklyReporter.generate()` 末尾新增板块（数据由 `run_weekly.py` 传入，不重新扫描）：

```
【本周策略信号汇总】
  J2 金叉信号 (3条):
    2026-04-07  NVDA   入场 $900  止损 $855
    2026-04-09  META   入场 $550  止损 $512

  N2M3 回调突破 (1条):
    2026-04-08  MSFT   入场 $420  止损 $395  止盈 $495
```

**`run_weekly.py` 中的调用**：
```python
# 查询本周策略信号
strategy_signals = db.get_scores_history(
    start_date=week_start, end_date=week_end,
    strategies=["j2_signal", "n2m3_signal"],
    signal="BUY"
)
# 传入 WeeklyReporter.generate()
terminal_text = reporter.generate(
    week_start, week_end,
    pool_changes=pool_changes,
    strategy_signals=strategy_signals,   # 新增参数
)
```

无信号时显示"  本周无策略信号"。

---

## 5. 测试策略

| 测试文件 | 覆盖内容 |
|---------|---------|
| `tests/test_strategy_signal_scanner.py` | **J2**：金叉BUY、死叉NEUTRAL、持平NEUTRAL、bar不足NEUTRAL、EMA含NaN防御、close列小写、止损=entry-2ATR计算；**N2M3**：有效回调+突破→BUY、无回调→NEUTRAL、回调存在但未突破→NEUTRAL、bar不足NEUTRAL、pullback_low_idx KeyError防御（内部 `_entry_mode_b` 已处理）、止损安全网（SL < entry×0.90 时截断） |
| `tests/test_dynamic_scanner_active.py` | 成交额排序正确；exclude 过滤生效；`get_scan_universe` 失败时返回空列表（mock）；S&P500 和 Nasdaq100 其中一个失败时返回另一个结果（视 `get_scan_universe` 实现而定）；volume=0 的股票被过滤 |
| `tests/test_pool_manager_auto_add.py` | 新 symbol 写入 YAML 正确；重复调用无副作用；行业映射正确（Technology→科技、Communication Services→科技）；yfinance info 失败 fallback "其他"；ruamel.yaml 未安装时 PyYAML fallback；DataUpdater.update() 被调用（mock 验证） |
| `tests/test_weekly_report_extended.py` | 更新：新增策略信号汇总板块渲染（有信号2策略/无信号两种情况） |

---

## 6. 文件变更清单

| 文件 | 变更类型 | 说明 |
|------|---------|------|
| `advisory/universe/dynamic_scanner.py` | 修改 | 新增 `get_top_active_by_turnover()`（内部调用 `get_scan_universe()`） |
| `advisory/universe/pool_manager.py` | 修改 | 新增 `auto_add_to_yaml()` + `YFINANCE_SECTOR_MAP` 常量 |
| `advisory/scorers/strategy_signal_scanner.py` | **新建** | J2 / N2M3 检测器（import nd_signals 辅助函数） |
| `advisory/portfolio/portfolio_db.py` | 修改 | `get_scores_history()` 新增 `strategies` / `signal` 参数 |
| `advisory/reports/retrospective.py` | 修改（1行） | `STRATEGY_ABBR` 追加 j2_signal / n2m3_signal |
| `advisory/run_daily.py` | 修改 | 集成活跃股探测 + 策略信号扫描；reload symbols |
| `advisory/reports/daily_report.py` | 修改 | 新增策略信号板块渲染 |
| `advisory/reports/weekly_report.py` | 修改 | 新增本周策略信号汇总；`generate()` 新增 `strategy_signals` 参数 |
| `advisory/run_weekly.py` | 修改 | 查询策略信号并传入 `WeeklyReporter.generate()` |
| `tests/test_strategy_signal_scanner.py` | **新建** | 检测器单元测试 |
| `tests/test_dynamic_scanner_active.py` | **新建** | 活跃股探测测试 |
| `tests/test_pool_manager_auto_add.py` | **新建** | 自动加池测试 |
| `tests/test_weekly_report_extended.py` | 修改 | 新增策略信号板块测试 |

---

## 7. 风险与约束

| 风险 | 缓解措施 |
|------|---------|
| `get_scan_universe()` 抓取失败（ETF holdings API 不稳定） | try/except 已在 `get_scan_universe()` 内处理，返回空列表，主流程不中断 |
| 自动加入低质量标的 | 每日仅加 5 只；PoolManager 现有淘汰机制（180天无BUY→候选淘汰）自然过滤 |
| N2M3 在某些市场条件下信号过多/过少 | 本期只做展示，不影响 Ranker 排名，观察效果后再调参 |
| universe.yaml 格式破坏 | 优先 ruamel.yaml 保留格式，fallback PyYAML |
| `_detect_pullback` / `_entry_mode_b` 为私有函数（单下划线）| 属于同一包内部，import 在技术上无阻碍；后续如有需要可改为 public |
| DataUpdater 为历史数据下载，每次 auto_add 额外下载 500天数据 | 仅在真正新增时触发（已在池中跳过），每日最多 5 次下载，可接受 |
