"""量研飞书长连接 ChatOps 网桥（独立 Sidecar 进程，Mobile-First Card JSON 2.0）。

第一性原理统一抽象：
  - 渐进式披露（Progressive Disclosure）：锁屏摘要(summary) → 1行标题/徽标 → 双列核心KPI
    → 原生结构化表格 → 折叠抽屉(collapsible_panel) → 上下文2按钮，手机端一屏看完零折行。
  - 零 N+1 查询：100% 复用本机 `/api/protocol`（Keep-Alive 连接池），股票名称与收盘价由后端
    单次批量查询随 `paper.report` 返回，彻底消除 50+ 次串行 HTTP 请求。
  - 静默信噪比纪律：边沿触发告警（不重复刷屏）、盘后每日最多 1 条汇总、有单日 09:15 提醒。
  - 并发隔离：IO 池（4 线程）与本机 AI 修改串行队列（1 线程 Lane Queue）分离。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime
import http.client
import json
import logging
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit
import uuid
from zoneinfo import ZoneInfo

from core.credentials import get_key

_log = logging.getLogger("lianghua.feishu")
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_BACKEND_BASE = os.environ.get("LIANGHUA_BACKEND_URL", "http://127.0.0.1:8000").rstrip("/")
_ALERT_COOLDOWN_SEC = 1800.0
_POLL_PAPER_SEC = 30.0
_AI_TIMEOUT_SEC = 300.0
_SH_ZONE = ZoneInfo("Asia/Shanghai")

_STRATEGY_NAMES = {
    "multi_factor_dedup_12_ml_macro_quad_vol": "多因子宏观风控",
    "multi_factor (dedup_12_ml · macro_quad_vol)": "多因子宏观风控",
    "multi_factor_dedup_12_ml": "多因子精简版",
    "multi_factor (dedup_12_ml)": "多因子精简版",
    "multi_factor": "多因子动态引擎",
    "alpha158_dynamic_ridge": "Alpha158 岭回归",
    "adaptive_rank": "极值价量自适应",
}

_IM_CMD_ALIASES = {
    **dict.fromkeys(("/status", "状态", "中控台"), "status"),
    **dict.fromkeys(("/paper", "实盘", "持仓"), "paper"),
    **dict.fromkeys(("/arena", "模拟盘", "模拟实盘", "赛马"), "arena"),
    **dict.fromkeys(("/plan", "计划", "明天", "明日计划", "买什么"), "plan"),
    **dict.fromkeys(("/strategies", "/strategy", "策略", "新策略"), "strategies"),
}


# ---------------------------------------------------------------------------
# 1. Local Protocol Client (stdlib http.client, zero collection-lib coupling)
# ---------------------------------------------------------------------------
def _post_json(url: str, payload: dict, *, headers: dict | None = None, timeout: float = 15.0) -> object:
    parts = urlsplit(url)
    conn_cls = http.client.HTTPSConnection if parts.scheme == "https" else http.client.HTTPConnection
    path = parts.path + (f"?{parts.query}" if parts.query else "")
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req_headers = {"Content-Type": "application/json", "Content-Length": str(len(body))}
    if headers:
        req_headers.update(headers)
    conn = conn_cls(parts.hostname, parts.port, timeout=timeout)
    try:
        conn.request("POST", path, body=body, headers=req_headers)
        resp = conn.getresponse()
        raw = resp.read()
        if resp.status >= 400:
            raise RuntimeError(f"HTTP {resp.status}: {raw.decode('utf-8', 'replace')[:200]}")
        return json.loads(raw.decode("utf-8"))
    finally:
        conn.close()


class LianghuaClient:
    def __init__(self, base_url: str = _BACKEND_BASE):
        self.base_url = base_url.rstrip("/")

    def call(self, operation: str, data: dict | None = None, *, timeout: float = 15.0) -> dict:
        msgs = _post_json(
            f"{self.base_url}/api/protocol",
            {
                "request_id": f"feishu-{uuid.uuid4().hex[:12]}",
                "operation": operation,
                "schema": f"urn:lianghua:ui:input:{operation}:v1",
                "data": data or {},
            },
            timeout=timeout,
        )
        if not msgs or msgs[0].get("kind") == "problem":
            detail = (msgs[0].get("data") or {}).get("detail") if msgs else "empty response"
            raise RuntimeError(f"{operation} failed: {detail}")
        return msgs[0].get("data") or {}

    def console_snapshot(self, timeout: float = 8.0) -> dict:
        return self.call("system.console", {}, timeout=timeout)

    def paper_report(self, ledger_id: str | None = None, *, timeout: float = 10.0) -> dict:
        return self.call("paper.report", {"ledger_id": ledger_id} if ledger_id else {}, timeout=timeout)

    def paper_select(self, payload: dict, *, timeout: float = 15.0) -> dict:
        return self.call("paper.select", payload, timeout=timeout)

    def research_runs(self, limit: int = 8, timeout: float = 12.0) -> dict:
        return self.call("research.runs", {"limit": limit}, timeout=timeout)

    def paper_reconcile(self, dry_run: bool = True, timeout: float = 30.0) -> dict:
        return self.call("paper.reconcile", {"dry_run": dry_run}, timeout=timeout)


# ---------------------------------------------------------------------------
# 2. Declarative Feishu Card JSON 2.0 Primitives (Mobile-First)
# ---------------------------------------------------------------------------
def _pretty(raw: str | None) -> str:
    text = str(raw or "").strip()
    if not text:
        return "—"
    return _STRATEGY_NAMES.get(text) or _STRATEGY_NAMES.get(text.rsplit(".", 1)[-1]) or text.rsplit(".", 1)[-1][:16]


def _code6(sym: str) -> str:
    return str(sym or "").split(".")[-1]


def _sym_meta(sym: str, symbols: dict[str, dict] | None) -> dict:
    return (symbols or {}).get(sym) or (symbols or {}).get(_code6(sym)) or {}


def _fmt_stock(sym: str, symbols: dict[str, dict] | None = None) -> str:
    name = str(_sym_meta(sym, symbols).get("name") or "").strip()
    code = _code6(sym)
    return f"**{name}** {code}" if name else code


def _stock_cell(sym: str, symbols: dict[str, dict] | None = None) -> str:
    name = str(_sym_meta(sym, symbols).get("name") or "").strip()
    code = _code6(sym)
    return f"**{name}**\n<font color='grey'>{code}</font>" if name else f"**{code}**"


def _fmt_cny(amount: float | None) -> str:
    if not isinstance(amount, (int, float)) or amount <= 0:
        return ""
    return f"¥{amount / 10000:.1f}万" if amount >= 10000 else f"¥{amount:,.0f}"


def _color_pct(val: float | None, *, bold: bool = False) -> str:
    if not isinstance(val, (int, float)):
        return "—"
    s = f"**{val * 100:+.2f}%**" if bold else f"{val * 100:+.2f}%"
    if val > 1e-6:
        return f"<font color='red'>{s}</font>"
    return f"<font color='green'>{s}</font>" if val < -1e-6 else s


def _split_orders(orders: list[dict]) -> tuple[list[dict], list[dict]]:
    buys = [o for o in orders if str(o.get("side") or "").lower() == "buy"]
    sells = [o for o in orders if str(o.get("side") or "").lower() == "sell"]
    return buys, sells


def _kpi_pair(left: tuple[str, str, str], right: tuple[str, str, str]) -> dict:
    """Side-by-side 2-column shaded KPI bar that stays horizontal on mobile."""
    return {
        "tag": "column_set", "flex_mode": "none", "background_style": "grey", "horizontal_spacing": "12px",
        "columns": [
            {
                "tag": "column", "width": "weighted", "weight": 1, "vertical_align": "top",
                "elements": [{"tag": "markdown", "content": (
                    f"<font color='grey'>{lbl}</font>\n**{val}**" + (f"\n<font color='grey'>{sub}</font>" if sub else "")
                )}],
            }
            for lbl, val, sub in (left, right)
        ],
    }


def _table(columns: list[tuple[str, str, str]], rows: list[dict], *, page_size: int = 10) -> dict:
    return {
        "tag": "table", "page_size": max(1, min(page_size, len(rows) or 1)), "row_height": "low",
        "header_style": {"text_align": "left", "text_size": "notation", "background_style": "grey", "bold": True},
        "columns": [{"name": k, "display_name": title, "width": "auto", "data_type": dtype} for k, title, dtype in columns],
        "rows": rows,
    }


def _drawer(title_md: str, content_md: str, *, expanded: bool = False) -> dict:
    return {
        "tag": "collapsible_panel", "expanded": expanded, "background_color": "grey",
        "header": {"title": {"tag": "markdown", "content": title_md}, "vertical_align": "center"},
        "elements": [{"tag": "markdown", "content": content_md}],
    }


def _btn_row(buttons: list[tuple[str, dict, str]]) -> dict:
    """Equal-width mobile button row (2 buttons max = 50% width each, never truncates)."""
    return {
        "tag": "column_set", "flex_mode": "none", "horizontal_spacing": "8px",
        "columns": [
            {
                "tag": "column", "width": "weighted", "weight": 1,
                "elements": [{
                    "tag": "button", "text": {"tag": "plain_text", "content": label},
                    "type": btype, "size": "small", "width": "fill",
                    "behaviors": [{"type": "callback", "value": val}],
                }],
            }
            for label, val, btype in buttons
        ],
    }


def _orders_table(orders: list[dict], *, weights: dict | None = None, symbols: dict[str, dict] | None = None) -> dict:
    rows = []
    for o in orders:
        sym, shares = str(o.get("symbol") or ""), int(o.get("shares") or 0)
        is_buy = str(o.get("side") or "").lower() == "buy"
        px = o.get("price") or _sym_meta(sym, symbols).get("price")
        est = _fmt_cny(float(px) * shares) if isinstance(px, (int, float)) and px > 0 and shares > 0 else ""
        w = (weights or {}).get(sym)
        sub = f"{est} · {w * 100:.0f}%" if (est and isinstance(w, (int, float)) and w > 0 and is_buy) else est
        rows.append({
            "side": "<font color='red'>**买入**</font>" if is_buy else "<font color='green'>**卖出**</font>",
            "stock": _stock_cell(sym, symbols),
            "qty": f"**{shares:,}股**\n<font color='grey'>{sub}</font>" if sub else f"**{shares:,}股**",
        })
    return _table([("side", "方向", "lark_md"), ("stock", "股票", "lark_md"), ("qty", "股数 / 金额", "lark_md")], rows, page_size=15)


def _fmt_order_line(order: dict, symbols: dict[str, dict] | None = None) -> str:
    sym, shares = str(order.get("symbol") or ""), int(order.get("shares") or 0)
    is_buy = str(order.get("side") or "").lower() == "buy"
    px = order.get("price") or _sym_meta(sym, symbols).get("price")
    est = _fmt_cny(float(px) * shares) if isinstance(px, (int, float)) and px > 0 and shares > 0 else ""
    return f"{'🔴' if is_buy else '🟢'} {_fmt_stock(sym, symbols)}　{'买' if is_buy else '卖'} {shares:,}股{f' · {est}' if est else ''}"


def _arena_order_drawers(arenas: list[dict], syms: dict[str, dict], *, expand_first: bool, prefix: str = "🧪") -> tuple[list[dict], str]:
    drawers, next_day = [], ""
    for a in arenas[:6]:
        ap = a.get("plan") if isinstance(a.get("plan"), dict) else None
        orders = (ap.get("orders") or []) if ap else []
        if not orders:
            continue
        next_day = str(ap.get("next_session") or next_day)
        buys, sells = _split_orders(orders)
        drawers.append(_drawer(
            f"{prefix} **{_pretty(a.get('label') or a.get('arena_id'))}**（买{len(buys)} / 卖{len(sells)}）",
            "\n".join(_fmt_order_line(o, syms) for o in [*buys, *sells]),
            expanded=(expand_first and not drawers),
        ))
    return drawers, next_day


def _ai_repair_form(context_summary: str, default_engine: str = "antigravity") -> dict:
    return {
        "tag": "form", "name": "ai_repair_form",
        "elements": [
            {
                "tag": "input", "name": "instruction", "max_length": 800, "width": "fill",
                "placeholder": {"tag": "plain_text", "content": "输入指令给本机 Antigravity（/claude 或 /codex 切换）…"},
            },
            {
                "tag": "button", "name": "submit_repair", "type": "primary", "size": "small", "width": "fill",
                "form_action_type": "submit",
                "text": {"tag": "plain_text", "content": f"派发给 {default_engine.title()} 处理"},
                "behaviors": [{"type": "callback", "value": {
                    "cmd": "ai_dispatch", "engine": default_engine, "context": context_summary[:400],
                }}],
            },
        ],
    }


def build_card(
    title: str, template: str, markdown_body: str = "", *,
    subtitle: str | None = None, tag: tuple[str, str] | None = None, summary: str | None = None,
    actions: list[list[tuple[str, dict, str]]] | None = None, include_actions: bool = True,
    repair_context: str | None = None, footer_note: str | None = None, extra_elements: list[dict] | None = None,
) -> dict:
    """Single declarative Feishu Card JSON 2.0 renderer (width_mode=fill + lock-screen summary)."""
    elements: list[dict] = list(extra_elements or ())
    if markdown_body:
        elements.append({"tag": "markdown", "content": markdown_body})
    if include_actions:
        rows = actions if actions is not None else [[("交易清单", {"cmd": "plan"}, "primary"), ("模拟赛马", {"cmd": "arena"}, "default")]]
        if rows:
            elements.extend([{"tag": "hr"}, *(_btn_row(r) for r in rows)])
    if repair_context is not None:
        elements.append(_ai_repair_form(repair_context))
    if footer_note:
        elements.append({"tag": "markdown", "content": f"<font color='grey'>{footer_note}</font>"})
    header: dict = {"template": template, "title": {"tag": "plain_text", "content": title}}
    if subtitle:
        header["subtitle"] = {"tag": "plain_text", "content": subtitle}
    if tag:
        header["text_tag_list"] = [{"tag": "text_tag", "text": {"tag": "plain_text", "content": tag[0]}, "color": tag[1]}]
    cfg: dict = {"update_multi": True, "width_mode": "fill"}
    if summary:
        cfg["summary"] = {"content": summary[:100]}
    return {"schema": "2.0", "config": cfg, "header": header, "body": {"elements": elements}}


# ---------------------------------------------------------------------------
# 3. Thin Card Data Mappers (One Responsibility Per Card)
# ---------------------------------------------------------------------------
def build_status_card(snapshot: dict) -> dict:
    modules = snapshot.get("modules") or []
    icon = {"ok": "🟢", "idle": "⚪", "warn": "🟡", "error": "🔴"}
    lines, errors = [], []
    for mod in modules:
        lvl = str(mod.get("level") or "idle")
        lines.append(f"{icon.get(lvl, '⚪')} **{mod.get('label', mod.get('key'))}**　<font color='grey'>{mod.get('summary', '—')}</font>")
        for fact in mod.get("facts") or []:
            if fact.get("label") in ("异常原因", "阻塞", "待补日线") and fact.get("value"):
                val = str(fact["value"])[:100]
                lines.append(f"<font color='grey'>· {fact['label']}：{val}</font>")
                if lvl == "error":
                    errors.append(f"{mod.get('label')}: {val}")
    has_err, has_warn = any(m.get("level") == "error" for m in modules), any(m.get("level") == "warn" for m in modules)
    tpl, badge = ("red", ("异常", "red")) if has_err else (("orange", ("需关注", "orange")) if has_warn else ("green", ("正常", "green")))
    return build_card(
        "量研中控台", tpl, "\n".join(lines) or "暂无状态", subtitle=datetime.now().strftime("%m-%d %H:%M"),
        tag=badge, summary=f"中控台：{badge[0]}" + (f" · {errors[0][:40]}" if errors else ""),
        actions=[
            [("交易清单", {"cmd": "plan"}, "primary"), ("模拟赛马", {"cmd": "arena"}, "default")],
            [("实盘持仓", {"cmd": "paper"}, "default"), ("刷新状态", {"cmd": "status"}, "default")],
        ],
        repair_context="; ".join(errors) if errors else "常规巡检/运维指令",
    )


def build_trade_card(
    trade_date: str, trades: list[dict], equity: float | None, cash: float | None,
    strategy: str, *, symbols: dict[str, dict] | None = None,
) -> dict:
    buys, sells = _split_orders(trades)
    exp = f"仓位 {(equity - cash) / equity * 100:.0f}%" if (equity and cash is not None and equity > 0) else ""
    elems = [
        _kpi_pair(("实盘资产", f"¥{equity / 10000:.2f}万" if equity else "—", exp), ("本次成交", f"买 {len(buys)} / 卖 {len(sells)}", _pretty(strategy))),
        *([_orders_table(trades, symbols=symbols)] if trades else []),
    ]
    return build_card(
        "实盘成交", "red" if buys else "turquoise", subtitle=trade_date,
        tag=(f"买{len(buys)} 卖{len(sells)}", "red" if buys else "turquoise"),
        summary=f"实盘成交 {trade_date}：买 {len(buys)} / 卖 {len(sells)}",
        extra_elements=elems, footer_note=f"成交推送 · {datetime.now().strftime('%H:%M')}",
    )


def build_plan_card(report: dict, *, symbols: dict[str, dict] | None = None, reminder_mode: bool = False) -> dict:
    syms = symbols if symbols is not None else (report.get("symbols") or {})
    live_plan = report.get("plan") if isinstance(report.get("plan"), dict) else None
    live_orders = (live_plan.get("orders") or []) if live_plan else []
    live_buys, live_sells = _split_orders(live_orders)
    live_holds = [d for d in ((live_plan or {}).get("decisions") or []) if d.get("status") == "unchanged"]
    live_w = ((live_plan or {}).get("target") or {}).get("weights") or {}
    strat = str(report.get("strategy") or "").rsplit(".", 1)[-1]
    standby = bool(report.get("mode") == "live" and not strat)
    active_arenas = [a for a in ((report.get("workspace") or {}).get("arenas") or []) if a.get("arena_status", "active") == "active"]
    arena_drawers, arena_next = _arena_order_drawers(active_arenas, syms, expand_first=not live_orders)
    next_day = (live_plan or {}).get("next_session") or arena_next or "下一交易日"

    elems: list[dict] = [_kpi_pair(
        ("真正实盘", f"买 {len(live_buys)} / 卖 {len(live_sells)}" if live_orders else ("无需下单" if standby else "持仓不动"),
         _pretty(strat) if strat else "纯现金待命"),
        ("模拟实盘", f"{len(arena_drawers)}/{len(active_arenas)} 有单" if active_arenas else "—", f"{next_day} 09:31"),
    )]
    if live_orders:
        exp = sum(float(v) for v in live_w.values()) * 100.0 if live_w else 0.0
        elems.extend([
            {"tag": "markdown", "content": f"**📱 实盘操作清单**　<font color='grey'>目标仓位 {exp:.0f}%</font>"},
            _orders_table([*live_buys, *live_sells], weights=live_w, symbols=syms),
        ])
        if live_holds:
            elems.append(_drawer(f"继续持有不变（{len(live_holds)} 只）", "\n".join(f"· {_fmt_stock(str(d.get('symbol') or ''), syms)}" for d in live_holds)))
    elif standby:
        eq = float((report.get("today") or {}).get("equity") or report.get("initial_cash") or 1_000_000.0)
        elems.append({"tag": "markdown", "content": f"📱 **真正实盘**：纯现金待命（¥{eq / 10000:.1f}万），无需手机下单。"})
    else:
        elems.append({"tag": "markdown", "content": f"📱 **真正实盘**：{_pretty(strat)} 本日不调仓。"})

    if arena_drawers:
        elems.extend(arena_drawers)
    elif active_arenas:
        notes = "\n".join(
            f"· **{_pretty(a.get('label') or a.get('arena_id'))}**　<font color='grey'>不调仓 · 持{len((a.get('today') or {}).get('positions') or {})}只</font>"
            for a in active_arenas[:6]
        )
        elems.append({"tag": "markdown", "content": "**🧪 模拟实盘安排**\n" + notes})

    title = ("开盘前下单提醒" if live_orders else "开盘前调仓提醒") if reminder_mode else ("实盘交易清单" if live_orders else "交易清单")
    tpl = ("red" if live_orders else "orange") if reminder_mode else ("red" if live_orders else ("blue" if arena_drawers else "grey"))
    badge = (f"买{len(live_buys)} 卖{len(live_sells)}", "red") if live_orders else ((f"{len(arena_drawers)}策略有单", "orange" if reminder_mode else "blue") if arena_drawers else ("暂无调仓", "neutral"))
    summary = f"{title}（{next_day}）：实盘{'买' + str(len(live_buys)) + '/卖' + str(len(live_sells)) if live_orders else '无单'}，模拟 {len(arena_drawers)} 策略调仓"
    return build_card(
        title, tpl, subtitle=f"{next_day} 09:30 执行", tag=badge, summary=summary, extra_elements=elems,
        actions=[[("模拟赛马", {"cmd": "arena"}, "default"), ("实盘持仓", {"cmd": "paper"}, "default")]],
        footer_note="09:15 开盘前提醒 · 09:25 集合竞价" if reminder_mode else f"有单日 09:15 会再提醒 · {datetime.now().strftime('%H:%M')}",
    )


def build_paper_card(report: dict, *, symbols: dict[str, dict] | None = None) -> dict:
    syms = symbols if symbols is not None else (report.get("symbols") or {})
    today = report.get("today") or {}
    eq, cash, positions = today.get("equity"), today.get("cash"), today.get("positions") or {}
    if report.get("mode") == "live" and not report.get("strategy"):
        arenas = (report.get("workspace") or {}).get("arenas") or []
        eq_val = float(eq if isinstance(eq, (int, float)) else (report.get("initial_cash") or 1_000_000.0))
        elems: list[dict] = [_kpi_pair(("实盘总资产", f"¥{eq_val / 10000:.1f}万", f"净值 {float(report.get('nav') or 1.0):.4f}"), ("账户状态", "纯现金待命", f"{len(arenas)} 策略孵化中"))]
        if arenas:
            rows = [{"name": f"**{_pretty(a.get('label') or a.get('arena_id'))}**", "ret": _color_pct((a.get("graduation") or {}).get("total_return"), bold=True),
                     "prog": f"{(a.get('graduation') or {}).get('days', 0)}/{(a.get('graduation') or {}).get('min_days', 0)}日"} for a in arenas[:6]]
            elems.append(_table([("name", "孵化策略", "lark_md"), ("ret", "累计收益", "lark_md"), ("prog", "毕业进度", "text")], rows))
        return build_card("真正实盘", "indigo", subtitle=f"{report.get('paper_start') or '—'} 开户", tag=("待命", "neutral"),
                          summary=f"真正实盘：纯现金待命 ¥{eq_val / 10000:.1f}万（{len(arenas)} 策略孵化）", extra_elements=elems)

    strat = _pretty(report.get("strategy"))
    exp = f"仓位 {(eq - cash) / eq * 100:.0f}% · {len(positions)}只" if (isinstance(eq, (int, float)) and isinstance(cash, (int, float)) and eq > 0) else f"持{len(positions)}只"
    init_cash = float(report.get("initial_cash") or 1_000_000.0)
    pnl = report["since_start_pct"] if isinstance(report.get("since_start_pct"), (int, float)) else ((eq / init_cash - 1.0) if isinstance(eq, (int, float)) and init_cash > 0 else 0.0)
    elems = [_kpi_pair(("实盘资产", f"¥{eq / 10000:.2f}万" if isinstance(eq, (int, float)) else "—", f"累计 {pnl * 100:+.2f}%"), ("当前策略", strat, exp))]
    if positions:
        rows = [
            {"stock": _stock_cell(str(k), syms), "shares": f"{int(v):,}股",
             "mv": _fmt_cny(float(px) * int(v)) if isinstance((px := _sym_meta(str(k), syms).get("price")), (int, float)) and px > 0 else "—"}
            for k, v in list(positions.items())[:20]
        ]
        elems.append(_table([("stock", "持仓股票", "lark_md"), ("shares", "股数", "text"), ("mv", "市值", "text")], rows, page_size=10))
    return build_card("实盘持仓", "indigo", subtitle=f"{report.get('paper_start') or '—'} 起", tag=(f"持{len(positions)}只", "blue"),
                      summary=f"实盘持仓：{strat}，累计 {pnl * 100:+.2f}%，持 {len(positions)} 只", extra_elements=elems)


def _format_fills_section(arenas: list[dict], syms: dict[str, dict]) -> list[str]:
    blocks = []
    for a in arenas[:6]:
        tr = (a.get("today") or {}).get("trades") or []
        if not tr:
            continue
        buys_m, sells_m = {}, {}
        for t in tr:
            bucket = buys_m if str(t.get("side") or "").lower() == "buy" else sells_m
            s = str(t.get("symbol") or "")
            bucket[s] = bucket.get(s, 0) + int(t.get("shares") or 0)
        sec = [f"**{_pretty(a.get('label') or a.get('arena_id'))}**（买{len(buys_m)} / 卖{len(sells_m)}）"]
        for icon, label, m in (("🔴", "买入", buys_m), ("🟢", "卖出", sells_m)):
            sec.extend(f"{icon} {_fmt_stock(s, syms)}　{sh:,}股" for s, sh in list(m.items())[:10])
            if len(m) > 10:
                sec.append(f"<font color='grey'>…其余{label} {len(m) - 10} 只</font>")
        blocks.append("\n".join(sec))
    return blocks


def build_arena_digest_card(report: dict, *, symbols: dict[str, dict] | None = None) -> dict:
    """1-screen mobile daily recap: 2-up KPI + native leaderboard table + tomorrow note + collapsed fills."""
    syms = symbols if symbols is not None else (report.get("symbols") or {})
    ws = report.get("workspace") or {}
    live_info, arenas = ws.get("live") or report, ws.get("arenas") or []
    live_eq = float((live_info.get("today") or {}).get("equity") or live_info.get("initial_cash") or 1_000_000.0)
    live_strat = _pretty(live_info.get("strategy")) if live_info.get("strategy") else "纯现金待命"
    latest_day = next(((a.get("today") or {}).get("at") for a in arenas if (a.get("today") or {}).get("at")),
                      (live_info.get("today") or {}).get("at") or datetime.now().strftime("%Y-%m-%d"))
    ranked = sorted(arenas, key=lambda a: float((a.get("graduation") or {}).get("total_return") or -999.0), reverse=True)
    leader = ranked[0] if ranked else None
    l_ret = (leader.get("graduation") or {}).get("total_return") if leader else None
    l_val, l_name = (f"{l_ret * 100:+.2f}%" if isinstance(l_ret, (int, float)) else "—"), (_pretty((leader or {}).get("label") or (leader or {}).get("arena_id")) if leader else "—")

    elems: list[dict] = [_kpi_pair(("真正实盘", f"¥{live_eq / 10000:.1f}万", live_strat), ("模拟领跑", l_val, l_name))]
    if ranked:
        rows = [
            {
                "strategy": f"**{_pretty(a.get('label') or a.get('arena_id'))}**\n<font color='grey'>{(g := a.get('graduation') or {}).get('frequency_label', '—')} · 持{len((a.get('today') or {}).get('positions') or {})}只</font>",
                "perf": f"{_color_pct(a.get('change_pct'))} / {_color_pct(g.get('total_return'), bold=True)}" if isinstance(a.get("change_pct"), (int, float)) else _color_pct(g.get("total_return"), bold=True),
                "prog": f"{g.get('days', 0)}/{g.get('min_days', 0)}日\n<font color='grey'>{g.get('rebalances', 0)}/{g.get('min_rebalances', 0)}调仓</font>",
            }
            for a in ranked[:8]
        ]
        elems.append(_table([("strategy", "模拟策略", "lark_md"), ("perf", "今日 / 累计", "lark_md"), ("prog", "毕业进度", "lark_md")], rows))

    next_drawers, next_day = _arena_order_drawers(ranked, syms, expand_first=True, prefix="📋 明日调仓 ·")
    elems.extend(next_drawers or [{"tag": "markdown", "content": "📋 **明日调仓**：全部策略均为非调仓日，持仓不变。"}])
    fill_blocks = _format_fills_section(ranked, syms)
    if fill_blocks:
        elems.append(_drawer(f"📌 展开今日模拟盘成交明细（{len(fill_blocks)} 策略）", "\n\n".join(fill_blocks), expanded=False))

    plan_hint = f"明日({next_day}) {len(next_drawers)}策略调仓" if next_drawers else "明日无调仓"
    return build_card(
        "每日复盘", "blue", subtitle=f"{latest_day} 收盘汇总", tag=(f"{len(arenas)}策略并行", "blue"),
        summary=f"每日复盘 {latest_day}｜{l_name} {l_val}｜{plan_hint}", extra_elements=elems,
        actions=[[("交易清单", {"cmd": "plan"}, "primary"), ("实盘持仓", {"cmd": "paper"}, "default")]],
        footer_note=f"盘后汇总 · {datetime.now().strftime('%H:%M')} · 每日仅发一次",
    )


def build_promotion_approval_card(proposal: dict) -> dict:
    g, arena_id = proposal.get("graduation") or {}, str(proposal.get("arena_id") or "")
    cname = _pretty(proposal.get("label") or arena_id)
    ret, mdd, sr, drift = g.get("total_return"), g.get("max_drawdown"), g.get("sharpe"), g.get("avg_drift_bps")
    ret_s = f"{ret * 100:+.2f}%" if isinstance(ret, (int, float)) else "—"
    mdd_s = f"回撤 {mdd * 100:.1f}%" if isinstance(mdd, (int, float)) else ""
    elems = [
        _kpi_pair(
            ("模拟实绩", ret_s, f"夏普 {sr if sr is not None else '—'} · {mdd_s}".strip(" ·")),
            ("观察期达标", f"{g.get('days', 0)}/{g.get('min_days', 0)}日", f"{g.get('frequency_label', '—')} · {g.get('rebalances', 0)}/{g.get('min_rebalances', 0)}调仓"),
        ),
        {"tag": "markdown", "content": (
            f"**候选策略**：{cname}\n"
            + (f"盘口滑点均差：{drift:.1f} bp（≤50 bp）\n" if isinstance(drift, (int, float)) else "")
            + f"{proposal.get('reason') or ''}\n\n<font color='grey'>确认后才会切入真正实盘。</font>"
        )},
    ]
    return build_card(
        "模拟盘毕业审批", "green", subtitle=cname, tag=("待确认", "green"),
        summary=f"🎓 {cname} 已达毕业标准（{ret_s}），待你确认切入真正实盘", extra_elements=elems,
        actions=[[("确认切入实盘", {"cmd": "confirm_promote", "arena_id": arena_id}, "primary"),
                  ("暂不切换", {"cmd": "dismiss_promote", "arena_id": arena_id}, "default")]],
    )


def build_strategies_card(runs_payload: dict) -> dict:
    items = runs_payload.get("runs") or runs_payload.get("items") or []
    rows = [
        {"strat": f"**{_pretty(r.get('strategy_id') or r.get('strategy'))}**",
         "ret": _color_pct((m := r.get("metrics") or {}).get("total_return"), bold=True),
         "sr": f"{m['sharpe']:.2f}" if isinstance(m.get("sharpe"), (int, float)) else "—"}
        for r in items[:8]
    ]
    return build_card(
        "策略研究动态", "wathet", "" if rows else "暂无存档。", subtitle=f"最近 {len(rows)} 次运行",
        summary=f"策略研究：最近 {len(rows)} 次回测存档",
        extra_elements=[_table([("strat", "策略", "lark_md"), ("ret", "总收益", "lark_md"), ("sr", "夏普", "text")], rows)] if rows else None,
    )


def build_alert_card(module_label: str, summary: str, detail: str) -> dict:
    return build_card(
        f"系统告警 · {module_label}", "red", f"**摘要**：{summary}\n**详情**：\n```\n{detail[:500]}\n```",
        tag=("告警", "red"), summary=f"🚨 {module_label}异常：{summary[:50]}",
        repair_context=f"[{module_label}] {summary} | {detail[:300]}",
        footer_note=f"首次触发 · {datetime.now().strftime('%m-%d %H:%M')}（未恢复前不再重复提醒）",
    )


# ---------------------------------------------------------------------------
# 4. Remote AI Dispatcher (Antigravity ConversationService -> Claude / Codex)
# ---------------------------------------------------------------------------
def _call_antigravity_ls(method: str, payload: dict, *, address: str, csrf_token: str, timeout: float = 20.0) -> dict:
    return _post_json(
        f"http://{address}/product.v1.ConversationService/{method}",
        payload,
        headers={"Connect-Protocol-Version": "1", "x-antigravity-csrf-token": csrf_token},
        timeout=timeout,
    )


def dispatch_to_ai(
    instruction: str, *, context: str = "", engine: str = "antigravity",
    cwd: Path = _PROJECT_ROOT, timeout: float = _AI_TIMEOUT_SEC,
) -> dict:
    text = instruction.strip()
    for prefix, target in (("/claude ", "claude"), ("/codex ", "codex"), ("/agy ", "antigravity")):
        if text.lower().startswith(prefix):
            engine, text = target, text[len(prefix):].strip()
            break
    prompt = f"【来自飞书远程指令】\n工作目录：{cwd}\n" + (f"触发上下文：{context}\n" if context else "") + f"用户指令：{text}\n请严格遵守 AGENTS.md，完成修复并跑完相关单测后简洁中文汇报。"
    if engine == "antigravity":
        addr, csrf, proj = (os.environ.get(k, "").strip() for k in ("ANTIGRAVITY_LS_ADDRESS", "ANTIGRAVITY_CSRF_TOKEN", "ANTIGRAVITY_PROJECT_ID"))
        if addr and csrf:
            try:
                body: dict = {"title": f"飞书远程：{text[:24]}", "model": "pro", "tags": ["feishu-remote"], "prompt": [{"text": prompt}]}
                if proj:
                    body["projectId"] = proj
                cid = ((_call_antigravity_ls("CreateConversation", body, address=addr, csrf_token=csrf)).get("conversation") or {}).get("id", "")
                if not cid:
                    return {"ok": False, "engine": "antigravity", "output": "创建 Antigravity 会话失败"}
                deadline, summary, run_state = time.monotonic() + timeout, "", "RUN_STATE_RUNNING"
                while time.monotonic() < deadline:
                    time.sleep(3.0)
                    st = ((_call_antigravity_ls("GetConversation", {"conversationId": cid}, address=addr, csrf_token=csrf)).get("conversation") or {}).get("state") or {}
                    run_state, summary = str(st.get("runState") or ""), str(st.get("summary") or summary)
                    if run_state == "RUN_STATE_IDLE":
                        break
                return {"ok": run_state == "RUN_STATE_IDLE", "engine": "antigravity", "conversation_id": cid,
                        "output": (summary or f"已在 Antigravity 会话 {cid[:8]} 中执行（状态 {run_state}）")[:1800]}
            except Exception as exc:
                _log.warning("Antigravity dispatch failed, falling back to CLI: %s", exc)
        engine = "claude" if shutil.which("claude") else "codex"
    binary = shutil.which(engine)
    if not binary:
        return {"ok": False, "engine": engine, "output": f"未找到本机 `{engine}` 命令"}
    cmd = [binary, "-p", prompt, "--output-format", "text"] if engine == "claude" else [binary, "exec", "--full-auto", prompt]
    proc = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout, check=False)
    return {"ok": proc.returncode == 0, "engine": engine, "output": (proc.stdout or proc.stderr or f"exit={proc.returncode}").strip()[:1800]}


# ---------------------------------------------------------------------------
# 5. Stateful Edge-Triggered Monitor & WebSocket Bridge Runtime
# ---------------------------------------------------------------------------
@dataclass
class AlertDebouncer:
    cooldown_sec: float = _ALERT_COOLDOWN_SEC
    last_sent: dict[str, float] = field(default_factory=dict)

    def should_notify(self, signature: str, *, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        if (prev := self.last_sent.get(signature)) is not None and (ts - prev) < self.cooldown_sec:
            return False
        self.last_sent[signature] = ts
        return True


class FeishuBridge:
    """Unified quiet outbound push + interactive mobile card & WebSocket command bridge."""

    _NOISE = ("security is not in the registered catalogue", "no observations in the requested range", "coverage_pending", "待补日线")

    def __init__(self, *, root: Path = _PROJECT_ROOT, backend_url: str = _BACKEND_BASE):
        self.root = root
        self.backend = LianghuaClient(backend_url)
        self.lane = ThreadPoolExecutor(max_workers=1, thread_name_prefix="feishu-ai")
        self.io_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="feishu-io")
        self.stop_event = threading.Event()
        self.state_path = root / "data" / "feishu_state.json"
        self.state = self._load_state()
        self._api_client = None
        self._backend_fail_streak = 0
        self._ws_connected = False

    def _write_heartbeat(self, detail: str = "") -> None:
        try:
            from core.paper import write_feishu_heartbeat
            write_feishu_heartbeat(self.root, pid=os.getpid(), ws_connected=self._ws_connected, detail=detail)
        except Exception:
            pass

    def _load_state(self) -> dict:
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                return data
        except Exception:
            pass
        return {"seen_orders": [], "last_strategy": None, "active_alerts": {}}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state["seen_orders"] = list(dict.fromkeys(self.state.get("seen_orders") or []))[-500:]
        tmp = self.state_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self.state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.state_path)

    def is_allowed(self, open_id: str | None) -> bool:
        allow = {p.strip() for p in (get_key("feishu_allowed_open_id", root=self.root) or "").split(",") if p.strip()}
        return bool(open_id and open_id in allow)

    def _target(self) -> tuple[str, str] | None:
        tid = (get_key("feishu_target_id", root=self.root) or "").strip()
        return (("chat_id" if tid.startswith("oc_") else "open_id"), tid) if tid else None

    def _ensure_api(self):
        if self._api_client is None:
            import lark_oapi as lark
            app_id, secret = get_key("feishu_app_id", root=self.root), get_key("feishu_app_secret", root=self.root)
            if not app_id or not secret:
                raise RuntimeError("请先在设置 → API 密钥中配置飞书 App ID 和 App Secret")
            self._api_client = lark.Client.builder().app_id(app_id).app_secret(secret).build()
        return self._api_client

    def send_card(self, card: dict, *, receive_id_type: str | None = None, receive_id: str | None = None) -> str | None:
        from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody
        if not receive_id or not receive_id_type:
            if not (target := self._target()):
                return None
            receive_id_type, receive_id = target
        req = CreateMessageRequest.builder().receive_id_type(receive_id_type).request_body(
            CreateMessageRequestBody.builder().receive_id(receive_id).msg_type("interactive")
            .content(json.dumps(card, ensure_ascii=False)).build()
        ).build()
        resp = self._ensure_api().im.v1.message.create(req)
        if not resp.success():
            _log.error("Feishu send_card failed: code=%s msg=%s", resp.code, resp.msg)
            return None
        mid = getattr(resp.data, "message_id", None)
        _log.info("Feishu send_card OK: receive=%s:%s message_id=%s", receive_id_type, receive_id, mid)
        return mid

    def patch_card(self, message_id: str, card: dict) -> bool:
        from lark_oapi.api.im.v1 import PatchMessageRequest, PatchMessageRequestBody
        req = PatchMessageRequest.builder().message_id(message_id).request_body(
            PatchMessageRequestBody.builder().content(json.dumps(card, ensure_ascii=False)).build()
        ).build()
        return bool(self._ensure_api().im.v1.message.patch(req).success())

    def _render_view(self, cmd: str) -> dict:
        if cmd == "status":
            return build_status_card(self.backend.console_snapshot())
        if cmd == "strategies":
            return build_strategies_card(self.backend.research_runs())
        rep = self.backend.paper_report()
        return {"paper": build_paper_card, "arena": build_arena_digest_card, "plan": build_plan_card}[cmd](rep)

    def _submit_ai(self, instruction: str, *, context: str = "", engine: str = "antigravity",
                   msg_id: str | None = None, receive: tuple[str, str] | None = None) -> None:
        def _run():
            res = dispatch_to_ai(instruction, context=context, engine=engine, cwd=self.root)
            card = build_card(
                "本机 AI 执行结果", "green" if res.get("ok") else "orange",
                f"**引擎**：`{res.get('engine')}`\n**指令**：{instruction}\n\n{res.get('output')}",
                repair_context=instruction, summary=f"AI({res.get('engine')}) 已完成：{instruction[:30]}",
            )
            if msg_id:
                self.patch_card(msg_id, card)
            elif receive:
                self.send_card(card, receive_id_type=receive[0], receive_id=receive[1])
        self.lane.submit(_run)

    def check_console_once(self) -> None:
        """Edge-triggered console alert + Dead-Man's-Switch when the backend itself goes silent."""
        active = dict(self.state.get("active_alerts") or {})
        dirty = False
        try:
            snap = self.backend.console_snapshot()
        except Exception as exc:
            self._backend_fail_streak += 1
            if self._backend_fail_streak >= 3 and active.get("_backend_down") != "down":
                self.send_card(build_alert_card(
                    "后端服务失联",
                    f"连续 {self._backend_fail_streak} 次无法连接后端（127.0.0.1:8000）",
                    f"错误详情：{str(exc)[:180]}；请检查 org.lianghua.backend 守护进程或内存状态。",
                ))
                active["_backend_down"] = "down"
                self.state["active_alerts"] = active
                self._save_state()
            return

        if self._backend_fail_streak >= 3 or "_backend_down" in active:
            if "_backend_down" in active:
                active.pop("_backend_down", None)
                dirty = True
                self.send_card(build_card(
                    "后端服务已恢复", "green",
                    "后端服务（127.0.0.1:8000）已恢复响应，中控台巡检恢复正常。",
                    summary="后端服务已恢复正常",
                ))
        self._backend_fail_streak = 0

        current = {}
        for mod in snap.get("modules") or []:
            key = str(mod.get("key") or "")
            # Interactive research/backtest runs report directly to their caller; all background
            # production daemons (collection / data / paper / radar / runtime) page on error.
            if not key or key in ("service", "research") or mod.get("level") != "error":
                continue
            detail = "；".join(f"{f['label']}={f['value']}" for f in (mod.get("facts") or [])
                               if f.get("label") in ("异常原因", "阻塞", "错误") and f.get("value")) or str(mod.get("summary") or "未知异常")
            if any(pat in detail.lower() for pat in self._NOISE):
                continue
            current[key] = (sig := f"{key}:{detail[:120]}")
            if active.get(key) != sig:
                self.send_card(build_alert_card(str(mod.get("label") or key), str(mod.get("summary") or ""), detail))
                active[key], dirty = sig, True
        for stale in [k for k in active if k != "_backend_down" and k not in current]:
            active.pop(stale, None)
            dirty = True
        if dirty:
            self.state["active_alerts"] = active
            self._save_state()

    def check_paper_once(self) -> None:
        try:
            report = self.backend.paper_report()
        except Exception:
            return
        if (report.get("job") or {}).get("status") == "running":
            return
        seen = set(self.state.get("seen_orders") or [])
        latest = (report.get("rows") or [None])[-1] or (report.get("today") or {})
        new_trades = [t for t in (latest.get("trades") or []) if t.get("status") == "filled" and t.get("order_id") and t["order_id"] not in seen]
        if new_trades and report.get("mode") != "arena":
            self.send_card(build_trade_card(str(latest.get("at") or ""), new_trades, latest.get("equity"), latest.get("cash"), str(report.get("strategy") or "—"), symbols=report.get("symbols")))
            self.state["seen_orders"] = list(seen | {t["order_id"] for t in new_trades})
            self._save_state()

        cur_strat, prev_strat = str(report.get("strategy") or ""), self.state.get("last_strategy")
        if cur_strat and cur_strat != prev_strat:
            if prev_strat:
                self.send_card(build_card("实盘策略切换", "purple", f"已从 **{_pretty(prev_strat)}** 切换为 **{_pretty(cur_strat)}**。", summary=f"实盘策略已切换为 {_pretty(cur_strat)}"))
            self.state["last_strategy"] = cur_strat
            self._save_state()

        if isinstance(plan := report.get("plan"), dict) and plan.get("next_session") and (plan.get("orders") or []):
            sig = f"{plan.get('as_of')}|{plan.get('next_session')}|{len(plan.get('orders') or [])}"
            if sig != self.state.get("last_plan_sig"):
                self.send_card(build_plan_card(report))
                self.state["last_plan_sig"] = sig
                self._save_state()

        if isinstance(ws := report.get("workspace"), dict):
            if isinstance(promo := ws.get("pending_promotion"), dict) and promo.get("arena_id"):
                psig = f"{promo.get('arena_id')}|{promo.get('proposed_at')}"
                if psig != self.state.get("last_promo_sig"):
                    self.send_card(build_promotion_approval_card(promo))
                    self.state["last_promo_sig"] = psig
                    self._save_state()
            arenas = [a for a in (ws.get("arenas") or []) if a.get("arena_status", "active") == "active"]
            days = [(a.get("today") or {}).get("at") for a in arenas]
            if arenas and all(days) and len(set(days)) == 1 and str(days[0]) != self.state.get("last_digest_day"):
                self.send_card(build_arena_digest_card(report))
                self.state["last_digest_day"] = str(days[0])
                self._save_state()

    def check_preopen_once(self, *, now: datetime | None = None) -> bool:
        """Fire ONCE between 09:15–09:24 on trading days when Real Live or any Arena has buy/sell orders."""
        cur = datetime.now(_SH_ZONE) if now is None else (now.astimezone(_SH_ZONE) if now.tzinfo else now.replace(tzinfo=_SH_ZONE))
        today_str = cur.date().isoformat()
        if not ("09:15" <= cur.strftime("%H:%M") < "09:25") or self.state.get("last_preopen_day") == today_str:
            return False
        try:
            report = self.backend.paper_report()
        except Exception:
            return False
        live_plan = report.get("plan") if isinstance(report.get("plan"), dict) else None
        live_due = bool(live_plan and live_plan.get("next_session") == today_str and (live_plan.get("orders") or []))
        arena_due = any(
            a.get("arena_status", "active") == "active" and isinstance(a.get("plan"), dict)
            and a["plan"].get("next_session") == today_str and bool(a["plan"].get("orders"))
            for a in ((report.get("workspace") or {}).get("arenas") or [])
        )
        self.state["last_preopen_day"] = today_str
        self._save_state()
        if not (live_due or arena_due):
            return False
        self.send_card(build_plan_card(report, reminder_mode=True))
        return True

    def _monitor_loop(self) -> None:
        try:
            rep = self.backend.paper_report()
            if not self.state.get("seen_orders"):
                self.state["seen_orders"] = [t["order_id"] for r in (rep.get("rows") or []) for t in (r.get("trades") or []) if t.get("order_id")]
                self.state["last_strategy"] = rep.get("strategy")
                self._save_state()
        except Exception:
            pass
        while not self.stop_event.is_set():
            self._write_heartbeat()
            self.check_console_once()
            self.check_paper_once()
            self.check_preopen_once()
            self.stop_event.wait(_POLL_PAPER_SEC)

    def handle_card_action(self, data) -> dict:
        open_id = getattr(getattr(getattr(data, "event", None), "operator", None), "open_id", None)
        if not self.is_allowed(open_id):
            return {"toast": {"type": "warning", "content": f"无操作权限（请将 {open_id or 'open_id'} 加入白名单）"}}
        action = getattr(getattr(data, "event", None), "action", None)
        val, form_val = getattr(action, "value", None) or {}, getattr(action, "form_value", None) or {}
        cmd, msg_id = str(val.get("cmd") or ""), getattr(getattr(getattr(data, "event", None), "context", None), "open_message_id", None)
        _log.info("Feishu card action: open_id=%s cmd=%s msg_id=%s", open_id, cmd, msg_id)

        if cmd in ("status", "paper", "arena", "plan", "strategies"):
            return {"card": {"type": "raw", "data": self._render_view(cmd)}}
        if cmd in ("confirm_promote", "dismiss_promote"):
            aid = str(val.get("arena_id") or "").strip()
            try:
                if cmd == "confirm_promote":
                    self.backend.paper_select({"action": "promote_confirm", "arena_id": aid, "reason": "feishu_approved"})
                    return {"card": {"type": "raw", "data": build_card("实盘晋升已生效", "green", f"已将 **{_pretty(aid)}** 切入真正实盘。", summary=f"实盘已切换为 {_pretty(aid)}")},
                            "toast": {"type": "success", "content": f"已切入真正实盘：{_pretty(aid)}"}}
                self.backend.paper_select({"action": "promote_dismiss", "reason": "feishu_dismissed"})
                return {"card": {"type": "raw", "data": build_card("已暂缓晋升", "grey", "真正实盘保持现状不变。")}, "toast": {"type": "info", "content": "已暂缓"}}
            except Exception as exc:
                return {"toast": {"type": "error", "content": f"操作失败：{exc}"}}
        if cmd == "reconcile":
            def _rec():
                try:
                    res = self.backend.paper_reconcile(dry_run=True)
                    card = build_card("策略对账体检", "blue", f"**结论**：{res.get('reason') or res.get('action')}")
                except Exception as exc:
                    card = build_alert_card("策略对账", "执行失败", str(exc))
                if msg_id:
                    self.patch_card(msg_id, card)
            self.io_pool.submit(_rec)
            return {"toast": {"type": "info", "content": "已触发对账体检，稍后更新卡片…"}}
        if cmd == "ai_dispatch":
            instruction = str(form_val.get("instruction") or val.get("instruction") or "").strip()
            if not instruction:
                return {"toast": {"type": "warning", "content": "请先输入修复指令"}}
            engine = str(val.get("engine") or "antigravity")
            self._submit_ai(instruction, context=str(val.get("context") or ""), engine=engine, msg_id=msg_id, receive=("open_id", open_id))
            return {"toast": {"type": "success", "content": f"已派发给本机 {engine.title()} 处理"}}
        return {"toast": {"type": "info", "content": f"已收到：{cmd}"}}

    @staticmethod
    def _extract_im_text(raw_content: str) -> str:
        try:
            doc = json.loads(raw_content or "{}")
        except Exception:
            return ""
        if not isinstance(doc, dict):
            return ""
        if isinstance(doc.get("text"), str):
            return doc["text"].strip()
        chunks = [doc["title"].strip()] if isinstance(doc.get("title"), str) and doc["title"].strip() else []
        for para in (doc.get("content") if isinstance(doc.get("content"), list) else ()):
            if isinstance(para, list):
                chunks.extend(n["text"] for n in para if isinstance(n, dict) and n.get("tag") == "text" and isinstance(n.get("text"), str))
        return " ".join(chunks).strip()

    def handle_im_message(self, data) -> None:
        try:
            ev = getattr(data, "event", None)
            sender = getattr(getattr(getattr(ev, "sender", None), "sender_id", None), "open_id", None)
            msg = getattr(ev, "message", None)
            chat_id = getattr(msg, "chat_id", None)
            clean = " ".join(p for p in self._extract_im_text(getattr(msg, "content", "") or "{}").split() if not p.startswith("@_user_")).strip()
            if clean.lower() in ("/id", "id"):
                self.send_card(build_card("飞书身份标识", "blue", f"• `open_id`：`{sender}`\n• `chat_id`：`{chat_id}`", include_actions=False), receive_id_type="chat_id", receive_id=chat_id)
                return
            if not self.is_allowed(sender) or not clean:
                return
            if cmd := _IM_CMD_ALIASES.get(clean.lower()):
                self.send_card(self._render_view(cmd), receive_id_type="chat_id", receive_id=chat_id)
            else:
                mid = self.send_card(build_card("已派发给本机 Antigravity", "blue", f"**指令**：{clean}\n\n正在处理中…", include_actions=False), receive_id_type="chat_id", receive_id=chat_id)
                self._submit_ai(clean, msg_id=mid, receive=("chat_id", chat_id))
        except Exception:
            _log.exception("handle_im_message failed")

    def run_forever(self) -> None:
        import lark_oapi as lark
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTriggerResponse
        app_id, secret = get_key("feishu_app_id", root=self.root), get_key("feishu_app_secret", root=self.root)
        if not app_id or not secret:
            raise SystemExit("缺少飞书 App ID / App Secret：请在「设置 → API 密钥」填写后再启动。")
        self._ws_connected = True
        self._write_heartbeat("ws_starting")
        threading.Thread(target=self._monitor_loop, name="feishu-monitor", daemon=True).start()
        handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_card_action_trigger(lambda ev: P2CardActionTriggerResponse(self.handle_card_action(ev)))
            .register_p2_im_message_receive_v1(self.handle_im_message)
            .build()
        )
        _log.info("量研飞书长连接 Sidecar 启动中 (app_id=%s...)", app_id[:8])
        try:
            lark.ws.Client(app_id, secret, event_handler=handler, log_level=lark.LogLevel.INFO).start()
        finally:
            self._ws_connected = False
            self._write_heartbeat("ws_stopped")


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    bridge = FeishuBridge()
    def _stop(*_args):
        bridge.stop_event.set()
        bridge.lane.shutdown(wait=False)
        bridge.io_pool.shutdown(wait=False)
        sys.exit(0)
    signal.signal(signal.SIGINT, _stop)
    signal.signal(signal.SIGTERM, _stop)
    bridge.run_forever()


if __name__ == "__main__":
    main()
