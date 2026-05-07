# ND 日线趋势回调策略系列 — 设计文档 V1.0

> **日期**：2026-04-09
> **作者**：Claude + User 协同 brainstorming
> **状态**：设计阶段（待 spec review + user approval）
> **源文档**：`docs/strategies/日线趋势回调策略（ND文档 V1.0）.md`

---

## 1. 背景与目标

### 1.1 源文档核心思想

ND 是一套日线级别的趋势跟随 + 回调再启动策略，核心口号是"**只做趋势中最确定的一段**"：

1. 不回调，不参与
2. 回调不结束，不参与
3. 只做回调结束后的再启动

文档定义了 **9 阶段结构**（阶段 1~9），其中阶段 7（MA5 拐头）→ 阶段 8（MA5 上穿 MA20）→ 阶段 9（突破结构高点）是核心交易区域，并列出了 3 种入场模式（A 激进 / B 稳健 / C 加仓）和 3 种出场方法（M1 MA5 跟踪 / M2 结构止损 / M3 固定 R:R）。

### 1.2 本次研究目标

在 `cc_quant_advisory` 现有策略对比框架中，**实现 ND 策略家族的量化版本**，与已有策略（J1/J2/COMP）在相同条件下做 5 年回测对比，得出明确结论：ND 家族是否有独立价值、哪个组合最优、是否值得纳入主系统。

### 1.3 成功标准（研究导向而非"必须赢"）

以下任一都算成功：

- ✅ 某个 ND 策略 Sharpe > 0.70（显著超过 COMP 的 0.62）→ 有独立主系统价值
- ✅ 某个 ND 策略 MDD < 18%（低于 J2 的 18.78%）→ 可作为风控增强
- ✅ N3 胜率显著高于 N1/N2（>45%）→ "二次入场"假设成立
- ✅ 所有 ND 都劣于 J2/COMP → 同样有价值，证伪 ND 思路，节省后续时间

失败定义：只有代码跑通但因 bug 导致数据不可信。

---

## 2. 范围与约束

### 2.1 范围（纳入）

- 实现 **3 种入场模式** × **2 种出场方法** = **6 个 ND 策略**
  - N1 = 模式 A（阶段 7，激进）
  - N2 = 模式 B（阶段 9，稳健）
  - N3 = 模式 C（二次入场，简化定义，见 §3.4）
  - M1 = MA5 跟踪出场
  - M3 = 固定 3R 出场
- 命名：N1M1 / N1M3 / N2M1 / N2M3 / N3M1 / N3M3
- 注册到现有 `SIGNAL_REGISTRY` 和 `STRATEGY_REGISTRY`
- 5 年基准回测 + 子周期分析 + 与 J 系列/COMP 的横向对比

### 2.2 范围外（显式排除）

- **M2 结构止损**：需要 pivot low 识别算法，复杂度高，先跳过
- **真正的金字塔加仓**：需改 `MABacktester` 的单仓位假设，工作量大 → N3 改为"二次入场"的简化定义
- **ATR 波动率过滤**：与 J1/J2 对比时不加，保证可比性
- **模式 B 的放量确认**：默认关闭，先看裸信号效果
- **严格九阶段状态机**：用轻量 pullback 检测代替（见 §3.2）
- **多周期共振**（日线+60分钟）：范围外

### 2.3 固定约束（与 J1/J2/COMP 可比）

- 股票池：135 只，来源 `advisory.db daily_prices`
- 回测区间：2021-04-06 ~ 2026-04-05（5 年）
- 初始资金：$1,000,000
- 组合参数：`max_positions=15, risk_per_trade=1.5%, max_position=10%`
- 大盘过滤：SPY > SMA50
- 执行规则：T 日信号 → T+1 日开盘执行，盘中止损/止盈
- 基本面数据：不使用

---

## 3. 信号逻辑设计

### 3.1 统一参数

```python
ND_PARAMS = {
    "ma_fast": 5,
    "ma_slow": 20,
    "pullback_lookback": 15,    # 回调检测窗口
    "pullback_below_m": 2,      # MA5<MA20 至少持续 2 bar
    "atr_period": 14,
    "tp_r_multiple": 3.0,       # M3 固定 3R
    "sl_buffer_atr": 0.5,       # 初始 SL 缓冲
    "min_bars": 40,             # N3 需要更多历史
    "n3_lookback": 30,          # N3 回看窗口
}
```

### 3.2 Pullback 检测 `_detect_pullback(bars)`

**目的**：识别"最近是否经历过一次到位的回调"。这是 ND 与 J2 的根本区别 —— 没有 pullback 前提，ND 就退化成 J2。

**算法**（当前 bar = t）：

```
ma5  = SMA(close, 5)
ma20 = SMA(close, 20)
window = bars[t-15 : t+1]   # 过去 15 个 bar

# 条件 1: 真正破位（非瞬时穿刺）
cond1 = (window.ma5 < window.ma20).sum() >= 2

# 条件 2: 深度到位（low 触及/跌破 MA20）
cond2 = (window.low <= window.ma20).any()

if cond1 and cond2:
    pb_low_idx = window.low.idxmin()
    return {
        "pullback_low":      window.low.min(),
        "pullback_low_idx":  pb_low_idx,
        "ma20_at_low":       window.ma20.loc[pb_low_idx],
    }
return None
```

**设计要点**：
- `>=2` bar 的 MA5<MA20 过滤瞬时穿刺（毛刺）
- 用 `low` 而非 `close` 触 MA20 —— 允许盘中触及即算数
- 返回回调低点信息供初始 SL 计算

### 3.3 入场模式

#### 模式 A（N1，激进入场，阶段 7）

```
pullback = _detect_pullback(bars)
if pullback is None: return False

# 阶段 7: MA5 刚拐头 + close 刚站上 MA20
cond_a1 = ma5[t] > ma5[t-1]            # MA5 向上
cond_a2 = ma5[t-1] <= ma5[t-2]         # 昨天还在走平/向下 → "刚拐头"
cond_a3 = close[t] > ma20[t]            # 收盘站上 MA20
cond_a4 = close[t-1] <= ma20[t-1]      # 前一日未站上 → "刚站上"
cond_a5 = ma5[t] >= ma20[t] * 0.998    # MA5 已接近/上穿 MA20（0.2% 容差）
```

条件 a2/a4 的"刚"是核心 —— 错过这根 bar 就只能等模式 B。

#### 模式 B（N2，稳健入场，阶段 9）

```
pullback = _detect_pullback(bars)
if pullback is None: return False

# 回调结构高点 = pullback_low 之前 10 bar 内的最高 high
pre = bars[pullback_low_idx - 10 : pullback_low_idx]
structure_high = pre.high.max()

cond_b1 = close[t] > structure_high        # 突破结构高点
cond_b2 = close[t-1] <= structure_high     # 当日刚突破
cond_b3 = ma5[t] > ma20[t]                  # MA5 已在 MA20 上方
```

**备注**：N2 信号必然比 N1 晚几个 bar 触发，入场价更高但确认度更强。

#### 模式 C（N3，二次入场，简化定义）

**设计决策**：`MABacktester` 的 `signal_fn(bars)` 是无状态函数，无法直接访问"过去发过什么信号"。方案是**在 signal 函数内部自己重放历史信号检测**，无需改引擎。

```
# 在过去 30 bar 内寻找最近一次 N1 或 N2 信号
# 注意: range 的下界用 max(t-30, 25) —— 25 是 pullback_lookback + 若干缓冲，
# 保证内层 _detect_pullback 有足够历史。这里的下界与外层 min_bars(=40) 不同，
# 后者确保当前 bar 本身有足够历史才调用 signal 函数。
prior_signal_bar = None
for k in range(max(t-30, 25), t):
    bars_k = bars[:k+1]
    pb_k = _detect_pullback(bars_k)
    if pb_k and (_entry_mode_a(bars_k, pb_k) or _entry_mode_b(bars_k, pb_k)):
        prior_signal_bar = k
        break

if prior_signal_bar is None:
    return False  # 前提不满足

# 寻找首次回踩 MA5 不破
after = bars[prior_signal_bar+1 : t+1]
cond_c1 = (after.low <= after.ma5).any()         # 曾回踩 MA5
cond_c2 = after.close.iloc[-1] > after.ma5.iloc[-1]  # 当前仍在 MA5 上
cond_c3 = (after.close < after.ma20).sum() == 0  # 期间未跌破 MA20
cond_c4 = close[t] > close[t-1]                  # 当日收阳
```

**性能影响**：N3 比 N1/N2 慢约 5×，但总开销约多 3-4 分钟，可接受。

**重要说明**：这里的 N3 不是真正的"金字塔加仓"（需要改 MABacktester 单仓位假设），而是重新定义为"**继首次 ND 信号后，回踩 MA5 确认后的二次独立入场**"。保留了原文档"首次回踩确认"的精神。

### 3.4 初始止损 `_initial_sl(bars, pullback)`

```
sl_candidate_1 = pullback["pullback_low"] - 0.5 * atr[t]
sl_candidate_2 = ma20[t] - 0.5 * atr[t]
sl = min(sl_candidate_1, sl_candidate_2)   # 取更保守（更低）

# 安全网: 止损不超过入场价 10%（比框架默认 25% 更严）
sl = max(sl, close[t] * 0.90)
```

### 3.5 出场方法

#### M1（MA5 跟踪）

```python
# signal 函数的 BUY 分支
if <entry_triggered>:
    sl = _initial_sl(bars, pullback)
    tp = 999_999.0  # 关闭固定 TP，让 MA5 跟踪接管
    return {"signal": "BUY", "entry": close[t], "sl": sl, "tp": tp}

# 无 BUY 时的 HOLD/SELL 判断（对已持仓股有效）
if close[t] < ma5[t]:
    return {"signal": "SELL", ...}   # 跟踪止损
return {"signal": "HOLD", ...}
```

初始 SL 仍然通过 `_check_intraday_stops` 起作用 —— MA5 跟踪被破之前，如果跌穿回调低点会先触发硬止损。

#### M3（固定 3R）

```python
if <entry_triggered>:
    sl = _initial_sl(bars, pullback)
    r  = entry - sl
    tp = entry + 3 * r                   # 真·3R
    return {"signal": "BUY", "entry": entry, "sl": sl, "tp": tp}

# M3 不需要 close 基的 SELL，出场完全由 SL/TP 触发
return {"signal": "HOLD", ...}
```

**与 J1/J2 的 M3 差异**：J1/J2 用 `tp = entry + 3×ATR`（绝对 ATR 距离），ND 的 M3 用 `tp = entry + 3×(entry-SL)`（真正的 3R）。这是有意的差异 —— ND 的 SL 基于结构（回调低点），所以 3R 反映的是 "1 份结构风险换 3 份结构收益"。

---

## 4. 架构与集成

### 4.1 文件布局

**新增**：
- `advisory/backtest/nd_signals.py` — 所有 ND 构建块和信号工厂
- `tests/test_nd_signals.py` — 构建块单元测试

**修改**：
- `advisory/backtest/ma_backtester.py` — 引入 `SIGNAL_REGISTRY`，去掉 J1/J2 硬编码
- `advisory/backtest/strategy_comparison.py` — 注册 6 个 N 策略

### 4.2 `nd_signals.py` 模块结构

```python
# 参数
ND_PARAMS = {...}

# 构建块（私有，可单测）
def _ma(bars, period): ...
def _atr(bars, period): ...
def _detect_pullback(bars) -> dict | None: ...
def _entry_mode_a(bars, pullback) -> bool: ...
def _entry_mode_b(bars, pullback) -> bool: ...
def _entry_mode_c(bars, pullback) -> bool: ...
def _initial_sl(bars, pullback) -> float: ...

# 工厂
def make_nd_signal(entry_mode: str, exit_method: str) -> Callable: ...

# 导出注册表
ND_SIGNALS = {
    "N1M1": make_nd_signal("A", "M1"),
    "N1M3": make_nd_signal("A", "M3"),
    "N2M1": make_nd_signal("B", "M1"),
    "N2M3": make_nd_signal("B", "M3"),
    "N3M1": make_nd_signal("C", "M1"),
    "N3M3": make_nd_signal("C", "M3"),
}
```

### 4.3 `ma_backtester.py` 改造

目前 `MABacktester.__init__` 用 `if strategy == "J1" else signal_j2` 硬编码。改造为 dict 查表：

```python
from advisory.backtest.nd_signals import ND_SIGNALS

SIGNAL_REGISTRY = {
    "J1": signal_j1,
    "J2": signal_j2,
    **ND_SIGNALS,
}

class MABacktester:
    def __init__(self, strategy: str, ...):
        assert strategy in SIGNAL_REGISTRY, f"未知策略: {strategy}"
        self.strategy = strategy
        self.signal_fn = SIGNAL_REGISTRY[strategy]
```

`Strategy = Literal["J1", "J2"]` 类型注解改为宽松的 `str`（因为 dict key 可能动态扩展）。同时 `ma_backtester.py` 第 202 行的 `assert strategy in ("J1", "J2")` 需要一并改为 `assert strategy in SIGNAL_REGISTRY`。

### 4.4 `strategy_comparison.py` 注册

在 `STRATEGY_REGISTRY` dict 中追加 6 行：

```python
STRATEGY_REGISTRY = {
    "J1":   ("MA Envelope (SMA20±3.5%)", _make_ma_runner("J1")),
    "J2":   ("EMA 8/21 交叉",             _make_ma_runner("J2")),
    "COMP": ("四策略综合评分",             _run_composite),
    # ND 系列
    "N1M1": ("ND 模式A激进 + MA5跟踪出场", _make_ma_runner("N1M1")),
    "N1M3": ("ND 模式A激进 + 固定3R出场",  _make_ma_runner("N1M3")),
    "N2M1": ("ND 模式B稳健 + MA5跟踪出场", _make_ma_runner("N2M1")),
    "N2M3": ("ND 模式B稳健 + 固定3R出场",  _make_ma_runner("N2M3")),
    "N3M1": ("ND 模式C二次入场 + MA5跟踪", _make_ma_runner("N3M1")),
    "N3M3": ("ND 模式C二次入场 + 固定3R",  _make_ma_runner("N3M3")),
}
```

`_make_ma_runner` 工厂已支持任意 strategy_id，无需修改。

---

## 5. 测试策略

### 5.1 单元测试（pytest）

文件：`tests/test_nd_signals.py`

**构建块测试（必测）**：

| 测试用例 | 验证内容 |
|---|---|
| `test_detect_pullback_no_pullback` | 单调上涨 → None |
| `test_detect_pullback_shallow` | 仅跌破 MA5 未触 MA20 → None |
| `test_detect_pullback_valid` | 跌破 MA5 + 触 MA20 → 返回正确 pullback_low |
| `test_detect_pullback_flash` | 仅 1 bar MA5<MA20（瞬时穿刺）→ None |
| `test_entry_mode_a_trigger` | 构造阶段 7 场景 → True |
| `test_entry_mode_a_too_late` | MA5 已拐头多日 → False |
| `test_entry_mode_a_tolerance` | MA5 刚好在 MA20 下方 0.1%（在 0.2% 容差内）→ True；在 0.3%（容差外）→ False |
| `test_entry_mode_b_breakout` | 突破 pre-pullback high → True |
| `test_entry_mode_b_false_breakout` | 接近但未突破 → False |
| `test_entry_mode_c_rebound` | 首次信号后回踩 MA5 不破 → True |
| `test_entry_mode_c_no_prior` | 过去 30 bar 无 ND 信号 → False |
| `test_initial_sl_uses_pullback_low` | SL 按回调低点 - 0.5×ATR 计算 |
| `test_m1_exit_on_ma5_break` | 持仓 close < MA5 → SELL |
| `test_m3_tp_is_3r` | TP - entry == 3 × (entry - SL) |

**集成测试**：

| 测试用例 | 验证内容 |
|---|---|
| `test_nd_signals_registered` | 6 个 ID 都在 `SIGNAL_REGISTRY` |
| `test_make_nd_signal_returns_callable` | 工厂返回可调用对象 |
| `test_mabacktester_accepts_nd_strategy` | `MABacktester(strategy="N1M1")` 不抛错 |
| `test_nd_backtest_smoke` | 小数据集（3 个月 × 5 股票）能产生至少 1 笔交易 |

**目标**：~15-20 个测试，总运行时间 < 5 秒。

### 5.2 回测执行流程

**Step 1 — 快速冒烟**（约 3 分钟）
```bash
python -m advisory.run_ma_backtest --strategy N1M1 --start 2024-01-01 --end 2024-12-31
```

**Step 2 — 6 个 ND 策略完整对比**（约 20-25 分钟）
```bash
python -m advisory.backtest.strategy_comparison \
    --strategies N1M1 N1M3 N2M1 N2M3 N3M1 N3M3 \
    --start 2021-04-06 --end 2026-04-05
```

**Step 3 — ND 最佳 + J 系列 + COMP 全对比**（约 50-60 分钟）
```bash
python -m advisory.backtest.strategy_comparison \
    --strategies <ND_best1> <ND_best2> J1 J2 COMP \
    --start 2021-04-06 --end 2026-04-05
```

**Step 4 — 子周期分析**
- 2022 熊市：`--start 2022-01-01 --end 2022-12-31` 检查 MDD 控制
- 2023-2024 牛市：`--start 2023-01-01 --end 2024-12-31` 检查趋势跟随

---

## 6. 交付物清单

| 交付 | 路径 |
|---|---|
| 设计文档 | `docs/specs/2026-04-09-nd-strategy-design.md`（本文件）|
| 信号实现 | `advisory/backtest/nd_signals.py` |
| 单元测试 | `tests/test_nd_signals.py` |
| 框架改动 | `advisory/backtest/ma_backtester.py` |
| 框架改动 | `advisory/backtest/strategy_comparison.py` |
| 回测结果 | `advisory/output/strategy_comparison/nd_v1/` |
| 研究报告 | 追加到 `docs/strategies/策略对比研究.md`，新增 "ND 系列" 章节 |

### 研究报告章节骨架

```markdown
### N1~N3 — ND 日线趋势回调策略系列（2026-04-09 测试）

**设计思想**：[简述]

**共享参数**：MA5/MA20, pullback_lookback=15, below_m=2,
              初始 SL = min(回调低点, MA20) - 0.5×ATR,
              其余风控与 J1/J2 一致

**6 策略 5 年回测对比**：[6x8 指标表]

**与 J 系列 + COMP 对比**：[3x8 指标表]

**关键发现**：
1. 激进 vs 稳健入场的真实差异
2. MA5 跟踪 vs 固定 3R 的差异
3. N3 二次入场是否有独立价值
4. ND 家族 vs J2/COMP 的相对定位

**结论 & 推荐**：是否纳入主系统、定位、下一步方向
```

---

## 7. 实现工作流

1. 本文档通过 spec review + user approval
2. 调用 `writing-plans` skill 生成详细实施计划（拆分为可并行任务）
3. subagent-driven 执行：
   - Agent 1：实现 `nd_signals.py` 所有构建块 + 工厂
   - Agent 2：写 `test_nd_signals.py` 完整测试
   - Agent 3：改 `ma_backtester.py` 和 `strategy_comparison.py`
   - 合并后 → 主会话跑回测（Step 1~4）
4. 调用 `superpowers:requesting-code-review` 做 code review
5. 更新 `docs/strategies/策略对比研究.md`
6. 如无 git 仓库则不做 commit，否则提交所有改动

---

## 8. 风险与缓解

| 风险 | 可能性 | 缓解 |
|---|---|---|
| Pullback 检测参数（N=15, M=2）过拟合 | 中 | 后续做参数敏感性分析（±50%） |
| N3 重放逻辑有 bug 导致"二次入场"识别错误 | 中 | 单元测试覆盖 rebound/no-prior/broke-ma20 三种场景 |
| M1 的 `tp=999999` "黑魔法" 被未来框架升级误伤 | 低 | 在 `_check_intraday_stops` 的 `tp` 比较处加注释 |
| 6 个策略跑完时间超 30 分钟 | 低 | 已有 J1/J2 参考，每个 ND ~3-4 分钟，总计约 20-25 分钟 |
| ND 全部劣于 J2/COMP | 中 | 这也是成功定义之一 —— 明确结论即有价值 |

---

## 9. 依赖与前提

- 现有 `MABacktester` 工作正常（已被 J1/J2 验证）
- `advisory.db daily_prices` 数据完整（135 只股票，2020-01-01 ~ 2026-04-06）
- SPY 数据可用（从 `stocks_data.db` 读取）
- Python 环境：pandas, numpy, pytest

---

## 10. 变更历史

| 日期 | 变更 | 作者 |
|---|---|---|
| 2026-04-09 | 初始设计，brainstorming V1.0 | Claude + User |
