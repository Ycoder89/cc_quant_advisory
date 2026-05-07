"""
Advisory 每日运行入口

用法：
    python -m advisory.run_daily                              # 标准运行
    python -m advisory.run_daily --date 2026-03-20            # 指定日期
    python -m advisory.run_daily --confirm-entry MSFT --price 420.50
    python -m advisory.run_daily --confirm-close AAPL --price 168.50
    python -m advisory.run_daily --confirm-trim NVDA --shares 50 --price 950.00
"""
from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import yaml
import pandas as pd

logger = logging.getLogger(__name__)


def setup_logging(run_date: str):
    """配置日志"""
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(message)s",
        handlers=[
            logging.FileHandler(log_dir / f"advisory_{run_date}.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


def load_config() -> dict:
    """加载 advisory 配置"""
    base = Path(__file__).parent / "config"
    settings = yaml.safe_load((base / "advisory_settings.yaml").read_text(encoding="utf-8"))
    strategies = yaml.safe_load((base / "strategies.yaml").read_text(encoding="utf-8"))
    return {"settings": settings, "strategies": strategies}


def _add_strategy_consecutive_days(db, strategy_signals: list, run_date: str) -> None:
    """为每个策略信号添加 consecutive_days 字段（连续多少个交易日出现 BUY 信号）。"""
    if not strategy_signals:
        return
    from datetime import datetime, timedelta

    start = (datetime.strptime(run_date, "%Y-%m-%d") - timedelta(days=14)).strftime("%Y-%m-%d")

    for sig in strategy_signals:
        symbol = sig["symbol"]
        strategy = sig["strategy"]
        rows = db.get_scores_history(
            start_date=start, end_date=run_date,
            symbol=symbol,
            strategies=[strategy],
            signal="BUY",
        )
        dates_with_buy = sorted({r["date"] for r in rows}, reverse=True)
        consec = 0
        for d in dates_with_buy:
            if d <= run_date:
                consec += 1
            else:
                break
        sig["consecutive_days"] = max(consec, 1)


def _add_consecutive_days(db, candidates: list, run_date: str, min_buy_count: int = 2) -> None:
    """为每个候选添加 consecutive_days 字段（连续多少个交易日达到推荐门槛）"""
    if not candidates:
        return
    from datetime import datetime, timedelta
    from collections import defaultdict

    MAIN_STRATS = {"trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"}
    start = (datetime.strptime(run_date, "%Y-%m-%d") - timedelta(days=45)).strftime("%Y-%m-%d")

    for c in candidates:
        symbol = c["symbol"]
        rows = db.get_scores_history(
            start_date=start, end_date=run_date,
            symbol=symbol,
            strategies=list(MAIN_STRATS),
        )
        # 按日期统计 BUY 信号数
        date_buy: dict[str, int] = defaultdict(int)
        for row in rows:
            if row.get("signal") == "BUY":
                date_buy[row["date"]] += 1

        # 从昨天往前数连续满足门槛的交易日（不含今天：今天的评分决定是否入选
        # 候选，但不参与连续天数计算，否则当天只有1个BUY会把连续streak清零）
        past_dates = sorted([d for d in date_buy.keys() if d < run_date], reverse=True)
        consec = 0
        for d in past_dates:
            if date_buy[d] >= min_buy_count:
                consec += 1
            else:
                break

        c["consecutive_days"] = consec + 1  # +1 代表今天本身


def _manage_hypo_trades(
    db, candidates: list, run_date: str, price_map: dict[str, float],
    all_bars: dict,
) -> tuple[list[dict], list[dict]]:
    """假设入场追踪：为新候选建仓，对所有开仓中假设持仓检查止盈/止损。

    规则：
    - 新进（consecutive_days==1）且有 entry_price/stop_loss/take_profit 的候选 → 创建假设入场
    - 所有 OPEN 假设持仓：使用当日 OHLC（low≤stop 则止损，high≥tp 则止盈）
    - 持仓超过 30 个交易日则按收盘价强制平仓（EXPIRED）

    返回 (open_list, closed_today_list)：
      open_list        — 当前仍 OPEN 的持仓（含未实现盈亏）
      closed_today_list — 本次运行中新平仓的持仓（含平仓信息），用于日报展示
    """
    from datetime import datetime, timedelta

    # 1. 为新进候选建仓（重新出现为新信号时，旧持仓标记 SUPERSEDED，建新仓）
    existing_open = {t["symbol"]: t for t in db.get_hypo_trades(status="OPEN")}
    for c in candidates:
        if c.get("consecutive_days", 1) != 1:
            continue
        ep = c.get("entry_price")
        sl = c.get("stop_loss")
        tp = c.get("take_profit")
        if not ep or not sl or not tp:
            continue
        symbol = c["symbol"]
        if symbol in existing_open:
            old = existing_open[symbol]
            if old["entry_date"] == run_date:
                # 同日已有 OPEN 持仓（历史重跑）：跳过，避免 UNIQUE(entry_date,symbol) 冲突
                continue
            db.supersede_hypo_trade(old["id"])
        db.create_hypo_trade(
            entry_date=run_date,
            symbol=symbol,
            sector=c.get("sector", ""),
            entry_price=ep,
            stop_loss=sl,
            take_profit=tp,
            composite_score=c.get("composite_score", 0.0),
            label=c.get("label", ""),
        )

    # 2. 检查所有 OPEN 假设持仓
    open_trades = db.get_hypo_trades(status="OPEN")
    run_dt = datetime.strptime(run_date, "%Y-%m-%d")
    closed_today: list[dict] = []

    for trade in open_trades:
        # 跳过入场日晚于当前扫描日的持仓（历史重跑时防止关闭未来建立的持仓）
        if trade["entry_date"] > run_date:
            continue
        symbol = trade["symbol"]
        ep = trade["entry_price"]
        sl = trade["stop_loss"]
        tp = trade["take_profit"]
        trade_id = trade["id"]
        entry_dt = datetime.strptime(trade["entry_date"], "%Y-%m-%d")
        holding_days = (run_dt - entry_dt).days

        bars = all_bars.get(symbol)
        close_price = price_map.get(symbol, 0.0)

        # 超过 45 日历日强制平仓（按收盘价）
        if holding_days > 45:
            if close_price > 0:
                r = (close_price - ep) / (ep - sl) if ep != sl else 0.0
                db.close_hypo_trade(trade_id, run_date, close_price, "EXPIRED", round(r, 2))
                t = dict(trade)
                t.update(exit_date=run_date, exit_price=close_price,
                         exit_reason="EXPIRED", r_multiple=round(r, 2),
                         holding_days=holding_days)
                closed_today.append(t)
            continue

        if bars is None or bars.empty or close_price == 0:
            continue

        # 取当日 OHLC（最后一行）
        try:
            today_row = bars[bars.index <= run_date].iloc[-1]
            day_high = float(today_row["high"])
            day_low  = float(today_row["low"])
        except Exception:
            continue

        # 入场当天不检查止盈止损（避免日内数据引起的假性触发）
        if trade["entry_date"] == run_date:
            continue

        # 判断当日是否触发（高优先止盈）
        if day_high >= tp:
            r = (tp - ep) / (ep - sl) if ep != sl else 0.0
            db.close_hypo_trade(trade_id, run_date, tp, "PROFIT", round(r, 2))
            t = dict(trade)
            t.update(exit_date=run_date, exit_price=tp,
                     exit_reason="PROFIT", r_multiple=round(r, 2),
                     holding_days=holding_days)
            closed_today.append(t)
        elif day_low <= sl:
            r = (sl - ep) / (ep - sl) if ep != sl else 0.0
            db.close_hypo_trade(trade_id, run_date, sl, "STOP", round(r, 2))
            t = dict(trade)
            t.update(exit_date=run_date, exit_price=sl,
                     exit_reason="STOP", r_multiple=round(r, 2),
                     holding_days=holding_days)
            closed_today.append(t)

    # 3. 返回仍 OPEN 的持仓，附上当前未实现盈亏
    # 只返回 entry_date <= run_date 的持仓（历史重跑时过滤掉未来建立的持仓，避免负持仓天数）
    remaining = [t for t in db.get_hypo_trades(status="OPEN") if t["entry_date"] <= run_date]
    for t in remaining:
        ep = t["entry_price"]
        sl = t["stop_loss"]
        current = price_map.get(t["symbol"], ep)
        t["current_price"] = current
        t["unrealized_pct"] = (current / ep - 1) * 100 if ep else 0.0
        t["unrealized_r"] = (current - ep) / (ep - sl) if ep != sl else 0.0
        t["holding_days"] = (run_dt - datetime.strptime(t["entry_date"], "%Y-%m-%d")).days
    return remaining, closed_today


def run_daily_scan(run_date: str, config: dict):
    """执行每日扫描全流程"""
    from advisory.portfolio.portfolio_db import PortfolioDB
    from advisory.portfolio.virtual_portfolio import VirtualPortfolio
    from advisory.portfolio.position_sizer import PositionSizer
    from advisory.universe.core_pool import load_universe
    from advisory.universe.data_updater import DataUpdater
    from advisory.universe.fundamentals import FundamentalsProvider
    from advisory.universe.dynamic_scanner import DynamicScanner
    from advisory.scorers.trend_momentum import TrendMomentumScorer
    from advisory.scorers.high52w_breakout import High52WBreakoutScorer
    from advisory.scorers.mean_reversion import MeanReversionScorer
    from advisory.scorers.fundamental_tech import FundamentalTechScorer
    from advisory.scorers.ranker import Ranker
    from advisory.reports.daily_report import DailyReporter

    settings = config["settings"]
    strat_config = config["strategies"]

    # 初始化 DB
    db_path = "data/db/advisory.db"
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    db = PortfolioDB(db_path)

    # 1. 加载股票池
    logger.info("[Daily] 加载股票池...")
    universe_path = str(Path(__file__).parent / "config" / "universe.yaml")
    universe = load_universe(universe_path)
    symbols = universe.symbols
    sector_map = universe.sector_map
    logger.info(f"[Daily] 股票池: {len(symbols)} 只")

    # 1a. 初始化数据更新器（供后续步骤共用）
    updater = DataUpdater(db, lookback_days=settings["data"]["lookback_days"])

    # 1b. 检测最活跃股票（成交额）→ 自动扩充股票池
    scanner_inst = DynamicScanner()
    logger.info("[Daily] 检测最活跃股票（成交额）→ 自动扩充股票池...")
    try:
        top_active = scanner_inst.get_top_active_by_volume(n=5, pool=set(symbols), as_of_date=run_date)
        if top_active:
            from advisory.universe.pool_manager import PoolManager as _PM
            _pm_cfg = settings.get("pool_management", {})
            _pm_active = _PM(db, _pm_cfg)
            newly_added = _pm_active.auto_add_to_yaml(top_active, universe_path, updater)
            if newly_added:
                universe = load_universe(universe_path)
                symbols = universe.symbols
                sector_map = universe.sector_map
                logger.info(f"[Daily] 股票池已扩充，新增: {newly_added}")
    except Exception as e:
        logger.warning(f"[Daily] 活跃股自动扩充失败: {e}")

    # 2. 更新价格数据（as_of_date=run_date 防止重跑时引入未来数据）
    logger.info("[Daily] 更新价格数据...")
    all_bars = updater.update(symbols, as_of_date=run_date)
    logger.info(f"[Daily] 获取到 {len(all_bars)}/{len(symbols)} 只股票数据")

    # 3. 获取基本面数据
    logger.info("[Daily] 获取基本面数据...")
    fund_provider = FundamentalsProvider(db)
    fundamentals = fund_provider.get_batch(symbols)

    # 3b. Market Pulse 大盘预警（先跑，确保 VIX/QQQ 缓存最新）
    market_pulse = None
    try:
        from advisory.market_pulse.analyzer import MarketPulseAnalyzer
        mp_analyzer = MarketPulseAnalyzer()
        market_pulse = mp_analyzer.analyze(run_date, spy_bars=all_bars.get("SPY"))
        logger.info(f"[Daily] Market Pulse: {market_pulse.signal_emoji} {market_pulse.signal} "
                    f"SPY={market_pulse.spy_close:.1f} VIX={market_pulse.vix_close:.1f}")
    except Exception as e:
        logger.warning(f"[Daily] Market Pulse 分析失败（不影响主流程）: {e}")

    # 3b-2. 保存 Market Pulse 结果到 DB（供周报查询）
    if market_pulse is not None:
        try:
            db.upsert_market_pulse_log(
                date=run_date,
                signal=market_pulse.signal,
                spy_close=market_pulse.spy_close,
                vix_close=market_pulse.vix_close,
                red_count=len(market_pulse.red_triggers),
                yellow_count=len(market_pulse.yellow_triggers),
            )
        except Exception as e:
            logger.warning(f"[Daily] 保存 Market Pulse 到 DB 失败: {e}")

    # 3c. 计算当日市场状态（MarketRegimeClassifier，SPY/VIX 优先用本地缓存）
    current_regime = "UNKNOWN"
    try:
        from data.market_regime import MarketRegimeClassifier
        from advisory.market_pulse.analyzer import (
            _load_from_index_cache, _load_from_horse_db, _load_yfinance,
        )
        # SPY：all_bars 里有就用（一般不在 universe），否则从 horse.db / yfinance 加载
        spy_bars_regime = all_bars.get("SPY")
        if spy_bars_regime is None or spy_bars_regime.empty:
            spy_bars_regime = _load_from_horse_db("SPY_1_day", run_date)
        if spy_bars_regime is None or spy_bars_regime.empty:
            spy_bars_regime = _load_yfinance("SPY", run_date)
        # VIX：优先 advisory.db 缓存（Market Pulse 刚刚确保了数据最新）
        vix_raw = _load_from_index_cache("VIX", run_date, lookback=120)
        if vix_raw is None:
            vix_raw = _load_from_horse_db("VIX_1_day", run_date)
        if vix_raw is None:
            import yfinance as yf
            vix_raw = yf.download("^VIX", period="60d", progress=False, auto_adjust=True)
            if isinstance(vix_raw.columns, pd.MultiIndex):
                vix_raw.columns = vix_raw.columns.get_level_values(0)
            vix_raw.columns = [c.lower() for c in vix_raw.columns]
        if (spy_bars_regime is not None and not spy_bars_regime.empty
                and vix_raw is not None and not vix_raw.empty):
            regime_start = spy_bars_regime.index.min().strftime("%Y-%m-%d")
            regimes = MarketRegimeClassifier().compute_from_dataframes(
                spy_bars_regime, vix_raw, regime_start, run_date
            )
            current_regime = regimes.get(run_date)
            if not current_regime:
                if regimes:
                    last_date = max(regimes.keys())
                    current_regime = regimes[last_date]
                    logger.info(f"[Daily] {run_date} 无市场数据（假日/非交易日），使用 {last_date} 的状态: {current_regime}")
                else:
                    current_regime = "UNKNOWN"
            logger.info(f"[Daily] 当日市场状态: {current_regime}")
    except Exception as e:
        logger.warning(f"[Daily] 市场状态计算失败，使用 UNKNOWN: {e}")

    # 4. 运行 4 个 Scorer
    logger.info("[Daily] 运行评分策略...")
    scorers = {
        "trend_momentum": TrendMomentumScorer(strat_config.get("trend_momentum", {})),
        "high52w_breakout": High52WBreakoutScorer(strat_config.get("high52w_breakout", {})),
        "mean_reversion": MeanReversionScorer(strat_config.get("mean_reversion", {})),
        "fundamental_tech": FundamentalTechScorer(strat_config.get("fundamental_tech", {})),
    }

    all_scores: dict[str, dict] = {}
    for symbol in symbols:
        if symbol not in all_bars:
            continue
        bars = all_bars[symbol]
        fund = fundamentals.get(symbol)

        symbol_scores = {}
        for name, scorer in scorers.items():
            try:
                result = scorer.score(symbol, bars, fundamentals=fund,
                                      market_regime=current_regime)
                symbol_scores[name] = result
                # 保存到 DB
                db.upsert_daily_score(
                    run_date, symbol, name, result.score, result.signal,
                    result.entry_price, result.stop_loss, result.take_profit,
                    result.confidence, result.reason,
                )
            except Exception as e:
                logger.warning(f"[Daily] {symbol}/{name} 评分失败: {e}")

        if symbol_scores:
            all_scores[symbol] = symbol_scores

    logger.info(f"[Daily] 评分完成: {len(all_scores)} 只股票")

    # 4b. J2 / N2M3-Final / N5M3-Final 策略信号扫描
    logger.info("[Daily] J2/N2M3/N5M3 策略信号扫描...")
    strategy_signals: list[dict] = []
    try:
        from advisory.scorers.strategy_signal_scanner import (
            J2SignalDetector, N2M3SignalDetector, N5M3SignalDetector,
        )
        j2_det = J2SignalDetector()
        n2m3_det = N2M3SignalDetector()
        n5m3_det = N5M3SignalDetector()

        # 当前 VIX（用于 N2M3-Final VIX≤19 过滤标记）
        current_vix = (market_pulse.vix_close if market_pulse is not None else 0.0) or 0.0
        n2m3_vix_ok = (current_vix <= 19.0 or current_vix == 0.0)
        if not n2m3_vix_ok:
            logger.info(f"[Daily] N2M3 VIX警告: VIX={current_vix:.1f} > 19，信号质量下降")

        # N2M3/N5M3 只扫描 ROE>15% 的股票（R5 回测验证：Sharpe 1.025 vs 基准 1.006）
        nd_qualified: set[str] = set()
        for sym in symbols:
            fund = fundamentals.get(sym)
            roe = (fund.get("roe") if fund else None) or 0.0
            if roe > 0.15:
                nd_qualified.add(sym)
        logger.info(f"[Daily] N2M3/N5M3 ROE>15% 合格股票: {len(nd_qualified)} 只")

        for symbol in symbols:
            if symbol not in all_bars:
                continue
            bars = all_bars[symbol]

            # J2: 全量扫描
            try:
                result = j2_det.detect(symbol, bars)
                db.upsert_daily_score(
                    run_date, symbol, "j2_signal",
                    score=100.0 if result.signal == "BUY" else 0.0,
                    signal=result.signal,
                    entry_price=result.entry_price if result.signal == "BUY" else None,
                    stop_loss=result.stop_loss if result.signal == "BUY" else None,
                    take_profit=result.take_profit if result.signal == "BUY" else None,
                    confidence=1.0 if result.signal == "BUY" else 0.0,
                    reason=result.reason,
                )
                if result.signal == "BUY":
                    strategy_signals.append({
                        "symbol": symbol,
                        "strategy": "j2_signal",
                        "entry_price": result.entry_price,
                        "stop_loss": result.stop_loss,
                        "take_profit": result.take_profit,
                        "reason": result.reason,
                        "rank_score": result.rank_score,
                        "attrs": result.attrs,
                        "sector": sector_map.get(symbol, ""),
                    })
            except Exception as e:
                logger.warning(f"[Daily] {symbol}/j2_signal 策略信号失败: {e}")

            # N2M3 / N5M3: 仅限 ROE>15% 的股票
            if symbol not in nd_qualified:
                continue

            # N2M3-Final: 检测基础信号，附加 VIX 过滤标记
            try:
                result = n2m3_det.detect(symbol, bars)
                db.upsert_daily_score(
                    run_date, symbol, "n2m3_signal",
                    score=100.0 if result.signal == "BUY" else 0.0,
                    signal=result.signal,
                    entry_price=result.entry_price if result.signal == "BUY" else None,
                    stop_loss=result.stop_loss if result.signal == "BUY" else None,
                    take_profit=result.take_profit if result.signal == "BUY" else None,
                    confidence=1.0 if result.signal == "BUY" else 0.0,
                    reason=result.reason,
                )
                if result.signal == "BUY":
                    attrs = dict(result.attrs)
                    attrs["vix"] = round(current_vix, 1)
                    attrs["vix_ok"] = n2m3_vix_ok
                    strategy_signals.append({
                        "symbol": symbol,
                        "strategy": "n2m3_signal",
                        "entry_price": result.entry_price,
                        "stop_loss": result.stop_loss,
                        "take_profit": result.take_profit,
                        "reason": result.reason,
                        "rank_score": result.rank_score,
                        "attrs": attrs,
                        "sector": sector_map.get(symbol, ""),
                    })
            except Exception as e:
                logger.warning(f"[Daily] {symbol}/n2m3_signal 策略信号失败: {e}")

            # N5M3-Final: 比 N2M3 更严格的三重过滤
            try:
                result = n5m3_det.detect(symbol, bars)
                db.upsert_daily_score(
                    run_date, symbol, "n5m3_signal",
                    score=100.0 if result.signal == "BUY" else 0.0,
                    signal=result.signal,
                    entry_price=result.entry_price if result.signal == "BUY" else None,
                    stop_loss=result.stop_loss if result.signal == "BUY" else None,
                    take_profit=result.take_profit if result.signal == "BUY" else None,
                    confidence=1.0 if result.signal == "BUY" else 0.0,
                    reason=result.reason,
                )
                if result.signal == "BUY":
                    attrs = dict(result.attrs)
                    attrs["vix"] = round(current_vix, 1)
                    strategy_signals.append({
                        "symbol": symbol,
                        "strategy": "n5m3_signal",
                        "entry_price": result.entry_price,
                        "stop_loss": result.stop_loss,
                        "take_profit": result.take_profit,
                        "reason": result.reason,
                        "rank_score": result.rank_score,
                        "attrs": attrs,
                        "sector": sector_map.get(symbol, ""),
                    })
            except Exception as e:
                logger.warning(f"[Daily] {symbol}/n5m3_signal 策略信号失败: {e}")

        # 按策略分组排序（rank_score 降序），各取前 N 条
        max_signals = settings.get("reporting", {}).get("max_strategy_signals", 5)
        from collections import defaultdict
        _by_strat: dict[str, list] = defaultdict(list)
        for sig in strategy_signals:
            _by_strat[sig["strategy"]].append(sig)
        strategy_signals = []
        for strat_sigs in _by_strat.values():
            strat_sigs.sort(key=lambda x: x.get("rank_score", 0), reverse=True)
            strategy_signals.extend(strat_sigs[:max_signals])
        # 最终按策略名再排序保持展示一致性
        strategy_signals.sort(key=lambda x: (x["strategy"], -x.get("rank_score", 0)))

        # 为每个策略信号计算连续天数
        _add_strategy_consecutive_days(db, strategy_signals, run_date)

        logger.info(f"[Daily] 策略信号扫描完成: {len(strategy_signals)} 个 BUY 信号（每策略≤{max_signals}）")
    except Exception as e:
        logger.warning(f"[Daily] J2/N2M3 策略扫描失败: {e}")
        strategy_signals = []

    # 5. 综合排序
    logger.info("[Daily] 综合排序...")
    ranker = Ranker(
        weights=strat_config.get("weights", {}),
        config={
            "min_composite_score": settings["scoring"]["min_composite_score"],
            "single_strategy_candidate": settings["scoring"]["single_strategy_candidate"],
            "strong_recommend_composite": settings["scoring"]["strong_recommend_composite"],
            "strong_recommend_single": settings["scoring"]["strong_recommend_single"],
            "max_daily_candidates": settings["risk"]["max_daily_candidates"],
            "max_sector_positions": settings["risk"]["max_sector_positions"],
            "min_buy_count": settings["scoring"].get("min_buy_count", 2),
            "regime_weights": settings.get("regime_weights", {}),
        },
    )
    candidates = ranker.rank(all_scores, sector_map, market_regime=current_regime)
    for c in candidates:
        c["sector"] = sector_map.get(c.get("symbol", ""), "")
    logger.info(f"[Daily] 候选: {len(candidates)} 只")

    # 5b. 保存候选到 DB（供周报行业轮动查询）
    try:
        db.insert_daily_candidates(run_date, candidates)
    except Exception as e:
        logger.warning(f"[Daily] 保存候选到 DB 失败: {e}")

    # 5c. 计算连续推荐天数
    _add_consecutive_days(
        db, candidates, run_date,
        min_buy_count=settings["scoring"].get("min_buy_count", 2),
    )

    # 6. 动态发现
    logger.info("[Daily] 动态发现扫描...")
    discoveries = []
    try:
        spy_bars = all_bars.get("SPY", pd.DataFrame())
        core_set = set(symbols)
        discoveries = scanner_inst.scan(core_set, {}, spy_bars)
    except Exception as e:
        logger.warning(f"[Daily] 动态发现失败: {e}")

    # 6.5 记录动态发现到 DB + 评估股票池变动
    for disc in discoveries:
        try:
            db.insert_discovery(run_date, disc["symbol"], disc.get("reason", "dynamic_scan"))
        except Exception:
            pass

    pool_changes = []
    pool_cfg = settings.get("pool_management")
    if pool_cfg:
        from advisory.universe.pool_manager import PoolManager
        pm = PoolManager(db, pool_cfg)
        spy_bars = all_bars.get("SPY", pd.DataFrame())
        removals = pm.evaluate_removals(symbols, spy_bars)
        additions = pm.evaluate_additions()
        pool_changes = removals + additions
        if pool_changes:
            logger.info(f"[Daily] 股票池变动建议: {len(pool_changes)} 项")
            for pc in pool_changes:
                logger.info(f"  {pc['symbol']}: {pc['status']} — {pc['reason']}")

    # 7. 检查现有持仓
    logger.info("[Daily] 检查持仓...")
    portfolio = VirtualPortfolio(db, {
        "initial_equity": settings["account"]["initial_equity"],
        "max_positions": settings["risk"]["max_positions"],
        "max_sector_positions": settings["risk"]["max_sector_positions"],
    })

    # 更新持仓价格
    price_map = {}
    for sym, bars in all_bars.items():
        if not bars.empty:
            price_map[sym] = bars["close"].iloc[-1]
    portfolio.update_prices(price_map)

    action_items = portfolio.daily_check(price_map)
    equity_snapshot = portfolio.get_equity_snapshot()

    # 8. 更新净值
    db.upsert_daily_equity(
        run_date,
        equity_snapshot["total_equity"],
        equity_snapshot["cash"],
        equity_snapshot.get("positions_value", 0),
        equity_snapshot.get("daily_pnl", 0),
        equity_snapshot.get("realized_pnl", 0),
    )

    # 9. 清理旧评分
    db.cleanup_old_scores(settings["data"]["score_retention_days"])

    # 10. 导出评分汇总 CSV
    logger.info("[Daily] 导出评分汇总...")
    from advisory.reports.score_exporter import ScoreExporter
    exporter = ScoreExporter(output_dir=settings["report"]["output_dir"])
    csv_path = exporter.export_daily(
        date=run_date,
        all_scores=all_scores,
        candidates=candidates,
        sector_map=sector_map,
        weights=strat_config.get("weights", {}),
    )
    logger.info(f"[Daily] 评分汇总: {csv_path}")

    # 11. 生成报告
    logger.info("[Daily] 生成报告...")
    reporter = DailyReporter(output_dir=settings["report"]["output_dir"])
    open_positions = db.get_open_positions()
    # 为持仓添加当前价格
    for pos in open_positions:
        pos["current_price"] = price_map.get(pos["symbol"], pos["entry_price"])

    # 11.5 回顾反思分析（失败不影响主流程）
    retrospective_items = []
    try:
        from advisory.reports.retrospective import RetrospectiveAnalyzer
        retro_config = {
            'single_strategy_candidate': settings['scoring']['single_strategy_candidate'],
            'default_stop_pct': settings.get('scoring', {}).get('default_stop_pct', 0.05),
            'min_buy_count': settings['scoring'].get('min_buy_count', 2),
            'max_daily_candidates': settings['risk']['max_daily_candidates'],
        }
        retro_analyzer = RetrospectiveAnalyzer(db, retro_config)
        today_composite_scores = {c["symbol"]: c["composite_score"] for c in candidates if c.get("composite_score")}
        retrospective_items = retro_analyzer.analyze(
            run_date=run_date,
            today_prices=price_map,
            today_scores=all_scores,
            open_positions=open_positions,
            today_composite_scores=today_composite_scores,
        )
        logger.info(f'[Daily] 回顾反思: {len(retrospective_items)} 条')
        # 保存回顾反思结果到 DB（供周报汇总）
        try:
            db.insert_retro_log(run_date, retrospective_items)
        except Exception as e:
            logger.warning(f'[Daily] 保存回顾反思到 DB 失败: {e}')
    except Exception as e:
        logger.warning(f'[Daily] 回顾反思分析失败（不影响主流程）: {e}')

    # 11.7 假设入场追踪
    open_hypo_trades: list[dict] = []
    hypo_closed_today: list[dict] = []
    try:
        open_hypo_trades, hypo_closed_today = _manage_hypo_trades(
            db, candidates, run_date, price_map, all_bars
        )
        logger.info(
            f"[Daily] 假设入场追踪: {len(open_hypo_trades)} 条 OPEN 持仓，"
            f"{len(hypo_closed_today)} 条今日出库"
        )
    except Exception as e:
        logger.warning(f"[Daily] 假设入场追踪失败（不影响主流程）: {e}")

    terminal_text = reporter.generate(
        date=run_date,
        equity_snapshot=equity_snapshot,
        action_items=action_items,
        candidates=candidates,
        open_positions=open_positions,
        dynamic_discoveries=discoveries,
        market_regime=current_regime,
        retrospective_items=retrospective_items,
        strategy_signals=strategy_signals,
        market_pulse=market_pulse,
        hypo_trades=open_hypo_trades,
        hypo_closed_today=hypo_closed_today,
    )

    print(terminal_text)
    logger.info("[Daily] 每日扫描完成")
    db.close()


def handle_confirm_entry(symbol: str, price: float, config: dict):
    """用户确认入场"""
    from advisory.portfolio.portfolio_db import PortfolioDB
    from advisory.portfolio.virtual_portfolio import VirtualPortfolio

    settings = config["settings"]
    db = PortfolioDB("data/db/advisory.db")

    # 查找最新评分
    today = date.today().isoformat()
    scores = db.get_daily_scores(today, symbol)
    if not scores:
        print(f"未找到 {symbol} 的今日评分，请先运行每日扫描")
        db.close()
        return

    # 找最高分策略
    best = max(scores, key=lambda s: s.get("score", 0))
    stop_loss = best.get("stop_loss", price * 0.95)
    take_profit = best.get("take_profit", price * 1.15)
    strategy = best.get("strategy", "manual")

    # 开仓（VirtualPortfolio 内部计算仓位）
    portfolio = VirtualPortfolio(db, {
        "initial_equity": settings["account"]["initial_equity"],
        "max_positions": settings["risk"]["max_positions"],
        "max_sector_positions": settings["risk"]["max_sector_positions"],
    })

    success = portfolio.open_position(
        symbol=symbol, strategy=strategy, entry_price=price,
        stop_loss=stop_loss, take_profit=take_profit,
    )
    if success:
        # 从 DB 查持仓详情
        positions = [p for p in db.get_open_positions() if p["symbol"] == symbol]
        if positions:
            pos = positions[0]
            print(f"✓ 已开仓: {symbol} {pos['shares']}股 @ ${price:.2f}")
            print(f"  止损: ${stop_loss:.2f}  止盈: ${take_profit:.2f}")
            print(f"  策略: {strategy}  仓位价值: ${pos['shares'] * price:,.0f}")
    else:
        print(f"✗ 开仓失败: {symbol}（可能超过持仓限制或仓位为0）")
    db.close()


def handle_confirm_close(symbol: str, price: float, config: dict):
    """用户确认平仓"""
    from advisory.portfolio.portfolio_db import PortfolioDB
    from advisory.portfolio.virtual_portfolio import VirtualPortfolio

    settings = config["settings"]
    db = PortfolioDB("data/db/advisory.db")
    portfolio = VirtualPortfolio(db, {
        "initial_equity": settings["account"]["initial_equity"],
        "max_positions": settings["risk"]["max_positions"],
        "max_sector_positions": settings["risk"]["max_sector_positions"],
    })

    result = portfolio.close_position(symbol, price, reason="用户手动平仓")
    if result:
        pnl = result.get("realized_pnl", 0)
        print(f"✓ 已平仓: {symbol} @ ${price:.2f}  PnL=${pnl:+,.0f}")
    else:
        print(f"✗ 平仓失败: 未找到 {symbol} 的开仓持仓")
    db.close()


def handle_confirm_trim(symbol: str, shares: int, price: float, config: dict):
    """用户确认减仓"""
    from advisory.portfolio.portfolio_db import PortfolioDB
    from advisory.portfolio.virtual_portfolio import VirtualPortfolio

    settings = config["settings"]
    db = PortfolioDB("data/db/advisory.db")
    portfolio = VirtualPortfolio(db, {
        "initial_equity": settings["account"]["initial_equity"],
        "max_positions": settings["risk"]["max_positions"],
        "max_sector_positions": settings["risk"]["max_sector_positions"],
    })

    result = portfolio.trim_position(symbol, shares, price)
    if result:
        print(f"✓ 已减仓: {symbol} -{shares}股 @ ${price:.2f}")
    else:
        print(f"✗ 减仓失败: {symbol}")
    db.close()


def _get_last_trading_day(today: date) -> date:
    """返回最近的交易日（仅做周末回退，不处理节假日）。

    周六 → 周五（-1天）
    周日 → 周五（-2天）
    其他 → 当天
    """
    weekday = today.weekday()  # 0=Mon … 6=Sun
    if weekday == 5:
        return today - timedelta(days=1)
    if weekday == 6:
        return today - timedelta(days=2)
    return today


def main():
    parser = argparse.ArgumentParser(description="Advisory daily scan")
    parser.add_argument("--date", type=str, default=None, help="运行日期 (YYYY-MM-DD)")
    parser.add_argument("--confirm-entry", type=str, default=None, help="确认入场股票")
    parser.add_argument("--confirm-close", type=str, default=None, help="确认平仓股票")
    parser.add_argument("--confirm-trim", type=str, default=None, help="确认减仓股票")
    parser.add_argument("--price", type=float, default=None, help="操作价格")
    parser.add_argument("--shares", type=int, default=None, help="减仓数量")
    args = parser.parse_args()

    # 未显式指定日期时，自动回退到最近交易日（避免周末/假日运行时用今天日期）
    if args.date:
        run_date = args.date
    else:
        today = date.today()
        run_date = _get_last_trading_day(today).isoformat()
        if run_date != today.isoformat():
            print(f"[Info] 今天是 {today.strftime('%A')}（非交易日），自动使用最近交易日: {run_date}")

    setup_logging(run_date)

    config = load_config()

    if args.confirm_entry:
        if not args.price:
            print("错误: --confirm-entry 需要 --price 参数")
            sys.exit(1)
        handle_confirm_entry(args.confirm_entry, args.price, config)
    elif args.confirm_close:
        if not args.price:
            print("错误: --confirm-close 需要 --price 参数")
            sys.exit(1)
        handle_confirm_close(args.confirm_close, args.price, config)
    elif args.confirm_trim:
        if not args.price or not args.shares:
            print("错误: --confirm-trim 需要 --price 和 --shares 参数")
            sys.exit(1)
        handle_confirm_trim(args.confirm_trim, args.shares, args.price, config)
    else:
        run_daily_scan(run_date, config)


if __name__ == "__main__":
    main()
