"""
Advisory 每周复盘入口

用法：
    python -m advisory.run_weekly                    # 本周复盘
    python -m advisory.run_weekly --week 2026-03-17  # 指定周一日期
"""
from __future__ import annotations

import argparse
import logging
from datetime import date, timedelta
from pathlib import Path

import yaml

logger = logging.getLogger(__name__)


def setup_logging():
    log_dir = Path("logs")
    log_dir.mkdir(exist_ok=True)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(name)s] %(message)s",
        handlers=[
            logging.FileHandler(log_dir / "advisory_weekly.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )


def _get_last_trading_day(today: date) -> date:
    """返回最近的交易日（仅做周末回退，不处理节假日）。"""
    weekday = today.weekday()  # 0=Mon … 6=Sun
    if weekday == 5:
        return today - timedelta(days=1)
    if weekday == 6:
        return today - timedelta(days=2)
    return today


def _get_week_bounds(today: date) -> tuple[date, date]:
    """返回（本周/上周 Monday, Friday）。

    逻辑：以最近交易日所在的自然周为准。
      - 若今天是周六/周日，最近交易日是周五，取上周五所在的 Mon-Fri。
      - 若今天是工作日，取本周 Mon-Fri。
    """
    last_td = _get_last_trading_day(today)
    monday = last_td - timedelta(days=last_td.weekday())  # 当周周一
    friday = monday + timedelta(days=4)
    return monday, friday


def _get_week_trading_days(monday: date, friday: date) -> list[date]:
    """返回 [monday, friday] 区间内所有周一到周五，且不超过最近交易日。"""
    cutoff = _get_last_trading_day(date.today())
    effective_end = min(friday, cutoff)
    days = []
    d = monday
    while d <= effective_end:
        if d.weekday() < 5:
            days.append(d)
        d += timedelta(days=1)
    return days


# 判断"当天扫描完整"：要求 4 个主策略都有数据（排除只有 j2/n2m3 的情况）
_MAIN_STRATS_WEEKLY = {
    "trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"
}


def _is_day_complete(db, date_str: str) -> bool:
    """当天 4 个主策略都有评分数据时视为"DB 完整"。"""
    scores = db.get_daily_scores(date_str)
    found = {s["strategy"] for s in scores if s.get("strategy") in _MAIN_STRATS_WEEKLY}
    return found == _MAIN_STRATS_WEEKLY


def _is_html_present(output_dir: str, date_str: str) -> bool:
    """检查该日期的 HTML 日报文件是否存在。"""
    return (Path(output_dir) / f"advisory_{date_str}.html").exists()


def _check_and_fill_missing_daily_scans(
    monday: date, friday: date, config: dict
) -> tuple[list[str], list[str]]:
    """检查本周缺少每日扫描的日期，逐一补做。

    "完整"定义（两者都要满足）：
      1. daily_scores 里 4 个主策略（TM/H52W/MR/FT）均有数据（DB 完整）
      2. advisory/output/advisory_YYYY-MM-DD.html 文件存在（报告已生成）

    只要任一条件不满足，就重新执行 run_daily_scan 补齐 DB + 重新生成 HTML。

    返回 (filled, not_ok) 两个日期列表（ISO 字符串）。
    """
    from advisory.portfolio.portfolio_db import PortfolioDB
    from advisory.run_daily import run_daily_scan

    db_path = "data/db/advisory.db"
    output_dir = config["settings"]["report"]["output_dir"]
    weekdays = _get_week_trading_days(monday, friday)
    if not weekdays:
        logger.info("[Weekly] 本周暂无已结束的交易日，无需检查")
        return [], []

    # ── 第一步：检测缺失（DB + HTML 双重检查）────────────────────────────
    _db = PortfolioDB(db_path)
    missing: list[date] = []
    complete: list[date] = []
    reasons: dict[str, str] = {}  # date_str → 缺失原因

    for d in weekdays:
        date_str = d.isoformat()
        db_ok   = _is_day_complete(_db, date_str)
        html_ok = _is_html_present(output_dir, date_str)
        if db_ok and html_ok:
            complete.append(d)
        else:
            missing.append(d)
            parts = []
            if not db_ok:
                parts.append("DB缺数据")
            if not html_ok:
                parts.append("HTML报告缺失")
            reasons[date_str] = "+".join(parts)
    _db.close()

    complete_strs = [d.strftime("%m/%d") for d in complete]
    missing_strs  = [d.strftime("%m/%d") for d in missing]

    if not missing:
        logger.info(f"[Weekly] 本周每日扫描全部完整（DB+HTML）: {complete_strs}")
        print(f"[步骤0] 完整(DB+HTML): {complete_strs}  →  无需补做")
        return [], []

    print(f"[步骤0] 完整: {complete_strs or ['无']}  |  需补做: {missing_strs}")
    for d in missing:
        logger.info(f"[Weekly] {d.isoformat()} 需补做: {reasons[d.isoformat()]}")
        print(f"         {d.isoformat()} — {reasons[d.isoformat()]}")
    print(f"\n[步骤0] 开始补做以下 {len(missing)} 个交易日：")
    print()

    # ── 第二步：逐日补做 ──────────────────────────────────────────────────
    filled:  list[str] = []
    not_ok:  list[str] = []

    for idx, d in enumerate(missing, 1):
        date_str = d.isoformat()
        print(f"{'='*60}")
        print(f"  [{idx}/{len(missing)}] 补做 {date_str}  ({reasons[date_str]})")
        print(f"{'='*60}")
        logger.info(f"[Weekly] 补做 [{idx}/{len(missing)}]: {date_str} ({reasons[date_str]})")
        try:
            run_daily_scan(date_str, config)
        except Exception as e:
            logger.warning(f"[Weekly] {date_str} 补做异常: {e}", exc_info=True)
            print(f"  ✗ {date_str} 补做异常: {e}")
            not_ok.append(date_str)
            continue

        # ── 第三步：验证 DB + HTML ────────────────────────────────────────
        _db2 = PortfolioDB(db_path)
        db_ok2   = _is_day_complete(_db2, date_str)
        _db2.close()
        html_ok2 = _is_html_present(output_dir, date_str)

        if db_ok2 and html_ok2:
            filled.append(date_str)
            logger.info(f"[Weekly] {date_str} 补做成功 ✓ (DB+HTML)")
            print(f"  ✓ {date_str} DB 落库 + HTML 报告已生成")
        elif db_ok2:
            not_ok.append(date_str)
            logger.warning(f"[Weekly] {date_str} DB 有数据但 HTML 未生成（见日志）")
            print(f"  ! {date_str} DB 完整，但 HTML 生成失败（查看日志排查）")
        else:
            not_ok.append(date_str)
            logger.warning(f"[Weekly] {date_str} 扫描完成但仍无主策略数据（可能为非交易日）")
            print(f"  ! {date_str} 无主策略数据（非交易日 or yfinance 无数据）")

    return filled, not_ok


def main():
    parser = argparse.ArgumentParser(description="Advisory weekly review")
    parser.add_argument("--week", type=str, default=None,
                        help="Week start date (Monday), e.g. 2026-03-17")
    args = parser.parse_args()

    setup_logging()

    # 计算目标周范围
    today = date.today()
    if args.week:
        from datetime import datetime as _dt
        monday = _dt.strptime(args.week, "%Y-%m-%d").date()
        friday = monday + timedelta(days=4)
    else:
        monday, friday = _get_week_bounds(today)
        last_td = _get_last_trading_day(today)
        if last_td != today:
            print(
                f"[Info] 今天是 {today.strftime('%A')}（非交易日），"
                f"自动使用本周: {monday.isoformat()} ~ {friday.isoformat()}"
            )

    week_start = monday.isoformat()
    week_end = friday.isoformat()

    # 加载配置
    base = Path(__file__).parent / "config"
    settings = yaml.safe_load((base / "advisory_settings.yaml").read_text(encoding="utf-8"))

    # ── 步骤0：检查并补做本周缺失的每日扫描 ──────────────────────────────
    logger.info(f"[Weekly] 开始周报生成: {week_start} ~ {week_end}")
    print(f"\n[步骤0] 检查本周每日扫描完整性...")
    strategies_cfg = yaml.safe_load(
        (base / "strategies.yaml").read_text(encoding="utf-8")
    )
    full_config = {"settings": settings, "strategies": strategies_cfg}
    filled, not_ok = _check_and_fill_missing_daily_scans(monday, friday, full_config)
    if filled:
        print(f"\n[步骤0] 补做成功 {len(filled)} 天: {filled}\n")
    if not_ok:
        print(f"[步骤0] ⚠ 以下 {len(not_ok)} 天仍无数据（非交易日 or 数据源问题）: {not_ok}\n")
    if not filled and not not_ok:
        pass  # 内层函数已打印"无需补做"

    # 生成周报
    import pandas as pd
    from advisory.portfolio.portfolio_db import PortfolioDB
    from advisory.reports.weekly_report import WeeklyReporter
    from advisory.universe.core_pool import load_universe
    from advisory.universe.pool_manager import PoolManager

    db_path = "data/db/advisory.db"
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    db = PortfolioDB(db_path)

    # 加载股票池并评估变动
    universe_path = Path(__file__).parent / "config" / "universe.yaml"
    universe = load_universe(str(universe_path))
    symbols = universe.symbols

    pool_cfg = settings.get("pool_management", {})
    pm = PoolManager(db, pool_cfg)
    # evaluate_removals 的 spy_data 参数当前未使用，传空 DataFrame 安全
    pool_changes = pm.evaluate_removals(symbols, pd.DataFrame()) + pm.evaluate_additions()

    # 查询本周 J2/N2M3/N5M3 BUY 信号（从 DB 读取，不重新扫描）
    strategy_signals: list[dict] = []
    try:
        raw_signals = db.get_scores_history(
            start_date=week_start,
            end_date=week_end,
            strategies=["j2_signal", "n2m3_signal", "n5m3_signal"],
            signal="BUY",
        )
        strategy_signals = raw_signals
        logger.info(f"[Weekly] 本周 J2/N2M3/N5M3 BUY 信号: {len(strategy_signals)} 条")
    except Exception as e:
        logger.warning(f"[Weekly] 获取策略信号失败: {e}")

    # 查询回顾反思周汇总数据
    retro_log: list[dict] = []
    try:
        retro_log = db.get_retro_log(start_date=week_start, end_date=week_end)
        logger.info(f"[Weekly] 本周回顾反思记录: {len(retro_log)} 条")
    except Exception as e:
        logger.warning(f"[Weekly] 获取回顾反思记录失败: {e}")

    # 查询 Market Pulse 周度数据
    market_pulse_log: list[dict] = []
    try:
        market_pulse_log = db.get_market_pulse_log(start_date=week_start, end_date=week_end)
        logger.info(f"[Weekly] 本周 Market Pulse 记录: {len(market_pulse_log)} 条")
    except Exception as e:
        logger.warning(f"[Weekly] 获取 Market Pulse 记录失败: {e}")

    # 查询每日候选（用于行业轮动分析）
    weekly_candidates: list[dict] = []
    try:
        weekly_candidates = db.get_daily_candidates(start_date=week_start, end_date=week_end)
        logger.info(f"[Weekly] 本周候选记录: {len(weekly_candidates)} 条")
    except Exception as e:
        logger.warning(f"[Weekly] 获取每日候选记录失败: {e}")

    # 查询假设交易绩效（本周新建 + 本周已平仓 + 历史全量）
    hypo_open: list[dict] = []
    hypo_closed_week: list[dict] = []
    hypo_closed_all: list[dict] = []
    try:
        hypo_open = db.get_hypo_trades(status="OPEN")
        hypo_closed_week = db.get_closed_hypo_trades(
            exit_start=week_start, exit_end=week_end
        )
        hypo_closed_all = db.get_closed_hypo_trades()  # 无日期过滤 = 历史全量
        logger.info(
            f"[Weekly] 假设入场: OPEN {len(hypo_open)} 条 | "
            f"本周平仓 {len(hypo_closed_week)} 条 | 历史全量 {len(hypo_closed_all)} 条"
        )
        # 补算 holding_days / current_price / unrealized 字段（DB 中不存储，需运行时计算）
        from datetime import datetime as _dt
        _week_end_dt = _dt.strptime(week_end, "%Y-%m-%d")
        for t in hypo_open:
            try:
                _entry_dt = _dt.strptime(t["entry_date"], "%Y-%m-%d")
                t["holding_days"] = max((_week_end_dt - _entry_dt).days, 0)
            except Exception:
                t["holding_days"] = 0
            # 从 DB 查最近收盘价
            try:
                _prices = db.get_daily_prices(t["symbol"], end_date=week_end)
                if _prices:
                    _last = _prices[-1]["close"]
                    _ep = t["entry_price"] or 0.0
                    _sl = t["stop_loss"] or 0.0
                    t["current_price"] = _last
                    t["unrealized_pct"] = (_last / _ep - 1) * 100 if _ep else 0.0
                    t["unrealized_r"] = (_last - _ep) / (_ep - _sl) if _ep and _ep != _sl else 0.0
                else:
                    t.setdefault("current_price", t.get("entry_price", 0.0))
                    t.setdefault("unrealized_pct", 0.0)
                    t.setdefault("unrealized_r", 0.0)
            except Exception:
                t.setdefault("current_price", t.get("entry_price", 0.0))
                t.setdefault("unrealized_pct", 0.0)
                t.setdefault("unrealized_r", 0.0)
    except Exception as e:
        logger.warning(f"[Weekly] 获取假设交易记录失败: {e}")

    # 查询近4周 Market Pulse（用于4周复盘板块）
    market_pulse_log_4w: list[dict] = []
    try:
        _4w_start = (monday - timedelta(days=21)).isoformat()  # 往前3周 = 共4周
        market_pulse_log_4w = db.get_market_pulse_log(start_date=_4w_start, end_date=week_end)
        logger.info(f"[Weekly] 近4周 Market Pulse 记录: {len(market_pulse_log_4w)} 条")
    except Exception as e:
        logger.warning(f"[Weekly] 获取近4周 Market Pulse 记录失败: {e}")

    reporter = WeeklyReporter(db=db, output_dir=settings["report"]["output_dir"])
    terminal_text = reporter.generate(
        week_start, week_end,
        pool_changes=pool_changes,
        strategy_signals=strategy_signals,
        retro_log=retro_log,
        market_pulse_log=market_pulse_log,
        weekly_candidates=weekly_candidates,
        hypo_open=hypo_open,
        hypo_closed_week=hypo_closed_week,
        hypo_closed_all=hypo_closed_all,
        market_pulse_log_4w=market_pulse_log_4w,
    )

    print(terminal_text)
    logger.info("[Weekly] 周报生成完成")
    db.close()


if __name__ == "__main__":
    main()
