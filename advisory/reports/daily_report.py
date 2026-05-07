"""
advisory/reports/daily_report.py — 每日报告生成

生成终端摘要文本 + HTML 详细报告。
"""
from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path

# 策略回测元数据（扩展池273只，2021-04-06~2026-04-05）
_STRATEGY_META = {
    "j2_signal": {
        "label": "J2",
        "desc": "EMA8/21金叉（辅助策略）",
        "sharpe": 0.52, "mdd": 18.78, "win_rate": None, "trades": None, "rr": "2R",
        "pool": "135只",
    },
    "n2m3_signal": {
        "label": "N2M3-Final",
        "desc": "回调结构突破+ROE>15%+VIX≤19",
        "sharpe": 0.80, "mdd": 16.72, "win_rate": 38.7, "trades": 254, "rr": "3R",
        "pool": "273只扩展池",
    },
    "n5m3_signal": {
        "label": "N5M3-Final★",
        "desc": "N2M3+ROE>15%+趋势龄≥4d+距52W高点<7.5%+RSI>55（当前最优）",
        "sharpe": 0.85, "mdd": 13.52, "win_rate": 44.0, "trades": 212, "rr": "3R",
        "pool": "273只扩展池",
    },
}

_REGIME_CN = {
    "TRENDING_UP":   "上升趋势（市场多头，趋势策略权重提高）",
    "TRENDING_DOWN": "下降趋势（市场空头，均值回归权重降低）",
    "HIGH_VOL":      "高波动（VIX 偏高，建议轻仓观望）",
    "RANGING":       "震荡整理（无明确方向，均值回归占优）",
    "UNKNOWN":       "未能判断（SPY/VIX 数据不足或异常，按默认权重运行）",
}

logger = logging.getLogger(__name__)


def _load_csv_stats(path: Path, key_col: str) -> dict:
    """通用：加载 CSV 为 dict，key = key_col 的值，value = 行 dict。处理 BOM。"""
    result: dict = {}
    try:
        import csv
        if path.exists():
            with open(path, encoding="utf-8-sig") as f:
                for row in csv.DictReader(f):
                    k = row.get(key_col, "").strip()
                    if k:
                        result[k] = row
    except Exception as e:
        logger.warning(f"[DailyReport] 无法加载 {path.name}: {e}")
    return result


def _load_signal_stats(output_dir: Path) -> tuple[dict, dict, dict, dict]:
    """加载 N2M3 和 J2 的 by_stock/by_sector 统计，返回 (n2m3_stock, n2m3_sector, j2_stock, j2_sector)。"""
    sig_dir = output_dir / "signal_analysis"
    n2m3_stock  = _load_csv_stats(sig_dir / "by_stock.csv",      "symbol")
    n2m3_sector = _load_csv_stats(sig_dir / "by_sector.csv",     "sector")
    j2_stock    = _load_csv_stats(sig_dir / "by_stock_j2.csv",   "symbol")
    j2_sector   = _load_csv_stats(sig_dir / "by_sector_j2.csv",  "sector")
    logger.info(f"[DailyReport] 统计加载: N2M3股票{len(n2m3_stock)}只/{len(n2m3_sector)}板块, "
                f"J2股票{len(j2_stock)}只/{len(j2_sector)}板块")
    return n2m3_stock, n2m3_sector, j2_stock, j2_sector


def _fmt_stock_stats(row: dict) -> str:
    """将 by_stock.csv 的一行格式化为终端摘要字符串。"""
    try:
        n        = int(float(row.get("n", 0)))
        wr       = float(row.get("win_rate", 0)) * 100
        avg_r    = float(row.get("avg_r", 0))
        hold     = float(row.get("avg_hold_days", 0))
        delta_wr = float(row.get("win_rate_delta", 0)) * 100
        delta_r  = float(row.get("avg_r_delta", 0))
        label    = row.get("label", "")
        label_tag = f" ★{label}" if label == "ALPHA" else (f" ✗{label}" if label == "BELOW" else "")
        delta_str = f"  vs基线 胜率{delta_wr:+.0f}pp 均R{delta_r:+.2f}"
        return f"{n}笔 胜率{wr:.0f}% 均R={avg_r:.2f} 持仓{hold:.0f}d{label_tag}{delta_str}"
    except Exception:
        return ""


def _fmt_sector_stats(row: dict, sector: str) -> str:
    """将 by_sector.csv 的一行格式化为终端摘要字符串。"""
    try:
        n     = int(float(row.get("n", 0)))
        wr    = float(row.get("win_rate", 0)) * 100
        avg_r = float(row.get("avg_r", 0))
        hold  = float(row.get("avg_hold_days", 0))
        return f"{sector} {n}笔 胜率{wr:.0f}% 均R={avg_r:.2f} 持仓{hold:.0f}d"
    except Exception:
        return ""


class DailyReporter:
    def __init__(self, output_dir: str = "advisory/output"):
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)
        (self._stock_stats, self._sector_stats,
         self._j2_stock_stats, self._j2_sector_stats) = _load_signal_stats(self.output_dir)

    def generate(
        self,
        date: str,
        equity_snapshot: dict,
        action_items: list[dict],
        candidates: list[dict],
        open_positions: list[dict],
        dynamic_discoveries: list[dict],
        market_regime: str = "UNKNOWN",
        retrospective_items: list = None,
        strategy_signals: list[dict] = None,
        market_pulse=None,   # MarketPulseResult | None
        hypo_trades: list[dict] = None,
        hypo_closed_today: list[dict] = None,
    ) -> str:
        """生成终端摘要（返回字符串）+ HTML 文件"""
        retro = retrospective_items or []
        sig = strategy_signals or []
        # 按 entry_date 升序（最老持仓在前，便于识别即将到期）
        hypo = sorted(hypo_trades or [], key=lambda t: t.get("entry_date", ""))
        hypo_closed = hypo_closed_today or []
        terminal_text = self._format_terminal(
            date, equity_snapshot, action_items, candidates,
            open_positions, dynamic_discoveries, market_regime,
            retrospective_items=retro,
            strategy_signals=sig,
            market_pulse=market_pulse,
            hypo_trades=hypo,
            hypo_closed_today=hypo_closed,
        )
        try:
            self._generate_html(
                date, equity_snapshot, action_items, candidates,
                open_positions, dynamic_discoveries, market_regime,
                retrospective_items=retro,
                strategy_signals=sig,
                market_pulse=market_pulse,
                hypo_trades=hypo,
                hypo_closed_today=hypo_closed,
            )
        except Exception as e:
            logger.warning(f"[DailyReport] HTML 生成失败: {e}")

        return terminal_text

    def _format_terminal(
        self, date, equity_snapshot, action_items, candidates,
        open_positions, dynamic_discoveries, market_regime,
        retrospective_items=None,
        strategy_signals=None,
        market_pulse=None,
        hypo_trades=None,
        hypo_closed_today=None,
    ) -> str:
        lines = []
        lines.append("=" * 60)
        lines.append(f"  ADVISORY DAILY REPORT — {date}")
        regime_label = _REGIME_CN.get(market_regime, market_regime)
        lines.append(f"  市场状态: {regime_label}")
        lines.append("=" * 60)

        # ── Market Pulse 大盘预警 ─────────────────────────────────────────
        if market_pulse is not None:
            p = market_pulse
            lines.append("")
            lines.append(f"【大盘预警 Market Pulse】  {p.signal_emoji} {p.signal} ({p.signal_cn})")
            lines.append(f"  SPY  {p.spy_close:.1f}  SMA50={p.spy_sma50:.1f}({p.spy_vs_sma50_pct:+.1%})  "
                         f"SMA200={p.spy_sma200:.1f}({p.spy_vs_sma200_pct:+.1%})  5日={p.spy_5d_return:+.1%}")
            if p.qqq_close > 0:
                sma200_str = f"  SMA200={p.qqq_sma200:.1f}({p.qqq_vs_sma200_pct:+.1%})" if p.qqq_sma200 > 0 else ""
                lines.append(f"  QQQ  {p.qqq_close:.1f}  SMA50={p.qqq_sma50:.1f}({p.qqq_vs_sma50_pct:+.1%})"
                             f"{sma200_str}  5日={p.qqq_5d_return:+.1%}")
            if p.vix_close > 0:
                lines.append(f"  VIX  {p.vix_close:.1f}  SMA20={p.vix_sma20:.1f}({p.vix_vs_sma20_pct:+.1%})  "
                             f"SPY波动率(30日年化)={p.spy_hv30:.1%}")
            # 触发原因
            for t in p.red_triggers:
                lines.append(f"  🔴 {t}")
            for t in p.yellow_triggers:
                lines.append(f"  🟡 {t}")
            # 建议
            lines.append(f"  → {p.advisory_text}")
            lines.append("")

        # 净值摘要
        lines.append("")
        lines.append("【账户概况】")
        total = equity_snapshot.get("total_equity", 0)
        cash = equity_snapshot.get("cash", 0)
        unrealized = equity_snapshot.get("unrealized_pnl", 0)
        realized = equity_snapshot.get("realized_pnl", 0)
        lines.append(f"  总净值: ${total:,.0f}  |  现金: ${cash:,.0f}")
        lines.append(f"  未实现盈亏: ${unrealized:,.0f}  |  已实现盈亏: ${realized:,.0f}")

        # ACTION REQUIRED
        lines.append("")
        lines.append("【ACTION REQUIRED】")
        if action_items:
            for item in action_items:
                symbol = item.get("symbol", "?")
                action = item.get("action", "?")
                reason = item.get("reason", "")
                lines.append(f"  ⚠ {symbol}: {action} — {reason}")
        else:
            lines.append("  无需操作")

        # Task 4: 回顾反思 — 放在 ACTION REQUIRED 之后、NEW CANDIDATES 之前
        lines.append("")
        lines.append("【回顾反思 — 未买入候选追踪】")
        if retrospective_items:
            _ICONS = {
                "VALID": "✓", "CAUTION": "~", "MISSED": "⚠",
                "STOPPED": "⚠", "WEAKENED": "✗", "FLIPPED": "⚡", "ENTERED": "●",
            }
            for item in list(retrospective_items)[:30]:
                icon = _ICONS.get(item.status, "?")
                pct_str = f"{item.price_change_pct:+.1f}%"
                # 将 prior_date "2026-04-09" 转为 "4月9日"
                try:
                    _dt = datetime.strptime(item.prior_date, "%Y-%m-%d")
                    date_label = f"{_dt.month}月{_dt.day}日"
                except Exception:
                    date_label = item.prior_date
                lines.append(
                    f"  {icon} {item.symbol:6s} [{date_label} "
                    f"${item.prior_entry:.0f}→${item.today_price:.0f} {pct_str}] "
                    f"{item.verdict}"
                )
        else:
            lines.append("  （无未解决候选）")

        # Task 5: NEW CANDIDATES — 详细推荐理由
        lines.append("")
        # P1-A: Market Pulse RED 时显示醒目警示横幅
        if market_pulse is not None and market_pulse.signal == "RED":
            lines.append("┌─────────────────────────────────────────────────┐")
            lines.append("│  ⚠  大盘 Market Pulse 🔴 RED — 建议暂停新开仓  │")
            lines.append("│  以下候选供参考，请结合大盘状态谨慎判断          │")
            lines.append("└─────────────────────────────────────────────────┘")
        lines.append("【NEW CANDIDATES】")
        if candidates:
            _ABBR = {
                "trend_momentum": "TM", "high52w_breakout": "H52W",
                "mean_reversion": "MR", "fundamental_tech": "FT",
            }
            for c in candidates:
                symbol = c.get("symbol", "?")
                score = c.get("composite_score", 0)
                best_score = c.get("best_score", score)
                label = c.get("label", "候选")
                buy_count = c.get("buy_count", 1)
                conflict = " [信号冲突]" if c.get("conflict") else ""
                details = c.get("strategy_details", {})

                # 连续天数标签
                consec = c.get("consecutive_days", 1)
                if consec == 1:
                    consec_tag = "  🆕新进"
                else:
                    consec_tag = f"  ⏱持续第{consec}天"

                sector = c.get("sector", "")
                sector_tag = f"  [{sector}]" if sector else ""

                # First line: title
                if label == "强烈推荐":
                    if best_score >= 85:
                        best_strat = c.get("primary_strategy", "")
                        abbr = _ABBR.get(best_strat, best_strat)
                        trigger = f"单策略{abbr}={best_score:.0f}≥85"
                    else:
                        trigger = f"综合分{score:.0f}≥80"
                    lines.append(f"  ★ {symbol}{sector_tag}  [综合{score:.0f}分]  强烈推荐 — {trigger}{conflict}{consec_tag}")
                elif buy_count >= 2:
                    buy_abbrs = [_ABBR.get(n, n) for n, d in details.items()
                                 if d.get("signal") == "BUY"]
                    lines.append(f"  ◆ {symbol}{sector_tag}  [综合{score:.0f}分]  共振推荐 — "
                                 f"{'+'.join(buy_abbrs)} 同时BUY{conflict}{consec_tag}")
                else:
                    lines.append(f"  ● {symbol}{sector_tag}  [综合{score:.0f}分]  候选{conflict}{consec_tag}")

                # Per-strategy BUY reasons
                for strat_name, d in details.items():
                    if d.get("signal") == "BUY":
                        abbr = _ABBR.get(strat_name, strat_name)
                        reason = d.get("reason", "")
                        reason_str = f": {reason}" if reason else ""
                        lines.append(f"    {abbr}({d['score']:.0f}) BUY{reason_str}")

                # Resonance line for strong+multi
                if label == "强烈推荐" and buy_count >= 2:
                    buy_abbrs = [_ABBR.get(n, n) for n, d in details.items()
                                 if d.get("signal") == "BUY"]
                    lines.append(f"    ★★ 共振：{' + '.join(buy_abbrs)} 同时看好")

                # Entry/stop/target
                entry = c.get("entry_price")
                trigger = c.get("trigger_price")
                sl = c.get("stop_loss")
                tp = c.get("take_profit")
                if entry:
                    trigger_str = f"  触发(BB下轨): ${trigger:.2f}" if trigger else ""
                    lines.append(f"    入场: ${entry:.2f}{trigger_str}  止损: ${sl:.2f}  止盈: ${tp:.2f}")
                lines.append("")  # blank line between candidates
        else:
            lines.append("  无新候选信号")

        # OPEN POSITIONS
        lines.append("")
        lines.append("【OPEN POSITIONS】")
        if open_positions:
            for pos in open_positions:
                symbol = pos.get("symbol", "?")
                shares = pos.get("shares", 0)
                entry = pos.get("entry_price", 0)
                current = pos.get("current_price", entry)
                pnl = (current - entry) * shares if current and entry else 0
                pnl_pct = (current / entry - 1) * 100 if entry and current else 0
                lines.append(f"  {symbol}: {shares}股 @ ${entry:.2f} → "
                             f"${current:.2f} ({pnl_pct:+.1f}%) PnL=${pnl:+,.0f}")
        else:
            lines.append("  无持仓")

        # 假设入场追踪
        lines.append("")
        lines.append("【假设入场追踪 — Advisory 推荐虚拟绩效】")

        # 今日出库（优先展示，使退出事件不会静默消失）
        closed_today = hypo_closed_today or []
        if closed_today:
            _EXIT_LABEL = {"PROFIT": "✓止盈", "STOP": "✗止损", "EXPIRED": "⏰超时"}
            lines.append(f"  ── 今日出库（{len(closed_today)} 笔）──")
            for t in closed_today:
                sym = t.get("symbol", "?")
                ep = t.get("entry_price", 0)
                xp = t.get("exit_price", 0)
                xr = t.get("exit_reason", "")
                rm = t.get("r_multiple", 0.0) or 0.0
                days = t.get("holding_days", 0)
                pct = (xp / ep - 1) * 100 if ep else 0.0
                label = t.get("label", "") or ""
                label_tag = f" [{label}]" if label else ""
                reason_tag = _EXIT_LABEL.get(xr, xr)
                lines.append(
                    f"  {reason_tag} {sym:6s}{label_tag}  "
                    f"入${ep:.0f}→出${xp:.0f} ({pct:+.1f}%)  "
                    f"R={rm:+.2f}  持仓{days}天"
                )
            lines.append("")

        # 当前持仓
        if hypo_trades:
            lines.append(f"  ── 持仓中（{len(hypo_trades)} 笔）──")
            for t in hypo_trades:
                sym = t.get("symbol", "?")
                ep = t.get("entry_price", 0)
                sl = t.get("stop_loss", 0)
                tp = t.get("take_profit", 0)
                cur = t.get("current_price", ep)
                upct = t.get("unrealized_pct", 0.0)
                ur = t.get("unrealized_r", 0.0)
                days = t.get("holding_days", 0)
                sign = "+" if upct >= 0 else ""
                r_color = "▲" if ur >= 0 else "▼"
                lines.append(
                    f"  {r_color} {sym:6s} 入场${ep:.0f} → 现${cur:.0f} "
                    f"({sign}{upct:.1f}%) R={ur:+.2f}  "
                    f"SL=${sl:.0f} TP=${tp:.0f}  持仓{days}天"
                )
        elif not closed_today:
            lines.append("  （暂无假设入场记录）")

        # DYNAMIC DISCOVERIES
        if dynamic_discoveries:
            lines.append("")
            lines.append("【动态发现】")
            for d in dynamic_discoveries[:5]:
                lines.append(f"  {d.get('symbol', '?')}: {d.get('reason', '')}")

        # 策略信号扫描 — 分三个独立小节
        from collections import defaultdict as _defaultdict
        _sigs_by_strat: dict = _defaultdict(list)
        for _s in (strategy_signals or []):
            _sigs_by_strat[_s.get("strategy", "")].append(_s)

        _SCAN_ORDER = ["j2_signal", "n2m3_signal", "n5m3_signal"]
        _SCAN_IDX   = {"j2_signal": "①", "n2m3_signal": "②", "n5m3_signal": "③"}

        for strat_key in _SCAN_ORDER:
            meta = _STRATEGY_META.get(strat_key, {})
            label = meta.get("label", strat_key)
            desc  = meta.get("desc", "")
            sharpe = meta.get("sharpe")
            mdd    = meta.get("mdd")
            wr     = meta.get("win_rate")
            trades = meta.get("trades")
            rr     = meta.get("rr", "")
            pool   = meta.get("pool", "")

            idx = _SCAN_IDX.get(strat_key, "")
            lines.append("")
            lines.append(f"【策略信号扫描 {idx} {label} — {desc}】")

            # 回测指标摘要行
            bt_parts = []
            if sharpe is not None:
                bt_parts.append(f"Sharpe {sharpe:.2f}")
            if mdd is not None:
                bt_parts.append(f"MDD {mdd:.1f}%")
            if wr is not None:
                bt_parts.append(f"胜率 {wr:.1f}%")
            if trades is not None:
                bt_parts.append(f"交易{trades}笔")
            if rr:
                bt_parts.append(f"出场 {rr}")
            if pool:
                bt_parts.append(f"（{pool}，2021-2026）")
            lines.append(f"  回测: {' | '.join(bt_parts)}")

            sigs = _sigs_by_strat.get(strat_key, [])
            if not sigs:
                lines.append("  无 BUY 信号")
                continue

            for sig in sigs:
                symbol = sig.get("symbol", "?")
                sector = sig.get("sector", "")
                sector_tag = f"  [{sector}]" if sector else ""
                ep = sig.get("entry_price") or 0.0
                sl = sig.get("stop_loss") or 0.0
                tp = sig.get("take_profit") or 0.0
                attrs = sig.get("attrs") or {}
                reason = sig.get("reason", "")
                tp_str = f"  止盈: ${tp:.2f}" if tp > 0 else ""
                vix_warn = ""
                if strat_key == "n2m3_signal" and not attrs.get("vix_ok", True):
                    vix_warn = f"  [⚠ VIX={attrs.get('vix',0):.0f}>19]"
                consec = sig.get("consecutive_days", 1)
                consec_tag = "  🆕新进" if consec == 1 else f"  ⏱连续第{consec}天"
                lines.append(f"  [{label}] {symbol}{sector_tag}  入场: ${ep:.2f}  止损: ${sl:.2f}{tp_str}{vix_warn}{consec_tag}")
                if attrs:
                    attr_str = (
                        f"趋势龄={attrs.get('trend_age','?')}d  "
                        f"RSI={attrs.get('rsi14','?')}  "
                        f"52W=-{attrs.get('pct_52w','?')}%  "
                        f"量比={attrs.get('vol_ratio','?')}x  "
                        f"VIX={attrs.get('vix','?')}"
                    )
                    lines.append(f"       属性: {attr_str}")
                if reason:
                    lines.append(f"       {reason}")
                # 每个策略都有对应的 signal_analysis 数据
                if strat_key == "j2_signal":
                    s_row   = self._j2_stock_stats.get(symbol)
                    sec_row = self._j2_sector_stats.get(sector) if sector else None
                    stat_tag = "J2"
                else:
                    s_row   = self._stock_stats.get(symbol)
                    sec_row = self._sector_stats.get(sector) if sector else None
                    stat_tag = "N2M3"
                if s_row:
                    lines.append(f"       股票回测({stat_tag}): {_fmt_stock_stats(s_row)}")
                if sec_row:
                    lines.append(f"       板块回测: {_fmt_sector_stats(sec_row, sector)}")

        lines.append("")
        lines.append("=" * 60)
        return "\n".join(lines)

    def _generate_html(
        self, date, equity_snapshot, action_items, candidates,
        open_positions, dynamic_discoveries, market_regime,
        retrospective_items=None,
        strategy_signals=None,
        market_pulse=None,
        hypo_trades=None,
        hypo_closed_today=None,
    ):
        """生成 HTML 报告文件"""
        html = self._build_html(
            date, equity_snapshot, action_items, candidates,
            open_positions, dynamic_discoveries, market_regime,
            retrospective_items=retrospective_items,
            strategy_signals=strategy_signals,
            market_pulse=market_pulse,
            hypo_trades=hypo_trades,
            hypo_closed_today=hypo_closed_today,
        )
        filename = self.output_dir / f"advisory_{date}.html"
        with open(filename, "w", encoding="utf-8") as f:
            f.write(html)
        logger.info(f"[DailyReport] HTML 报告已生成: {filename}")

    def _build_html(
        self, date, equity_snapshot, action_items, candidates,
        open_positions, dynamic_discoveries, market_regime,
        retrospective_items=None,
        strategy_signals=None,
        market_pulse=None,
        hypo_trades=None,
        hypo_closed_today=None,
    ) -> str:
        total = equity_snapshot.get("total_equity", 0)
        cash = equity_snapshot.get("cash", 0)
        unrealized = equity_snapshot.get("unrealized_pnl", 0)
        realized = equity_snapshot.get("realized_pnl", 0)

        # ── Market Pulse HTML 横幅 ─────────────────────────────────────────
        pulse_html = ""
        if market_pulse is not None:
            p = market_pulse
            trigger_rows = ""
            for t in p.red_triggers:
                trigger_rows += f'<li style="color:#e74c3c">🔴 {t}</li>'
            for t in p.yellow_triggers:
                trigger_rows += f'<li style="color:#e67e22">🟡 {t}</li>'
            if not p.red_triggers and not p.yellow_triggers:
                trigger_rows = '<li style="color:#27ae60">无异常触发</li>'

            spy_sma50_color  = "#27ae60" if p.spy_vs_sma50_pct  >= 0 else "#e74c3c"
            spy_sma200_color = "#27ae60" if p.spy_vs_sma200_pct >= 0 else "#e74c3c"
            qqq_row = ""
            if p.qqq_close > 0:
                qc50  = "#27ae60" if p.qqq_vs_sma50_pct  >= 0 else "#e74c3c"
                qc200 = "#27ae60" if p.qqq_vs_sma200_pct >= 0 else "#e74c3c"
                q5d_color = "#27ae60" if p.qqq_5d_return >= 0 else "#e74c3c"
                qqq_sma200_str = (
                    f'{p.qqq_sma200:.2f} ({p.qqq_vs_sma200_pct:+.1%})'
                    if p.qqq_sma200 > 0 else "—"
                )
                qqq_5d_str = f'{p.qqq_5d_return:+.1%}' if p.qqq_5d_return != 0 else "—"
                qqq_row = (
                    f'<tr>'
                    f'<td style="padding:5px 8px"><b>QQQ</b></td>'
                    f'<td style="padding:5px 8px">{p.qqq_close:.2f}</td>'
                    f'<td style="padding:5px 8px; color:{qc50}">{p.qqq_sma50:.2f} ({p.qqq_vs_sma50_pct:+.1%})</td>'
                    f'<td style="padding:5px 8px; color:{qc200}">{qqq_sma200_str}</td>'
                    f'<td style="padding:5px 8px; color:{q5d_color}">{qqq_5d_str}</td>'
                    f'<td style="padding:5px 8px">—</td>'
                    f'</tr>'
                )
            vix_sma_color = "#e74c3c" if p.vix_vs_sma20_pct > 0.3 else (
                "#e67e22" if p.vix_vs_sma20_pct > 0 else "#27ae60"
            )

            pulse_html = f"""
<div style="border:2px solid {p.signal_border}; border-radius:8px; overflow:hidden; margin-bottom:20px;">
  <div style="background:{p.signal_header_bg}; padding:12px 20px; display:flex; align-items:center; gap:12px;">
    <span style="font-size:2em">{p.signal_emoji}</span>
    <div>
      <div style="font-size:1.4em; font-weight:bold; color:white">
        Market Pulse — {p.signal} ({p.signal_cn})
      </div>
      <div style="color:rgba(255,255,255,0.85); font-size:0.9em">{p.advisory_text}</div>
    </div>
  </div>
  <div style="background:{p.signal_body_bg}; padding:16px 20px;">
    <table style="width:100%; border-collapse:collapse; background:transparent; box-shadow:none;">
      <tr>
        <td style="padding:6px 8px; font-weight:bold; color:#555; background:rgba(0,0,0,0.07); text-align:left">标的</td>
        <td style="padding:6px 8px; font-weight:bold; color:#555; background:rgba(0,0,0,0.07)">收盘</td>
        <td style="padding:6px 8px; font-weight:bold; color:#555; background:rgba(0,0,0,0.07)">vs SMA50</td>
        <td style="padding:6px 8px; font-weight:bold; color:#555; background:rgba(0,0,0,0.07)">vs SMA200</td>
        <td style="padding:6px 8px; font-weight:bold; color:#555; background:rgba(0,0,0,0.07)">5日涨跌</td>
        <td style="padding:6px 8px; font-weight:bold; color:#555; background:rgba(0,0,0,0.07)">波动率/VIX</td>
      </tr>
      <tr>
        <td style="padding:5px 8px"><b>SPY</b></td>
        <td style="padding:5px 8px">{p.spy_close:.2f}</td>
        <td style="padding:5px 8px; color:{spy_sma50_color}">{p.spy_sma50:.2f} ({p.spy_vs_sma50_pct:+.1%})</td>
        <td style="padding:5px 8px; color:{spy_sma200_color}">{p.spy_sma200:.2f} ({p.spy_vs_sma200_pct:+.1%})</td>
        <td style="padding:5px 8px; color:{"#27ae60" if p.spy_5d_return >= 0 else "#e74c3c"}">{p.spy_5d_return:+.1%}</td>
        <td style="padding:5px 8px">HV30={p.spy_hv30:.1%}</td>
      </tr>
      {qqq_row}
      <tr>
        <td style="padding:5px 8px"><b>VIX</b></td>
        <td style="padding:5px 8px; color:{"#e74c3c" if p.vix_close > 25 else ("#e67e22" if p.vix_close > 20 else "#27ae60")}">{p.vix_close:.2f}</td>
        <td colspan="3" style="padding:5px 8px; color:{vix_sma_color}">
          SMA20={p.vix_sma20:.2f} ({p.vix_vs_sma20_pct:+.1%})</td>
        <td></td>
      </tr>
    </table>
    <ul style="margin:10px 0 0 0; padding-left:20px; font-size:0.9em">
      {trigger_rows}
    </ul>
  </div>
</div>
"""
        # Build action items HTML
        action_html = ""
        if action_items:
            for item in action_items:
                action_html += (
                    f'<tr><td>{item.get("symbol","")}</td>'
                    f'<td>{item.get("action","")}</td>'
                    f'<td>{item.get("reason","")}</td></tr>\n'
                )
        else:
            action_html = '<tr><td colspan="3">无需操作</td></tr>'

        # Task 4: Build retrospective HTML
        _RETRO_ROW_STYLE = {
            "VALID":    "background:#d5f5e3",           # 绿
            "CAUTION":  "background:#fadbd8",           # 红
            "MISSED":   "background:#e8daef",           # 紫
            "STOPPED":  "background:#fdebd0",
            "WEAKENED": "background:#fdfefe",
            "FLIPPED":  "background:#d6eaf8",
            "ENTERED":  "background:#d6eaf8",
        }
        _RETRO_ICON_STYLE = {
            "VALID":   "color:#1e8449;font-weight:bold",
            "CAUTION": "color:#c0392b;font-weight:bold",
            "MISSED":  "color:#7d3c98;font-weight:bold",
        }
        retro_html = ""
        if retrospective_items:
            _ICONS = {"VALID": "✓", "CAUTION": "~", "MISSED": "⚠", "STOPPED": "⚠",
                      "WEAKENED": "✗", "FLIPPED": "⚡", "ENTERED": "●"}
            for item in list(retrospective_items)[:30]:
                icon = _ICONS.get(item.status, "?")
                pct_str = f"{item.price_change_pct:+.1f}%"
                row_style = _RETRO_ROW_STYLE.get(item.status, "")
                icon_style = _RETRO_ICON_STYLE.get(item.status, "")
                try:
                    _dt = datetime.strptime(item.prior_date, "%Y-%m-%d")
                    date_label = f"{_dt.month}月{_dt.day}日"
                except Exception:
                    date_label = item.prior_date
                retro_html += (
                    f'<tr style="{row_style}">'
                    f'<td><span style="{icon_style}">{icon} {item.status}</span></td>'
                    f'<td>{item.symbol}</td>'
                    f'<td>{date_label}</td>'
                    f'<td>${item.prior_entry:.2f}→${item.today_price:.2f}</td>'
                    f'<td>{pct_str}</td>'
                    f'<td>{item.verdict}</td></tr>\n'
                )
        else:
            retro_html = '<tr><td colspan="6">（无未解决候选）</td></tr>'

        # Task 5: Build candidates HTML with reasons column
        _ABBR = {
            "trend_momentum": "TM", "high52w_breakout": "H52W",
            "mean_reversion": "MR", "fundamental_tech": "FT",
        }
        candidates_html = ""
        if candidates:
            for c in candidates:
                conflict_mark = " ⚠冲突" if c.get("conflict") else ""
                if c.get("entry_price"):
                    entry = f'${c["entry_price"]:.2f}'
                    if c.get("trigger_price"):
                        entry += f'<br><small style="color:#888">触发(BB下轨): ${c["trigger_price"]:.2f}</small>'
                else:
                    entry = "-"
                sl = f'${c["stop_loss"]:.2f}' if c.get("stop_loss") else "-"
                tp = f'${c["take_profit"]:.2f}' if c.get("take_profit") else "-"
                label = c.get("label", "")
                details = c.get("strategy_details", {})
                reasons_parts = []
                for strat_name, d in details.items():
                    if d.get("signal") == "BUY":
                        abbr = _ABBR.get(strat_name, strat_name)
                        reason = d.get("reason", "")
                        reason_str = f": {reason}" if reason else ""
                        reasons_parts.append(f"{abbr}({d['score']:.0f}) BUY{reason_str}")
                reasons_html = "<br>".join(reasons_parts) if reasons_parts else "-"
                consec = c.get("consecutive_days", 1)
                if consec == 1:
                    consec_html = '<span style="color:#27ae60;font-weight:bold">🆕 新进</span>'
                else:
                    color = "#e67e22" if consec >= 3 else "#2980b9"
                    consec_html = f'<span style="color:{color}">⏱ 第{consec}天</span>'
                sector_html = c.get("sector", "") or "-"
                candidates_html += (
                    f'<tr><td>{c.get("symbol","")}</td>'
                    f'<td>{sector_html}</td>'
                    f'<td>{c.get("composite_score",0):.0f}</td>'
                    f'<td>{c.get("primary_signal","")}{conflict_mark}</td>'
                    f'<td>{label}</td>'
                    f'<td>{consec_html}</td>'
                    f'<td>{reasons_html}</td>'
                    f'<td>{entry}</td><td>{sl}</td><td>{tp}</td>'
                    f'</tr>\n'
                )
        else:
            candidates_html = '<tr><td colspan="10">无新候选</td></tr>'

        # Build positions HTML
        positions_html = ""
        if open_positions:
            for pos in open_positions:
                entry = pos.get("entry_price", 0)
                current = pos.get("current_price", entry)
                pnl_pct = (current / entry - 1) * 100 if entry else 0
                positions_html += (
                    f'<tr><td>{pos.get("symbol","")}</td>'
                    f'<td>{pos.get("shares",0)}</td>'
                    f'<td>${entry:.2f}</td>'
                    f'<td>${current:.2f}</td>'
                    f'<td class="{"positive" if pnl_pct >= 0 else "negative"}">'
                    f'{pnl_pct:+.1f}%</td></tr>\n'
                )
        else:
            positions_html = '<tr><td colspan="5">无持仓</td></tr>'

        # Build hypo_trades HTML — 今日出库 + 持仓中两个子区域
        _EXIT_STYLE = {
            "PROFIT":  ('<span style="color:#27ae60;font-weight:bold">✓ 止盈</span>', "#d5f5e3"),
            "STOP":    ('<span style="color:#e74c3c;font-weight:bold">✗ 止损</span>', "#fadbd8"),
            "EXPIRED": ('<span style="color:#e67e22">⏰ 超时</span>',                "#fef9e7"),
        }
        closed_today_rows = ""
        for t in (hypo_closed_today or []):
            ep  = t.get("entry_price", 0)
            xp  = t.get("exit_price", 0)
            rm  = t.get("r_multiple", 0.0) or 0.0
            days = t.get("holding_days", 0)
            pct  = (xp / ep - 1) * 100 if ep else 0.0
            xr   = t.get("exit_reason", "")
            reason_html, row_bg = _EXIT_STYLE.get(xr, ("?", "#fff"))
            pct_color = "#27ae60" if pct >= 0 else "#e74c3c"
            r_color   = "#27ae60" if rm >= 0 else "#e74c3c"
            try:
                from datetime import datetime as _dt2
                ed = _dt2.strptime(t.get("entry_date", ""), "%Y-%m-%d")
                entry_label = f"{ed.month}/{ed.day}"
            except Exception:
                entry_label = t.get("entry_date", "")
            closed_today_rows += (
                f'<tr style="background:{row_bg}">'
                f'<td><b>{t.get("symbol","")}</b></td>'
                f'<td style="font-size:0.85em;color:#555">{t.get("sector","") or "-"}</td>'
                f'<td>{entry_label}（{days}天）</td>'
                f'<td>${ep:.2f}</td>'
                f'<td>{reason_html}</td>'
                f'<td>${xp:.2f}</td>'
                f'<td style="color:{pct_color}">{pct:+.1f}%</td>'
                f'<td style="color:{r_color};font-weight:bold">{rm:+.2f}R</td>'
                f'<td style="font-size:0.85em">{t.get("label","") or "-"}</td>'
                f'</tr>\n'
            )

        hypo_html = ""
        if hypo_trades:
            for t in (hypo_trades or []):
                ep = t.get("entry_price", 0)
                sl = t.get("stop_loss", 0)
                tp = t.get("take_profit", 0)
                cur = t.get("current_price", ep)
                upct = t.get("unrealized_pct", 0.0)
                ur = t.get("unrealized_r", 0.0)
                days = t.get("holding_days", 0)
                upct_class = "positive" if upct >= 0 else "negative"
                r_color = "#27ae60" if ur >= 0 else "#e74c3c"
                try:
                    from datetime import datetime as _dt
                    ed = _dt.strptime(t["entry_date"], "%Y-%m-%d")
                    entry_label = f"{ed.month}/{ed.day}"
                except Exception:
                    entry_label = t.get("entry_date", "")
                hypo_html += (
                    f'<tr>'
                    f'<td><b>{t.get("symbol","")}</b></td>'
                    f'<td style="font-size:0.85em;color:#555">{t.get("sector","") or "-"}</td>'
                    f'<td>{entry_label}（{days}天）</td>'
                    f'<td>${ep:.2f}</td>'
                    f'<td>${cur:.2f}</td>'
                    f'<td class="{upct_class}">{upct:+.1f}%</td>'
                    f'<td style="color:{r_color};font-weight:bold">{ur:+.2f}R</td>'
                    f'<td>${sl:.2f}</td>'
                    f'<td>${tp:.2f}</td>'
                    f'<td style="font-size:0.85em">{t.get("label","")}</td>'
                    f'</tr>\n'
                )
        if not hypo_html:
            hypo_html = '<tr><td colspan="10">（暂无假设持仓）</td></tr>'

        # 今日出库 HTML 区域（预计算，避免模板中嵌套 f-string）
        n_closed_today = len(hypo_closed_today or [])
        hypo_closed_today_html = (
            f'<h3 style="color:#c0392b;margin:12px 0 4px">今日出库（{n_closed_today} 笔）</h3>\n'
            f'<table>\n'
            f'<tr><th>股票</th><th>行业</th><th>入场日（持仓天数）</th><th>入场价</th>'
            f'<th>结果</th><th>出场价</th><th>涨跌幅</th><th>R值</th><th>标签</th></tr>\n'
            + (closed_today_rows or '<tr><td colspan="9">今日无出库</td></tr>\n')
            + '</table>\n'
        )

        # Build discoveries HTML
        discoveries_html = ""
        if dynamic_discoveries:
            for d in dynamic_discoveries[:10]:
                discoveries_html += (
                    f'<tr><td>{d.get("symbol","")}</td>'
                    f'<td>{d.get("reason","")}</td></tr>\n'
                )
        else:
            discoveries_html = '<tr><td colspan="2">无发现</td></tr>'

        # Build strategy signals HTML — 三个独立小节
        _STRAT_COLOR = {
            "n5m3_signal": "#1a5276",
            "n2m3_signal": "#1e8449",
            "j2_signal":   "#7d6608",
        }
        from collections import defaultdict as _dd2
        _sigs_by_strat_html: dict = _dd2(list)
        for _s in (strategy_signals or []):
            _sigs_by_strat_html[_s.get("strategy", "")].append(_s)

        _SCAN_ORDER_HTML = ["j2_signal", "n2m3_signal", "n5m3_signal"]
        signals_sections_html = ""
        for strat_key in _SCAN_ORDER_HTML:
            meta = _STRATEGY_META.get(strat_key, {})
            label    = meta.get("label", strat_key)
            desc     = meta.get("desc", "")
            sharpe   = meta.get("sharpe")
            mdd      = meta.get("mdd")
            wr       = meta.get("win_rate")
            trades   = meta.get("trades")
            rr       = meta.get("rr", "")
            pool     = meta.get("pool", "")
            color    = _STRAT_COLOR.get(strat_key, "#333")

            bt_parts = []
            if sharpe is not None:
                bt_parts.append(f"Sharpe {sharpe:.2f}")
            if mdd is not None:
                bt_parts.append(f"MDD {mdd:.1f}%")
            if wr is not None:
                bt_parts.append(f"胜率 {wr:.1f}%")
            if trades is not None:
                bt_parts.append(f"交易{trades}笔")
            if rr:
                bt_parts.append(f"出场 {rr}")
            if pool:
                bt_parts.append(f"{pool} 2021-2026")
            bt_str = " &nbsp;|&nbsp; ".join(bt_parts)

            has_nd_stats = True   # 所有三个策略都有 signal_analysis 数据
            sigs = _sigs_by_strat_html.get(strat_key, [])
            rows = ""
            if sigs:
                for sig in sigs:
                    ep     = sig.get("entry_price") or 0.0
                    sl_v   = sig.get("stop_loss") or 0.0
                    tp     = sig.get("take_profit") or 0.0
                    attrs  = sig.get("attrs") or {}
                    tp_str_h = f"${tp:.2f}" if tp > 0 else "-"
                    trend_age = attrs.get("trend_age", "-")
                    rsi14_v   = attrs.get("rsi14", "-")
                    pct_52w_v = attrs.get("pct_52w", "-")
                    vix_v     = attrs.get("vix", "-")
                    vix_ok    = attrs.get("vix_ok", True)
                    vix_cell  = (
                        f'<span style="color:#e74c3c;font-weight:bold">{vix_v}⚠</span>'
                        if not vix_ok else str(vix_v)
                    )
                    sector_v  = sig.get("sector", "") or ""
                    sym_v     = sig.get("symbol", "")

                    # per-stock & per-sector backtest stats（三个策略都支持）
                    if strat_key == "j2_signal":
                        _stock_dict  = self._j2_stock_stats
                        _sector_dict = self._j2_sector_stats
                        _stat_tag    = "J2"
                    else:
                        _stock_dict  = self._stock_stats
                        _sector_dict = self._sector_stats
                        _stat_tag    = "N2M3"

                    stock_cell = ""
                    sector_cell = sector_v or "-"
                    s_row = _stock_dict.get(sym_v)
                    if s_row:
                        try:
                            sn       = int(float(s_row.get("n", 0)))
                            swr      = float(s_row.get("win_rate", 0)) * 100
                            savg_r   = float(s_row.get("avg_r", 0))
                            shold    = float(s_row.get("avg_hold_days", 0))
                            sdwr     = float(s_row.get("win_rate_delta", 0)) * 100
                            sdr      = float(s_row.get("avg_r_delta", 0))
                            slabel   = s_row.get("label", "")
                            lcolor   = "#27ae60" if slabel == "ALPHA" else ("#e74c3c" if slabel == "BELOW" else "#555")
                            ltag     = f'<b style="color:{lcolor}">★{slabel}</b> ' if slabel in ("ALPHA","BELOW") else ""
                            stock_cell = (
                                f'{ltag}{sn}笔 胜率{swr:.0f}% 均R={savg_r:.2f} 持仓{shold:.0f}d'
                                f'<br><small style="color:#888">vs基线 胜率{sdwr:+.0f}pp 均R{sdr:+.2f}</small>'
                            )
                        except Exception:
                            pass
                    sec_row = _sector_dict.get(sector_v) if sector_v else None
                    if sec_row:
                        try:
                            xn    = int(float(sec_row.get("n", 0)))
                            xwr   = float(sec_row.get("win_rate", 0)) * 100
                            xavgr = float(sec_row.get("avg_r", 0))
                            xhold = float(sec_row.get("avg_hold_days", 0))
                            sector_cell = (
                                f'{sector_v or "-"}'
                                f'<br><small style="color:#888">{xn}笔 胜率{xwr:.0f}% 均R={xavgr:.2f} 持仓{xhold:.0f}d</small>'
                            )
                        except Exception:
                            pass

                    stock_td = f'<td style="font-size:0.85em">{stock_cell if stock_cell else "-"}</td>' if has_nd_stats else ""
                    consec_v = sig.get("consecutive_days", 1)
                    if consec_v == 1:
                        consec_html_v = '<span style="color:#27ae60;font-weight:bold">🆕 新进</span>'
                    else:
                        ccolor = "#e67e22" if consec_v >= 3 else "#2980b9"
                        consec_html_v = f'<span style="color:{ccolor}">⏱ 第{consec_v}天</span>'
                    rows += (
                        f'<tr>'
                        f'<td><b>{sym_v}</b></td>'
                        f'<td style="color:#555;font-size:0.85em">{sector_cell}</td>'
                        f'<td>${ep:.2f}</td><td>${sl_v:.2f}</td><td>{tp_str_h}</td>'
                        f'<td style="text-align:center">{trend_age}d</td>'
                        f'<td style="text-align:center">{rsi14_v}</td>'
                        f'<td style="text-align:center">-{pct_52w_v}%</td>'
                        f'<td style="text-align:center">{vix_cell}</td>'
                        f'<td style="text-align:center">{consec_html_v}</td>'
                        f'{stock_td}'
                        f'<td style="font-size:0.85em;color:#555">{sig.get("reason","")}</td>'
                        f'</tr>\n'
                    )
            else:
                rows = '<tr><td colspan="11" style="color:#999">无 BUY 信号</td></tr>'

            _th_tag = "J2" if strat_key == "j2_signal" else "N2M3"
            stock_th = f"<th>股票回测({_th_tag})</th>"
            signals_sections_html += f"""
<h3 style="color:{color};margin-top:24px;margin-bottom:4px">{label} — {desc}</h3>
<p style="font-size:0.82em;color:#666;margin:2px 0 6px 0">回测: {bt_str}</p>
<table>
<tr><th>股票</th><th>板块（板块回测）</th><th>入场价</th><th>止损</th><th>止盈</th><th>趋势龄</th><th>RSI14</th><th>52W距离</th><th>VIX</th><th>连续天数</th>{stock_th}<th>原因</th></tr>
{rows}
</table>
"""

        return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="UTF-8">
<title>Advisory Daily Report — {date}</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
       max-width: 1000px; margin: 0 auto; padding: 20px; background: #f5f5f5; }}
h1 {{ color: #1a1a2e; border-bottom: 2px solid #16213e; padding-bottom: 10px; }}
h2 {{ color: #16213e; margin-top: 30px; }}
table {{ width: 100%; border-collapse: collapse; margin: 10px 0; background: white;
         box-shadow: 0 1px 3px rgba(0,0,0,0.1); }}
th {{ background: #16213e; color: white; padding: 10px; text-align: left; }}
td {{ padding: 8px 10px; border-bottom: 1px solid #eee; }}
tr:hover {{ background: #f8f9fa; }}
.summary-box {{ display: flex; gap: 20px; flex-wrap: wrap; margin: 15px 0; }}
.stat {{ background: white; padding: 15px 20px; border-radius: 8px;
         box-shadow: 0 1px 3px rgba(0,0,0,0.1); min-width: 180px; }}
.stat-label {{ font-size: 0.85em; color: #666; }}
.stat-value {{ font-size: 1.4em; font-weight: bold; color: #1a1a2e; }}
.positive {{ color: #27ae60; }}
.negative {{ color: #e74c3c; }}
.regime {{ display: inline-block; padding: 4px 12px; border-radius: 4px;
           background: #e8e8e8; font-weight: bold; }}
</style>
</head>
<body>
<h1>Advisory Daily Report — {date}</h1>
<p>市场状态: <span class="regime">{_REGIME_CN.get(market_regime, market_regime)}</span></p>

{pulse_html}
<h2>账户概况</h2>
<div class="summary-box">
  <div class="stat"><div class="stat-label">总净值</div><div class="stat-value">${total:,.0f}</div></div>
  <div class="stat"><div class="stat-label">现金</div><div class="stat-value">${cash:,.0f}</div></div>
  <div class="stat"><div class="stat-label">未实现盈亏</div>
    <div class="stat-value {'positive' if unrealized >= 0 else 'negative'}">${unrealized:+,.0f}</div></div>
  <div class="stat"><div class="stat-label">已实现盈亏</div>
    <div class="stat-value {'positive' if realized >= 0 else 'negative'}">${realized:+,.0f}</div></div>
</div>

<h2>ACTION REQUIRED</h2>
<table>
<tr><th>股票</th><th>操作</th><th>原因</th></tr>
{action_html}
</table>

<h2>回顾反思 — 未买入候选追踪</h2>
<table>
<tr><th>状态</th><th>股票</th><th>推荐日期</th><th>推荐价→今日</th><th>变化</th><th>判断</th></tr>
{retro_html}
</table>

{"" if market_pulse is None or market_pulse.signal != "RED" else
'<div style="background:#fdedec;border:2px solid #e74c3c;border-radius:6px;padding:12px 18px;margin-bottom:10px;display:flex;align-items:center;gap:10px">'
'<span style="font-size:1.5em">⚠</span>'
'<div><b style="color:#c0392b">大盘 Market Pulse 🔴 RED — 建议暂停新开仓</b>'
'<br><span style="color:#555;font-size:0.9em">以下候选供参考，请结合大盘状态谨慎决策，不宜主动开新仓</span></div></div>'}
<h2>NEW CANDIDATES</h2>
<table>
<tr><th>股票</th><th>板块</th><th>综合分</th><th>信号</th><th>标签</th><th>连续天数</th><th>推荐理由</th><th>入场</th><th>止损</th><th>止盈</th></tr>
{candidates_html}
</table>

<h2>OPEN POSITIONS</h2>
<table>
<tr><th>股票</th><th>持仓</th><th>入场价</th><th>现价</th><th>盈亏%</th></tr>
{positions_html}
</table>

<h2>假设入场追踪 — Advisory 推荐虚拟绩效</h2>
<p style="font-size:0.85em;color:#666;margin:4px 0 8px">
  每次新进候选（第1天）自动建立假设入场记录，追踪止盈/止损结果，展示如实际按推荐价入场的虚拟表现。
</p>
{hypo_closed_today_html}
<h3 style="color:#16213e;margin:12px 0 4px">持仓中</h3>
<table>
<tr><th>股票</th><th>行业</th><th>入场日（持仓天数）</th><th>入场价</th><th>现价</th><th>盈亏%</th><th>当前R</th><th>止损</th><th>止盈</th><th>标签</th></tr>
{hypo_html}
</table>

<h2>动态发现</h2>
<table>
<tr><th>股票</th><th>原因</th></tr>
{discoveries_html}
</table>

<h2>策略信号扫描</h2>
{signals_sections_html}

<p style="color:#999; margin-top:30px; font-size:0.85em;">
  Generated at {datetime.now().strftime("%Y-%m-%d %H:%M:%S")} by cc_quant_advisory system
</p>
</body>
</html>"""
