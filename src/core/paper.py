"""模拟实盘账本：一个冻结的方法，从开户那天起每个交易日一行，只追加，不覆写。

为什么需要一个单独的模块：回测每跑一次就重写一条净值曲线，而"未来到底赚不赚"
的问题只能由一段**不可能被重新拟合**的记录回答。所以这里只做三件事——
读账本、追加今天、给出今天赚了多少。选方法、调参数、换策略都不属于这里：
账本一旦开户，方法就冻结，任何一次改动都必须开新账本（新的`created_at`）。

账本的第一行就是开户那天，权益等于配置里的初始资金：开户前没有任何一天属于
这段记录。把冻结前回放的净值当作"实盘历史"是另一种曲线拟合——图上有 120 个点，
但没有一天是用真金白银按当时的信息承担过风险的。
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timezone
from math import ceil, isfinite, sqrt
from pathlib import Path
from tempfile import NamedTemporaryFile

LEDGER = Path("data") / "paper" / "ledger.json"
LIVE_LEDGER = Path("data") / "paper" / "live.json"
ARENA_DIR = Path("data") / "paper" / "arenas"
FROZEN_CONFIG_DIR = Path("data") / "paper" / "configs"
RECONCILE_STATE = Path("data") / "paper" / "reconcile_state.json"
FEISHU_HEARTBEAT = Path("data") / "paper" / "feishu_heartbeat.json"

_ST_NAME_RE = re.compile(r"(?:^s?\*?(?:st|pt)|^退市|退$)", re.IGNORECASE)
_ARENA_SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$")


def is_st_name(name: str | None) -> bool:
    """Return True when an A-share security name carries an ST/PT or delisting risk tag."""
    if not isinstance(name, str):
        return False
    compact = "".join(name.split())
    return bool(compact) and bool(_ST_NAME_RE.search(compact))


def normalize_arena_id(raw: str) -> str:
    slug = re.sub(r"[^A-Za-z0-9._-]+", "_", str(raw or "").strip()).strip("._-")
    if not slug or not _ARENA_SLUG_RE.match(slug):
        raise ValueError(f"invalid arena_id: {raw!r}")
    return slug[:80]


def arena_ledger_id(arena_id: str) -> str:
    return f"arena:{normalize_arena_id(arena_id)}"


def path(root: Path, ledger_id: str | None = None) -> Path:
    base = Path(root)
    if ledger_id is None or ledger_id in ("", "default"):
        return base / LEDGER
    if ledger_id == "live":
        return base / LIVE_LEDGER
    if ledger_id.startswith("arena:"):
        slug = ledger_id.split(":", 1)[1]
        if not _ARENA_SLUG_RE.match(slug):
            raise ValueError(f"invalid arena ledger_id: {ledger_id!r}")
        return base / ARENA_DIR / f"{slug}.json"
    raise ValueError(f"unsupported ledger_id: {ledger_id!r}")


def _read(root: Path, ledger_id: str | None = None) -> dict | None:
    target = path(root, ledger_id)
    if not target.exists():
        return None
    document = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("rows"), list):
        raise ValueError("paper ledger is malformed: rows must be a list")
    return document


def _write(root: Path, document: dict, ledger_id: str | None = None) -> None:
    document["updated_at"] = datetime.now(timezone.utc).isoformat()
    target = path(root, ledger_id)
    target.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(document, stream, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
            stream.flush()
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


def _day(value: str) -> str:
    return value[:10]


def _states(initial_cash: float, opening: str, trades: list[dict],
            days: list[str]) -> dict[str, dict]:
    """从成交流水推出每个交易日收盘的现金与持仓。

    成交是唯一的事实来源：买入花掉的现金等于成交额加三项费用，卖出收回的现金
    等于成交额减三项费用。持仓由同一批成交累加，所以现金与持仓永远和成交自洽
    ——这正是将来接券商时需要交给对方的那份对账单，不必为此另建一套账。
    """
    filled: dict[str, list[dict]] = {}
    for trade in trades:
        day = _day(str(trade.get("trade_date") or ""))
        if day:
            filled.setdefault(day, []).append(trade)
    cash = float(initial_cash)
    held: dict[str, int] = {}
    states: dict[str, dict] = {}
    for day in sorted(days):
        for trade in filled.get(day, ()):
            shares = int(trade.get("shares") or 0)
            gross = float(trade.get("gross_amount") or 0)
            fees = sum(float(trade.get(key) or 0)
                       for key in ("commission", "stamp_duty", "transfer_fee"))
            if str(trade.get("side")) == "sell":
                cash += gross - fees
                held[trade["symbol"]] = held.get(trade["symbol"], 0) - shares
            else:
                cash -= gross + fees
                held[trade["symbol"]] = held.get(trade["symbol"], 0) + shares
            if not held[trade["symbol"]]:
                held.pop(trade["symbol"])
        states[day] = {"cash": cash, "positions": dict(held)}
    return states


def _row_nav(row: dict, baseline: float | None, default_units: float | None) -> float | None:
    if isinstance(row.get("nav"), (int, float)) and isfinite(float(row["nav"])) and float(row["nav"]) > 0:
        return float(row["nav"])
    units = row.get("units", default_units)
    eq = row.get("equity")
    if isinstance(eq, (int, float)) and isinstance(units, (int, float)) and float(units) > 0:
        return float(eq) / float(units)
    if isinstance(eq, (int, float)) and baseline and baseline > 0:
        return float(eq) / baseline
    return None


def _summary(document: dict) -> dict:
    rows = document["rows"]
    today = rows[-1] if rows else None
    previous = rows[-2] if len(rows) > 1 else None
    baseline = rows[0]["equity"] if rows else None
    initial_cash = document.get("initial_cash")
    units = document.get("units")
    cashflows = list(document.get("cashflows") or ())
    net_cf = sum(float(cf.get("amount") or 0.0) for cf in cashflows)
    net_invested = (float(initial_cash) + net_cf) if isinstance(initial_cash, (int, float)) else (
        float(baseline) + net_cf if isinstance(baseline, (int, float)) else None
    )
    today_nav = _row_nav(today, baseline, units) if today else None
    prev_nav = _row_nav(previous, baseline, units) if previous else None
    first_nav = _row_nav(rows[0], baseline, units) if rows else None
    # Daily return uses TWR NAV when cashflows are present so deposits/withdrawals never distort return.
    today_cf = sum(float(cf.get("amount") or 0.0) for cf in cashflows if today and _day(str(cf.get("at") or "")) == today["at"])
    change = None if today is None or previous is None else (today["equity"] - previous["equity"] - today_cf)
    if cashflows and today_nav is not None and prev_nav is not None and prev_nav > 0:
        change_pct = today_nav / prev_nav - 1.0
    elif change is not None and previous and previous["equity"]:
        change_pct = change / previous["equity"]
    else:
        change_pct = None
    if cashflows and today_nav is not None and first_nav is not None and first_nav > 0:
        since_start_pct = today_nav / first_nav - 1.0
    else:
        since_start_pct = None if not baseline or today is None else today["equity"] / baseline - 1.0
    total_pnl = (float(today["equity"]) - net_invested) if (today is not None and net_invested is not None) else None
    mode = str(document.get("mode") or ("live" if document.get("ledger_id") == "live" else "arena" if document.get("arena_id") else "paper"))
    status = str(document.get("status") or document.get("arena_status") or ("active" if document.get("config") else "standby"))
    return {
        "ledger_id": document.get("ledger_id"),
        "mode": mode,
        "arena_id": document.get("arena_id"),
        "label": document.get("label"),
        "status": status,
        "idle_policy": document.get("idle_policy"),
        "config": document.get("config"),
        "strategy": document.get("strategy"),
        "strategies": _doc_strategies(document),
        "created_at": document.get("created_at"),
        "paper_start": document.get("paper_start"),
        "strategy_started_at": document.get("strategy_started_at"),
        "promoted_from": document.get("promoted_from"),
        "pending_promotion": document.get("pending_promotion"),
        "backtest_meta": document.get("backtest_meta"),
        "initial_cash": initial_cash,
        "baseline": baseline,
        "units": units,
        "nav": today_nav,
        "twr_pct": since_start_pct,
        "net_invested": net_invested,
        "total_pnl": total_pnl,
        "cashflows": cashflows,
        "rows": rows,
        "plan": document.get("plan"),
        "session": document.get("session"),
        "today": None if today is None else {
            "at": today["at"], "equity": today["equity"], "run_id": today.get("run_id"),
            "trades": list(today.get("trades") or ()),
            "cash": today.get("cash"), "positions": dict(today.get("positions") or {}),
            "cost_basis": dict(today.get("cost_basis") or {}),
            "closing_marks": dict(today.get("closing_marks") or {}),
            "nav": today_nav, "units": today.get("units", units),
        },
        "previous": None if previous is None else {"at": previous["at"], "equity": previous["equity"], "nav": prev_nav},
        "change": change,
        "change_pct": change_pct,
        "since_start_pct": since_start_pct,
        "days": len(rows),
    }


def report(root: Path, *, ledger_id: str | None = None) -> dict:
    """账本的当前状态；还没开户时返回一份空账本，而不是报错。"""
    document = _read(root, ledger_id)
    if document is None:
        return {"ledger_id": ledger_id, "mode": "live" if ledger_id == "live" else "arena" if (ledger_id or "").startswith("arena:") else "paper",
                "arena_id": None, "label": None, "status": "standby", "idle_policy": None,
                "config": None, "strategy": None, "strategies": [], "created_at": None, "paper_start": None,
                "strategy_started_at": None, "promoted_from": None, "pending_promotion": None,
                "backtest_meta": None, "initial_cash": None, "baseline": None, "units": None, "nav": None,
                "twr_pct": None, "net_invested": None, "total_pnl": None, "cashflows": [],
                "rows": [], "today": None, "plan": None, "session": None, "previous": None,
                "change": None, "change_pct": None, "since_start_pct": None, "days": 0}
    return _summary(document)


def record(root: Path, *, config: str, strategy: str, start: str, run_id: str, last_at: str,
           final_equity: float, equity: list[dict], initial_cash: float | None = None,
           trades: list[dict] | None = None, plan: dict | None = None,
           ledger_id: str | None = None) -> dict:
    """把一次回放里 ``start`` 之后（含）的每一天写进账本；同一天不写第二行。

    ``start`` 是这段记录的起点，也是回放的起点：开户时它就是今天，所以第一天
    的权益等于初始资金，第一天买入的股票才真正被记在这本账上。之后每天用同一
    个起点重放一次，缺哪一天补哪一天——漏跑一天不会在图上留下一个空洞，因为
    下一天的重放会把它按当时的行情补上。

    ``trades`` 是这次回放成交的完整流水；它按 ``trade_date`` 归到当天的行，
    现金与持仓由它重算，所以每行同时回答"那天做了什么"和"收盘还剩多少现金、
    拿着什么"。``plan`` 是决策日收盘后算出的下一交易日委托：它属于账本的当前
    状态，不属于某一天的历史，所以只保留最新一份。
    """
    value = float(final_equity)
    if not isfinite(value) or value <= 0:
        raise ValueError("paper ledger requires a finite positive final equity")
    at = _day(last_at)
    opening = _day(start)
    day_trades: dict[str, list[dict]] = {}
    for trade in trades or ():
        trade_day = _day(str(trade.get("trade_date") or ""))
        if trade_day:
            day_trades.setdefault(trade_day, []).append(dict(trade))
    document = _read(root, ledger_id)
    if document is None:
        document = {"config": config, "strategy": strategy,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "paper_start": opening, "initial_cash": initial_cash,
                    "rows": [], "version": 2}
        if ledger_id:
            document["ledger_id"] = ledger_id
    elif document.get("config") != config:
        raise ValueError(f"paper ledger already frozen on {document.get('config')}; "
                         "freeze a new method by using a new ledger")
    else:
        if not document.get("paper_start"):
            document["paper_start"] = opening
        if initial_cash is not None and not document.get("rows"):
            document["initial_cash"] = initial_cash
    rows = document["rows"]
    if any(row["at"] == at for row in rows):
        if plan is not None:
            document["plan"] = plan
            _write(root, document, ledger_id)
        return _summary(document)
    seen = {row["at"] for row in rows}
    if rows and at < rows[-1]["at"]:
        raise ValueError(f"paper ledger is append-only: {at} precedes {rows[-1]['at']}")
    days = [opening]
    for point in equity:
        days.append(_day(str(point["at"])))
    opening_cash = float(initial_cash) if initial_cash is not None else value
    units = float(document.get("units") or opening_cash)
    if document.get("mode") == "live" and not document.get("units"):
        document["units"] = units
    states = _states(opening_cash, opening, list(trades or ()), sorted(set(days)))
    for point in equity:
        day = _day(str(point["at"]))
        if day < opening or day in seen:
            continue
        equity_value = float(point["equity"])
        if not isfinite(equity_value) or equity_value <= 0:
            continue
        state = states.get(day) or {"cash": opening_cash, "positions": {}}
        row = {"at": day, "equity": equity_value, "cash": state["cash"],
               "positions": state["positions"], "run_id": run_id if day == at else None}
        if document.get("units"):
            row["units"] = units
            row["nav"] = equity_value / units
        if day_trades.get(day):
            row["trades"] = day_trades[day]
        rows.append(row)
        seen.add(day)
    if at not in seen:
        state = states.get(at) or {"cash": opening_cash, "positions": {}}
        row = {"at": at, "equity": value, "cash": state["cash"],
               "positions": state["positions"], "run_id": run_id}
        if document.get("units"):
            row["units"] = units
            row["nav"] = value / units
        if day_trades.get(at):
            row["trades"] = day_trades[at]
        rows.append(row)
    document.pop("plan", None)
    document["rows"] = sorted(rows, key=lambda row: row["at"])
    if plan is not None:
        document["plan"] = plan
    _write(root, document, ledger_id)
    return _summary(document)


def save_plan(root: Path, plan: dict, *, ledger_id: str | None = None) -> None:
    document = _read(root, ledger_id)
    if not document or plan["as_of"] != document["rows"][-1]["at"]:
        raise ValueError("plan date differs from the latest account")
    document["plan"] = plan
    _write(root, document, ledger_id)


def append_close(root, row, plan, *, ledger_id: str | None = None):
    document = _read(root, ledger_id)
    if not document:
        raise ValueError("close differs from the saved order session")
    session = document.get("session")
    from_session = (isinstance(session, dict) and session.get("at") == row["at"]
                    and session.get("executed_plan") == plan)
    from_plan = document.get("plan") == plan
    from_hold = bool(plan.get("hold_only") and not document.get("plan") and not session)
    if ((not from_plan and not from_session and not from_hold) or plan["next_session"] != row["at"]
            or document["rows"][-1]["at"] != plan["as_of"]):
        raise ValueError("close differs from the saved order session")
    if from_plan:
        document.pop("plan", None)
    if from_session:
        document.pop("session", None)
    enriched = {**row, "executed_plan": plan}
    units = document.get("units")
    if isinstance(units, (int, float)) and float(units) > 0:
        enriched["units"] = float(units)
        enriched["nav"] = float(row["equity"]) / float(units)
    document["rows"].append(enriched)
    _write(root, document, ledger_id)


def note_failure(root, day, error, *, ledger_id: str | None = None):
    document = _read(root, ledger_id)
    plan = active_plan(document or {})
    if not plan or plan["next_session"] != day:
        return
    incidents = plan.setdefault("incidents", [])
    if not incidents or incidents[-1]["error"] != error:
        incidents.append({"at": datetime.now(timezone.utc).isoformat(), "error": error})
        _write(root, document, ledger_id)


def active_plan(book):
    session = book.get("session") or {}
    return book.get("plan") or (session.get("executed_plan") if session.get("pending") else None)


def needs_comparison(row):
    return (row.get("source") == "sina_best_quote"
            and bool((row.get("executed_plan") or {}).get("submission"))
            and "quantity" not in (row.get("backtest") or {}))


def due_close(book, now):
    """Return the oldest unfinished step visible in the current account."""
    if not book["rows"]:
        return None
    row = book["rows"][-1]
    session, plan = book.get("session"), book.get("plan")
    if needs_comparison(row):
        return row["at"]
    if not (session or plan):
        today_str = now.date().isoformat()
        hm = now.strftime("%H:%M:%S")
        if today_str <= row["at"] or hm < "09:25:00":
            return row["at"]
        if hm >= "16:30:00":
            return today_str
        return None
    day = session["at"] if session else plan["next_session"]
    if day and now.isoformat()[:19] >= day + "T16:30:00":
        return day
    return None


def expire_orders(root, now, *, ledger_id: str | None = None):
    document = _read(root, ledger_id)
    plan = active_plan(document or {})
    if not plan or not plan.get("submission") or now.isoformat()[:19] < plan["next_session"] + "T15:00:00":
        return
    session = document.get("session")
    if not session:
        session = start_session(document, plan, now)
    session["cancelled"].extend({**o, "reason": "day_expired", "expired_at": now.isoformat()}
                                for o in session.pop("pending", []))
    _write(root, document, ledger_id)


def start_session(document, plan, now):
    previous = document["rows"][-1]
    sub = plan["submission"]
    session = {"cash": previous["cash"], "positions": dict(previous["positions"]),
               "cost_basis": dict(previous.get("cost_basis") or {})}
    session.update(at=plan["next_session"], executed_at=now.isoformat(), source="sina_best_quote",
                   trades=[], cancelled=list(sub["cancelled"]), executed_plan=document.pop("plan"),
                   pending=[{**order, "reason": "working", "order_id": f"{plan['next_session']}-{i}"} for i, order in enumerate(sub["orders"])],
                   open_marks={}, levels={})
    document["session"] = session
    return session


def continuous(clock):
    return "09:30:00" <= clock < "11:30:00" or "13:00:00" <= clock < "14:57:00"


def quote_time(quote, now):
    if not quote or not quote.get("data_at"):
        return None
    stamp = datetime.fromisoformat(quote["data_at"])
    if stamp.tzinfo is None or not 0 <= (now - stamp).total_seconds() <= 10:
        return None
    return stamp if continuous(stamp.astimezone(now.tzinfo).strftime("%H:%M:%S")) else None


def touch(quote, side, now):
    """Best executable price and displayed shares as of receipt."""
    if not quote_time(quote, now) or quote.get("volume", 0) <= 0:
        return None
    price, size = quote.get("ask" if side == "buy" else "bid") or (0, 0)
    if not isfinite(price) or price <= 0 or type(size) is not int or size <= 0:
        return None
    return price, size


def _execute(previous, orders, rules, limits, signal_day, trade_day, bars, prev_closes,
             open_marks, amount20, volume20, initial_cash, liquidity_as_of):
    from decimal import Decimal
    from core.calculation import AccountExecutionSession, AccountLedger, OpeningRiskSnapshot, PositionLot
    from protocol import Order, Side

    initial = Decimal(str(initial_cash))
    account = AccountLedger(initial)
    account._cash = Decimal(str(previous["cash"]))
    account._lots = tuple(
        PositionLot(f"carry:{sym}", sym, signal_day, trade_day, shares, Decimal(str(previous.get("cost_basis", {}).get(sym, open_marks[sym]))) * shares)
        for sym, shares in sorted(previous["positions"].items())
    )
    session_exec = AccountExecutionSession(account, rules)
    if previous.get("at") == str(trade_day):
        for trade in previous.get("trades", []):
            key = (trade_day, trade["symbol"])
            session_exec._capacity_used[key] = session_exec._capacity_used.get(key, 0) + trade["shares"]
    for index, order in enumerate(orders):
        session_exec.submit(Order(
            order.get("order_id", f"{trade_day}-{index}"), str(order["symbol"]), Side(str(order["side"])),
            int(order["shares"]), signal_day, trade_day, "paper",
        ))
    dec_amount20 = {sym: Decimal(str(amount20[sym])) for sym in open_marks if sym in amount20}
    dec_volume20 = {sym: Decimal(str(volume20[sym])) for sym in open_marks if sym in volume20}
    risk = OpeningRiskSnapshot(liquidity_as_of, open_marks, dec_amount20, Decimal(0), Decimal(0), limits)
    fills = session_exec.execute_open(trade_day, bars, prev_closes, risk=risk, volume20=dec_volume20)
    return account, session_exec, fills


_VOLATILE_CHECKED: dict[tuple[str, str, str, str], datetime] = {}
_MAX_ORDER_EVENTS = 20
_STALE_FEED_SEC = 120.0


def compact_plan_events(document: dict) -> int:
    """Deduplicate flapping quote-freshness events in historical rows without altering fills or NAV."""
    removed = 0
    for row in document.get("rows") or ():
        plan = row.get("executed_plan")
        if not isinstance(plan, dict) or not isinstance(plan.get("events"), list):
            continue
        events = plan["events"]
        if len(events) <= _MAX_ORDER_EVENTS:
            continue
        kept: list[dict] = []
        per_order: dict[str, int] = {}
        last_key: dict[str, tuple[str, int]] = {}
        for ev in events:
            oid = str(ev.get("order_id") or ev.get("symbol") or "")
            reason = str(ev.get("reason") or "")
            shares = int(ev.get("shares") or 0)
            prev = last_key.get(oid)
            # Collapse back-and-forth no_fresh_opposite_quote flapping when shares did not change
            if prev is not None and prev[1] == shares and reason == "no_fresh_opposite_quote" and prev[0] in (
                "limit_not_marketable", "insufficient_book_depth", "partially_filled",
            ):
                continue
            if prev == (reason, shares):
                continue
            cnt = per_order.get(oid, 0)
            if cnt >= _MAX_ORDER_EVENTS:
                continue
            kept.append(ev)
            per_order[oid] = cnt + 1
            last_key[oid] = (reason, shares)
        removed += len(events) - len(kept)
        plan["events"] = kept
    return removed


def _record_checked(cache_key: tuple[str, str, str, str], stamp: datetime) -> None:
    if len(_VOLATILE_CHECKED) >= 512:
        _VOLATILE_CHECKED.clear()
    _VOLATILE_CHECKED[cache_key] = stamp


def execute_open_quotes(
    root: Path,
    *,
    rules,
    limits,
    liquidity_as_of: date,
    amount20: dict[str, object],
    volume20: dict[str, object],
    quotes: dict[str, dict],
    now: datetime | None = None,
    exclude_st: bool = False,
    ledger_id: str | None = None,
) -> dict:
    """Reserve day orders and match their remaining shares against later quotes."""
    from decimal import Decimal
    from zoneinfo import ZoneInfo
    from protocol import Bar, Side, _json_value

    document = _read(root, ledger_id)
    if not document or not document.get("rows"):
        raise ValueError("paper ledger has not been opened")
    plan = active_plan(document)
    if not plan:
        session = document.get("session")
        if isinstance(session, dict):
            return _summary(document)
        raise ValueError("no saved plan to execute")
    prev_row = document["rows"][-1]
    if plan["as_of"] != prev_row["at"]:
        raise ValueError("plan date differs from the latest account")
    day = str(plan["next_session"])
    existing = document.get("session")

    zone = ZoneInfo("Asia/Shanghai")
    current_now = datetime.now(zone) if now is None else (now.astimezone(zone) if now.tzinfo else now.replace(tzinfo=zone))
    open_at = datetime.fromisoformat(day + "T09:30:00").replace(tzinfo=zone)
    if current_now < open_at:
        raise ValueError("market has not opened yet")
    created = datetime.fromisoformat(str(plan["created_at"]))
    if created.tzinfo is None:
        created = created.replace(tzinfo=zone)
    if created >= datetime.fromisoformat(day + "T09:25:00").replace(tzinfo=zone):
        raise ValueError("orders must be saved before the session opens")

    trade_day = date.fromisoformat(day)
    signal_day = date.fromisoformat(str(plan["as_of"]))
    prev_cash = Decimal(str(prev_row["cash"]))
    prev_positions = {str(k): int(v) for k, v in (prev_row.get("positions") or {}).items() if int(v) > 0}
    orders = list(plan.get("orders") or ())

    if current_now.date() != trade_day or not continuous(current_now.strftime("%H:%M:%S")):
        raise ValueError("outside continuous trading session")
    # Never fill against the snapshot used to admit an order.
    submission = plan.get("submission")
    if submission is None and orders:
        # At the opening bell the feed can still contain yesterday's close or
        # the auction. Wait briefly for the first continuous-session snapshot.
        if not all(quote_time(quotes.get(o["symbol"]), current_now) for o in orders):
            if not plan.get("waiting_since"):
                plan["waiting_since"] = current_now.isoformat()
                _write(root, document, ledger_id)
            if (current_now - datetime.fromisoformat(plan["waiting_since"])).total_seconds() < 15:
                return _summary(document)
        cash = prev_cash
        available = dict(prev_positions)
        accepted, cancelled = [], []
        for order in orders:
            sym, side, qty = order["symbol"], order["side"], int(order["shares"])
            q = quotes.get(sym, {})
            level = touch(q, side, current_now)
            reason = None
            reserve = Decimal(0)
            if exclude_st and side == "buy" and is_st_name(q.get("name")):
                reason = "st_risk_warning"
            elif q.get("date") == day and q.get("volume") == 0:
                reason = "suspended_or_zero_volume"
            elif not level:
                reason = "no_fresh_opposite_quote"
            elif side == "buy":
                gross = Decimal(str(level[0])) * qty
                fees = rules.fees(gross, Side.BUY, trade_day, symbol=sym, shares=qty)
                reserve = gross + fees.commission + fees.transfer_fee + fees.stamp_duty
                if reserve > cash:
                    reason = "insufficient_cash"
                else:
                    cash -= reserve
            elif qty > available.get(sym, 0):
                reason = "insufficient_sellable_shares"
            else:
                available[sym] -= qty
            if reason:
                cancelled.append({**order, "reason": reason})
            else:
                accepted.append({**order, "limit": level[0], "reserved_cash": str(reserve),
                                 "quote_at": q["data_at"]})
        reference = {sym: {k: quotes[sym][k] for k in ("date", "previous_close", "price")}
                     for sym in prev_positions if sym in quotes and quotes[sym].get("date") == day}
        plan["submission"] = {"at": current_now.isoformat(), "orders": accepted,
                              "reference": reference, "amount20": amount20, "volume20": volume20,
                              "reserved_cash": str(prev_cash - cash), "cancelled": cancelled}
        _write(root, document, ledger_id)
        return _summary(document)

    from copy import copy
    from core.calculation import FeeBreakdown

    submission = plan.setdefault(
        "submission",
        {"orders": [], "cancelled": [], "at": current_now.isoformat(),
         "amount20": amount20, "volume20": volume20},
    )
    arrived = datetime.fromisoformat(submission["at"])
    if current_now <= arrived and orders:
        return _summary(document)
    if not existing and (current_now - arrived).total_seconds() < 15 and submission["orders"] and not any(
        (stamp := quote_time(quotes.get(o["symbol"]), current_now)) and stamp > arrived
        for o in submission["orders"]
    ):
        return _summary(document)
    session = existing or start_session(document, plan, current_now)
    observed = submission.setdefault("observations", {})
    marks = {sym: Decimal(str(px)) for sym, px in session["open_marks"].items()}
    closes = {}
    for sym in session["positions"]:
        q = quotes.get(sym) or submission["reference"].get(sym, {})
        if q.get("date") == day and q.get("previous_close"):
            closes[sym] = q["previous_close"]
            marks[sym] = Decimal(str(q.get("price") or closes[sym]))
    durable_change = not existing
    levels = session["levels"]
    previous_reasons = {o["order_id"]: o.get("reason") for o in session["pending"]}
    root_key = str(root)
    lid_key = str(ledger_id or "")
    for order in list(session["pending"]):
        sym, side = order["symbol"], order["side"]
        oid = order["order_id"]
        ckey = (root_key, lid_key, day, oid)
        last_checked = _VOLATILE_CHECKED.get(ckey) or datetime.fromisoformat(order.get("checked_at", submission["at"]))
        q = quotes.get(sym)
        stamp = quote_time(q, current_now)
        if not stamp:
            cur_reason = order.get("reason")
            stale_sec = (current_now - last_checked).total_seconds()
            # Hysteresis: only mark no_fresh_opposite_quote on initial wait ("working") or a truly dead feed (>120s),
            # never flipping back and forth on quiet stocks that simply didn't print a tick in 10 seconds.
            if cur_reason in (None, "working") or (cur_reason != "no_fresh_opposite_quote" and stale_sec > _STALE_FEED_SEC):
                order["reason"] = "no_fresh_opposite_quote"
                durable_change = True
            continue
        if stamp <= last_checked:
            continue
        _record_checked(ckey, stamp)
        if sym not in observed:
            observed[sym] = {"quote": {**q, "bid": list(q.get("bid") or ()), "ask": list(q.get("ask") or ())}, "received_at": current_now.isoformat()}
            durable_change = True
        level = touch(q, side, current_now)
        key = side + ":" + sym
        if not level:
            if levels.pop(key, None) is not None:
                durable_change = True
            if order.get("reason") != "no_fresh_opposite_quote":
                order["reason"] = "no_fresh_opposite_quote"
                durable_change = True
            continue
        px, size = level
        last = levels.get(key, {})
        available = size
        if last.get("price") == px:
            available = min(size, last["available"] + max(0, size - last["size"]))
        depth = levels[key] = {"price": px, "size": size, "available": available}
        if (side == "buy" and px > order["limit"]) or (side == "sell" and px < order["limit"]):
            if order.get("reason") != "limit_not_marketable":
                order["reason"] = "limit_not_marketable"
                durable_change = True
            continue
        qty = min(order["shares"], available)
        minimum, step = (rules.check_config["params"][k] for k in ("min_qty", "step"))
        if qty != order["shares"] and (side == "buy" or qty != session["positions"].get(sym)):
            qty = minimum + (qty - minimum) // step * step if qty >= minimum else 0
        if not qty:
            if order.get("reason") != "insufficient_book_depth":
                order["reason"] = "insufficient_book_depth"
                durable_change = True
            continue
        closes[sym] = q["previous_close"]
        marks[sym] = Decimal(str(px))
        if set(session["positions"]) - marks.keys():
            raise ValueError("missing live reference for held securities")
        live_rules = copy(rules)
        live_rules.price_config = {"model": "tick", "params": {"ticks": 0, "tick": rules.check_config["params"]["tick"]}}
        prior = [t for t in session["trades"] if t["order_id"] == oid]
        def incremental_fees(gross, side, day, *, symbol, shares):
            total = rules.fees(gross + sum(Decimal(str(t["gross_amount"])) for t in prior),
                               side, day, symbol=symbol, shares=shares + sum(t["shares"] for t in prior))
            return FeeBreakdown(*(getattr(total, k) - sum(Decimal(str(t[k])) for t in prior)
                                  for k in ("commission", "stamp_duty", "transfer_fee")))
        live_rules.fees = incremental_fees
        bar = Bar.open_bar(sym, trade_day, px, size, px * size)
        account, _, fills = _execute(session, [{**order, "shares": qty}], live_rules, limits,
            signal_day, trade_day, {sym: bar}, closes, marks, amount20, volume20, document["initial_cash"], liquidity_as_of)
        fill = fills[0]
        if fill.status != "filled":
            if order.get("reason") != fill.reason:
                order["reason"] = fill.reason
                durable_change = True
            continue
        durable_change = True
        depth["available"] -= fill.shares
        session["cash"] = float(account.cash)
        lots = [lot for lot in account.lots if lot.symbol == sym and lot.shares]
        position = sum(lot.shares for lot in lots)
        if position:
            session["positions"][sym] = position
            session["cost_basis"][sym] = float(sum(lot.cost for lot in lots) / position)
        else:
            session["positions"].pop(sym, None)
            session["cost_basis"].pop(sym, None)
        trade = {**_json_value(fill), "submitted_at": submission["at"], "quote_at": q["data_at"],
                 "received_at": current_now.isoformat(), "book": list(level)}
        session["trades"].append(trade)
        order["shares"] -= fill.shares
        if order["shares"]:
            order["reason"] = "partially_filled"
            if side == "buy":
                prior.append(trade)
                gross = Decimal(str(order["limit"])) * order["shares"]
                fee = incremental_fees(gross, Side.BUY, trade_day, symbol=sym, shares=order["shares"])
                order["reserved_cash"] = str(gross + fee.commission + fee.transfer_fee + fee.stamp_duty)
        else:
            session["pending"].remove(order)
            _VOLATILE_CHECKED.pop(ckey, None)
    events = plan.setdefault("events", [])
    for order in session["pending"]:
        oid = order["order_id"]
        if order.get("reason") != previous_reasons[oid]:
            durable_change = True
            if sum(1 for e in events if e.get("order_id") == oid) < _MAX_ORDER_EVENTS:
                events.append({"at": current_now.isoformat(), "symbol": order["symbol"],
                               "order_id": oid, "reason": order["reason"], "shares": order["shares"]})
    new_open_marks = {sym: float(mark) for sym, mark in marks.items() if sym not in session["open_marks"]}
    if new_open_marks:
        session["open_marks"].update(new_open_marks)
        durable_change = True
    if not durable_change:
        return _summary(document)
    # Flush latest volatile checked_at stamps only when we are already writing durable state
    for order in session["pending"]:
        ckey = (root_key, lid_key, day, order["order_id"])
        if ckey in _VOLATILE_CHECKED:
            order["checked_at"] = _VOLATILE_CHECKED[ckey].isoformat()
    _write(root, document, ledger_id)
    return _summary(document)


def compare_close(root, previous, row, rules, limits, daily, previous_closes, *, ledger_id: str | None = None):
    """Replay the same intents with the configured backtest fill and fee models."""
    from decimal import Decimal
    document = _read(root, ledger_id)
    plan = row["executed_plan"]
    inputs = plan["submission"]
    day = date.fromisoformat(row["at"])
    marks = {sym: Decimal(str(bar.open)) for sym, bar in daily.items()}
    account, _, fills = _execute(previous, plan["orders"], rules, limits, date.fromisoformat(plan["as_of"]),
        day, daily, previous_closes, marks, inputs.get("amount20") or {}, inputs.get("volume20") or {}, document["initial_cash"], date.fromisoformat(plan["as_of"]))
    equity = account.cash + sum(Decimal(str(daily[lot.symbol].close)) * lot.shares for lot in account.lots)
    delta = Decimal(str(row["equity"])) - equity
    result = {"equity": float(equity), "pnl": float(equity - Decimal(str(previous["equity"]))),
              "fills": sum(f.status == "filled" for f in fills), "delta": float(delta),
              "delta_bps": float(delta * 10000 / Decimal(str(previous["equity"])))}
    from protocol import _json_value
    price = quantity = fees = Decimal(0)
    for group, weight in ((row["trades"], 1), ([_json_value(f) for f in fills if f.status == "filled"], -1)):
        for trade in group:
            bar = daily[trade["symbol"]]
            shares = trade["shares"] * weight * (1 if trade["side"] == "buy" else -1)
            opening = Decimal(str(bar.open))
            quantity += shares * (Decimal(str(bar.close)) - opening)
            price += shares * (opening - Decimal(str(trade["price"])))
            fees -= weight * sum(Decimal(str(trade.get(k, 0))) for k in ("commission", "stamp_duty", "transfer_fee"))
    if abs(quantity + price + fees - delta) > Decimal("0.01"):
        raise ValueError("execution attribution differs from account reconciliation")
    result.update(quantity=float(quantity), price=float(price), fees=float(fees))
    document = _read(root, ledger_id)
    if document["rows"][-1] != row:
        raise ValueError("account changed during reconciliation")
    document["rows"][-1]["backtest"] = result
    _write(root, document, ledger_id)
    return result


def close_observed(root, book, day, marks, *, allow_hold_only: bool = False, ledger_id: str | None = None):
    """Value the recorded account. Missing an execution window expires its orders."""
    session = book.get("session")
    account = session or book["rows"][-1]
    plan = session["executed_plan"] if session else book["plan"]
    hold_only = False
    if not plan or plan["next_session"] != day:
        if allow_hold_only and not session and not book.get("plan"):
            plan = {"as_of": book["rows"][-1]["at"], "next_session": day,
                    "orders": [], "decisions": [], "hold_only": True}
            hold_only = True
        else:
            raise ValueError("no instructions for the closing session")
    positions = account["positions"]
    if any(sym not in marks or not isfinite(marks[sym]) or marks[sym] <= 0 for sym in positions):
        raise ValueError("missing verified closing price for held security")
    pending = plan.get("submission", {})
    cancelled = ([] if hold_only else
                 ([*session.get("cancelled", []), *({**o, "reason": "day_expired"} for o in session.get("pending", []))] if session else
                  [*pending.get("cancelled", []), *({**order, "reason": "day_expired" if pending else "execution_window_missed"}
                   for order in pending.get("orders", plan["orders"]))]))
    row = {"at": day, "cash": account["cash"], "positions": positions,
           "equity": account["cash"] + sum(qty * marks[sym] for sym, qty in positions.items()),
           "trades": session["trades"] if session else [], "cancelled": cancelled,
           "cost_basis": account.get("cost_basis", {}), "closing_marks": marks,
           "source": "hold_only" if hold_only else (session["source"] if session else "no_execution")}
    append_close(root, row, plan, ledger_id=ledger_id)


def mark_live(report: dict, quotes: dict[str, dict], *, now: datetime | None = None) -> dict | None:
    """Compute read-only real-time intraday valuation without touching the ledger."""
    from zoneinfo import ZoneInfo

    if not report or not report.get("rows"):
        return None
    session = report.get("session")
    today_row = report.get("today")
    if isinstance(session, dict):
        day = str(session["at"])
        cash = float(session["cash"])
        positions = {str(k): int(v) for k, v in (session.get("positions") or {}).items() if int(v) > 0}
        cost_basis = session.get("cost_basis") or {}
        open_marks = session.get("open_marks") or {}
        prev_equity = float(today_row["equity"]) if today_row else float(report.get("initial_cash") or 0)
    elif today_row and (today_row.get("positions") or {}):
        # No morning plan executed yet, but holdings exist and live quotes are newer than last close.
        positions = {str(k): int(v) for k, v in (today_row.get("positions") or {}).items() if int(v) > 0}
        if not positions:
            return None
        quote_dates = {str(q.get("date") or "") for sym in positions if (q := quotes.get(sym))}
        if not quote_dates or max(quote_dates) <= str(today_row["at"]):
            return None
        day = max(quote_dates)
        cash = float(today_row.get("cash") or 0)
        cost_basis = today_row.get("cost_basis") or (
            (report["rows"][-1].get("cost_basis") or {}) if report.get("rows") else {}
        )
        open_marks = {}
        prev_equity = float(today_row["equity"])
    else:
        return None

    marks: dict[str, dict] = {}
    market_value = 0.0
    quote_times: list[str] = []
    for sym, shares in sorted(positions.items()):
        q = quotes.get(sym)
        if isinstance(q, dict) and q.get("date") == day and float(q.get("price") or 0) > 0:
            price = float(q["price"])
            open_px = float(q.get("open") or open_marks.get(sym) or price)
            prev_px = float(q.get("previous_close") or price)
            name = str(q.get("name") or "")
            data_at = str(q.get("data_at") or "")
            if data_at:
                quote_times.append(data_at)
        else:
            return None
        cost = float(cost_basis.get(sym) or open_px or price)
        mv = shares * price
        market_value += mv
        pnl = (price - cost) * shares if cost > 0 else 0.0
        pnl_pct = (price / cost - 1.0) if cost > 0 else None
        day_chg = (price / prev_px - 1.0) if prev_px > 0 else None
        marks[sym] = {
            "name": name, "shares": shares, "cost": cost, "open": open_px,
            "previous_close": prev_px, "price": price, "market_value": mv,
            "pnl": pnl, "pnl_pct": pnl_pct, "change_pct": day_chg, "data_at": data_at,
        }

    equity = cash + market_value
    change = equity - prev_equity if prev_equity > 0 else 0.0
    change_pct = (change / prev_equity) if prev_equity > 0 else None
    baseline = float(report.get("baseline") or prev_equity or 0)
    since_start_pct = (equity / baseline - 1.0) if baseline > 0 else None
    zone = ZoneInfo("Asia/Shanghai")
    current_now = datetime.now(zone) if now is None else (now.astimezone(zone) if now.tzinfo else now.replace(tzinfo=zone))
    hm = current_now.strftime("%H:%M")
    phase = "post_close" if hm >= "15:00" else "lunch" if "11:30" <= hm < "13:00" else "trading"
    return {
        "at": day,
        "quote_at": max(quote_times) if quote_times else current_now.isoformat(),
        "phase": phase,
        "cash": cash,
        "market_value": market_value,
        "equity": equity,
        "positions": positions,
        "change": change,
        "change_pct": change_pct,
        "since_start_pct": since_start_pct,
        "marks": marks,
    }


def settle(dataset, settlement, rows, plan, end):
    """Restore the account from dated instructions, checking every saved close."""
    from protocol import Order, Side, _json_value
    from zoneinfo import ZoneInfo
    prior = {row["at"]: row for row in rows}
    plans = {row["at"]: row["executed_plan"] for row in rows if "executed_plan" in row}
    plans[end] = plan
    latest = None
    for record, following in zip(dataset.records, dataset.calendar[1:], strict=True):
        day = record.trade_date.isoformat()
        if day < rows[0]["at"]:
            continue
        instruction = plans.get(day)
        if instruction is not None:
            signal = date.fromisoformat(instruction["as_of"])
            created = datetime.fromisoformat(instruction["created_at"])
            zone = ZoneInfo("Asia/Shanghai")
            if created.tzinfo is None:
                created = created.replace(tzinfo=zone)
            if (instruction["next_session"] != day or signal >= record.trade_date
                    or created >= datetime.fromisoformat(day + "T09:25:00").replace(tzinfo=zone)):
                raise ValueError("orders must be saved before the session opens")
            for index, order in enumerate(instruction["orders"]):
                settlement.execution.submit(Order(f"{day}-{index}", order["symbol"],
                    Side(order["side"]), order["shares"], signal, record.trade_date, "paper"))
        _, state = settlement.apply(record, following)
        fills = [f for f in settlement.execution.fills if f.trade_date == record.trade_date]
        cancelled = []
        reasons = {f.order_id: f.reason for f in fills if f.reason}
        for order in settlement.execution.pending:
            cancelled.append({"symbol": order.symbol, "side": order.side.value,
                              "shares": order.requested_shares, "reason": reasons.get(order.order_id) or "session_ended"})
            settlement.execution.cancel(order.order_id, record.trade_date, "session_ended")
        settlement.plan(None, "paper")
        latest = {"at": day, "cash": float(state.cash), "equity": float(state.equity),
                  "positions": {k: int(v) for k, v in state.positions.items()},
                  "trades": [_json_value(f) for f in fills if f.status == "filled"]}
        if cancelled:
            latest["cancelled"] = cancelled
        if day != end and (day not in prior or any(prior[day].get(k) != latest[k]
                for k in ("cash", "equity", "positions"))):
            raise ValueError(f"saved account differs on {day}")
    if latest is None or latest["at"] != end:
        raise ValueError("missing closing market data")
    return latest


def today() -> date:
    return datetime.now(timezone.utc).date()


def accounts(root: Path, days: list[str], *, ledger_id: str | None = None) -> dict[str, dict]:
    """账本在每一个指定日期收盘时的账户状态。

    ``predict`` 要求决策日之前每一天都有一份真实账户，而账本是从开户那天开始
    记的：更早的日子账户还不存在，它当然也没有持仓、没有花掉一分钱。所以早于
    开户日的日期一律返回开户时的状态，这不是填补，是"那时账户确实是空的"。
    """
    document = _read(root, ledger_id)
    if document is None:
        raise ValueError("paper ledger has not been opened")
    opening = _day(str(document["paper_start"]))
    cash = float(document.get("initial_cash") or 0)
    if cash <= 0:
        raise ValueError("paper ledger has no opening cash")
    known = {row["at"]: row for row in document["rows"] if row.get("cash") is not None}
    states: dict[str, dict] = {}
    for day in days:
        if day in known:
            row = known[day]
            states[day] = {"cash": float(row["cash"]),
                           "equity": float(row["equity"]),
                           "positions": dict(row.get("positions") or {})}
        elif day < opening:
            states[day] = {"cash": cash, "equity": cash, "positions": {}}
        else:
            raise ValueError(f"paper ledger is missing the account for {day}")
    return states


ARCHIVE_DIR = Path("data") / "paper" / "archive"


def _doc_strategies(document: dict | None) -> list[dict]:
    if not isinstance(document, dict):
        return []
    raw = document.get("strategies")
    if isinstance(raw, list) and raw:
        return [
            {
                "module": str(item.get("module") or ""),
                "config": item.get("config"),
                "weight": float(item.get("weight", 1.0)),
                "weight_source": str(item.get("weight_source") or "single"),
            }
            for item in raw if item.get("module")
        ]
    strategy = document.get("strategy")
    if strategy:
        return [{
            "module": str(strategy),
            "config": document.get("config"),
            "weight": 1.0,
            "weight_source": "single",
        }]
    return []


def _ledger_brief(document: dict, *, archive_id: str | None = None) -> dict:
    rows = document.get("rows") or []
    initial = document.get("initial_cash")
    baseline = float(rows[0]["equity"]) if rows else (float(initial) if initial else None)
    final_equity = float(rows[-1]["equity"]) if rows else baseline
    since = (None if not baseline or final_equity is None else final_equity / baseline - 1.0)
    return {
        "id": archive_id,
        "strategy": document.get("strategy"),
        "config": document.get("config"),
        "strategies": _doc_strategies(document),
        "paper_start": document.get("paper_start"),
        "days": len(rows),
        "initial_cash": float(initial) if initial is not None else None,
        "equity": final_equity,
        "since_start_pct": since,
        "created_at": document.get("created_at"),
        "updated_at": document.get("updated_at"),
        "reason": document.get("selection_reason"),
    }


def _describe_composition(root: Path, module: str, config_rel: str | None) -> dict | None:
    """Inspect a strategy's atomic factor composition and dynamic weighting method."""
    if not module:
        return None
    short = module.rsplit(".", 1)[-1]
    params: dict = {}
    if config_rel:
        cfg_path = root / config_rel
        if cfg_path.is_file():
            try:
                params = dict((json.loads(cfg_path.read_text(encoding="utf-8"))).get("params") or {})
            except (OSError, ValueError):
                params = {}

    factor_spec: str | None = None
    if short == "alpha158_dynamic_ridge":
        factor_spec = "all"
    elif short == "pillar_price_volume":
        factor_spec = str(params.get("factors") or "price_volume")
    elif short == "pillar_fundamental_quality":
        factor_spec = str(params.get("factors") or "fundamental_quality")
    elif short == "multi_factor" or "factors" in params:
        factor_spec = str(params.get("factors") or "all")
    if factor_spec is None:
        return None

    try:
        from core.factor import resolve_factors
        resolved = resolve_factors(factor_spec)
    except Exception:
        return None

    wm = str(params.get("weight_method") or "dynamic_ridge")
    hl = params.get("ridge_halflife", 90)
    if wm == "equal":
        weight_label = "等权秩和（Equal Weight）"
    elif wm == "rolling_ic":
        weight_label = f"滚动 {hl} 日半衰期 IC 加权（Rolling IC）"
    else:
        weight_label = f"滚动 {hl} 日半衰期在线秩岭回归（Dynamic Ridge）"

    vt = params.get("vol_target")
    vf = params.get("vol_floor")
    risk_label = (
        f"大盘 60 日波动率目标 {float(vt) * 100:.0f}%（敞口下限 {float(vf) * 100:.0f}%）"
        if vt is not None and vf is not None
        else None
    )
    return {
        "weight_method": wm,
        "weight_method_label": weight_label,
        "ridge_halflife": int(hl),
        "positions": int(params.get("positions", 15)),
        "risk_control": risk_label,
        "factor_count": len(resolved),
        "factor_ids": [f["id"] for f in resolved],
        "factors": [
            {"id": f["id"], "name": f["name"], "category": f["category"]}
            for f in resolved
        ],
    }


def configure_live_factors(
    root: Path,
    factors: list[str],
    *,
    weight_method: str = "dynamic_ridge",
    ridge_halflife: int = 90,
    positions: int = 15,
    reason: str = "ui_factor_config",
) -> dict:
    """Save checked atomic factors + weighting method as live multi-factor config and switch."""
    from core.factor import resolve_factors

    root = Path(root)
    if not isinstance(factors, list) or not factors:
        raise ValueError("请至少勾选 1 个单因子")
    resolved = resolve_factors(",".join(str(x).strip() for x in factors if str(x).strip()))
    if weight_method not in ("dynamic_ridge", "rolling_ic", "equal"):
        raise ValueError(f"unsupported weight_method: {weight_method}")
    hl = max(10, min(1000, int(ridge_halflife)))
    pos = max(5, min(200, int(positions)))

    # Reuse base execution/market template from alpha158_dynamic_ridge.json if present
    template_path = root / "configs" / "alpha158_dynamic_ridge.json"
    if template_path.is_file():
        doc = json.loads(template_path.read_text(encoding="utf-8"))
    else:
        doc = {
            "dataset_id": "cn_a",
            "market": {"scope": "CN_A_SH_SZ"},
            "initial_cash": "1000000",
            "accounting": "account",
            "benchmark_id": "nasdaq_composite",
        }
    doc["module"] = "plugins.strategies.multi_factor"
    doc["params"] = {
        "factors": ",".join(f["id"] for f in resolved),
        "weight_method": weight_method,
        "positions": pos,
        "lookback": 60,
        "horizon": 5,
        "training_days": 30,
        "ridge": 0.05,
        "ridge_halflife": hl,
        "price_min": 2.0,
        "min_amount": 20000000.0,
        "vol_target": 0.22,
        "vol_floor": 0.3,
    }
    out_rel = Path("configs") / "live_multi_factor.json"
    out_path = root / out_rel
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return switch_selection(
        root,
        [{"module": "plugins.strategies.multi_factor", "config": out_rel.as_posix()}],
        reason=reason,
    )


def selection_state(root: Path) -> dict:
    """Return current active live/paper strategy selection and all backed-up archive snapshots."""
    root = Path(root)
    doc = _read(root)
    active = _ledger_brief(doc) if doc is not None else {
        "id": None, "strategy": None, "config": None, "strategies": [],
        "paper_start": None, "days": 0, "initial_cash": 1000000.0,
        "equity": None, "since_start_pct": None, "created_at": None,
        "updated_at": None, "reason": None,
    }
    for item in active.get("strategies") or ():
        comp = _describe_composition(root, item.get("module") or "", item.get("config"))
        if comp:
            item["composition"] = comp
    archives: list[dict] = []
    folder = root / ARCHIVE_DIR
    if folder.is_dir():
        files = sorted(folder.glob("ledger-*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
        for item in files:
            try:
                archived = json.loads(item.read_text(encoding="utf-8"))
                if not isinstance(archived, dict):
                    continue
                brief = _ledger_brief(archived, archive_id=item.name)
                brief["archived_at"] = datetime.fromtimestamp(
                    item.stat().st_mtime, tz=timezone.utc,
                ).isoformat()
                archives.append(brief)
            except (OSError, ValueError):
                continue
    try:
        from core.factor import discover_factors
        available_factors = [
            {"id": f["id"], "name": f["name"], "category": f["category"]}
            for _, f in sorted(discover_factors().items())
        ]
    except Exception:
        available_factors = []
    return {"active": active, "archives": archives, "available_factors": available_factors}


def archive_current(root: Path, *, tag: str = "", ledger_id: str | None = None) -> str | None:
    """Atomically back up a paper/live ledger into data/paper/archive/ before replacing it."""
    root = Path(root)
    current = path(root, ledger_id)
    if not current.is_file():
        return None
    doc = _read(root, ledger_id)
    if not doc or (not doc.get("strategy") and not doc.get("rows")):
        return None
    folder = root / ARCHIVE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    prefix = "live" if ledger_id == "live" else "ledger"
    short = str(doc.get("strategy") or ("standby" if ledger_id == "live" else "empty")).rsplit(".", 1)[-1]
    short = re.sub(r"[^A-Za-z0-9_-]", "", short)[:32] or "ledger"
    suffix = f"-{re.sub(r'[^A-Za-z0-9_-]', '', tag)[:20]}" if tag else ""
    name = f"{prefix}-{stamp}-{short}{suffix}.json"
    dest = folder / name
    counter = 1
    while dest.exists():
        name = f"ledger-{stamp}-{short}{suffix}-{counter}.json"
        dest = folder / name
        counter += 1
    raw_bytes = current.read_bytes()
    with NamedTemporaryFile(mode="wb", dir=folder, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(raw_bytes)
            stream.flush()
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)
    return name


def switch_selection(root: Path, strategies: list[dict], *,
                     reason: str = "manual_switch",
                     initial_cash: float | None = None) -> dict:
    """Replace the active paper strategy/portfolio after backing up the previous ledger."""
    root = Path(root)
    if not isinstance(strategies, list):
        raise ValueError("strategies must be a list")
    cleaned: list[dict] = []
    seen: set[str] = set()
    for item in strategies:
        if not isinstance(item, dict) or not isinstance(item.get("module"), str) or not item["module"].strip():
            raise ValueError("each strategy requires a non-empty module string")
        mod = item["module"].strip()
        if mod in seen:
            continue
        seen.add(mod)
        weight = item.get("weight")
        w = 1.0 if weight is None else float(weight)
        if not isfinite(w) or w <= 0:
            raise ValueError("strategy weight must be a positive finite number")
        cfg = item.get("config")
        if not cfg:
            short = mod.rsplit(".", 1)[-1]
            for rel in (Path(f"{short}.json"), Path("configs") / f"{short}.json"):
                if (root / rel).is_file():
                    cfg = rel.as_posix()
                    break
            else:
                cfg = None
        cleaned.append({
            "module": mod,
            "config": cfg,
            "weight": w,
            "weight_source": str(item.get("weight_source") or ""),
        })

    if len(cleaned) == 1:
        cleaned[0]["weight"] = 1.0
        cleaned[0]["weight_source"] = "single"
    elif len(cleaned) > 1:
        total = sum(item["weight"] for item in cleaned)
        all_equal = len({round(item["weight"], 8) for item in cleaned}) == 1
        for item in cleaned:
            item["weight"] = round(item["weight"] / total, 6)
            if not item["weight_source"]:
                item["weight_source"] = "equal" if all_equal else "manual"

    previous = _read(root)
    cash = float(initial_cash) if initial_cash is not None else float(
        (previous or {}).get("initial_cash") or 1000000.0
    )
    archive_current(root, tag="replaced")

    primary = cleaned[0] if cleaned else None
    now = datetime.now(timezone.utc).isoformat()
    # Account history (rows, cash, holdings, paper_start) is continuous real-world state.
    # Switching or evicting strategies MUST preserve the existing ledger history and only
    # replace the strategy binding + clear stale unexecuted orders from the old strategy.
    document = dict(previous) if isinstance(previous, dict) else {
        "created_at": now,
        "paper_start": None,
        "version": 2,
        "rows": [],
    }
    document.update({
        "config": primary["config"] if primary else None,
        "strategy": primary["module"] if primary else None,
        "strategies": cleaned,
        "initial_cash": cash,
        "plan": None,
        "selection_reason": reason,
    })
    _write(root, document)
    return selection_state(root)


def reset_ledger(root: Path, *, initial_cash: float | None = None,
                 reason: str = "manual_reset") -> dict:
    """Dangerous explicit reset: archive current ledger and open a brand-new 1M empty account,
    preserving the active strategy binding so the next advance opens cleanly."""
    root = Path(root)
    previous = _read(root) or {}
    cash = float(initial_cash) if initial_cash is not None else float(
        previous.get("initial_cash") or 1000000.0
    )
    archive_current(root, tag="before-reset")
    now = datetime.now(timezone.utc).isoformat()
    document = {
        "config": previous.get("config"),
        "strategy": previous.get("strategy"),
        "strategies": list(previous.get("strategies") or []),
        "created_at": now,
        "paper_start": None,
        "initial_cash": cash,
        "version": 2,
        "rows": [],
        "plan": None,
        "selection_reason": reason,
    }
    _write(root, document)
    return selection_state(root)


def rollback_selection(root: Path, archive_id: str) -> dict:
    """Restore an archived paper ledger snapshot, backing up the current one first."""
    root = Path(root)
    if not isinstance(archive_id, str) or "/" in archive_id or "\\" in archive_id or not archive_id.startswith("ledger-") or not archive_id.endswith(".json"):
        raise ValueError("invalid archive_id")
    source = root / ARCHIVE_DIR / archive_id
    if not source.is_file():
        raise FileNotFoundError(f"archive not found: {archive_id}")
    restored = json.loads(source.read_text(encoding="utf-8"))
    if not isinstance(restored, dict) or not isinstance(restored.get("rows"), list):
        raise ValueError("archived ledger is malformed")
    archive_current(root, tag="before-rollback")
    restored["selection_reason"] = f"rollback:{archive_id}"
    _write(root, restored)
    return selection_state(root)


# ---------------------------------------------------------------------------
# Dual-Track Engine: Single Real Live (TWR NAV) + Parallel Paper Arena
# ---------------------------------------------------------------------------
_FREQ_NAME_DAYS = {
    "daily": 1, "day": 1, "1d": 1,
    "weekly": 5, "week": 5, "1w": 5,
    "biweekly": 10, "2w": 10,
    "monthly": 21, "month": 21, "1m": 21,
    "quarterly": 63, "quarter": 63, "1q": 63,
}


def frequency_label(rebalance_days: int) -> str:
    h = max(1, int(rebalance_days))
    if h <= 2:
        return "日频"
    if h <= 7:
        return "周频"
    if h <= 14:
        return "双周频"
    if h <= 35:
        return "月频"
    return "季频"


def graduation_schedule(rebalance_days: int) -> dict:
    """Square-root frequency scaling for paper-to-live incubation duration.

    T_min(H) = clip(ceil(28 * sqrt(H)), 30, 189) trading days
    N_min(H) = max(3, min(20, T_min(H) // H)) independent rebalance cycles
    """
    h = max(1, min(63, int(round(rebalance_days))))
    min_days = max(30, min(189, ceil(28.0 * sqrt(h))))
    min_rebalances = max(3, min(20, min_days // h))
    return {
        "rebalance_days": h,
        "frequency_label": frequency_label(h),
        "min_days": min_days,
        "min_rebalances": min_rebalances,
    }


def _read_config_doc(root: Path | None, config_rel: str | None) -> dict:
    if not root or not config_rel:
        return {}
    cfg = Path(root) / config_rel
    if not cfg.is_file():
        return {}
    try:
        doc = json.loads(cfg.read_text(encoding="utf-8"))
        return dict(doc) if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _read_config_params(root: Path | None, config_rel: str | None) -> dict:
    doc = _read_config_doc(root, config_rel)
    return dict(doc.get("params") or {}) if isinstance(doc.get("params"), dict) else {}


def _canonical_market_contract(market: dict | None) -> dict:
    m = dict(market or {}) if isinstance(market, dict) else {}
    raw_filters = m.get("filters") or ()
    norm_filters = []
    for item in raw_filters:
        if isinstance(item, dict) and item.get("field"):
            norm_filters.append({
                "field": str(item["field"]),
                "op": str(item.get("op") or "").lower(),
                "value": item.get("value"),
            })
    norm_filters.sort(key=lambda f: (f["field"], f["op"], json.dumps(f["value"], sort_keys=True, default=str)))
    out: dict = {}
    if m.get("scope"):
        out["scope"] = str(m["scope"])
    if m.get("index"):
        out["index"] = str(m["index"])
    if norm_filters:
        out["filters"] = norm_filters
    return out


def _effective_cn_a_filters(market_filters: list[dict] | None, *, default_exclude_st: bool = True) -> list[dict]:
    filters = [dict(f) for f in (market_filters or ()) if isinstance(f, dict) and f.get("field")]
    if default_exclude_st and not any(f.get("field") == "isST" for f in filters):
        filters.append({"field": "isST", "op": "eq", "value": 0})
    return filters


def _config_excludes_st(doc: dict | None) -> bool:
    if not isinstance(doc, dict):
        return False
    market = doc.get("market")
    if not isinstance(market, dict):
        return False
    for f in market.get("filters") or ():
        if not isinstance(f, dict) or str(f.get("field") or "") != "isST":
            continue
        op = str(f.get("op") or "").lower()
        try:
            num = float(f.get("value"))
        except (TypeError, ValueError):
            continue
        if (op in ("eq", "le") and num == 0.0) or (op in ("lt", "ne") and num == 1.0):
            return True
    return False


def save_reconcile_state(root: Path, state: dict) -> None:
    """Persist lightweight last-reconcile status (<2 KB) for UI/Control Room visibility."""
    target = Path(root) / RECONCILE_STATE
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {**dict(state), "updated_at": datetime.now(timezone.utc).isoformat()}
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


def read_reconcile_state(root: Path) -> dict | None:
    target = Path(root) / RECONCILE_STATE
    if not target.is_file():
        return None
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def write_feishu_heartbeat(root: Path, *, pid: int, ws_connected: bool, detail: str = "") -> None:
    """Atomically record Feishu daemon heartbeat for Control Room meta-monitoring."""
    import time as _time
    target = Path(root) / FEISHU_HEARTBEAT
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "at": _time.time(),
        "iso": datetime.now(timezone.utc).isoformat(),
        "pid": int(pid),
        "ws_connected": bool(ws_connected),
        "detail": str(detail or "")[:200],
    }
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=target.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(payload, stream, ensure_ascii=False, separators=(",", ":"))
            stream.flush()
            temp.replace(target)
        finally:
            temp.unlink(missing_ok=True)


def read_feishu_heartbeat(root: Path) -> dict | None:
    target = Path(root) / FEISHU_HEARTBEAT
    if not target.is_file():
        return None
    try:
        doc = json.loads(target.read_text(encoding="utf-8"))
        return doc if isinstance(doc, dict) else None
    except (OSError, ValueError):
        return None


def detect_rebalance_days(document: dict, root: Path | None = None) -> tuple[int, int, int | None]:
    """Infer effective rebalance cadence H from config params and realized ledger turnover."""
    params = _read_config_params(root, document.get("config"))
    cfg_h: int | None = None
    for key in ("rebalance_period", "rebalance_freq", "frequency", "rebalance_interval", "rebalance_days"):
        val = params.get(key)
        if isinstance(val, str) and val.strip().lower() in _FREQ_NAME_DAYS:
            cfg_h = _FREQ_NAME_DAYS[val.strip().lower()]
            break
        if isinstance(val, (int, float)) and isfinite(float(val)) and float(val) >= 1:
            cfg_h = max(1, min(63, int(round(float(val)))))
            break
    if cfg_h is None:
        for key in ("horizon", "holding_days", "hold_days"):
            val = params.get(key)
            if isinstance(val, (int, float)) and isfinite(float(val)) and float(val) >= 1:
                cfg_h = max(1, min(63, int(round(float(val)))))
                break
    if cfg_h is None:
        cfg_h = 5  # conservative weekly default for A-share cross-sectional strategies

    rows = document.get("rows") or []
    observed_h: int | None = None
    if len(rows) >= max(10, 2 * cfg_h):
        # Measure realized cadence by interval between actual rebalance sessions
        # (so smart partial-turnover strategies keeping winners are never penalized,
        # while idle strategies claiming high frequency cannot game the timer).
        rebal_days = sum(1 for r in rows[1:] if (r.get("trades") or ()))
        span_days = max(1, len(rows) - 1)
        if rebal_days > 0:
            observed_h = max(1, min(63, int(round(span_days / rebal_days))))
        else:
            observed_h = min(63, span_days)
    eff_h = max(cfg_h, observed_h) if observed_h is not None else cfg_h
    return eff_h, cfg_h, observed_h


def evaluate_graduation(document: dict, root: Path | None = None) -> dict:
    """Evaluate an arena ledger against frequency-calibrated paper-to-live graduation gates."""
    rows = document.get("rows") or []
    eff_h, cfg_h, obs_h = detect_rebalance_days(document, root)
    sched = graduation_schedule(eff_h)
    min_days = sched["min_days"]
    min_rebalances = sched["min_rebalances"]

    days = len(rows)
    rebalances = sum(1 for r in rows if (r.get("trades") or ()))
    baseline = float(rows[0]["equity"]) if rows and rows[0].get("equity") else None
    units = document.get("units")
    series = [
        v for r in rows
        if (v := _row_nav(r, baseline, units)) is not None and isfinite(v) and v > 0
    ]
    total_return: float | None = None
    max_drawdown: float | None = None
    sharpe: float | None = None
    if len(series) >= 2:
        total_return = series[-1] / series[0] - 1.0
        peak = series[0]
        mdd = 0.0
        daily_rets: list[float] = []
        for idx, val in enumerate(series):
            if val > peak:
                peak = val
            dd = val / peak - 1.0
            if dd < mdd:
                mdd = dd
            if idx > 0 and series[idx - 1] > 0:
                daily_rets.append(val / series[idx - 1] - 1.0)
        max_drawdown = mdd
        if len(daily_rets) >= 5:
            mean_r = sum(daily_rets) / len(daily_rets)
            var_r = sum((x - mean_r) ** 2 for x in daily_rets) / (len(daily_rets) - 1)
            std_r = sqrt(var_r) if var_r > 0 else 0.0
            if std_r > 1e-12:
                sharpe = mean_r / std_r * sqrt(252.0)
    elif len(series) == 1:
        total_return = 0.0
        max_drawdown = 0.0

    drifts = [
        abs(float(r["backtest"]["delta_bps"]))
        for r in rows
        if isinstance(r.get("backtest"), dict)
        and isinstance(r["backtest"].get("delta_bps"), (int, float))
        and isfinite(float(r["backtest"]["delta_bps"]))
    ]
    avg_drift_bps = (sum(drifts) / len(drifts)) if drifts else None

    bt_meta = document.get("backtest_meta") if isinstance(document.get("backtest_meta"), dict) else {}
    bt_mdd = bt_meta.get("oos_max_drawdown")
    if isinstance(bt_mdd, (int, float)) and isfinite(float(bt_mdd)):
        mdd_limit = min(0.25, max(0.15, abs(float(bt_mdd)) * 1.25))
    else:
        mdd_limit = 0.25

    duration_ok = days >= min_days and rebalances >= min_rebalances
    fidelity_ok = avg_drift_bps is None or avg_drift_bps <= 50.0
    risk_ok = max_drawdown is None or max_drawdown >= -mdd_limit
    performance_ok = (
        total_return is not None
        and total_return > 0.0
        and (sharpe is None or sharpe >= 0.50)
    )
    disqualified = bool(
        (max_drawdown is not None and max_drawdown < -0.25)
        or (len(drifts) >= 3 and avg_drift_bps is not None and avg_drift_bps > 150.0)
    )

    arena_status = str(document.get("arena_status") or document.get("status") or "active")
    if arena_status == "paused":
        stage = "paused"
    elif disqualified or arena_status == "disqualified":
        stage = "disqualified"
    elif duration_ok and fidelity_ok and risk_ok and performance_ok:
        stage = "graduated"
    else:
        stage = "incubating"

    day_ratio = min(1.0, days / min_days) if min_days > 0 else 1.0
    reb_ratio = min(1.0, rebalances / min_rebalances) if min_rebalances > 0 else 1.0
    progress = round(0.5 * day_ratio + 0.5 * reb_ratio, 4)

    blockers: list[str] = []
    if days < min_days:
        blockers.append(f"还需观察 {min_days - days} 个交易日（{days}/{min_days}）")
    if rebalances < min_rebalances:
        blockers.append(f"还需完成 {min_rebalances - rebalances} 次调仓（{rebalances}/{min_rebalances}）")
    if not fidelity_ok and avg_drift_bps is not None:
        blockers.append(f"盘口滑点偏差偏高（{avg_drift_bps:.1f} bps > 50 bps）")
    if not risk_ok and max_drawdown is not None:
        blockers.append(f"模拟回撤超限（{max_drawdown * 100:.1f}% < -{mdd_limit * 100:.1f}%）")
    if duration_ok and not performance_ok:
        blockers.append("模拟收益或夏普未达毕业门槛（需正收益且夏普 ≥ 0.50）")

    return {
        "stage": stage,
        "ready": stage == "graduated",
        "disqualified": disqualified,
        "progress": progress,
        "rebalance_days": eff_h,
        "configured_rebalance_days": cfg_h,
        "observed_rebalance_days": obs_h,
        "frequency_label": sched["frequency_label"],
        "days": days,
        "min_days": min_days,
        "rebalances": rebalances,
        "min_rebalances": min_rebalances,
        "total_return": total_return,
        "max_drawdown": max_drawdown,
        "mdd_limit": mdd_limit,
        "sharpe": None if sharpe is None else round(sharpe, 3),
        "avg_drift_bps": None if avg_drift_bps is None else round(avg_drift_bps, 2),
        "drift_samples": len(drifts),
        "gates": {
            "duration": duration_ok,
            "fidelity": fidelity_ok,
            "risk": risk_ok,
            "performance": performance_ok,
        },
        "blockers": blockers,
    }


def freeze_strategy_config(
    root: Path,
    *,
    arena_id: str,
    module: str,
    params: dict | None = None,
    market_filters: list[dict] | None = None,
    market_index: str | None = None,
    template_config: str | None = None,
    initial_cash: float = 1_000_000.0,
) -> str:
    """Write an immutable strategy config JSON under data/paper/configs/ so params never drift."""
    root = Path(root)
    slug = normalize_arena_id(arena_id)
    doc: dict | None = None
    candidates = [
        root / template_config if template_config else None,
        root / "configs" / f"{module.rsplit('.', 1)[-1]}.json",
        root / "configs" / "alpha158_dynamic_ridge.json",
    ]
    for cand in candidates:
        if cand is not None and cand.is_file():
            try:
                loaded = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    doc = dict(loaded)
                    break
            except (OSError, ValueError):
                continue
    if doc is None:
        doc = {
            "dataset_id": "cn_a",
            "market": {"scope": "CN_A_SH_SZ"},
            "accounting": "account",
            "benchmark_id": "nasdaq_composite",
        }
    doc.pop("intervals", None)
    doc["module"] = module
    doc["accounting"] = "account"
    doc["initial_cash"] = str(int(initial_cash)) if float(initial_cash).is_integer() else str(initial_cash)
    # Preserve explicit market contract & apply default compliance gate for CN A-share arenas.
    market = dict(doc.get("market") or {})
    if market_index:
        market["index"] = str(market_index)
    is_cn_a = str(doc.get("dataset_id") or "") == "cn_a" or str(market.get("scope") or "").startswith("CN_A")
    if market_filters is not None:
        market["filters"] = _effective_cn_a_filters(market_filters, default_exclude_st=is_cn_a)
        doc["market"] = market
    elif is_cn_a:
        market["filters"] = _effective_cn_a_filters(list(market.get("filters") or ()), default_exclude_st=True)
        doc["market"] = market
    if params is not None:
        doc["params"] = dict(params)
    rel = FROZEN_CONFIG_DIR / f"{slug}.json"
    dest = root / rel
    dest.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=dest.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(doc, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
            stream.flush()
            temp.replace(dest)
        finally:
            temp.unlink(missing_ok=True)
    return rel.as_posix()


def ensure_dual_track(
    root: Path,
    *,
    opening_day: str | None = None,
    initial_cash: float = 1_000_000.0,
) -> dict:
    """Idempotently initialize the Single Real Live ledger + migrate legacy ledger into Paper Arena."""
    root = Path(root)
    cash = float(initial_cash)
    live_doc = _read(root, "live")
    if live_doc is None:
        now = datetime.now(timezone.utc).isoformat()
        rows = []
        if opening_day:
            day_str = _day(opening_day)
            rows.append({
                "at": day_str,
                "equity": cash,
                "cash": cash,
                "positions": {},
                "units": cash,
                "nav": 1.0,
                "trades": [],
                "source": "standby_cash",
            })
        live_doc = {
            "version": 3,
            "mode": "live",
            "ledger_id": "live",
            "status": "standby",
            "idle_policy": "cash",
            "initial_cash": cash,
            "units": cash,
            "cashflows": [],
            "config": None,
            "strategy": None,
            "strategies": [],
            "strategy_started_at": None,
            "promoted_from": None,
            "pending_promotion": None,
            "created_at": now,
            "paper_start": _day(opening_day) if opening_day else None,
            "rows": rows,
            "plan": None,
            "selection_reason": "live_standby_init",
        }
        _write(root, live_doc, "live")

    migrated_arena: str | None = None
    legacy = _read(root, None)
    arena_folder = root / ARENA_DIR
    already_migrated = False
    if arena_folder.is_dir():
        for file in arena_folder.glob("*.json"):
            try:
                existing = json.loads(file.read_text(encoding="utf-8"))
                if isinstance(existing, dict) and existing.get("migrated_from_legacy"):
                    already_migrated = True
                    break
            except (OSError, ValueError):
                continue
    if legacy and legacy.get("strategy") and not already_migrated:
        short = str(legacy["strategy"]).rsplit(".", 1)[-1]
        slug = normalize_arena_id(short)
        lid = arena_ledger_id(slug)
        if _read(root, lid) is None:
            arena_doc = dict(legacy)
            arena_doc.update({
                "version": 3,
                "mode": "arena",
                "ledger_id": lid,
                "arena_id": slug,
                "label": slug,
                "arena_status": "active",
                "status": "active",
                "migrated_from_legacy": True,
            })
            _write(root, arena_doc, lid)
            migrated_arena = slug
    return {"live": _summary(live_doc), "migrated_arena": migrated_arena}


def record_standby_day(root: Path, day: str, *, ledger_id: str = "live") -> dict:
    """Record a flat pure-cash standby day on an uninvested live account (honest opportunity cost)."""
    root = Path(root)
    day_str = _day(day)
    document = _read(root, ledger_id)
    if document is None:
        ensure_dual_track(root, opening_day=day_str)
        document = _read(root, ledger_id)
    assert document is not None
    if document.get("config"):
        return _summary(document)
    rows = document["rows"]
    if rows and day_str <= rows[-1]["at"]:
        return _summary(document)
    last_cash = float(rows[-1]["cash"]) if rows else float(document.get("initial_cash") or 1_000_000.0)
    units = float(document.get("units") or last_cash)
    if not document.get("units"):
        document["units"] = units
    if not document.get("paper_start"):
        document["paper_start"] = day_str
    rows.append({
        "at": day_str,
        "equity": last_cash,
        "cash": last_cash,
        "positions": {},
        "units": units,
        "nav": last_cash / units if units > 0 else 1.0,
        "trades": [],
        "source": "standby_cash",
    })
    document["status"] = "standby"
    _write(root, document, ledger_id)
    return _summary(document)


def record_cashflow(
    root: Path,
    amount: float,
    *,
    at: str | None = None,
    note: str = "",
    ledger_id: str = "live",
) -> dict:
    """Record a real deposit (+) or withdrawal (-) using Unitized TWR NAV so NAV never jumps."""
    val = float(amount)
    if not isfinite(val) or abs(val) < 0.01:
        raise ValueError("cashflow amount must be a non-zero finite number")
    root = Path(root)
    document = _read(root, ledger_id)
    if document is None:
        ensure_dual_track(root, opening_day=at or today().isoformat())
        document = _read(root, ledger_id)
    assert document is not None
    rows = document["rows"]
    day_str = _day(at) if at else (rows[-1]["at"] if rows else today().isoformat())
    if rows:
        last = rows[-1]
        cur_cash = float(last.get("cash") if last.get("cash") is not None else last["equity"])
        cur_eq = float(last["equity"])
        cur_units = float(document.get("units") or document.get("initial_cash") or cur_eq)
        nav_before = (cur_eq / cur_units) if cur_units > 0 else 1.0
    else:
        cur_cash = float(document.get("initial_cash") or 1_000_000.0)
        cur_eq = cur_cash
        cur_units = float(document.get("units") or cur_cash)
        nav_before = 1.0
    if cur_cash + val < -1e-6:
        raise ValueError(f"可用现金 ¥{cur_cash:,.2f} 不足以取出 ¥{abs(val):,.2f}")
    units_delta = val / nav_before if nav_before > 0 else val
    new_units = cur_units + units_delta
    if new_units <= 0:
        raise ValueError("出金后账户份额必须大于 0")
    new_cash = max(0.0, cur_cash + val)
    new_eq = cur_eq + val
    new_nav = new_eq / new_units

    entry = {
        "at": day_str,
        "amount": round(val, 2),
        "nav_before": round(nav_before, 6),
        "units_delta": round(units_delta, 6),
        "note": str(note or "").strip()[:120],
        "recorded_at": datetime.now(timezone.utc).isoformat(),
    }
    document.setdefault("cashflows", []).append(entry)
    document["units"] = new_units
    if rows:
        rows[-1]["cash"] = new_cash
        rows[-1]["equity"] = new_eq
        rows[-1]["units"] = new_units
        rows[-1]["nav"] = new_nav
    else:
        document["paper_start"] = day_str
        rows.append({
            "at": day_str,
            "equity": new_eq,
            "cash": new_cash,
            "positions": {},
            "units": new_units,
            "nav": new_nav,
            "trades": [],
            "source": "standby_cash",
        })
    session = document.get("session")
    if isinstance(session, dict) and isinstance(session.get("cash"), (int, float)):
        session["cash"] = max(0.0, float(session["cash"]) + val)
    _write(root, document, ledger_id)
    return _summary(document)


def _canonical_strategy_key_from_parts(
    module: str | None,
    params: dict | None,
    market: dict | None = None,
) -> str:
    payload = {
        "module": str(module or ""),
        "params": dict(params or {}),
        "market": _canonical_market_contract(market),
    }
    return json.dumps(payload, sort_keys=True, ensure_ascii=False, default=str)


def _canonical_strategy_key(root: Path, module: str | None, config_rel: str | None) -> str:
    doc = _read_config_doc(root, config_rel)
    params = dict(doc.get("params") or {}) if isinstance(doc.get("params"), dict) else {}
    market = dict(doc.get("market") or {}) if isinstance(doc.get("market"), dict) else {}
    return _canonical_strategy_key_from_parts(module, params, market)


def resolve_arena_slot(
    root: Path,
    *,
    arena_id: str,
    module: str,
    params: dict | None = None,
    market_filters: list[dict] | None = None,
    market_index: str | None = None,
) -> tuple[str, bool, str | None]:
    """Resolve an immutable arena slot before freezing a config.

    Returns ``(resolved_arena_id, already_enrolled, challenger_tag)``.
    - If an existing arena already runs the exact same ``(module, params, market)``,
      returns its ``arena_id`` with ``already_enrolled=True`` so frozen configs are never overwritten.
    - If ``arena_id`` is free, returns ``(arena_id, False, None)``.
    - If ``arena_id`` is occupied by a *different* config (e.g. a legacy arena without ST filter
      or an older parameter set), mints a non-colliding Challenger slug so both run in parallel.
    """
    import hashlib

    root = Path(root)
    slug = normalize_arena_id(arena_id)
    eff_market: dict = {
        "scope": "CN_A_SH_SZ",
        "filters": _effective_cn_a_filters(market_filters, default_exclude_st=True),
    }
    if market_index:
        eff_market["index"] = str(market_index)
    target_key = _canonical_strategy_key_from_parts(module, params or {}, eff_market)

    folder = root / ARENA_DIR
    existing_by_slug: dict[str, dict] = {}
    if folder.is_dir():
        for file in sorted(folder.glob("*.json")):
            try:
                doc = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            cur_slug = str(doc.get("arena_id") or file.stem)
            existing_by_slug[cur_slug] = doc
            if _canonical_strategy_key(root, doc.get("strategy"), doc.get("config")) == target_key:
                return cur_slug, True, None

    if slug not in existing_by_slug:
        return slug, False, None

    # Occupied by a different config -> mint a clean Challenger slot without mutating the existing arena!
    old_doc = existing_by_slug[slug]
    old_cfg = _read_config_doc(root, old_doc.get("config"))
    old_excl_st = _config_excludes_st(old_cfg)
    new_excl_st = _config_excludes_st({"market": eff_market})
    if new_excl_st and not old_excl_st:
        cand = normalize_arena_id(f"{slug}_nost")
        if cand not in existing_by_slug:
            return cand, False, "去ST"
    digest = hashlib.sha1(target_key.encode("utf-8")).hexdigest()[:6]
    cand = normalize_arena_id(f"{slug[:72]}_{digest}")
    return cand, cand in existing_by_slug, f"v-{digest[:4]}"


def register_arena(
    root: Path,
    *,
    arena_id: str,
    module: str,
    config_rel: str,
    label: str | None = None,
    initial_cash: float = 1_000_000.0,
    backtest_meta: dict | None = None,
    reason: str = "auto_enroll",
) -> dict:
    """Idempotently enroll a healthy strategy config into the parallel Paper Arena."""
    root = Path(root)
    slug = normalize_arena_id(arena_id)
    lid = arena_ledger_id(slug)
    existing = _read(root, lid)
    if existing is not None:
        if backtest_meta:
            existing["backtest_meta"] = dict(backtest_meta)
            _write(root, existing, lid)
        summary = _summary(existing)
        summary["graduation"] = evaluate_graduation(existing, root)
        summary["created"] = False
        return summary

    # Deduplicate by canonical (module, params) across existing arenas so the same config never doubles.
    target_key = _canonical_strategy_key(root, module, config_rel)
    folder = root / ARENA_DIR
    if folder.is_dir():
        for file in sorted(folder.glob("*.json")):
            try:
                doc = json.loads(file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(doc, dict):
                continue
            if _canonical_strategy_key(root, doc.get("strategy"), doc.get("config")) == target_key:
                if backtest_meta:
                    doc["backtest_meta"] = dict(backtest_meta)
                    _write(root, doc, doc.get("ledger_id") or arena_ledger_id(file.stem))
                summary = _summary(doc)
                summary["graduation"] = evaluate_graduation(doc, root)
                summary["created"] = False
                return summary

    now = datetime.now(timezone.utc).isoformat()
    cash = float(initial_cash)
    doc = {
        "version": 3,
        "mode": "arena",
        "ledger_id": lid,
        "arena_id": slug,
        "label": str(label or slug),
        "arena_status": "active",
        "status": "active",
        "config": config_rel,
        "strategy": module,
        "strategies": [{"module": module, "config": config_rel, "weight": 1.0, "weight_source": "single"}],
        "initial_cash": cash,
        "units": cash,
        "created_at": now,
        "paper_start": None,
        "rows": [],
        "plan": None,
        "backtest_meta": dict(backtest_meta) if backtest_meta else None,
        "selection_reason": reason,
    }
    _write(root, doc, lid)
    summary = _summary(doc)
    summary["graduation"] = evaluate_graduation(doc, root)
    summary["created"] = True
    return summary


def list_arenas(root: Path, *, include_rows: bool = False) -> list[dict]:
    """List all parallel Paper Arena ledgers with frequency-calibrated graduation metrics."""
    root = Path(root)
    folder = root / ARENA_DIR
    if not folder.is_dir():
        return []
    items: list[dict] = []
    for file in sorted(folder.glob("*.json")):
        slug = file.stem
        if not _ARENA_SLUG_RE.match(slug):
            continue
        lid = arena_ledger_id(slug)
        try:
            doc = _read(root, lid)
        except (OSError, ValueError):
            continue
        if not doc:
            continue
        summary = _summary(doc)
        grad = evaluate_graduation(doc, root)
        rows = doc.get("rows") or []
        baseline = float(rows[0]["equity"]) if rows and rows[0].get("equity") else None
        units = doc.get("units")
        curve = [
            {"at": r["at"], "equity": r["equity"], "nav": _row_nav(r, baseline, units) or 1.0}
            for r in rows
        ]
        comp = _describe_composition(root, doc.get("strategy") or "", doc.get("config"))
        entry = {
            **summary,
            "arena_id": doc.get("arena_id") or slug,
            "ledger_id": lid,
            "label": doc.get("label") or slug,
            "arena_status": doc.get("arena_status") or doc.get("status") or "active",
            "graduation": grad,
            "composition": comp,
            "curve": curve,
        }
        if not include_rows:
            entry["rows"] = []
        items.append(entry)
    # Sort: graduated first, then active incubating by progress/return, paused/disqualified last
    order = {"graduated": 0, "incubating": 1, "paused": 2, "disqualified": 3}
    items.sort(key=lambda x: (
        order.get(x["graduation"]["stage"], 9),
        -(x["graduation"]["progress"] or 0.0),
        -(x["graduation"]["total_return"] or -999.0),
        x["arena_id"],
    ))
    return items


def set_arena_status(root: Path, arena_id: str, status: str, *, reason: str = "") -> dict:
    if status not in ("active", "paused", "disqualified"):
        raise ValueError(f"unsupported arena status: {status}")
    lid = arena_ledger_id(arena_id)
    doc = _read(root, lid)
    if doc is None:
        raise FileNotFoundError(f"arena not found: {arena_id}")
    doc["arena_status"] = status
    doc["status"] = status
    if reason:
        doc["status_reason"] = reason
    _write(root, doc, lid)
    out = _summary(doc)
    out["graduation"] = evaluate_graduation(doc, root)
    return out


def propose_promotion(root: Path, arena_id: str, *, reason: str = "") -> dict:
    """Attach a pending graduation promotion proposal onto Real Live (awaits user approval)."""
    root = Path(root)
    lid = arena_ledger_id(arena_id)
    arena_doc = _read(root, lid)
    if arena_doc is None:
        raise FileNotFoundError(f"arena not found: {arena_id}")
    ensure_dual_track(root)
    live_doc = _read(root, "live")
    assert live_doc is not None
    grad = evaluate_graduation(arena_doc, root)
    proposal = {
        "arena_id": normalize_arena_id(arena_id),
        "label": arena_doc.get("label") or arena_id,
        "strategy": arena_doc.get("strategy"),
        "config": arena_doc.get("config"),
        "proposed_at": datetime.now(timezone.utc).isoformat(),
        "reason": reason or f"{arena_doc.get('label') or arena_id} 已完成 {grad['days']} 交易日 / {grad['rebalances']} 次调仓并全部达标",
        "graduation": grad,
    }
    live_doc["pending_promotion"] = proposal
    _write(root, live_doc, "live")
    return proposal


def confirm_promotion(root: Path, arena_id: str, *, reason: str = "user_approved_promotion") -> dict:
    """Promote a graduated Paper Arena strategy into the Single Real Live account after user confirmation."""
    root = Path(root)
    slug = normalize_arena_id(arena_id)
    arena_doc = _read(root, arena_ledger_id(slug))
    if arena_doc is None:
        raise FileNotFoundError(f"arena not found: {slug}")
    if not arena_doc.get("strategy") or not arena_doc.get("config"):
        raise ValueError(f"arena {slug} has no valid frozen strategy config")
    ensure_dual_track(root)
    archive_current(root, tag="before-promote", ledger_id="live")
    live_doc = _read(root, "live")
    assert live_doc is not None
    rows = live_doc.get("rows") or []
    started_at = rows[-1]["at"] if rows else today().isoformat()
    live_doc.update({
        "status": "active",
        "strategy": arena_doc["strategy"],
        "config": arena_doc["config"],
        "strategies": _doc_strategies(arena_doc),
        "backtest_meta": arena_doc.get("backtest_meta"),
        "promoted_from": slug,
        "strategy_started_at": started_at,
        "pending_promotion": None,
        "plan": None,
        "selection_reason": f"{reason}:{slug}",
    })
    _write(root, live_doc, "live")
    return _summary(live_doc)


def dismiss_promotion(root: Path, *, reason: str = "user_dismissed") -> dict:
    root = Path(root)
    live_doc = _read(root, "live")
    if live_doc is None:
        return report(root, ledger_id="live")
    live_doc["pending_promotion"] = None
    live_doc["selection_reason"] = reason
    _write(root, live_doc, "live")
    return _summary(live_doc)
