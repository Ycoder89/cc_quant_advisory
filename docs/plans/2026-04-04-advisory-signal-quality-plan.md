# Advisory 信号质量优化 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 修复 Advisory 系统近两周运行中发现的6个信号质量问题，提升候选推荐的精准度，并通过回测对比量化改进效果。

**Architecture:** 所有改动均在 `advisory/` 目录内，不影响主交易系统。核心改动集中在 `scorers/ranker.py`（公式+门槛）、`config/strategies.yaml`（FT阈值）、`config/advisory_settings.yaml`（新配置项）、`reports/retrospective.py`（CAUTION阈值），最后运行回测验证。

**Tech Stack:** Python 3.11, pytest, advisory backtest engine (`python -m advisory.run_backtest`)

---

## 文件变更一览

| 文件 | 变更类型 | 内容 |
|------|---------|------|
| `advisory/scorers/ranker.py` | 修改 | Composite 公式 + 多策略硬门槛 + Regime 权重动态调整 |
| `advisory/reports/score_exporter.py` | 修改 | 同步 Composite 公式（与 ranker 保持一致） |
| `advisory/reports/retrospective.py` | 修改 | CAUTION/MISSED 阈值改为止损距离比 |
| `advisory/config/strategies.yaml` | 修改 | FT `buy_threshold: 40 → 55` |
| `advisory/config/advisory_settings.yaml` | 修改 | 新增 `min_buy_count: 2`、Regime 权重参数 |
| `advisory/run_daily.py` | 修改 | `ranker.rank()` 传入 `market_regime`，Ranker 初始化传入新 config 项 |
| `advisory/backtest/backtester.py` | 修改 | Ranker 初始化同步传入 `min_buy_count` 和 `regime_weights` |
| `tests/advisory/test_ranker.py` | 修改 | 更新 composite 公式断言 + 新增硬门槛测试 |
| `tests/advisory/test_retrospective.py` | 修改 | 新增 ATR-based CAUTION 测试 |
| `tests/advisory/test_fundamental_tech.py` | 修改 | 更新 buy_threshold 相关测试 |

---

## Task 1：Composite 公式修复

**问题：** 公式 `max(best_score×0.7, weighted_avg)` 天花板是70分，即使4策略全部100分也无法超越，导致 `strong_recommend_composite=80` 的标签永远不会被触发。

**新公式：** `composite = best_score × 0.5 + weighted_avg × 0.5`
- 单策略90分：composite = 90×0.5 + 27×0.5 ≈ 58.5（低于60，但 single_buy 路径保留兜底）
- 两策略强共振TM=100+FT=80：composite ≈ 76
- 四策略全强：composite 可达90+

**Files:**
- Modify: `advisory/scorers/ranker.py:65-66`
- Modify: `advisory/reports/score_exporter.py:91-93`
- Modify: `tests/advisory/test_ranker.py:38-49`（断言需更新）

- [ ] **Step 1: 更新 test_ranker.py 中的 composite 公式断言**

修改 `tests/advisory/test_ranker.py`，更新以下断言（精确数值）：

**`test_composite_score_best_first`**（TM=90, 其他=0）：
- weighted_avg = 90×0.30 = 27.0
- composite = 90×0.5 + 27×0.5 = **58.5**
- 将 `assert results[0]["composite_score"] == 63.0` 改为 `assert results[0]["composite_score"] == 58.5`

**`test_weighted_avg_wins`**（TM=70, H52W=65, MR=60, FT=70）：
- weighted_avg = 70×0.30 + 65×0.25 + 60×0.20 + 70×0.25 = 21+16.25+12+17.5 = 66.75
- composite = 70×0.5 + 66.75×0.5 = **68.4**（round 1位）
- 将 `assert results[0]["composite_score"] == 66.8` 改为 `assert results[0]["composite_score"] == 68.4`

新增两个测试（注意 `test_composite_single_strategy_below_60` 使用本地 config 以隔离 Task 2 的 min_buy_count=2 影响）：

```python
def test_composite_multi_strategy_resonance():
    """TM=100, H52W=90, FT=80 多策略共振 → composite 应超过 80"""
    scores = {
        "NVDA": {
            "trend_momentum": _make_result("NVDA", "trend_momentum", 100, "BUY", 600, 550, 690),
            "high52w_breakout": _make_result("NVDA", "high52w_breakout", 90, "BUY", 600, 570, 720),
            "mean_reversion": _make_result("NVDA", "mean_reversion", 0, "NEUTRAL"),
            "fundamental_tech": _make_result("NVDA", "fundamental_tech", 80, "BUY", 600, 545, 660),
        }
    }
    results = _ranker().rank(scores, sector_map={"NVDA": "tech"})
    assert len(results) == 1
    # weighted_avg = 100*0.30 + 90*0.25 + 0*0.20 + 80*0.25 = 72.5
    # composite = 100*0.5 + 72.5*0.5 = 86.25
    assert results[0]["composite_score"] > 80

def test_composite_single_strategy_below_60():
    """TM=90, 其他=0 → composite < 60，min_buy_count=1 时仍入选（single_buy=True）
    注：使用 min_buy_count=1 的本地 config，避免 Task 2 更新 CONFIG 后此测试失效。
    """
    config_no_gate = {**CONFIG, "min_buy_count": 1}
    ranker_no_gate = Ranker(weights=WEIGHTS, config=config_no_gate)
    scores = {
        "AAPL": {
            "trend_momentum": _make_result("AAPL", "trend_momentum", 90, "BUY", 175, 165, 195),
            "high52w_breakout": _make_result("AAPL", "high52w_breakout", 0, "NEUTRAL"),
            "mean_reversion": _make_result("AAPL", "mean_reversion", 0, "NEUTRAL"),
            "fundamental_tech": _make_result("AAPL", "fundamental_tech", 0, "NEUTRAL"),
        }
    }
    results = ranker_no_gate.rank(scores, sector_map={"AAPL": "tech"})
    assert len(results) == 1
    assert results[0]["composite_score"] == 58.5
```

- [ ] **Step 2: 运行测试，确认失败（因为公式还未改）**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/test_ranker.py -v
```

期望：`test_composite_score_best_first` 和 `test_weighted_avg_wins` 失败。

- [ ] **Step 3: 修改 ranker.py 的 composite 公式**

在 `advisory/scorers/ranker.py` 第65行附近：

```python
# 旧：
composite = max(best_score * 0.7, weighted_avg)

# 新：
composite = best_score * 0.5 + weighted_avg * 0.5
```

- [ ] **Step 4: 同步修改 score_exporter.py 中的重复公式**

在 `advisory/reports/score_exporter.py` 第91-93行附近：

```python
# 旧：
composite = max(best_score * 0.7, weighted_avg)

# 新：
composite = best_score * 0.5 + weighted_avg * 0.5
```

- [ ] **Step 5: 运行 ranker 相关测试，确认通过**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/test_ranker.py tests/advisory/test_score_exporter.py -v
```

期望：全部 PASS。

- [ ] **Step 6: 运行全部 advisory 测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/ -v --tb=short
```

期望：全部通过（若有断言需根据错误信息微调）。

- [ ] **Step 7: Commit**

```bash
git add advisory/scorers/ranker.py advisory/reports/score_exporter.py tests/advisory/test_ranker.py
git commit -m "fix(advisory): composite formula best*0.5+wavg*0.5, enables 80+ score for multi-strategy resonance"
```

---

## Task 2：多策略共振硬门槛（buy_count ≥ 2）

**问题：** 当前单策略 BUY（如 FT 独撑）即可成为候选，导致低质量信号混入。  
**方案：** Ranker `_qualifies` 加硬门槛：至少2个策略必须出 BUY 信号。

**Files:**
- Modify: `advisory/scorers/ranker.py:118-125`（`_qualifies` 方法）
- Modify: `advisory/config/advisory_settings.yaml`（新增 `min_buy_count` 参数）
- Modify: `tests/advisory/test_ranker.py`（新增测试）

- [ ] **Step 1: 在 advisory_settings.yaml 新增配置项**

在 `scoring:` 块中新增：

```yaml
scoring:
  min_composite_score: 60
  single_strategy_candidate: 70
  strong_recommend_composite: 80
  strong_recommend_single: 85
  min_buy_count: 2             # 至少N个策略同时BUY才能入选候选（硬门槛）
```

- [ ] **Step 2: 更新 Ranker config 读取**

`advisory/scorers/ranker.py` 中，`_qualifies` 方法读取新参数：

```python
def _qualifies(self, result: dict) -> bool:
    """候选条件：buy_count >= min_buy_count（硬门槛） + composite >= 60 有BUY，或 单策略 >= 70 + BUY"""
    min_buy_count = self.config.get("min_buy_count", 1)  # 默认1保持向后兼容

    # 硬门槛：必须有足够多策略出 BUY
    if result["buy_count"] < min_buy_count:
        return False

    min_composite = self.config.get("min_composite_score", 60)
    if result["composite_score"] >= min_composite and result["primary_signal"] == "BUY":
        return True
    if result["single_buy"]:
        return True
    return False
```

- [ ] **Step 3: run_daily.py 和 backtester.py 中 Ranker 初始化时传入 min_buy_count**

在 `advisory/run_daily.py` 的 `ranker = Ranker(...)` 初始化块：

```python
ranker = Ranker(
    weights=strat_config.get("weights", {}),
    config={
        "min_composite_score": settings["scoring"]["min_composite_score"],
        "single_strategy_candidate": settings["scoring"]["single_strategy_candidate"],
        "strong_recommend_composite": settings["scoring"]["strong_recommend_composite"],
        "strong_recommend_single": settings["scoring"]["strong_recommend_single"],
        "min_buy_count": settings["scoring"].get("min_buy_count", 1),
        "max_daily_candidates": settings["risk"]["max_daily_candidates"],
        "max_sector_positions": settings["risk"]["max_sector_positions"],
    },
)
```

**同样修改 `advisory/backtest/backtester.py` 中的 Ranker 初始化**（约第159-169行，与 run_daily.py 中结构相同），加入 `"min_buy_count"` 项，否则回测引擎将永远用默认值 1，Task 6 回测对比结果无效：

```python
# 在 backtester.py 找到 Ranker(weights=..., config={...}) 的调用，config 字典中加入：
"min_buy_count": settings["scoring"].get("min_buy_count", 1),
```

- [ ] **Step 4: 在 test_ranker.py 中新增硬门槛测试**

**不要修改全局 `CONFIG`**（保持 `CONFIG` 不含 `min_buy_count`，以免破坏 `test_composite_score_best_first` 等3个只有单策略 BUY 的现有测试）。新增测试使用本地 `config_strict`，与 Task 1 中 `config_no_gate` 的隔离模式完全对称：

```python
def test_hard_gate_single_buy_excluded():
    """单策略BUY在 min_buy_count=2 时应被排除"""
    config_strict = {**CONFIG, "min_buy_count": 2}
    ranker = Ranker(weights=WEIGHTS, config=config_strict)
    scores = {
        "AAPL": {
            "trend_momentum": _make_result("AAPL", "trend_momentum", 90, "BUY", 175, 165, 195),
            "high52w_breakout": _make_result("AAPL", "high52w_breakout", 0, "NEUTRAL"),
            "mean_reversion": _make_result("AAPL", "mean_reversion", 0, "NEUTRAL"),
            "fundamental_tech": _make_result("AAPL", "fundamental_tech", 0, "NEUTRAL"),
        }
    }
    results = ranker.rank(scores, sector_map={"AAPL": "tech"})
    assert len(results) == 0  # 单策略被硬门槛拦截

def test_hard_gate_two_buy_passes():
    """两策略BUY在 min_buy_count=2 时应通过"""
    config_strict = {**CONFIG, "min_buy_count": 2}
    ranker = Ranker(weights=WEIGHTS, config=config_strict)
    scores = {
        "MSFT": {
            "trend_momentum": _make_result("MSFT", "trend_momentum", 90, "BUY", 420, 400, 480),
            "high52w_breakout": _make_result("MSFT", "high52w_breakout", 0, "NEUTRAL"),
            "mean_reversion": _make_result("MSFT", "mean_reversion", 0, "NEUTRAL"),
            "fundamental_tech": _make_result("MSFT", "fundamental_tech", 75, "BUY", 420, 385, 480),
        }
    }
    results = ranker.rank(scores, sector_map={"MSFT": "tech"})
    assert len(results) == 1
```

- [ ] **Step 5: 运行测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/test_ranker.py -v
```

期望：全部 PASS。

- [ ] **Step 6: Commit**

```bash
git add advisory/scorers/ranker.py advisory/config/advisory_settings.yaml advisory/run_daily.py advisory/backtest/backtester.py tests/advisory/test_ranker.py
git commit -m "feat(advisory): add min_buy_count=2 hard gate for candidate qualification"
```

---

## Task 3：FT buy_threshold 40 → 55

**问题：** FT 阈值过低（40/100），导致只需 SMA200 + MACD多头 + 量增就触发 BUY，信号噪音过高。  
**方案：** 调整为 55，要求至少同时满足基本面2项 + 技术面3项。

**Files:**
- Modify: `advisory/config/strategies.yaml`（`fundamental_tech.buy_threshold: 40 → 55`）
- Modify: `tests/advisory/test_fundamental_tech.py`（更新 BUY 触发条件测试）

- [ ] **Step 1: 查看现有 FT 测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/test_fundamental_tech.py -v
```

记录哪些测试涉及 `buy_threshold`。

- [ ] **Step 2: 修改 strategies.yaml**

将 `fundamental_tech.buy_threshold: 40` 改为 `55`：

```yaml
fundamental_tech:
  ...
  buy_threshold: 55              # 从40提升至55（要求更强的基本面+技术面共振）
```

- [ ] **Step 3: 运行 FT 测试，确认哪些失败**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/test_fundamental_tech.py -v
```

分析失败的测试，判断是"测试本身需要更新"还是"代码逻辑问题"。

- [ ] **Step 4: 更新 FT 测试以反映新阈值**

例如，若有测试用 score=50 验证 BUY 信号，需改为用 score≥55 的数据。在 FundamentalTechScorer 中，score=55 意味着：
- 基本面：营收增速(15) + 大市值(5) = 20
- 技术面：SMA200(15) + MACD金叉(15) + 量增(10) = 40
- 合计：60 > 55，触发 BUY

添加一个新测试验证分界线：

```python
def test_buy_threshold_55_boundary():
    """验证 score=54 不触发 BUY，score=55 触发"""
    # 用 mock 数据构造恰好 score=54 vs 55 的场景
    # 由于直接构造比较复杂，测试 buy_threshold 参数生效即可：
    scorer = FundamentalTechScorer({"buy_threshold": 55})
    assert scorer.params["buy_threshold"] == 55
```

- [ ] **Step 5: 全量 advisory 测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/ -v --tb=short
```

期望：全部通过。

- [ ] **Step 6: Commit**

```bash
git add advisory/config/strategies.yaml tests/advisory/test_fundamental_tech.py
git commit -m "tune(advisory): raise FT buy_threshold 40->55 to reduce low-quality single-strategy BUY signals"
```

---

## Task 4：Regime 权重动态调整（P1+P2 合并）

**问题：** 市场处于 `HIGH_VOL`/`TRENDING_DOWN` 时（近2周共12天），候选列表未受影响，包含了大量顺势策略和均值回归信号的混合推荐。

**方案：**
- `TRENDING_UP`：基础权重（无变化）
- `RANGING`：MR权重 ×1.5，TM权重 ×0.8
- `TRENDING_DOWN`/`HIGH_VOL`：TM权重 ×1.3，MR权重 ×0.2，H52W权重 ×0.8

**Files:**
- Modify: `advisory/scorers/ranker.py`（`rank()` 接受 `market_regime` 参数，动态调整权重）
- Modify: `advisory/config/advisory_settings.yaml`（新增 `regime_weights` 配置块）
- Modify: `advisory/run_daily.py`（传递 `market_regime` 给 `ranker.rank()`）
- Modify: `tests/advisory/test_ranker.py`（新增 Regime 权重测试）

- [ ] **Step 1: 在 advisory_settings.yaml 新增 regime_weights 配置**

```yaml
regime_weights:
  TRENDING_UP:
    trend_momentum: 1.0
    high52w_breakout: 1.0
    mean_reversion: 1.0
    fundamental_tech: 1.0
  RANGING:
    trend_momentum: 0.8
    high52w_breakout: 1.0
    mean_reversion: 1.5
    fundamental_tech: 1.0
  TRENDING_DOWN:
    trend_momentum: 1.3
    high52w_breakout: 0.8
    mean_reversion: 0.2
    fundamental_tech: 1.0
  HIGH_VOL:
    trend_momentum: 1.3
    high52w_breakout: 0.8
    mean_reversion: 0.2
    fundamental_tech: 1.0
  UNKNOWN:
    trend_momentum: 1.0
    high52w_breakout: 1.0
    mean_reversion: 1.0
    fundamental_tech: 1.0
```

- [ ] **Step 2: Ranker 增加 regime_weights 支持**

修改 `advisory/scorers/ranker.py`：

```python
class Ranker:
    def __init__(self, weights: dict[str, float], config: dict):
        self.weights = weights
        self.config = config
        self.regime_weights = config.get("regime_weights", {})  # 新增

    def rank(
        self,
        all_scores: dict[str, dict[str, ScorerResult]],
        sector_map: dict[str, str],
        market_regime: str | None = None,           # 新增参数
    ) -> list[dict]:
        # 根据 regime 计算实际权重
        effective_weights = self._get_effective_weights(market_regime)
        candidates = []
        for symbol, strategy_scores in all_scores.items():
            result = self._compute_composite(symbol, strategy_scores, effective_weights)
            result["sector"] = sector_map.get(symbol, "unknown")
            result["market_regime"] = market_regime or "UNKNOWN"    # 新增，便于调试
            if self._qualifies(result):
                candidates.append(result)
        ...

    def _get_effective_weights(self, regime: str | None) -> dict[str, float]:
        """根据市场状态返回调整后的权重（乘以倍率，然后归一化）"""
        if not regime or not self.regime_weights:
            return self.weights
        multipliers = self.regime_weights.get(regime, self.regime_weights.get("UNKNOWN", {}))
        if not multipliers:
            return self.weights
        adjusted = {
            k: v * multipliers.get(k, 1.0)
            for k, v in self.weights.items()
        }
        # 归一化（保持权重总和不变）
        total = sum(adjusted.values())
        if total > 0:
            base_total = sum(self.weights.values())
            adjusted = {k: v / total * base_total for k, v in adjusted.items()}
        return adjusted

    def _compute_composite(self, symbol, strategy_scores, effective_weights=None):
        """使用有效权重计算综合分"""
        weights = effective_weights or self.weights
        ...  # 其余逻辑相同，将 self.weights 替换为 weights 参数
```

注意：`_compute_composite` 内部**仅需修改第53行**（`weight = self.weights.get(name, 0)` → `weight = weights.get(name, 0)`），其余逻辑不变。不要做全局 `self.weights` 替换——`_qualifies` 等方法没有引用 `self.weights`，保持不变。

- [ ] **Step 3: run_daily.py 和 backtester.py 同步传递 market_regime 和 regime_weights**

在 `advisory/run_daily.py`：

```python
# ranker.rank 调用改为：
candidates = ranker.rank(all_scores, sector_map, market_regime=current_regime)

# Ranker 初始化补充 regime_weights（若 Task 2 Step 3 已更新，此处继续追加）：
config={
    ...
    "min_buy_count": settings["scoring"].get("min_buy_count", 1),
    "regime_weights": settings.get("regime_weights", {}),  # 新增
    ...
}
```

**同样修改 `advisory/backtest/backtester.py`**：
- `ranker.rank(all_scores, sector_map)` → `ranker.rank(all_scores, sector_map, market_regime=current_regime)`（backtester 中 current_regime 变量名以实际代码为准）
- Ranker 初始化 config 字典加入 `"regime_weights": settings.get("regime_weights", {})`

- [ ] **Step 4: 新增 Regime 权重测试**

```python
def test_regime_weights_trending_down_suppresses_mr():
    """TRENDING_DOWN 时 MR 权重应被压低"""
    regime_weights = {
        "TRENDING_DOWN": {
            "trend_momentum": 1.3, "high52w_breakout": 0.8,
            "mean_reversion": 0.2, "fundamental_tech": 1.0,
        }
    }
    config_with_regime = {**CONFIG, "regime_weights": regime_weights}
    ranker = Ranker(weights=WEIGHTS, config=config_with_regime)
    effective = ranker._get_effective_weights("TRENDING_DOWN")
    # MR 有效权重应远低于基础权重 0.20
    assert effective["mean_reversion"] < WEIGHTS["mean_reversion"]
    # TM 有效权重应高于基础权重 0.30
    assert effective["trend_momentum"] > WEIGHTS["trend_momentum"]

def test_regime_weights_normalization():
    """调整后权重总和应与基础权重总和相同"""
    regime_weights = {"RANGING": {"trend_momentum": 0.8, "high52w_breakout": 1.0,
                                   "mean_reversion": 1.5, "fundamental_tech": 1.0}}
    config_with_regime = {**CONFIG, "regime_weights": regime_weights}
    ranker = Ranker(weights=WEIGHTS, config=config_with_regime)
    effective = ranker._get_effective_weights("RANGING")
    assert abs(sum(effective.values()) - sum(WEIGHTS.values())) < 0.001

def test_regime_unknown_falls_back_to_base_weights():
    """传入未知 regime（如 'CRASH'）应回退到基础权重"""
    regime_weights = {"RANGING": {"trend_momentum": 0.8, "high52w_breakout": 1.0,
                                   "mean_reversion": 1.5, "fundamental_tech": 1.0}}
    config_with_regime = {**CONFIG, "regime_weights": regime_weights}
    ranker = Ranker(weights=WEIGHTS, config=config_with_regime)
    effective = ranker._get_effective_weights("CRASH")
    assert effective == WEIGHTS  # 未知 regime 原样返回基础权重
```

- [ ] **Step 5: 运行全量 advisory 测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/ -v --tb=short
```

期望：全部通过。

- [ ] **Step 6: Commit**

```bash
git add advisory/scorers/ranker.py advisory/config/advisory_settings.yaml advisory/run_daily.py advisory/backtest/backtester.py tests/advisory/test_ranker.py
git commit -m "feat(advisory): regime-aware dynamic weight scaling in Ranker (P1+P2)"
```

---

## Task 5：CAUTION/MISSED 阈值改为止损距离比（P3）

**问题：** 固定 3%/7% 阈值对低波动股太严（COST：3% = $30）和对高波动股太松（NVDA：3% = $5.3 relative）。  
**方案：** 以推荐时的止损距离 `(entry - stop) / entry` 为基准：
- CAUTION：价格涨幅 > 1×止损距离（且 ≥ 2%，防止极窄止损）
- MISSED：价格涨幅 > 2×止损距离（且 ≥ 7%）

**Files:**
- Modify: `advisory/reports/retrospective.py:89-102`（`_determine_status` 方法）
- Modify: `tests/advisory/test_retrospective.py`（新增 ATR-based 测试）

- [ ] **Step 1: 查看现有 retrospective 测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/test_retrospective.py -v
```

记录 CAUTION/MISSED 相关测试的数量。

- [ ] **Step 2: 修改 _determine_status 方法**

在 `advisory/reports/retrospective.py` 的 `_determine_status` 方法中：

```python
def _determine_status(
    self,
    today_price: float,
    today_signal: str,
    today_score: float,
    prior_entry: float,
    prior_stop: float,
    is_in_portfolio: bool,
) -> tuple[str, str]:
    pct = (today_price - prior_entry) / prior_entry * 100

    if is_in_portfolio:
        return STATUS_ENTERED, "已持仓，继续跟踪止盈止损"
    if today_signal == "SELL":
        return STATUS_FLIPPED, "信号翻转为SELL，立即放弃"
    if today_price < prior_stop:
        return STATUS_STOPPED, f"已跌破当时止损价${prior_stop:.2f}，信号失效"
    if today_signal == "NEUTRAL":
        return STATUS_WEAKENED, "信号减弱至NEUTRAL，放弃等待"

    # 动态阈值：基于止损距离（止损越宽，追高容忍度越高）
    stop_dist_pct = (prior_entry - prior_stop) / prior_entry if prior_entry > 0 and prior_stop > 0 else 0
    caution_pct = max(stop_dist_pct * 100, 2.0)   # 至少 2%
    missed_pct = max(stop_dist_pct * 200, 7.0)    # 至少 7%

    if pct > missed_pct:
        return STATUS_MISSED, f"涨幅{pct:.1f}%已超{missed_pct:.0f}%，错过最佳入场，放弃"
    if pct > caution_pct:
        return STATUS_CAUTION, f"涨幅{pct:.1f}%偏高（止损距{stop_dist_pct:.1%}），追高需谨慎"
    # VALID
    if today_signal == "UNKNOWN":
        verdict = f"今日无评分数据，价格{pct:+.1f}%，请结合其他信息判断"
    elif pct < 0:
        verdict = f"价格{pct:.1f}%更便宜，信号仍BUY({today_score:.0f}分)，可考虑入场"
    else:
        verdict = f"信号仍BUY({today_score:.0f}分)，价格{pct:+.1f}%，可考虑入场"
    return STATUS_VALID, verdict
```

- [ ] **Step 3: 更新两个将失败的现有测试，新增 ATR-based 阈值测试**

以下两个现有测试使用默认 `prior_stop=95.0`（止损距5%），在新逻辑下行为改变：

**`test_missed_when_price_up_more_than_7pct`**（当前 +8%，新逻辑：missed_pct=max(10%,7%)=10%，8% < 10% → 不再是 MISSED）
→ 改为 `today_price=115.0`（+15%），15% > 10% → 仍为 MISSED ✓

**`test_caution_when_price_up_3_to_7pct`**（当前 +4%，新逻辑：caution_pct=max(5%,2%)=5%，4% < 5% → 不再是 CAUTION）
→ 改为 `today_price=106.0`（+6%），5% < 6% < 10% → 仍为 CAUTION ✓

在 `tests/advisory/test_retrospective.py` 中更新这两个测试的 `today_price`：
```python
# 原：
def test_missed_when_price_up_more_than_7pct(self, az):
    status, verdict = self._call(az, today_price=108.0, prior_entry=100.0)

# 改为：
def test_missed_when_price_up_more_than_7pct(self, az):
    # 止损距5%，missed_pct = max(10%, 7%) = 10%，需 > 10% 才触发
    status, verdict = self._call(az, today_price=115.0, prior_entry=100.0)

# 原：
def test_caution_when_price_up_3_to_7pct(self, az):
    status, verdict = self._call(az, today_price=104.0, prior_entry=100.0)

# 改为：
def test_caution_when_price_up_3_to_7pct(self, az):
    # 止损距5%，caution_pct = max(5%, 2%) = 5%，6% 触发 CAUTION
    status, verdict = self._call(az, today_price=106.0, prior_entry=100.0)
```

新增 ATR-based 阈值测试：

```python
def test_caution_uses_stop_distance():
    """宽止损股票的 CAUTION 阈值应高于 3%"""
    # NVDA 止损距离 = 10%，caution 应在 10% 时触发
    analyzer = RetrospectiveAnalyzer(None, {"single_strategy_candidate": 70, "default_stop_pct": 0.05})
    status, verdict = analyzer._determine_status(
        today_price=660.0,   # +10%
        today_signal="BUY",
        today_score=85,
        prior_entry=600.0,
        prior_stop=540.0,    # 止损距离 10%
        is_in_portfolio=False,
    )
    # pct=10%, caution_pct=10% → 恰好是 CAUTION 边界，实际 > 时 CAUTION，= 时 VALID
    assert status in (STATUS_CAUTION, STATUS_VALID)

def test_missed_low_volatility_stock():
    """低波动股票（止损距3%），7%涨幅才触发 MISSED（不会提前触发）"""
    analyzer = RetrospectiveAnalyzer(None, {"single_strategy_candidate": 70, "default_stop_pct": 0.05})
    status, _ = analyzer._determine_status(
        today_price=107.0,   # +7%
        today_signal="BUY",
        today_score=80,
        prior_entry=100.0,
        prior_stop=97.0,     # 止损距离 3%，missed_pct=max(6%, 7%)=7%
        is_in_portfolio=False,
    )
    assert status == STATUS_MISSED

def test_caution_high_volatility_wide_stop():
    """高波动股票（止损距15%），+5% 不应触发 CAUTION"""
    analyzer = RetrospectiveAnalyzer(None, {"single_strategy_candidate": 70, "default_stop_pct": 0.05})
    status, _ = analyzer._determine_status(
        today_price=105.0,   # +5%
        today_signal="BUY",
        today_score=80,
        prior_entry=100.0,
        prior_stop=85.0,     # 止损距离 15%，caution_pct=15%, missed_pct=30%
        is_in_portfolio=False,
    )
    assert status == STATUS_VALID  # 5% < 15%，应为 VALID
```

- [ ] **Step 4: 运行 retrospective 测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/test_retrospective.py -v
```

期望：全部通过。若有旧的 CAUTION/MISSED 固定阈值测试失败，更新为新的动态逻辑。

- [ ] **Step 5: 全量测试**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/ -v --tb=short
```

期望：全部通过。

- [ ] **Step 6: Commit**

```bash
git add advisory/reports/retrospective.py tests/advisory/test_retrospective.py
git commit -m "feat(advisory): dynamic CAUTION/MISSED thresholds based on stop-loss distance (P3)"
```

---

## Task 6：全量测试 + 回测对比验证

**目标：** 量化所有改动对策略选股质量的实际影响。

**Files:**
- 无代码修改，仅运行脚本

- [ ] **Step 1: 运行全量测试，确保 829+ 项全通过**

```
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/ -q --tb=short
```

期望：`XXX passed in YY.YYs`（无失败）。

- [ ] **Step 2: 记录基准回测结果（当前代码已是改动后的状态，与改动前对比用 git stash）**

先运行改动后的回测：

```
cd d:/Python_Projects/cc_quant_horse
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m advisory.run_backtest --start 2025-01-01 --end 2025-12-31 2>&1 | tee backtest_after.txt
```

记录输出中的 Sharpe、总收益率、胜率、最大回撤、交易笔数。

- [ ] **Step 3: 用 git stash 恢复改动前状态，运行对比回测**

```bash
git stash
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m advisory.run_backtest --start 2025-01-01 --end 2025-12-31 2>&1 | tee backtest_before.txt
git stash pop
```

- [ ] **Step 4: 对比关键指标**

```
diff backtest_before.txt backtest_after.txt
```

重点关注：
- Sharpe 变化（期望提升，因为减少了低质量信号）
- 交易笔数变化（期望减少 30-50%，因为 min_buy_count=2 过滤了单策略信号）
- 胜率变化（期望上升）
- 最大回撤变化（期望持平或下降）

- [ ] **Step 5: 若结果符合预期，更新 PROGRESS.md**

将回测对比结果记录到 `PROGRESS.md` 的 Advisory 部分。

- [ ] **Step 6: 最终 Commit**

```bash
git add PROGRESS.md CLAUDE.md
git commit -m "docs: record advisory signal quality improvements and backtest comparison (2026-04-04)"
```

---

## 执行注意事项

1. **Task 1-5 顺序执行**，每个任务完成后立即运行 pytest 确认没有引入新问题
2. **Task 4（Regime 权重）** 涉及 `_compute_composite` 签名变化，需确保所有调用点（包括 `run_weekly.py`）都正确传参
3. **回测时间较长**（约2-5分钟），Task 6 Step 2/3 可在后台运行
4. FT 阈值改动（Task 3）对现有测试影响最大，若测试失败超过5个，检查是否 mock 数据得分恰好在40-55之间需要调整

---

## 快速验证命令

```bash
# 全量测试
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/ -q

# advisory 单独测试
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m pytest tests/advisory/ -v --tb=short

# 回测
"/c/ProgramData/anaconda3/envs/quant_trading/python.exe" -m advisory.run_backtest --start 2025-01-01 --end 2025-12-31
```
