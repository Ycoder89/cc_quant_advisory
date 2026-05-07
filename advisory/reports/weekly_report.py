"""
advisory/reports/weekly_report.py — 每周复盘报告

生成周报：本周交易汇总、策略表现、行业分布、下周关注。
"""
from __future__ import annotations

import logging
from datetime import datetime
from pathlib import Path

import pandas as pd

from advisory.portfolio.portfolio_db import PortfolioDB
from advisory.run_score_analysis import (
    analyze_rising,
    analyze_weekly_high_floor,
    load_scores_df,
    build_pivot,
)

logger = logging.getLogger(__name__)


class WeeklyReporter:
    def __init__(self, db: PortfolioDB, output_dir: str = "advisory/output"):
        self.db = db
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def generate(
        self,
        week_start: str,
        week_end: str,
        pool_changes: list = None,
        strategy_signals: list[dict] = None,
        retro_log: list[dict] = None,
        market_pulse_log: list[dict] = None,
        weekly_candidates: list[dict] = None,
        hypo_open: list[dict] = None,
        hypo_closed_week: list[dict] = None,
        hypo_closed_all: list[dict] = None,
        market_pulse_log_4w: list[dict] = None,
    ) -> str:
        """生成周报终端摘要 + HTML"""
        trades = self._get_week_trades(week_start, week_end)
        equity_history = self._get_equity_history(week_start, week_end)
        strategy_perf = self._compute_strategy_performance(trades)
        sector_dist = self._compute_sector_distribution()
        watchlist = self._get_watchlist(week_end)
        rising, high_floor, week_dates = self._get_score_momentum(week_start, week_end)
        sig = strategy_signals or []
        retro = retro_log or []
        pulse_log = market_pulse_log or []
        cands = weekly_candidates or []
        h_open = hypo_open or []
        h_closed = hypo_closed_week or []
        h_closed_all = hypo_closed_all or []
        pulse_log_4w = market_pulse_log_4w or pulse_log  # 降级用本周数据

        terminal = self._format_terminal(
            week_start, week_end, trades, equity_history,
            strategy_perf, sector_dist, watchlist,
            pool_changes=pool_changes,
            rising=rising,
            high_floor=high_floor,
            week_dates=week_dates,
            strategy_signals=sig,
            retro_log=retro,
            market_pulse_log=pulse_log,
            weekly_candidates=cands,
            hypo_open=h_open,
            hypo_closed_week=h_closed,
            hypo_closed_all=h_closed_all,
            market_pulse_log_4w=pulse_log_4w,
        )

        try:
            self._generate_html(
                week_start, week_end, trades, equity_history,
                strategy_perf, sector_dist, watchlist,
                pool_changes=pool_changes,
                rising=rising,
                high_floor=high_floor,
                week_dates=week_dates,
                strategy_signals=sig,
                retro_log=retro,
                market_pulse_log=pulse_log,
                weekly_candidates=cands,
                hypo_open=h_open,
                hypo_closed_week=h_closed,
                hypo_closed_all=h_closed_all,
                market_pulse_log_4w=pulse_log_4w,
            )
        except Exception as e:
            logger.warning(f"[WeeklyReport] HTML 生成失败: {e}")

        return terminal

    def _get_week_trades(self, start: str, end: str) -> list[dict]:
        """查询本周 trade_log"""
        rows = self.db.get_trade_log(start_date=start, end_date=end)
        return rows

    def _get_equity_history(self, start: str, end: str) -> list[dict]:
        """查询每日净值"""
        rows = self.db.get_equity_history(start_date=start, end_date=end)
        return rows

    def _compute_strategy_performance(self, trades: list[dict]) -> dict[str, dict]:
        """计算各策略胜率、盈亏比"""
        perf: dict[str, dict] = {}
        for t in trades:
            if t.get("action") != "EXIT":
                continue
            strat = t.get("strategy", "unknown")
            if strat not in perf:
                perf[strat] = {"wins": 0, "losses": 0, "total_pnl": 0, "trades": 0}
            pnl = t.get("pnl", 0) or 0
            perf[strat]["trades"] += 1
            perf[strat]["total_pnl"] += pnl
            if pnl > 0:
                perf[strat]["wins"] += 1
            else:
                perf[strat]["losses"] += 1

        for strat, data in perf.items():
            total = data["trades"]
            data["win_rate"] = data["wins"] / total if total > 0 else 0

        return perf

    def _compute_sector_distribution(self) -> dict[str, int]:
        """当前持仓行业分布"""
        positions = self.db.get_open_positions()
        sector_count: dict[str, int] = {}
        for pos in positions:
            notes = pos.get("notes", "") or ""
            sector = "unknown"
            if notes.startswith("[") and "]" in notes:
                sector = notes[1:notes.index("]")]
            sector_count[sector] = sector_count.get(sector, 0) + 1
        return sector_count

    # 只看主策略评分（j2/n2m3 是辅助扫描，不参与"下周关注"统计）
    _MAIN_STRATS = {"trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"}
    _STRAT_ABBR = {
        "trend_momentum": "TM", "high52w_breakout": "H52W",
        "mean_reversion": "MR", "fundamental_tech": "FT",
    }

    def _get_watchlist(self, end_date: str) -> list[dict]:
        """下周关注：主策略中恰好 1 个 BUY（未满足多策略共振但有苗头）。

        按最高主策略分数降序，最多返回 15 只，去重（每只股票只出现一次）。
        """
        scores = self.db.get_daily_scores(end_date)

        # 按 symbol 汇总主策略评分
        by_symbol: dict[str, dict] = {}
        for s in scores:
            if s.get("strategy") not in self._MAIN_STRATS:
                continue
            symbol = s["symbol"]
            score = s.get("score", 0) or 0
            signal = s.get("signal", "")
            if symbol not in by_symbol:
                by_symbol[symbol] = {"symbol": symbol, "max_score": 0, "buy_strats": []}
            if score > by_symbol[symbol]["max_score"]:
                by_symbol[symbol]["max_score"] = score
            if signal == "BUY":
                abbr = self._STRAT_ABBR.get(s["strategy"], s["strategy"])
                by_symbol[symbol]["buy_strats"].append(abbr)

        # 只保留 1 个 BUY 策略（有潜力但还不够强）且分数在 55-75 区间
        # - < 55: 信号太弱，不值得关注
        # - > 75: 已是强力单策略信号，明日候选或需重点关注，不在此列
        watchlist = [
            data for data in by_symbol.values()
            if len(data["buy_strats"]) == 1 and 55 <= data["max_score"] <= 75
        ]
        watchlist.sort(key=lambda x: -x["max_score"])
        return watchlist[:15]

    # 评分动量只看主策略（j2/n2m3 是辅助扫描，分数非连续，不参与动量统计）
    _MOMENTUM_STRATS = {"trend_momentum", "high52w_breakout", "mean_reversion", "fundamental_tech"}

    def _get_score_momentum(self, week_start: str, week_end: str):
        """加载评分动量数据（评分上升 + 全周高位），仅统计四个主策略。

        返回 (rising, high_floor, week_dates_list)。
        rising: 斜率上升 DataFrame（最后一天综合分 ≥ 60）
        high_floor: 全周综合分地板排名 DataFrame（top10）
        week_dates_list: 本周实际有评分数据的交易日列表
        """
        try:
            from datetime import date, timedelta
            end = datetime.strptime(week_end, "%Y-%m-%d").date()
            start = datetime.strptime(week_start, "%Y-%m-%d").date()
            days = max((end - start).days + 7, 14)

            df = load_scores_df(self.db, days)
            if df.empty:
                return pd.DataFrame(), pd.DataFrame(), []

            df_week = df[
                (df["date"] >= week_start)
                & (df["date"] <= week_end)
                & (df["strategy"].isin(self._MOMENTUM_STRATS))
            ]
            if df_week.empty:
                return pd.DataFrame(), pd.DataFrame(), []

            week_dates_list = sorted(df_week["date"].unique().tolist())
            pivot = build_pivot(df_week)
            # 斜率用全5天数据；门槛：最后一天综合分 ≥ 60
            n_days = len(week_dates_list)
            rising = analyze_rising(pivot, min_days=max(n_days, 3), min_last_day_score=60.0)
            high_floor = analyze_weekly_high_floor(pivot, week_dates_list, top_n=10)
            return rising, high_floor, week_dates_list
        except Exception as e:
            logger.warning(f"[WeeklyReport] 评分动量计算失败: {e}")
            return pd.DataFrame(), pd.DataFrame(), []

    def _format_pool_changes(self, pool_changes: list | None) -> list[str]:
        """格式化股票池变动建议"""
        lines = []
        lines.append("")
        lines.append("【股票池变动建议】")
        if not pool_changes:
            lines.append("  （暂无建议）")
            return lines

        for item in pool_changes:
            symbol = item.get("symbol", "?")
            status = item.get("status", "")
            reason = item.get("reason", "")

            if status == "candidate_removal":
                lines.append(f"  ⚠ {symbol:<6s} → 候选淘汰（{reason}）")
            elif status == "watch" and item.get("last_buy_date"):
                # 来自 evaluate_removals 的 watch
                lines.append(f"  ⚠ {symbol:<6s} → 观察期（{reason}）")
            elif status == "watch" and item.get("first_seen"):
                # 来自 evaluate_additions 的 watch
                lines.append(f"  ✚ {symbol:<6s} → 建议纳入观察（{reason}）")
            else:
                lines.append(f"  • {symbol:<6s} {reason}")

        return lines

    def _format_score_momentum(
        self,
        rising: pd.DataFrame,
        high_floor: pd.DataFrame,
        week_dates: list[str],
    ) -> list[str]:
        """格式化评分动量"""
        lines = []
        lines.append("")
        lines.append("【评分动量 — 本周表现】")

        has_data = False
        rising_empty = rising is None or not (hasattr(rising, "empty")) or rising.empty
        high_floor_empty = high_floor is None or not (hasattr(high_floor, "empty")) or high_floor.empty

        # 日期短标签（如 4/21）
        date_labels = []
        for d in (week_dates or []):
            try:
                dt = datetime.strptime(d, "%Y-%m-%d")
                date_labels.append(f"{dt.month}/{dt.day}")
            except Exception:
                date_labels.append(d)

        if not rising_empty:
            has_data = True
            lines.append("  ▲ 分数持续上升（周五综合≥60，5日斜率排名前5）：")
            for _, r in rising.head(5).iterrows():
                symbol = r.get("symbol", "?")
                slope = r.get("slope", 0)
                earliest = r.get("earliest_score", 0)
                latest = r.get("latest_score", 0)
                change = r.get("change", 0)
                lines.append(
                    f"    {symbol:<6s} 斜率{slope:+.1f}/天  "
                    f"{earliest:.0f}→{latest:.0f}分（+{change:.0f}分）"
                )

        if not high_floor_empty:
            has_data = True
            lines.append("  ◆ 全周综合分高位（最低分排名前10，展示前5）：")
            # 日期表头
            if date_labels:
                header = "         " + "  ".join(f"{lb:>5}" for lb in date_labels)
                lines.append(header)
            for _, r in high_floor.head(5).iterrows():
                symbol = r.get("symbol", "?")
                floor = r.get("floor_score", 0)
                score_seq = r["score_seq"] if "score_seq" in r.index else {}
                if week_dates and score_seq:
                    scores_str = "  ".join(
                        f"{int(score_seq.get(d, 0)):>5}" for d in week_dates
                    )
                else:
                    scores_str = str(score_seq)
                lines.append(f"    {symbol:<6s} 最低{floor:.0f}  {scores_str}")

        if not has_data:
            lines.append("  （数据积累中，需至少3个交易日）")

        return lines

    def _format_strategy_signals(self, signals: list[dict], week_end: str) -> list[str]:
        """格式化本周策略信号——按策略分组，每组内按股票聚合，显示出现日期和周五是否在榜"""
        from collections import defaultdict as _dd
        _STRAT_LABEL = {
            "j2_signal":   "J2",
            "n2m3_signal": "N2M3-Final",
            "n5m3_signal": "N5M3-Final ★",
        }
        _STRAT_ORDER = ["j2_signal", "n2m3_signal", "n5m3_signal"]

        lines = []
        lines.append("")
        lines.append("【本周策略信号 — J2 / N2M3-Final / N5M3-Final】")
        if not signals:
            lines.append("  （本周无 J2/N2M3/N5M3 BUY 信号）")
            return lines

        # 按策略 → 股票分组
        by_strat: dict = _dd(lambda: _dd(list))
        for sig in signals:
            by_strat[sig.get("strategy", "")][sig.get("symbol", "")].append(sig)

        for strat_key in _STRAT_ORDER:
            sym_map = by_strat.get(strat_key)
            if not sym_map:
                continue
            label = _STRAT_LABEL.get(strat_key, strat_key)
            lines.append(f"")
            lines.append(f"  ── {label} ── （{len(sym_map)} 只股票出现过信号）")

            # 按出现天数降序，再字母序
            for symbol, sig_list in sorted(sym_map.items(), key=lambda x: (-len(x[1]), x[0])):
                sig_list_sorted = sorted(sig_list, key=lambda s: s.get("date", ""))
                dates = [s.get("date", "") for s in sig_list_sorted]
                on_friday = week_end in dates

                # 日期格式化为 M/D
                date_labels = []
                for d in dates:
                    try:
                        dt = datetime.strptime(d, "%Y-%m-%d")
                        date_labels.append(f"{dt.month}/{dt.day}")
                    except Exception:
                        date_labels.append(d)

                friday_tag = "✓ 周五在榜" if on_friday else "✗ 已离榜"
                # 最新信号的入场/止损
                last = sig_list_sorted[-1]
                ep = last.get("entry_price") or 0.0
                sl = last.get("stop_loss") or 0.0
                ep_str = f"  入场${ep:.0f} 止损${sl:.0f}" if ep > 0 else ""
                lines.append(
                    f"    {symbol:<6s} 出现{len(sig_list)}天 "
                    f"[{', '.join(date_labels)}]  {friday_tag}{ep_str}"
                )
        return lines

    # ── P1-C: 回顾反思周统计 ──────────────────────────────────────

    def _format_retro_stats(self, retro_log: list[dict]) -> list[str]:
        """格式化回顾反思周统计"""
        lines = ["", "【回顾反思周统计】"]
        if not retro_log:
            lines.append("  （本周无回顾反思数据）")
            return lines

        from collections import Counter
        counts = Counter(r.get("status", "") for r in retro_log)
        total = len(retro_log)
        lines.append(f"  本周共 {total} 条追踪记录:")
        for status, cnt in sorted(counts.items(), key=lambda x: -x[1]):
            _icons = {"VALID": "✓", "CAUTION": "~", "MISSED": "⚠",
                      "STOPPED": "⚠", "WEAKENED": "✗", "FLIPPED": "⚡", "ENTERED": "●"}
            icon = _icons.get(status, "?")
            pct = cnt / total * 100
            lines.append(f"  {icon} {status:<10s} {cnt}条 ({pct:.0f}%)")
        return lines

    def _build_retro_stats_html(self, retro_log: list[dict]) -> str:
        """构建回顾反思周统计 HTML"""
        if not retro_log:
            return "<p>（本周无回顾反思数据）</p>"

        from collections import Counter, defaultdict
        counts = Counter(r.get("status", "") for r in retro_log)
        total = len(retro_log)

        _STATUS_STYLE = {
            "VALID":    ("✓", "#27ae60", "#d5f5e3"),
            "MISSED":   ("⚠", "#7d3c98", "#e8daef"),
            "CAUTION":  ("~", "#c0392b", "#fadbd8"),
            "STOPPED":  ("⚠", "#e67e22", "#fdebd0"),
            "WEAKENED": ("✗", "#555",    "#fdfefe"),
            "FLIPPED":  ("⚡","#2980b9", "#d6eaf8"),
            "ENTERED":  ("●", "#2980b9", "#d6eaf8"),
        }

        # 汇总条
        stat_cards = ""
        for status in ["VALID", "MISSED", "CAUTION", "STOPPED", "WEAKENED", "FLIPPED", "ENTERED"]:
            cnt = counts.get(status, 0)
            if cnt == 0:
                continue
            icon, color, bg = _STATUS_STYLE.get(status, ("?", "#333", "#fff"))
            pct = cnt / total * 100
            stat_cards += (
                f'<div style="background:{bg};border-left:4px solid {color};'
                f'padding:10px 16px;border-radius:4px;min-width:120px;">'
                f'<div style="color:{color};font-weight:bold;font-size:1.1em">{icon} {status}</div>'
                f'<div style="font-size:1.4em;font-weight:bold;color:{color}">{cnt}</div>'
                f'<div style="font-size:0.8em;color:#888">{pct:.0f}% of {total}</div>'
                f'</div>\n'
            )

        # 按日期展示明细
        by_date: dict = defaultdict(list)
        for r in retro_log:
            by_date[r.get("date", "")].append(r)

        detail_rows = ""
        for date_str in sorted(by_date.keys()):
            day_items = by_date[date_str]
            try:
                from datetime import datetime as _dt
                d = _dt.strptime(date_str, "%Y-%m-%d")
                day_label = f"{d.month}/{d.day}"
            except Exception:
                day_label = date_str
            for r in day_items:
                status = r.get("status", "")
                icon, color, bg = _STATUS_STYLE.get(status, ("?", "#333", "#fff"))
                pct_str = f'{r.get("price_change_pct", 0):+.1f}%'
                pct_color = "#27ae60" if r.get("price_change_pct", 0) >= 0 else "#e74c3c"
                detail_rows += (
                    f'<tr style="background:{bg}">'
                    f'<td>{day_label}</td>'
                    f'<td><b>{r.get("symbol","")}</b></td>'
                    f'<td><span style="color:{color};font-weight:bold">{icon} {status}</span></td>'
                    f'<td style="color:{pct_color}">{pct_str}</td>'
                    f'<td style="font-size:0.85em;color:#555">{r.get("verdict","")}</td>'
                    f'</tr>\n'
                )

        return f"""
<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px">
{stat_cards}
</div>
<table>
<tr><th>日期</th><th>股票</th><th>状态</th><th>变化</th><th>判断</th></tr>
{detail_rows if detail_rows else '<tr><td colspan="5">无数据</td></tr>'}
</table>"""

    # ── P2-C: Market Pulse 周度趋势 ──────────────────────────────

    def _format_market_pulse_week(self, pulse_log: list[dict]) -> list[str]:
        """格式化 Market Pulse 周度趋势"""
        lines = ["", "【Market Pulse 大盘状态 — 本周回顾】"]
        if not pulse_log:
            lines.append("  （无 Market Pulse 数据，需运行每日扫描）")
            return lines

        from collections import Counter
        counts = Counter(r.get("signal", "") for r in pulse_log)
        _icons = {"GREEN": "🟢", "YELLOW": "🟡", "RED": "🔴"}
        summary = "  本周信号: " + "  ".join(
            f"{_icons.get(s, '?')}{s}×{cnt}" for s, cnt in sorted(counts.items())
        )
        lines.append(summary)
        lines.append("  每日详情:")
        for r in pulse_log:
            date_str = r.get("date", "")
            try:
                from datetime import datetime as _dt
                d = _dt.strptime(date_str, "%Y-%m-%d")
                day_label = f"  {d.month}/{d.day}"
            except Exception:
                day_label = f"  {date_str}"
            signal = r.get("signal", "?")
            icon = _icons.get(signal, "?")
            spy = r.get("spy_close", 0)
            vix = r.get("vix_close", 0)
            red_n = r.get("red_count", 0)
            yel_n = r.get("yellow_count", 0)
            trigger_str = ""
            if red_n:
                trigger_str += f" [{red_n}红触发]"
            if yel_n:
                trigger_str += f" [{yel_n}黄触发]"
            lines.append(f"{day_label}  {icon} {signal:<7s}  SPY={spy:.1f}  VIX={vix:.1f}{trigger_str}")
        return lines

    def _build_market_pulse_week_html(self, pulse_log: list[dict]) -> str:
        """构建 Market Pulse 周度趋势 HTML"""
        if not pulse_log:
            return "<p>（无 Market Pulse 数据，需运行每日扫描后才能汇总）</p>"

        from collections import Counter
        counts = Counter(r.get("signal", "") for r in pulse_log)
        _signal_style = {
            "GREEN":  ("#27ae60", "#d5f5e3", "🟢"),
            "YELLOW": ("#e67e22", "#fef9e7", "🟡"),
            "RED":    ("#e74c3c", "#fdedec", "🔴"),
        }

        # 汇总卡片
        summary_cards = ""
        for sig in ["GREEN", "YELLOW", "RED"]:
            cnt = counts.get(sig, 0)
            color, bg, icon = _signal_style.get(sig, ("#333", "#fff", "?"))
            summary_cards += (
                f'<div style="background:{bg};border-left:4px solid {color};'
                f'padding:10px 16px;border-radius:4px;min-width:90px;text-align:center">'
                f'<div style="font-size:1.5em">{icon}</div>'
                f'<div style="font-weight:bold;color:{color}">{sig}</div>'
                f'<div style="font-size:1.6em;font-weight:bold;color:{color}">{cnt}天</div>'
                f'</div>\n'
            )

        # 每日明细行
        detail_rows = ""
        for r in pulse_log:
            date_str = r.get("date", "")
            try:
                from datetime import datetime as _dt
                d = _dt.strptime(date_str, "%Y-%m-%d")
                day_label = f"{d.month}/{d.day}"
            except Exception:
                day_label = date_str
            signal = r.get("signal", "?")
            color, bg, icon = _signal_style.get(signal, ("#333", "#fff", "?"))
            spy = r.get("spy_close", 0)
            vix = r.get("vix_close", 0)
            red_n = r.get("red_count", 0)
            yel_n = r.get("yellow_count", 0)
            trigger_html = ""
            if red_n:
                trigger_html += f'<span style="color:#e74c3c;font-size:0.85em">[{red_n}红触发]</span> '
            if yel_n:
                trigger_html += f'<span style="color:#e67e22;font-size:0.85em">[{yel_n}黄触发]</span>'
            detail_rows += (
                f'<tr style="background:{bg}">'
                f'<td>{day_label}</td>'
                f'<td><span style="color:{color};font-weight:bold">{icon} {signal}</span></td>'
                f'<td>{spy:.2f}</td>'
                f'<td style="color:{"#e74c3c" if vix > 25 else ("#e67e22" if vix > 20 else "#27ae60")}">{vix:.2f}</td>'
                f'<td>{trigger_html or "—"}</td>'
                f'</tr>\n'
            )

        return f"""
<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px">
{summary_cards}
</div>
<table>
<tr><th>日期</th><th>信号</th><th>SPY收盘</th><th>VIX</th><th>触发因素</th></tr>
{detail_rows}
</table>"""

    # ── P2-B: 行业轮动分析 ───────────────────────────────────────

    def _format_sector_rotation(
        self,
        weekly_candidates: list[dict],
        strategy_signals: list[dict],
    ) -> list[str]:
        """格式化行业轮动分析（候选 + N2M3/N5M3 信号行业分布）"""
        lines = ["", "【行业轮动分析 — 本周信号集中度】"]
        from collections import defaultdict, Counter

        # 候选行业统计（去重：每个 symbol 只算一次）
        seen_cand = set()
        sector_cand: Counter = Counter()
        for c in weekly_candidates:
            sym = c.get("symbol", "")
            if sym and sym not in seen_cand:
                seen_cand.add(sym)
                sec = c.get("sector") or "其他"
                sector_cand[sec] += 1

        # N2M3/N5M3 信号行业统计
        seen_nd = set()
        sector_nd: Counter = Counter()
        for sig in strategy_signals:
            if sig.get("strategy") not in ("n2m3_signal", "n5m3_signal"):
                continue
            sym = sig.get("symbol", "")
            if sym and sym not in seen_nd:
                seen_nd.add(sym)
                sec = sig.get("sector") or "其他"
                sector_nd[sec] += 1

        if not sector_cand and not sector_nd:
            lines.append("  （本周无候选或 N2M3/N5M3 信号）")
            return lines

        def _ascii_bar(counter: Counter, total: int) -> list[str]:
            max_cnt = max(counter.values(), default=1)
            rows = []
            for sec, cnt in counter.most_common():
                bar_len = max(1, round(cnt / max_cnt * 12))
                bar = "█" * bar_len
                pct = cnt / total * 100 if total else 0
                rows.append(f"    {sec:<18s} {bar:<12s} {cnt}只 ({pct:.0f}%)")
            return rows

        if sector_cand:
            lines.append(f"  NEW CANDIDATES 行业分布（{len(seen_cand)} 只去重）:")
            lines.extend(_ascii_bar(sector_cand, len(seen_cand)))

        if sector_nd:
            lines.append(f"  N2M3/N5M3 信号行业分布（{len(seen_nd)} 只去重）:")
            lines.extend(_ascii_bar(sector_nd, len(seen_nd)))

        # 共振行业（两者都有）
        common = set(sector_cand.keys()) & set(sector_nd.keys())
        if common:
            lines.append(f"  ★ 共振行业（候选+N2M3/N5M3 同时出现）: {', '.join(sorted(common))}")

        return lines

    def _build_sector_rotation_html(
        self,
        weekly_candidates: list[dict],
        strategy_signals: list[dict],
    ) -> str:
        """构建行业轮动分析 HTML"""
        from collections import Counter

        seen_cand: set = set()
        sector_cand: Counter = Counter()
        for c in weekly_candidates:
            sym = c.get("symbol", "")
            if sym and sym not in seen_cand:
                seen_cand.add(sym)
                sec = c.get("sector") or "其他"
                sector_cand[sec] += 1

        seen_nd: set = set()
        sector_nd: Counter = Counter()
        for sig in strategy_signals:
            if sig.get("strategy") not in ("n2m3_signal", "n5m3_signal"):
                continue
            sym = sig.get("symbol", "")
            if sym and sym not in seen_nd:
                seen_nd.add(sym)
                sec = sig.get("sector") or "其他"
                sector_nd[sec] += 1

        if not sector_cand and not sector_nd:
            return "<p>（本周无候选或 N2M3/N5M3 信号）</p>"

        common = set(sector_cand.keys()) & set(sector_nd.keys())
        common_tag = ""
        if common:
            common_tag = (
                f'<p style="margin:8px 0;color:#1a5276;font-weight:bold">'
                f'★ 共振行业（候选+N2M3/N5M3 同时出现）: {", ".join(sorted(common))}</p>'
            )

        max_cnt = max((max(sector_cand.values(), default=0), max(sector_nd.values(), default=0)), default=1)

        def _make_table(title: str, counter: Counter, n_sym: int, color: str) -> str:
            if not counter:
                return ""
            rows = ""
            for sec, cnt in counter.most_common():
                pct = cnt / n_sym * 100
                bar_w = int(cnt / max_cnt * 120)
                is_common = sec in common
                bold = "font-weight:bold;color:#1a5276" if is_common else ""
                rows += (
                    f'<tr>'
                    f'<td style="{bold}">{sec}{"★" if is_common else ""}</td>'
                    f'<td style="text-align:center">{cnt}</td>'
                    f'<td><div style="background:{color};height:12px;width:{bar_w}px;border-radius:2px"></div></td>'
                    f'<td style="color:#888;font-size:0.85em">{pct:.0f}%</td>'
                    f'</tr>\n'
                )
            return (
                f'<h4 style="margin:12px 0 4px;color:{color}">{title}（{n_sym}只去重）</h4>'
                f'<table><tr><th>行业</th><th>只数</th><th>占比</th><th>%</th></tr>{rows}</table>'
            )

        parts = [
            _make_table("NEW CANDIDATES 行业分布", sector_cand, len(seen_cand), "#16213e"),
            _make_table("N2M3/N5M3 信号行业分布", sector_nd, len(seen_nd), "#1e8449"),
        ]
        return common_tag + "\n".join(p for p in parts if p)

    # ── P2-D: 假设入场绩效 ──────────────────────────────────────

    def _format_hypo_perf(
        self,
        hypo_open: list[dict],
        hypo_closed_week: list[dict],
        hypo_closed_all: list[dict] = None,
    ) -> list[str]:
        """格式化假设入场绩效板块（终端）"""
        lines = ["", "【假设入场绩效 — Advisory 推荐虚拟收益】"]

        # ── 历史累计统计 ──────────────────────────────────────────
        all_closed = hypo_closed_all or hypo_closed_week
        if all_closed:
            _profit_all = [t for t in all_closed if t.get("exit_reason") == "PROFIT"]
            _stop_all   = [t for t in all_closed if t.get("exit_reason") == "STOP"]
            _exp_all    = [t for t in all_closed if t.get("exit_reason") == "EXPIRED"]
            _wr_all = len(_profit_all) / len(all_closed) * 100
            _r_all  = sum(t.get("r_multiple", 0.0) or 0.0 for t in all_closed) / len(all_closed)
            lines.append(
                f"  累计已平仓: {len(all_closed)} 笔  "
                f"止盈{len(_profit_all)} 止损{len(_stop_all)} 超时{len(_exp_all)}  "
                f"胜率{_wr_all:.0f}%  均R={_r_all:+.2f}"
            )

        # ── 本周平仓明细 + 出库回顾 ──────────────────────────────────
        n_closed = len(hypo_closed_week)
        profit_trades = [t for t in hypo_closed_week if t.get("exit_reason") == "PROFIT"]
        stop_trades   = [t for t in hypo_closed_week if t.get("exit_reason") == "STOP"]
        expired       = [t for t in hypo_closed_week if t.get("exit_reason") == "EXPIRED"]

        if n_closed > 0:
            win_rate = len(profit_trades) / n_closed * 100
            r_vals = [t.get("r_multiple", 0.0) or 0.0 for t in hypo_closed_week]
            avg_r = sum(r_vals) / len(r_vals)
            lines.append(f"  本周平仓: {n_closed} 笔  止盈{len(profit_trades)} 止损{len(stop_trades)} 超时{len(expired)}")
            lines.append(f"  本周胜率: {win_rate:.0f}%  本周均R: {avg_r:+.2f}")

            # 出库回顾：每笔展示入库原因 → 出库原因 → 结果
            lines.append("  本周出库股票回顾:")
            _EXIT_LABEL = {"PROFIT": "✓止盈", "STOP": "✗止损", "EXPIRED": "⏰超时"}
            for t in sorted(hypo_closed_week, key=lambda x: x.get("exit_date", "")):
                sym     = t.get("symbol", "?")
                ep      = t.get("entry_price", 0)
                xp      = t.get("exit_price", 0)
                rm      = t.get("r_multiple", 0.0) or 0.0
                xr      = t.get("exit_reason", "")
                label   = t.get("label", "") or "候选"
                score   = t.get("composite_score", 0.0) or 0.0
                ed      = t.get("entry_date", "")
                xd      = t.get("exit_date", "")
                pct     = (xp / ep - 1) * 100 if ep else 0
                try:
                    from datetime import datetime as _dt
                    ed_fmt = _dt.strptime(ed, "%Y-%m-%d")
                    xd_fmt = _dt.strptime(xd, "%Y-%m-%d")
                    hold_d = (xd_fmt - ed_fmt).days
                    ed_label = f"{ed_fmt.month}/{ed_fmt.day}"
                    xd_label = f"{xd_fmt.month}/{xd_fmt.day}"
                except Exception:
                    hold_d = 0
                    ed_label = ed
                    xd_label = xd
                reason_tag = _EXIT_LABEL.get(xr, xr)
                lines.append(
                    f"    {reason_tag} {sym:6s}  "
                    f"入库: {ed_label} [{label}，综合{score:.0f}分]  "
                    f"出库: {xd_label} {reason_tag}  "
                    f"结果: 入${ep:.0f}→出${xp:.0f} ({pct:+.1f}%) R={rm:+.2f}  持仓{hold_d}天"
                )
        else:
            lines.append("  本周无假设交易平仓")

        # ── 当前持仓汇总 ──────────────────────────────────────────
        lines.append(f"  当前持仓中: {len(hypo_open)} 笔假设入场")
        for t in hypo_open[:5]:
            sym = t.get("symbol", "?")
            ur = t.get("unrealized_r", 0.0)
            upct = t.get("unrealized_pct", 0.0)
            days = t.get("holding_days", 0)
            sign = "▲" if ur >= 0 else "▼"
            lines.append(f"    {sign} {sym:6s}  {upct:+.1f}%  R={ur:+.2f}  {days}天")
        if len(hypo_open) > 5:
            lines.append(f"    ... 另 {len(hypo_open)-5} 笔（见日报）")

        return lines

    def _build_hypo_perf_html(
        self,
        hypo_open: list[dict],
        hypo_closed_week: list[dict],
        hypo_closed_all: list[dict] = None,
    ) -> str:
        """构建假设入场绩效 HTML"""
        # 历史累计统计（置顶）
        cumulative_html = ""
        all_closed_data = hypo_closed_all or hypo_closed_week
        if all_closed_data:
            _profit_all = [t for t in all_closed_data if t.get("exit_reason") == "PROFIT"]
            _stop_all   = [t for t in all_closed_data if t.get("exit_reason") == "STOP"]
            _exp_all    = [t for t in all_closed_data if t.get("exit_reason") == "EXPIRED"]
            _wr_all = len(_profit_all) / len(all_closed_data) * 100
            _r_all  = sum(t.get("r_multiple", 0.0) or 0.0 for t in all_closed_data) / len(all_closed_data)
            _r_color = "#27ae60" if _r_all >= 0 else "#e74c3c"
            cumulative_html = f"""
<div style="background:#f8f9fa;border:1px solid #dee2e6;border-radius:6px;padding:12px 16px;margin-bottom:12px">
  <span style="font-weight:bold;color:#16213e">累计已平仓</span>
  <span style="margin:0 16px">{len(all_closed_data)} 笔</span>
  <span style="color:#27ae60">✓止盈 {len(_profit_all)}</span>
  <span style="margin:0 8px;color:#e74c3c">✗止损 {len(_stop_all)}</span>
  <span style="color:#e67e22">⏰超时 {len(_exp_all)}</span>
  <span style="margin-left:16px;color:#2980b9">胜率 {_wr_all:.0f}%</span>
  <span style="margin-left:8px;color:{_r_color};font-weight:bold">均R={_r_all:+.2f}</span>
</div>"""

        closed_all = hypo_closed_week
        profit_trades = [t for t in closed_all if t.get("exit_reason") == "PROFIT"]
        stop_trades   = [t for t in closed_all if t.get("exit_reason") == "STOP"]
        expired       = [t for t in closed_all if t.get("exit_reason") == "EXPIRED"]
        n_closed = len(closed_all)

        # 本周汇总卡片
        summary_html = ""
        if n_closed > 0:
            win_rate = len(profit_trades) / n_closed * 100
            r_vals = [t.get("r_multiple", 0.0) or 0.0 for t in closed_all]
            avg_r = sum(r_vals) / len(r_vals)
            avg_r_color = "#27ae60" if avg_r >= 0 else "#e74c3c"
            summary_html = f"""
<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px">
  <div style="background:#d5f5e3;border-left:4px solid #27ae60;padding:10px 16px;border-radius:4px;min-width:100px;text-align:center">
    <div style="color:#27ae60;font-weight:bold">✓ 止盈</div>
    <div style="font-size:1.6em;font-weight:bold;color:#27ae60">{len(profit_trades)}</div>
  </div>
  <div style="background:#fadbd8;border-left:4px solid #e74c3c;padding:10px 16px;border-radius:4px;min-width:100px;text-align:center">
    <div style="color:#e74c3c;font-weight:bold">✗ 止损</div>
    <div style="font-size:1.6em;font-weight:bold;color:#e74c3c">{len(stop_trades)}</div>
  </div>
  <div style="background:#fef9e7;border-left:4px solid #e67e22;padding:10px 16px;border-radius:4px;min-width:100px;text-align:center">
    <div style="color:#e67e22;font-weight:bold">⏰ 超时</div>
    <div style="font-size:1.6em;font-weight:bold;color:#e67e22">{len(expired)}</div>
  </div>
  <div style="background:#eaf4fb;border-left:4px solid #2980b9;padding:10px 16px;border-radius:4px;min-width:120px;text-align:center">
    <div style="color:#2980b9;font-weight:bold">胜率</div>
    <div style="font-size:1.6em;font-weight:bold;color:#2980b9">{win_rate:.0f}%</div>
  </div>
  <div style="background:#eaf4fb;border-left:4px solid #2980b9;padding:10px 16px;border-radius:4px;min-width:120px;text-align:center">
    <div style="color:#2980b9;font-weight:bold">平均R</div>
    <div style="font-size:1.6em;font-weight:bold;color:{avg_r_color}">{avg_r:+.2f}R</div>
  </div>
</div>"""
        else:
            summary_html = "<p style='color:#999'>本周无假设交易平仓</p>"

        # 本周平仓明细 + 出库回顾（含入库原因）
        closed_rows = ""
        for t in sorted(closed_all, key=lambda x: x.get("exit_date", "")):
            ep      = t.get("entry_price", 0)
            xp      = t.get("exit_price", 0)
            pct     = (xp / ep - 1) * 100 if ep else 0
            r       = t.get("r_multiple", 0.0) or 0.0
            reason  = t.get("exit_reason", "")
            label   = t.get("label", "") or "候选"
            score   = t.get("composite_score", 0.0) or 0.0
            reason_html = (
                '<span style="color:#27ae60;font-weight:bold">✓ 止盈</span>' if reason == "PROFIT" else
                '<span style="color:#e74c3c;font-weight:bold">✗ 止损</span>' if reason == "STOP" else
                '<span style="color:#e67e22">⏰ 超时</span>'
            )
            pct_color = "#27ae60" if pct >= 0 else "#e74c3c"
            r_color   = "#27ae60" if r >= 0 else "#e74c3c"
            try:
                from datetime import datetime as _dt
                ed_dt = _dt.strptime(t.get("entry_date", ""), "%Y-%m-%d")
                xd_dt = _dt.strptime(t.get("exit_date", ""), "%Y-%m-%d")
                hold  = (xd_dt - ed_dt).days
                ed_label = f"{ed_dt.month}/{ed_dt.day}"
            except Exception:
                hold = "-"
                ed_label = t.get("entry_date", "")
            # 入库原因标签：label + composite_score
            entry_reason_html = (
                f'<span style="font-size:0.85em;color:#555">'
                f'{label}，综合{score:.0f}分</span>'
            )
            closed_rows += (
                f'<tr>'
                f'<td><b>{t.get("symbol","")}</b></td>'
                f'<td style="font-size:0.85em;color:#555">{t.get("sector","") or "-"}</td>'
                f'<td>{ed_label}{entry_reason_html}</td>'
                f'<td>${ep:.2f}</td>'
                f'<td>{reason_html}</td>'
                f'<td>${xp:.2f}</td>'
                f'<td style="color:{pct_color}">{pct:+.1f}%</td>'
                f'<td style="color:{r_color};font-weight:bold">{r:+.2f}R</td>'
                f'<td>{hold}天</td>'
                f'</tr>\n'
            )

        closed_table = (
            f'<h4 style="margin:12px 0 4px;color:#16213e">本周出库回顾（{n_closed} 笔）</h4>'
            f'<p style="font-size:0.82em;color:#666;margin:2px 0 6px">每笔展示：入库日期与原因 → 出库结果</p>'
            f'<table><tr><th>股票</th><th>行业</th><th>入场日（入库原因）</th><th>入场价</th>'
            f'<th>结果</th><th>出场价</th><th>涨跌幅</th><th>R值</th><th>持仓天数</th></tr>'
            f'{closed_rows if closed_rows else "<tr><td colspan=9>本周无出库</td></tr>"}'
            f'</table>'
        ) if True else ""

        # 当前开仓汇总
        open_rows = ""
        for t in hypo_open:
            ep = t.get("entry_price", 0)
            cur = t.get("current_price", ep)
            upct = t.get("unrealized_pct", 0.0)
            ur = t.get("unrealized_r", 0.0)
            days = t.get("holding_days", 0)
            pct_color = "#27ae60" if upct >= 0 else "#e74c3c"
            r_color = "#27ae60" if ur >= 0 else "#e74c3c"
            open_rows += (
                f'<tr>'
                f'<td><b>{t.get("symbol","")}</b></td>'
                f'<td style="font-size:0.85em;color:#555">{t.get("sector","") or "-"}</td>'
                f'<td>{t.get("entry_date","")}</td>'
                f'<td>${ep:.2f}</td>'
                f'<td>${cur:.2f}</td>'
                f'<td style="color:{pct_color}">{upct:+.1f}%</td>'
                f'<td style="color:{r_color};font-weight:bold">{ur:+.2f}R</td>'
                f'<td>${t.get("stop_loss",0):.2f}</td>'
                f'<td>${t.get("take_profit",0):.2f}</td>'
                f'<td>{days}天</td>'
                f'</tr>\n'
            )
        open_table = (
            f'<h4 style="margin:16px 0 4px;color:#16213e">当前假设持仓（{len(hypo_open)} 笔）</h4>'
            f'<table><tr><th>股票</th><th>行业</th><th>入场日</th><th>入场价</th>'
            f'<th>现价</th><th>涨跌幅</th><th>浮动R</th><th>止损</th><th>止盈</th><th>持仓天数</th></tr>'
            f'{open_rows if open_rows else "<tr><td colspan=10>暂无假设持仓</td></tr>"}'
            f'</table>'
        )

        return cumulative_html + summary_html + closed_table + open_table

    # ── P3-B-4: Market Pulse 4周复盘 ─────────────────────────────

    def _format_market_pulse_review(self, pulse_log_4w: list[dict]) -> list[str]:
        """格式化 Market Pulse 4周复盘（终端）"""
        lines = ["", "【Market Pulse 4周复盘 — 信号分布与 SPY 准确率】"]
        if not pulse_log_4w:
            lines.append("  （无近4周 Market Pulse 数据）")
            return lines

        from collections import Counter
        from datetime import datetime as _dt

        # 排序
        sorted_log = sorted(pulse_log_4w, key=lambda r: r.get("date", ""))

        # 总体信号分布
        total_counts = Counter(r.get("signal", "") for r in sorted_log)
        total = len(sorted_log)
        _icons = {"GREEN": "🟢", "YELLOW": "🟡", "RED": "🔴"}
        dist_str = "  ".join(
            f"{_icons.get(s,'?')}{s}×{total_counts.get(s,0)}"
            for s in ["GREEN", "YELLOW", "RED"]
        )
        lines.append(f"  4周期间共 {total} 天  {dist_str}")

        # RED 信号次日 SPY 准确率（次日下跌 = RED 预警命中）
        spy_closes = {r["date"]: r.get("spy_close", 0.0) for r in sorted_log if r.get("spy_close")}
        red_days = [r for r in sorted_log if r.get("signal") == "RED"]
        if red_days:
            hit, miss = 0, 0
            for r in red_days:
                d = r.get("date", "")
                # 找次日数据
                try:
                    next_d = (_dt.strptime(d, "%Y-%m-%d") + __import__("datetime").timedelta(days=1)).strftime("%Y-%m-%d")
                    # 往后最多4天找到有数据的下一日
                    for offset in range(1, 5):
                        nd = (_dt.strptime(d, "%Y-%m-%d") + __import__("datetime").timedelta(days=offset)).strftime("%Y-%m-%d")
                        if nd in spy_closes:
                            next_d = nd
                            break
                    cur = spy_closes.get(d, 0)
                    nxt = spy_closes.get(next_d, 0)
                    if cur > 0 and nxt > 0:
                        if nxt < cur:
                            hit += 1
                        else:
                            miss += 1
                except Exception:
                    pass
            evaluated = hit + miss
            if evaluated > 0:
                acc = hit / evaluated * 100
                lines.append(
                    f"  RED 次日 SPY 下跌: {hit}/{evaluated} ({acc:.0f}%)  "
                    f"上涨: {miss}/{evaluated} ({100-acc:.0f}%)"
                )

        # 按周统计
        lines.append("  按周分布:")
        # 将日期分组到自然周（周一为起点）
        from collections import defaultdict
        week_buckets: dict[str, list] = defaultdict(list)
        for r in sorted_log:
            try:
                dt = _dt.strptime(r["date"], "%Y-%m-%d")
                week_mon = (dt - __import__("datetime").timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
                week_buckets[week_mon].append(r)
            except Exception:
                pass

        for week_mon in sorted(week_buckets.keys()):
            entries = week_buckets[week_mon]
            wc = Counter(e.get("signal", "") for e in entries)
            try:
                wdt = _dt.strptime(week_mon, "%Y-%m-%d")
                wfri = wdt + __import__("datetime").timedelta(days=4)
                wlabel = f"W({wdt.month}/{wdt.day}-{wfri.month}/{wfri.day})"
            except Exception:
                wlabel = week_mon
            parts = "  ".join(
                f"{_icons.get(s,'?')}{s}×{wc.get(s,0)}"
                for s in ["GREEN", "YELLOW", "RED"] if wc.get(s, 0) > 0
            )
            lines.append(f"    {wlabel}  {parts}")

        return lines

    def _build_market_pulse_review_html(self, pulse_log_4w: list[dict]) -> str:
        """构建 Market Pulse 4周复盘 HTML"""
        if not pulse_log_4w:
            return "<p>（无近4周 Market Pulse 数据）</p>"

        from collections import Counter, defaultdict
        from datetime import datetime as _dt
        import datetime as _datetime

        sorted_log = sorted(pulse_log_4w, key=lambda r: r.get("date", ""))
        total_counts = Counter(r.get("signal", "") for r in sorted_log)
        total = len(sorted_log)

        _signal_style = {
            "GREEN":  ("#27ae60", "#d5f5e3", "🟢"),
            "YELLOW": ("#e67e22", "#fef9e7", "🟡"),
            "RED":    ("#e74c3c", "#fdedec", "🔴"),
        }

        # 汇总卡片
        summary_cards = ""
        for sig in ["GREEN", "YELLOW", "RED"]:
            cnt = total_counts.get(sig, 0)
            color, bg, icon = _signal_style.get(sig, ("#333", "#fff", "?"))
            pct = cnt / total * 100 if total else 0
            summary_cards += (
                f'<div style="background:{bg};border-left:4px solid {color};'
                f'padding:10px 16px;border-radius:4px;min-width:90px;text-align:center">'
                f'<div style="font-size:1.4em">{icon}</div>'
                f'<div style="font-weight:bold;color:{color}">{sig}</div>'
                f'<div style="font-size:1.4em;font-weight:bold;color:{color}">{cnt}天</div>'
                f'<div style="font-size:0.8em;color:#888">{pct:.0f}%</div>'
                f'</div>\n'
            )

        # RED 次日 SPY 准确率
        spy_closes = {r["date"]: r.get("spy_close", 0.0) for r in sorted_log if r.get("spy_close")}
        red_days = [r for r in sorted_log if r.get("signal") == "RED"]
        acc_html = ""
        if red_days:
            hit, miss = 0, 0
            for r in red_days:
                d = r.get("date", "")
                try:
                    cur = spy_closes.get(d, 0)
                    for offset in range(1, 5):
                        nd = (_dt.strptime(d, "%Y-%m-%d") + _datetime.timedelta(days=offset)).strftime("%Y-%m-%d")
                        if nd in spy_closes:
                            nxt = spy_closes[nd]
                            if cur > 0 and nxt > 0:
                                if nxt < cur:
                                    hit += 1
                                else:
                                    miss += 1
                            break
                except Exception:
                    pass
            evaluated = hit + miss
            if evaluated > 0:
                acc = hit / evaluated * 100
                acc_color = "#27ae60" if acc >= 55 else ("#e67e22" if acc >= 40 else "#e74c3c")
                acc_html = (
                    f'<div style="margin:8px 0;padding:10px 14px;background:#f8f9fa;border-radius:4px">'
                    f'<b>🔴 RED 信号次日 SPY 下跌准确率: </b>'
                    f'<span style="color:{acc_color};font-weight:bold;font-size:1.1em">{acc:.0f}%</span>'
                    f'<span style="color:#888;font-size:0.85em;margin-left:8px">'
                    f'（{hit}/{evaluated} 次命中）</span>'
                    f'</div>'
                )

        # 按周分布表格
        week_buckets: dict[str, list] = defaultdict(list)
        for r in sorted_log:
            try:
                dt = _dt.strptime(r["date"], "%Y-%m-%d")
                week_mon = (dt - _datetime.timedelta(days=dt.weekday())).strftime("%Y-%m-%d")
                week_buckets[week_mon].append(r)
            except Exception:
                pass

        week_rows = ""
        for week_mon in sorted(week_buckets.keys()):
            entries = week_buckets[week_mon]
            wc = Counter(e.get("signal", "") for e in entries)
            try:
                wdt = _dt.strptime(week_mon, "%Y-%m-%d")
                wfri = wdt + _datetime.timedelta(days=4)
                wlabel = f"{wdt.month}/{wdt.day} - {wfri.month}/{wfri.day}"
            except Exception:
                wlabel = week_mon
            g = wc.get("GREEN", 0)
            y = wc.get("YELLOW", 0)
            r_cnt = wc.get("RED", 0)
            bar_html = (
                f'<span style="color:#27ae60">🟢×{g}</span> ' * (1 if g > 0 else 0) +
                f'<span style="color:#e67e22">🟡×{y}</span> ' * (1 if y > 0 else 0) +
                f'<span style="color:#e74c3c">🔴×{r_cnt}</span>' * (1 if r_cnt > 0 else 0)
            )
            dominant = max(wc, key=wc.get) if wc else "GREEN"
            dom_color, dom_bg, _ = _signal_style.get(dominant, ("#333", "#fff", "?"))
            week_rows += (
                f'<tr style="background:{dom_bg}">'
                f'<td>{wlabel}</td>'
                f'<td>{len(entries)}天</td>'
                f'<td>{bar_html}</td>'
                f'</tr>\n'
            )

        return f"""
<div style="display:flex;gap:12px;flex-wrap:wrap;margin-bottom:12px">
{summary_cards}
</div>
{acc_html}
<table>
<tr><th>周次</th><th>交易日数</th><th>信号分布</th></tr>
{week_rows if week_rows else '<tr><td colspan="3">无数据</td></tr>'}
</table>"""

    def _format_terminal(
        self, week_start, week_end, trades, equity_history,
        strategy_perf, sector_dist, watchlist,
        pool_changes=None, rising=None, high_floor=None, week_dates=None,
        strategy_signals=None,
        retro_log=None, market_pulse_log=None, weekly_candidates=None,
        hypo_open=None, hypo_closed_week=None,
        hypo_closed_all=None, market_pulse_log_4w=None,
    ) -> str:
        lines = []
        lines.append("=" * 60)
        lines.append(f"  ADVISORY WEEKLY REPORT — {week_start} ~ {week_end}")
        lines.append("=" * 60)

        # 净值变化
        lines.append("")
        lines.append("【净值变化】")
        if equity_history:
            start_eq = equity_history[0].get("total_equity", 0)
            end_eq = equity_history[-1].get("total_equity", 0)
            change = end_eq - start_eq
            change_pct = (change / start_eq * 100) if start_eq else 0
            lines.append(f"  周初: ${start_eq:,.0f} → 周末: ${end_eq:,.0f} "
                         f"({change_pct:+.2f}%)")
        else:
            lines.append("  无净值数据")

        # 交易汇总
        lines.append("")
        lines.append("【本周交易】")
        entries = [t for t in trades if t.get("action") == "ENTRY"]
        exits = [t for t in trades if t.get("action") == "EXIT"]
        trims = [t for t in trades if t.get("action") == "TRIM"]
        lines.append(f"  新开仓: {len(entries)}  |  平仓: {len(exits)}  |  减仓: {len(trims)}")
        for t in trades:
            action = t.get("action", "?")
            symbol = t.get("symbol", "?")
            pnl = t.get("pnl", 0) or 0
            lines.append(f"    {action} {symbol}" + (f" PnL=${pnl:+,.0f}" if pnl else ""))

        # 策略表现
        lines.append("")
        lines.append("【策略表现】")
        if strategy_perf:
            for strat, data in strategy_perf.items():
                wr = data["win_rate"] * 100
                lines.append(f"  {strat}: {data['trades']}笔 胜率{wr:.0f}% "
                             f"PnL=${data['total_pnl']:+,.0f}")
        else:
            lines.append("  本周无平仓交易")

        # 行业分布
        lines.append("")
        lines.append("【行业分布】")
        if sector_dist:
            for sector, count in sorted(sector_dist.items(), key=lambda x: -x[1]):
                lines.append(f"  {sector}: {count}只")
        else:
            lines.append("  无持仓")

        # 下周关注
        lines.append("")
        lines.append("【下周关注 — 单策略 BUY，接近共振门槛】")
        if watchlist:
            for w in watchlist:
                symbol = w.get("symbol", "?")
                max_score = w.get("max_score", 0)
                buy_strats = w.get("buy_strats", [])
                strat_str = f"[{buy_strats[0]}]" if buy_strats else ""
                lines.append(f"  {symbol:<6s} 最高分{max_score:.0f}  {strat_str} BUY")
        else:
            lines.append("  无关注目标")

        # 股票池变动建议
        lines.extend(self._format_pool_changes(pool_changes))

        # 评分动量
        if rising is None:
            rising = pd.DataFrame()
        if high_floor is None:
            high_floor = pd.DataFrame()
        lines.extend(self._format_score_momentum(rising, high_floor, week_dates or []))

        # 本周策略信号（J2/N2M3/N5M3）
        lines.extend(self._format_strategy_signals(strategy_signals or [], week_end))

        # P2-C: Market Pulse 周度趋势
        lines.extend(self._format_market_pulse_week(market_pulse_log or []))

        # P2-B: 行业轮动分析
        lines.extend(self._format_sector_rotation(weekly_candidates or [], strategy_signals or []))

        # P1-C: 回顾反思周统计
        lines.extend(self._format_retro_stats(retro_log or []))

        # P2-D: 假设入场绩效
        lines.extend(self._format_hypo_perf(hypo_open or [], hypo_closed_week or [], hypo_closed_all))

        # P3-B-4: Market Pulse 4周复盘
        lines.extend(self._format_market_pulse_review(market_pulse_log_4w or []))

        lines.append("")
        lines.append("=" * 60)
        return "\n".join(lines)

    def _generate_html(
        self, week_start, week_end, trades, equity_history,
        strategy_perf, sector_dist, watchlist,
        pool_changes=None, rising=None, high_floor=None, week_dates=None,
        strategy_signals=None,
        retro_log=None, market_pulse_log=None, weekly_candidates=None,
        hypo_open=None, hypo_closed_week=None,
        hypo_closed_all=None, market_pulse_log_4w=None,
    ):
        """生成 HTML 周报"""
        # 净值变化
        if equity_history:
            start_eq = equity_history[0].get("total_equity", 0)
            end_eq = equity_history[-1].get("total_equity", 0)
            change = end_eq - start_eq
            change_pct = (change / start_eq * 100) if start_eq else 0
            pct_class = "positive" if change_pct >= 0 else "negative"
            equity_html = f"""
<div class="summary-box">
  <div class="stat"><div class="stat-label">周初净值</div>
    <div class="stat-value">${start_eq:,.0f}</div></div>
  <div class="stat"><div class="stat-label">周末净值</div>
    <div class="stat-value">${end_eq:,.0f}</div></div>
  <div class="stat"><div class="stat-label">本周变化</div>
    <div class="stat-value {pct_class}">{change_pct:+.2f}%</div></div>
</div>"""
        else:
            equity_html = "<p>无净值数据（本周日常扫描尚未完成）</p>"

        # 构建交易表格
        trades_html = ""
        if trades:
            for t in trades:
                pnl = t.get("pnl", 0) or 0
                pnl_class = "positive" if pnl > 0 else ("negative" if pnl < 0 else "")
                trades_html += (
                    f'<tr><td>{t.get("date","")}</td>'
                    f'<td>{t.get("symbol","")}</td>'
                    f'<td>{t.get("action","")}</td>'
                    f'<td>{t.get("strategy","")}</td>'
                    f'<td class="{pnl_class}">${pnl:+,.0f}</td></tr>\n'
                )
        else:
            trades_html = '<tr><td colspan="5">本周无交易</td></tr>'

        # 策略表现
        perf_html = ""
        if strategy_perf:
            for strat, data in strategy_perf.items():
                wr = data["win_rate"] * 100
                perf_html += (
                    f'<tr><td>{strat}</td><td>{data["trades"]}</td>'
                    f'<td>{wr:.0f}%</td><td>${data["total_pnl"]:+,.0f}</td></tr>\n'
                )
        else:
            perf_html = '<tr><td colspan="4">无平仓数据</td></tr>'

        # 行业分布
        sector_html = ""
        if sector_dist:
            for sector, count in sorted(sector_dist.items(), key=lambda x: -x[1]):
                sector_html += f'<tr><td>{sector}</td><td>{count}只</td></tr>\n'
        else:
            sector_html = '<tr><td colspan="2">无持仓</td></tr>'

        # 下周关注
        watchlist_html = ""
        if watchlist:
            for w in watchlist:
                symbol = w.get("symbol", "?")
                max_score = w.get("max_score", 0)
                buy_strats = w.get("buy_strats", [])
                strat_str = buy_strats[0] if buy_strats else "-"
                watchlist_html += (
                    f'<tr><td>{symbol}</td>'
                    f'<td>{max_score:.0f}</td>'
                    f'<td>{strat_str}</td></tr>\n'
                )
        else:
            watchlist_html = '<tr><td colspan="3">无关注目标</td></tr>'

        # 股票池变动建议 HTML
        pool_html = self._build_pool_changes_html(pool_changes)

        # 评分动量 HTML
        if rising is None:
            rising = pd.DataFrame()
        if high_floor is None:
            high_floor = pd.DataFrame()
        momentum_html = self._build_score_momentum_html(rising, high_floor, week_dates or [])

        # 策略信号 HTML（按策略分组，每组内按股票聚合）
        signals_html = self._build_strategy_signals_html(strategy_signals or [], week_end)

        # P2-C: Market Pulse 周度趋势 HTML
        pulse_week_html = self._build_market_pulse_week_html(market_pulse_log or [])

        # P2-B: 行业轮动分析 HTML
        sector_rotation_html = self._build_sector_rotation_html(
            weekly_candidates or [], strategy_signals or []
        )

        # P1-C: 回顾反思周统计 HTML
        retro_stats_html = self._build_retro_stats_html(retro_log or [])

        # P2-D: 假设入场绩效 HTML
        hypo_perf_html = self._build_hypo_perf_html(hypo_open or [], hypo_closed_week or [], hypo_closed_all)

        # P3-B-4: Market Pulse 4周复盘 HTML
        pulse_review_html = self._build_market_pulse_review_html(market_pulse_log_4w or [])

        html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>Advisory Weekly Report — {week_start} ~ {week_end}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
       max-width: 1000px; margin: 0 auto; padding: 20px; background: #f5f5f5; }}
h1 {{ color: #1a1a2e; border-bottom: 2px solid #16213e; padding-bottom: 10px; }}
h2 {{ color: #16213e; margin-top: 30px; }}
table {{ width: 100%; border-collapse: collapse; margin: 10px 0; background: white;
         box-shadow: 0 1px 3px rgba(0,0,0,0.1); }}
th {{ background: #16213e; color: white; padding: 10px; text-align: left; }}
td {{ padding: 8px 10px; border-bottom: 1px solid #eee; }}
.summary-box {{ display: flex; gap: 20px; flex-wrap: wrap; margin: 15px 0; }}
.stat {{ background: white; padding: 15px 20px; border-radius: 8px;
         box-shadow: 0 1px 3px rgba(0,0,0,0.1); min-width: 160px; }}
.stat-label {{ font-size: 0.85em; color: #666; }}
.stat-value {{ font-size: 1.4em; font-weight: bold; color: #1a1a2e; }}
.positive {{ color: #27ae60; }}
.negative {{ color: #e74c3c; }}
.warning {{ color: #e67e22; }}
.addition {{ color: #27ae60; }}
.momentum-rising {{ color: #2980b9; font-weight: bold; }}
</style>
</head>
<body>
<h1>Advisory Weekly Report — {week_start} ~ {week_end}</h1>

<h2>净值变化</h2>
{equity_html}

<h2>本周交易</h2>
<table>
<tr><th>日期</th><th>股票</th><th>操作</th><th>策略</th><th>盈亏</th></tr>
{trades_html}
</table>

<h2>策略表现</h2>
<table>
<tr><th>策略</th><th>交易数</th><th>胜率</th><th>总盈亏</th></tr>
{perf_html}
</table>

<h2>行业分布（当前持仓）</h2>
<table>
<tr><th>行业</th><th>持仓数量</th></tr>
{sector_html}
</table>

<h2>下周关注 — 单策略 BUY，接近共振门槛</h2>
<table>
<tr><th>股票</th><th>最高策略分</th><th>BUY 策略</th></tr>
{watchlist_html}
</table>

<h2>股票池变动建议</h2>
{pool_html}

<h2>评分动量 — 本周表现</h2>
{momentum_html}

<h2>本周策略信号 — J2 / N2M3-Final / N5M3-Final</h2>
{signals_html}

<h2>Market Pulse 大盘状态 — 本周回顾</h2>
{pulse_week_html}

<h2>行业轮动分析 — 本周信号集中度</h2>
{sector_rotation_html}

<h2>回顾反思周统计</h2>
{retro_stats_html}

<h2>假设入场绩效 — Advisory 推荐虚拟收益</h2>
<p style="font-size:0.85em;color:#666;margin:4px 0 8px">
  每次新进候选（第1天）自动建立假设入场记录，追踪止盈/止损结果，量化 Advisory 推荐的虚拟绩效。
</p>
{hypo_perf_html}

<h2>Market Pulse 4周复盘 — 信号分布与 SPY 准确率</h2>
<p style="font-size:0.85em;color:#666;margin:4px 0 8px">
  近4周 Market Pulse 信号分布统计及 RED 信号次日 SPY 下跌命中率。
</p>
{pulse_review_html}

<p style="color:#999; margin-top:30px; font-size:0.85em;">
  Generated at {datetime.now().strftime("%Y-%m-%d %H:%M:%S")} by cc_quant_advisory system
</p>
</body>
</html>"""
        filename = self.output_dir / f"advisory_weekly_{week_start}_{week_end}.html"
        with open(filename, "w", encoding="utf-8") as f:
            f.write(html)
        logger.info(f"[WeeklyReport] HTML 周报已生成: {filename}")

    def _build_pool_changes_html(self, pool_changes: list | None) -> str:
        """构建股票池变动建议 HTML 片段"""
        if not pool_changes:
            return "<p>（暂无建议）</p>"

        rows = ""
        for item in pool_changes:
            symbol = item.get("symbol", "?")
            status = item.get("status", "")
            reason = item.get("reason", "")

            if status == "candidate_removal":
                icon = "⚠"
                css = "warning"
                action_text = "候选淘汰"
            elif status == "watch" and item.get("last_buy_date"):
                icon = "⚠"
                css = "warning"
                action_text = "观察期"
            elif status == "watch" and item.get("first_seen"):
                icon = "✚"
                css = "addition"
                action_text = "建议纳入观察"
            else:
                icon = "•"
                css = ""
                action_text = status

            rows += (
                f'<tr><td class="{css}">{icon} {symbol}</td>'
                f'<td class="{css}">{action_text}</td>'
                f'<td>{reason}</td></tr>\n'
            )

        return (
            '<table>'
            '<tr><th>股票</th><th>建议</th><th>原因</th></tr>\n'
            + rows
            + '</table>'
        )

    def _build_score_momentum_html(
        self,
        rising: pd.DataFrame,
        high_floor: pd.DataFrame,
        week_dates: list[str],
    ) -> str:
        """构建评分动量 HTML 片段"""
        parts = []

        rising_empty = rising is None or (hasattr(rising, "empty") and rising.empty)
        high_floor_empty = high_floor is None or (hasattr(high_floor, "empty") and high_floor.empty)

        # 日期短标签
        date_labels = []
        for d in (week_dates or []):
            try:
                dt = datetime.strptime(d, "%Y-%m-%d")
                date_labels.append(f"{dt.month}/{dt.day}")
            except Exception:
                date_labels.append(d)

        if not rising_empty:
            rows = ""
            for _, r in rising.head(5).iterrows():
                symbol = r.get("symbol", "?")
                slope = r.get("slope", 0)
                earliest = r.get("earliest_score", 0)
                latest = r.get("latest_score", 0)
                change = r.get("change", 0)
                rows += (
                    f'<tr>'
                    f'<td class="momentum-rising">▲ {symbol}</td>'
                    f'<td>{slope:+.1f}/天</td>'
                    f'<td>{earliest:.0f} → {latest:.0f}分</td>'
                    f'<td class="positive">+{change:.0f}分</td>'
                    f'</tr>\n'
                )
            parts.append(
                '<p style="font-size:0.9em;color:#555;margin:4px 0">▲ 分数持续上升（周五综合≥60，5日斜率）</p>'
                '<table>'
                '<tr><th>股票</th><th>斜率</th><th>评分变化（首→末）</th><th>上升幅度</th></tr>\n'
                + rows
                + '</table>'
            )

        if not high_floor_empty:
            # 表头：日期列
            date_ths = "".join(f"<th>{lb}</th>" for lb in date_labels)
            rows = ""
            for _, r in high_floor.head(5).iterrows():
                symbol = r.get("symbol", "?")
                floor = r.get("floor_score", 0)
                score_seq = r["score_seq"] if "score_seq" in r.index else {}
                date_tds = ""
                for d in (week_dates or []):
                    val = score_seq.get(d)
                    score_val = int(val) if val is not None else "—"
                    color = "#27ae60" if (val or 0) >= 70 else ("#e67e22" if (val or 0) >= 55 else "#e74c3c")
                    date_tds += f'<td style="text-align:center;color:{color};font-weight:bold">{score_val}</td>'
                rows += (
                    f'<tr><td class="momentum-rising">{symbol}</td>'
                    f'<td style="text-align:center">{floor:.0f}</td>'
                    f'{date_tds}</tr>\n'
                )
            parts.append(
                '<p style="font-size:0.9em;color:#555;margin:4px 0">◆ 全周综合分高位（按最低分排名，前5展示，70+绿/55-69橙/低红）</p>'
                '<table>'
                f'<tr><th>股票</th><th>最低分</th>{date_ths}</tr>\n'
                + rows
                + '</table>'
            )

        if not parts:
            return "<p>（数据积累中，需至少3个交易日）</p>"

        return "\n".join(parts)

    def _build_strategy_signals_html(self, signals: list[dict], week_end: str) -> str:
        """构建策略信号 HTML 片段——按策略分组，每组内按股票聚合"""
        from collections import defaultdict as _dd
        _STRAT_LABEL = {
            "j2_signal":   "J2",
            "n2m3_signal": "N2M3-Final",
            "n5m3_signal": "N5M3-Final ★",
        }
        _STRAT_COLOR = {
            "j2_signal":   "#7d6608",
            "n2m3_signal": "#1e8449",
            "n5m3_signal": "#1a5276",
        }
        _STRAT_ORDER = ["j2_signal", "n2m3_signal", "n5m3_signal"]

        if not signals:
            return '<p style="color:#999">本周无 J2/N2M3/N5M3 BUY 信号</p>'

        by_strat: dict = _dd(lambda: _dd(list))
        for sig in signals:
            by_strat[sig.get("strategy", "")][sig.get("symbol", "")].append(sig)

        html_parts = []
        for strat_key in _STRAT_ORDER:
            sym_map = by_strat.get(strat_key)
            if not sym_map:
                continue
            label = _STRAT_LABEL.get(strat_key, strat_key)
            color = _STRAT_COLOR.get(strat_key, "#333")

            rows = ""
            for symbol, sig_list in sorted(sym_map.items(), key=lambda x: (-len(x[1]), x[0])):
                sig_list_sorted = sorted(sig_list, key=lambda s: s.get("date", ""))
                dates = [s.get("date", "") for s in sig_list_sorted]
                on_friday = week_end in dates

                date_labels = []
                for d in dates:
                    try:
                        dt = datetime.strptime(d, "%Y-%m-%d")
                        date_labels.append(f"{dt.month}/{dt.day}")
                    except Exception:
                        date_labels.append(d)

                friday_html = (
                    '<span style="color:#27ae60;font-weight:bold">✓ 周五在榜</span>'
                    if on_friday else
                    '<span style="color:#e74c3c">✗ 已离榜</span>'
                )
                last = sig_list_sorted[-1]
                ep = last.get("entry_price") or 0.0
                sl = last.get("stop_loss") or 0.0
                tp = last.get("take_profit") or 0.0
                tp_str = f"${tp:.2f}" if tp > 0 else "-"
                reason = last.get("reason", "") or ""
                rows += (
                    f'<tr>'
                    f'<td><b>{symbol}</b></td>'
                    f'<td style="text-align:center">{len(sig_list)}天</td>'
                    f'<td style="font-size:0.85em;color:#555">{", ".join(date_labels)}</td>'
                    f'<td>{friday_html}</td>'
                    f'<td>${ep:.2f}</td><td>${sl:.2f}</td><td>{tp_str}</td>'
                    f'<td style="font-size:0.85em;color:#555">{reason}</td>'
                    f'</tr>\n'
                )

            html_parts.append(
                f'<h3 style="color:{color};margin-top:20px;margin-bottom:4px">'
                f'{label} — {len(sym_map)} 只</h3>\n'
                f'<table>'
                f'<tr><th>股票</th><th>出现天数</th><th>上榜日期</th><th>周五状态</th>'
                f'<th>入场价</th><th>止损</th><th>止盈</th><th>原因</th></tr>\n'
                + rows
                + '</table>'
            )

        return "\n".join(html_parts) if html_parts else '<p style="color:#999">本周无 BUY 信号</p>'
