"""
advisory/backtest/signal_analysis.py — N2M3+ROE15 信号级诊断分析（Stage 1+2）

目标：
    把每一次 N2M3+ROE15 信号当作独立样本，记录信号发出当刻的 ~20 维环境特征，
    独立模拟该信号到止盈/止损的结果，输出 signals.csv 供后续分层统计与组合挖掘。

与 ma_backtester 的区别：
    - 不做组合层面的 max_positions / max_sector_positions 限制
    - 每个信号独立模拟出场（不会因为组合切掉而漏样本）
    - 无大盘过滤（全量采集，事后分层看大盘环境影响）

输出：
    DataFrame 包含以下列：
      symbol, date, sector, industry,
      atr14_pct, hv20, range_20d_pct,
      rsi14, pct_from_52w_high, pct_from_sma50, pct_from_sma200,
      adv_20d, vol_ratio, vol_breakout_vs_pullback,
      pullback_depth_pct, pullback_bars, breakout_distance_pct, sl_distance_pct,
      ma20_slope_20d, trend_age_days,
      roe, profit_margin,
      spy_vs_sma50_pct, vix_level, market_regime_simple,
      entry_price, stop_loss, take_profit,
      outcome, r_multiple, holding_days, mfe_r, mae_r, exit_reason
"""
from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass, asdict
from pathlib import Path

import numpy as np
import pandas as pd

from advisory.backtest.nd_signals import (
    ND_PARAMS, _ma, _atr, _detect_pullback, _entry_mode_b, _initial_sl,
)

logger = logging.getLogger(__name__)

ADVISORY_DB = Path("D:/Python_Projects/cc_quant_advisory/data/db/advisory.db")
HORSE_DB    = Path("D:/Python_Projects/cc_quant_horse/data/db/stocks_data.db")


# ─── RSI ──────────────────────────────────────────────────────────────────────

def _rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0)
    loss = -delta.clip(upper=0)
    avg_gain = gain.ewm(alpha=1 / period, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1 / period, adjust=False).mean()
    rs = avg_gain / avg_loss.replace(0, np.nan)
    return 100 - 100 / (1 + rs)


# ─── 数据加载 ─────────────────────────────────────────────────────────────────

def load_all_data(start: str, end: str, lookback_days: int = 400) -> dict[str, pd.DataFrame]:
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    conn = sqlite3.connect(str(ADVISORY_DB))
    df = pd.read_sql_query(
        f"SELECT symbol, date, open, high, low, close, volume FROM daily_prices "
        f"WHERE date >= '{lookback_start}' AND date <= '{end}' ORDER BY symbol, date",
        conn,
    )
    conn.close()
    result: dict[str, pd.DataFrame] = {}
    for sym, grp in df.groupby("symbol"):
        grp = grp.set_index(pd.to_datetime(grp["date"])).drop(columns=["symbol", "date"]).sort_index()
        if len(grp) > 50:
            result[sym] = grp
    return result


def load_index(symbol: str, start: str, end: str, lookback_days: int = 400) -> pd.DataFrame | None:
    """从 horse DB 加载 SPY/VIX/QQQ 等指数历史。"""
    lookback_start = (pd.Timestamp(start) - pd.Timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    conn = sqlite3.connect(str(HORSE_DB))
    try:
        df = pd.read_sql_query(
            f'SELECT date, open, high, low, close, volume FROM "{symbol}_1_day" '
            f'WHERE date >= "{lookback_start}" AND date <= "{end}" ORDER BY date',
            conn,
        )
        if df.empty:
            return None
        df["date"] = pd.to_datetime(df["date"])
        return df.set_index("date").sort_index()
    except Exception as e:
        logger.warning(f"[SignalAnalysis] 加载 {symbol} 失败: {e}")
        return None
    finally:
        conn.close()


def load_roe_filter(min_roe: float = 0.15) -> tuple[set[str], dict[str, dict]]:
    """从 fundamentals_cache 获取 ROE>阈值 的股票集 + 完整基本面字典。"""
    conn = sqlite3.connect(str(ADVISORY_DB))
    try:
        df = pd.read_sql_query(
            "SELECT symbol, roe, profit_margin, pe_ratio, sector, industry "
            "FROM fundamentals_cache WHERE roe IS NOT NULL",
            conn,
        )
    finally:
        conn.close()
    qualified = set(df[df["roe"] > min_roe]["symbol"].tolist())
    fund_map = {r["symbol"]: dict(r) for _, r in df.iterrows()}
    return qualified, fund_map


# ─── 特征计算（信号日 T 的快照） ──────────────────────────────────────────────

@dataclass
class SignalRecord:
    symbol: str
    date: str
    sector: str
    industry: str
    # 波动率
    atr14_pct: float
    hv20: float
    range_20d_pct: float
    # 位置
    rsi14: float
    pct_from_52w_high: float
    pct_from_sma50: float
    pct_from_sma200: float
    # 量能
    vol_ratio: float
    vol_breakout_vs_pullback: float
    # 突破结构
    pullback_depth_pct: float
    pullback_bars: int
    breakout_distance_pct: float
    sl_distance_pct: float
    # 趋势
    ma20_slope_20d: float
    trend_age_days: int
    # 体量
    adv_20d: float          # 20日均成交额（美元），无前视偏差
    # 基本面
    roe: float
    profit_margin: float
    # 大盘环境
    spy_vs_sma50_pct: float
    vix_level: float
    market_regime_simple: str
    # 入场/出场
    entry_price: float
    stop_loss: float
    take_profit: float
    # 结果（事后填充）
    outcome: str = ""            # WIN / LOSS / OPEN
    r_multiple: float = 0.0
    holding_days: int = 0
    mfe_r: float = 0.0
    mae_r: float = 0.0
    exit_reason: str = ""


def _compute_features(
    bars: pd.DataFrame,
    pullback: dict,
    structure_high: float,
    sl: float,
    sector: str,
    industry: str,
    roe: float,
    profit_margin: float,
    spy_bars: pd.DataFrame | None,
    vix_bars: pd.DataFrame | None,
    today_ts: pd.Timestamp,
) -> dict:
    """计算信号日 T 的 ~20 维特征快照。"""
    close = bars["close"]
    high = bars["high"]
    low = bars["low"]
    vol = bars["volume"]

    # ── 波动率 ──
    atr_series = _atr(bars, 14)
    atr_val = float(atr_series.iloc[-1]) if not pd.isna(atr_series.iloc[-1]) else np.nan
    atr14_pct = atr_val / close.iloc[-1] if close.iloc[-1] > 0 else np.nan

    returns = close.pct_change()
    hv20 = float(returns.iloc[-20:].std() * np.sqrt(252)) if len(returns) >= 20 else np.nan

    if len(bars) >= 20:
        range_20d_pct = (high.iloc[-20:].max() - low.iloc[-20:].min()) / close.iloc[-20:].mean()
    else:
        range_20d_pct = np.nan

    # ── 位置 ──
    rsi_series = _rsi(close, 14)
    rsi14 = float(rsi_series.iloc[-1]) if not pd.isna(rsi_series.iloc[-1]) else np.nan

    if len(bars) >= 252:
        high_52w = high.iloc[-252:].max()
    else:
        high_52w = high.max()
    pct_from_52w_high = (high_52w - close.iloc[-1]) / high_52w if high_52w > 0 else np.nan

    sma50 = close.iloc[-50:].mean() if len(bars) >= 50 else np.nan
    pct_from_sma50 = (close.iloc[-1] - sma50) / sma50 if sma50 > 0 else np.nan

    sma200 = close.iloc[-200:].mean() if len(bars) >= 200 else np.nan
    pct_from_sma200 = (close.iloc[-1] - sma200) / sma200 if sma200 and sma200 > 0 else np.nan

    # ── 体量 ──
    dollar_vol = close * vol
    adv_20d = float(dollar_vol.iloc[-20:].mean()) if len(dollar_vol) >= 20 else float(dollar_vol.mean())

    # ── 量能 ──
    avg_vol_20 = vol.iloc[-20:].mean() if len(vol) >= 20 else vol.mean()
    vol_ratio = float(vol.iloc[-1] / avg_vol_20) if avg_vol_20 > 0 else np.nan

    # pullback 期间的量（从 pullback_low 到 T-1）
    pb_idx = pullback["pullback_low_idx"]
    try:
        pb_pos = bars.index.get_loc(pb_idx)
        pb_vol_slice = vol.iloc[pb_pos:-1]
        pb_avg_vol = float(pb_vol_slice.mean()) if len(pb_vol_slice) > 0 else np.nan
        vol_breakout_vs_pullback = float(vol.iloc[-1] / pb_avg_vol) if pb_avg_vol and pb_avg_vol > 0 else np.nan
    except Exception:
        pb_pos = -1
        vol_breakout_vs_pullback = np.nan

    # ── 突破结构 ──
    # pre-pullback high
    pre_start = max(pb_pos - 10, 0) if pb_pos >= 0 else 0
    if pb_pos >= 0 and pre_start < pb_pos:
        pre_high = bars.iloc[pre_start:pb_pos]["high"].max()
    else:
        pre_high = structure_high
    pb_low = pullback["pullback_low"]
    pullback_depth_pct = (pre_high - pb_low) / pre_high if pre_high > 0 else np.nan

    pullback_bars = (len(bars) - 1) - pb_pos if pb_pos >= 0 else 0

    breakout_distance_pct = (close.iloc[-1] - structure_high) / structure_high if structure_high > 0 else np.nan

    sl_distance_pct = (close.iloc[-1] - sl) / close.iloc[-1] if close.iloc[-1] > 0 else np.nan

    # ── 趋势 ──
    ma20 = _ma(bars, 20)
    if len(ma20.dropna()) >= 21:
        ma20_slope_20d = (ma20.iloc[-1] - ma20.iloc[-21]) / ma20.iloc[-21] if ma20.iloc[-21] > 0 else np.nan
    else:
        ma20_slope_20d = np.nan

    # trend_age_days：最近一次 MA5>MA20 连续的天数（含今日）
    ma5 = _ma(bars, 5)
    above = (ma5 > ma20).values
    age = 0
    for v in above[::-1]:
        if v:
            age += 1
        else:
            break
    trend_age_days = age

    # ── 大盘环境 ──
    spy_vs_sma50_pct = np.nan
    if spy_bars is not None:
        spy_up = spy_bars[spy_bars.index <= today_ts]
        if len(spy_up) >= 50:
            spy_sma50 = spy_up["close"].iloc[-50:].mean()
            spy_vs_sma50_pct = (spy_up["close"].iloc[-1] - spy_sma50) / spy_sma50

    vix_level = np.nan
    if vix_bars is not None:
        vix_up = vix_bars[vix_bars.index <= today_ts]
        if not vix_up.empty:
            vix_level = float(vix_up["close"].iloc[-1])

    if pd.notna(spy_vs_sma50_pct) and pd.notna(vix_level):
        if spy_vs_sma50_pct > 0 and vix_level < 20:
            regime = "GREEN"
        elif spy_vs_sma50_pct > 0 and vix_level < 30:
            regime = "YELLOW"
        else:
            regime = "RED"
    else:
        regime = "UNKNOWN"

    return dict(
        sector=sector, industry=industry,
        atr14_pct=atr14_pct, hv20=hv20, range_20d_pct=range_20d_pct,
        rsi14=rsi14,
        pct_from_52w_high=pct_from_52w_high,
        pct_from_sma50=pct_from_sma50,
        pct_from_sma200=pct_from_sma200,
        adv_20d=adv_20d,
        vol_ratio=vol_ratio,
        vol_breakout_vs_pullback=vol_breakout_vs_pullback,
        pullback_depth_pct=pullback_depth_pct,
        pullback_bars=int(pullback_bars),
        breakout_distance_pct=breakout_distance_pct,
        sl_distance_pct=sl_distance_pct,
        ma20_slope_20d=ma20_slope_20d,
        trend_age_days=int(trend_age_days),
        roe=roe,
        profit_margin=profit_margin,
        spy_vs_sma50_pct=spy_vs_sma50_pct,
        vix_level=vix_level,
        market_regime_simple=regime,
    )


# ─── 结果模拟（每个信号独立） ─────────────────────────────────────────────────

def _simulate_outcome(
    bars_future: pd.DataFrame,
    entry_price: float,
    sl: float,
    tp: float,
    max_hold_days: int = 100,
) -> dict:
    """
    对单个信号从 T+1 开盘价入场，日线逐日模拟：
      low <= sl → LOSS（R = -1）
      high >= tp → WIN（R = +3）
      max_hold_days 到期 → 收盘平仓，按实际 R 记录
    记录 MFE/MAE（以 R 为单位）。
    """
    risk = entry_price - sl
    if risk <= 0 or bars_future.empty:
        return dict(outcome="INVALID", r_multiple=0.0, holding_days=0,
                    mfe_r=0.0, mae_r=0.0, exit_reason="invalid_risk")

    mfe_r = 0.0
    mae_r = 0.0
    for i, (ts, row) in enumerate(bars_future.iterrows()):
        low = float(row["low"])
        high = float(row["high"])
        # MFE/MAE 每日更新
        day_mfe_r = (high - entry_price) / risk
        day_mae_r = (low - entry_price) / risk
        mfe_r = max(mfe_r, day_mfe_r)
        mae_r = min(mae_r, day_mae_r)

        if low <= sl:
            return dict(outcome="LOSS", r_multiple=-1.0, holding_days=i + 1,
                        mfe_r=mfe_r, mae_r=mae_r, exit_reason="stop_loss")
        if high >= tp:
            return dict(outcome="WIN", r_multiple=3.0, holding_days=i + 1,
                        mfe_r=mfe_r, mae_r=mae_r, exit_reason="take_profit_3R")
        if i + 1 >= max_hold_days:
            last_close = float(row["close"])
            r = (last_close - entry_price) / risk
            return dict(outcome="WIN" if r > 0 else "LOSS",
                        r_multiple=r, holding_days=i + 1,
                        mfe_r=mfe_r, mae_r=mae_r, exit_reason="time_stop")

    # 数据不足 max_hold_days，按最后一根收盘强平
    last_close = float(bars_future["close"].iloc[-1])
    r = (last_close - entry_price) / risk
    return dict(outcome="WIN" if r > 0 else "LOSS",
                r_multiple=r, holding_days=len(bars_future),
                mfe_r=mfe_r, mae_r=mae_r, exit_reason="data_end")


# ─── 主扫描函数 ───────────────────────────────────────────────────────────────

def scan_all_signals(
    start: str,
    end: str,
    all_data: dict[str, pd.DataFrame],
    qualified_symbols: set[str],
    fund_map: dict[str, dict],
    sector_map: dict[str, str],
    spy_bars: pd.DataFrame | None,
    vix_bars: pd.DataFrame | None,
    max_hold_days: int = 100,
) -> pd.DataFrame:
    """
    扫描所有股票 × 所有交易日，检测 N2M3 入场信号（B 模式 + 3R 固定止盈）。
    只保留 ROE>阈值 的标的。
    """
    # 交易日列表：用 SPY 或最长数据源
    ref = spy_bars if spy_bars is not None else all_data.get(
        max(all_data.keys(), key=lambda s: len(all_data[s]))
    )
    mask = (ref.index >= pd.Timestamp(start)) & (ref.index <= pd.Timestamp(end))
    trading_days = ref[mask].index
    logger.info(f"[SignalAnalysis] 扫描区间: {trading_days[0]} ~ {trading_days[-1]} "
                f"({len(trading_days)} 个交易日)")

    # 只处理 ROE 合格的股票
    target_symbols = [s for s in all_data.keys() if s in qualified_symbols]
    logger.info(f"[SignalAnalysis] 扫描股票: {len(target_symbols)} 只（ROE>阈值）")

    records: list[SignalRecord] = []
    min_bars = ND_PARAMS["min_bars"]

    for sym_i, symbol in enumerate(target_symbols):
        bars_all = all_data[symbol]
        fund = fund_map.get(symbol, {})
        roe = float(fund.get("roe") or np.nan)
        profit_margin = float(fund.get("profit_margin") or np.nan)
        sector = sector_map.get(symbol) or fund.get("sector") or "unknown"
        industry = fund.get("industry") or "unknown"

        if sym_i % 20 == 0:
            logger.info(f"[SignalAnalysis] 进度 {sym_i}/{len(target_symbols)}: "
                        f"{symbol} (已采集 {len(records)} 条信号)")

        for today_ts in trading_days:
            bars = bars_all[bars_all.index <= today_ts]
            if len(bars) < min_bars:
                continue

            # 回调 + B 模式入场
            pullback = _detect_pullback(bars)
            if pullback is None:
                continue
            if not _entry_mode_b(bars, pullback):
                continue

            # 复现 _entry_mode_b 的 structure_high 计算
            pb_pos = bars.index.get_loc(pullback["pullback_low_idx"])
            pre_start = max(pb_pos - 10, 0)
            if pre_start >= pb_pos:
                continue
            structure_high = float(bars.iloc[pre_start:pb_pos]["high"].max())

            # SL/TP（与 nd_signals.make_nd_signal("B","M3") 一致）
            sl = _initial_sl(bars, pullback)
            cur_close = float(bars["close"].iloc[-1])
            risk = cur_close - sl
            if risk <= 0:
                continue
            tp = cur_close + 3.0 * risk

            # 信号日特征
            try:
                feat = _compute_features(
                    bars, pullback, structure_high, sl,
                    sector, industry, roe, profit_margin,
                    spy_bars, vix_bars, today_ts,
                )
            except Exception as e:
                logger.debug(f"[SignalAnalysis] {symbol} {today_ts} 特征计算失败: {e}")
                continue

            # 入场价 = T+1 开盘（如果有）
            future_mask = bars_all.index > today_ts
            bars_future = bars_all[future_mask]
            if bars_future.empty:
                continue  # 最后一天信号，无法模拟
            entry_price = float(bars_future["open"].iloc[0])
            if entry_price <= 0 or np.isnan(entry_price):
                continue

            # 按实际入场价等比例调整 SL/TP
            adj = entry_price / cur_close
            sl_actual = sl * adj
            tp_actual = tp * adj

            # 独立模拟出场
            outcome = _simulate_outcome(
                bars_future, entry_price, sl_actual, tp_actual, max_hold_days
            )

            rec = SignalRecord(
                symbol=symbol,
                date=today_ts.strftime("%Y-%m-%d"),
                entry_price=entry_price,
                stop_loss=sl_actual,
                take_profit=tp_actual,
                **feat,
                **outcome,
            )
            records.append(rec)

    df = pd.DataFrame([asdict(r) for r in records])
    logger.info(f"[SignalAnalysis] 扫描完成: 共 {len(df)} 条信号")
    return df
