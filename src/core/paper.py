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
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

LEDGER = Path("data") / "paper" / "ledger.json"

_ST_NAME_RE = re.compile(r"(?:^s?\*?(?:st|pt)|^退市|退$)", re.IGNORECASE)


def is_st_name(name: str | None) -> bool:
    """Return True when an A-share security name carries an ST/PT or delisting risk tag."""
    if not isinstance(name, str):
        return False
    compact = "".join(name.split())
    return bool(compact) and bool(_ST_NAME_RE.search(compact))


def path(root: Path) -> Path:
    return Path(root) / LEDGER


def _read(root: Path) -> dict | None:
    target = path(root)
    if not target.exists():
        return None
    document = json.loads(target.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or not isinstance(document.get("rows"), list):
        raise ValueError("paper ledger is malformed: rows must be a list")
    return document


def _write(root: Path, document: dict) -> None:
    document["updated_at"] = datetime.now(timezone.utc).isoformat()
    target = path(root)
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


def _summary(document: dict) -> dict:
    rows = document["rows"]
    today = rows[-1] if rows else None
    previous = rows[-2] if len(rows) > 1 else None
    baseline = rows[0]["equity"] if rows else None
    change = None if today is None or previous is None else today["equity"] - previous["equity"]
    return {
        "config": document.get("config"),
        "strategy": document.get("strategy"),
        "created_at": document.get("created_at"),
        "paper_start": document.get("paper_start"),
        "initial_cash": document.get("initial_cash"),
        "baseline": baseline,
        "rows": rows,
        "plan": document.get("plan"),
        "session": document.get("session"),
        "today": None if today is None else {
            "at": today["at"], "equity": today["equity"], "run_id": today.get("run_id"),
            "trades": list(today.get("trades") or ()),
            "cash": today.get("cash"), "positions": dict(today.get("positions") or {}),
        },
        "previous": None if previous is None else {"at": previous["at"], "equity": previous["equity"]},
        "change": change,
        "change_pct": None if change is None or not previous["equity"] else change / previous["equity"],
        "since_start_pct": None if not baseline else today["equity"] / baseline - 1.0,
        "days": len(rows),
    }


def report(root: Path) -> dict:
    """账本的当前状态；还没开户时返回一份空账本，而不是报错。"""
    document = _read(root)
    if document is None:
        return {"config": None, "strategy": None, "created_at": None, "paper_start": None,
                "initial_cash": None, "baseline": None, "rows": [], "today": None, "plan": None,
                "session": None, "previous": None, "change": None, "change_pct": None,
                "since_start_pct": None, "days": 0}
    return _summary(document)


def record(root: Path, *, config: str, strategy: str, start: str, run_id: str, last_at: str,
           final_equity: float, equity: list[dict], initial_cash: float | None = None,
           trades: list[dict] | None = None, plan: dict | None = None) -> dict:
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
    document = _read(root)
    if document is None:
        document = {"config": config, "strategy": strategy,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "paper_start": opening, "initial_cash": initial_cash,
                    "rows": [], "version": 2}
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
            _write(root, document)
        return _summary(document)
    seen = {row["at"] for row in rows}
    if rows and at < rows[-1]["at"]:
        raise ValueError(f"paper ledger is append-only: {at} precedes {rows[-1]['at']}")
    days = [opening]
    for point in equity:
        days.append(_day(str(point["at"])))
    opening_cash = float(initial_cash) if initial_cash is not None else value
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
        if day_trades.get(day):
            row["trades"] = day_trades[day]
        rows.append(row)
        seen.add(day)
    if at not in seen:
        state = states.get(at) or {"cash": opening_cash, "positions": {}}
        row = {"at": at, "equity": value, "cash": state["cash"],
               "positions": state["positions"], "run_id": run_id}
        if day_trades.get(at):
            row["trades"] = day_trades[at]
        rows.append(row)
    document.pop("plan", None)
    document["rows"] = sorted(rows, key=lambda row: row["at"])
    if plan is not None:
        document["plan"] = plan
    _write(root, document)
    return _summary(document)


def save_plan(root: Path, plan: dict) -> None:
    document = _read(root)
    if not document or plan["as_of"] != document["rows"][-1]["at"]:
        raise ValueError("plan date differs from the latest account")
    document["plan"] = plan
    _write(root, document)


def append_close(root, row, plan):
    document = _read(root)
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
    document["rows"].append({**row, "executed_plan": plan})
    _write(root, document)


def note_failure(root, day, error):
    document = _read(root)
    plan = active_plan(document or {})
    if not plan or plan["next_session"] != day:
        return
    incidents = plan.setdefault("incidents", [])
    if not incidents or incidents[-1]["error"] != error:
        incidents.append({"at": datetime.now(timezone.utc).isoformat(), "error": error})
        _write(root, document)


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


def expire_orders(root, now):
    document = _read(root)
    plan = active_plan(document or {})
    if not plan or not plan.get("submission") or now.isoformat()[:19] < plan["next_session"] + "T15:00:00":
        return
    session = document.get("session")
    if not session:
        session = start_session(document, plan, now)
    session["cancelled"].extend({**o, "reason": "day_expired", "expired_at": now.isoformat()}
                                for o in session.pop("pending", []))
    _write(root, document)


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
) -> dict:
    """Reserve day orders and match their remaining shares against later quotes."""
    from decimal import Decimal
    from zoneinfo import ZoneInfo
    from protocol import Bar, Side, _json_value

    document = _read(root)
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
                _write(root, document)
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
        _write(root, document)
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
    updated = not existing
    levels = session["levels"]
    previous_reasons = {o["order_id"]: o.get("reason") for o in session["pending"]}
    for order in list(session["pending"]):
        sym, side = order["symbol"], order["side"]
        q = quotes.get(sym)
        stamp = quote_time(q, current_now)
        if not stamp:
            if order.get("reason") != "no_fresh_opposite_quote":
                order["reason"] = "no_fresh_opposite_quote"
                updated = True
            continue
        if stamp <= datetime.fromisoformat(order.get("checked_at", submission["at"])):
            continue
        updated = True
        order["checked_at"] = stamp.isoformat()
        observed.setdefault(sym, {"quote": {**q, "bid": list(q.get("bid") or ()), "ask": list(q.get("ask") or ())}, "received_at": current_now.isoformat()})
        level = touch(q, side, current_now)
        key = side + ":" + sym
        if not level:
            levels.pop(key, None)
            order["reason"] = "no_fresh_opposite_quote"
            continue
        px, size = level
        last = levels.get(key, {})
        available = size
        if last.get("price") == px:
            available = min(size, last["available"] + max(0, size - last["size"]))
        depth = levels[key] = {"price": px, "size": size, "available": available}
        if (side == "buy" and px > order["limit"]) or (side == "sell" and px < order["limit"]):
            order["reason"] = "limit_not_marketable"
            continue
        qty = min(order["shares"], available)
        minimum, step = (rules.check_config["params"][k] for k in ("min_qty", "step"))
        if qty != order["shares"] and (side == "buy" or qty != session["positions"].get(sym)):
            qty = minimum + (qty - minimum) // step * step if qty >= minimum else 0
        if not qty:
            order["reason"] = "insufficient_book_depth"
            continue
        closes[sym] = q["previous_close"]
        marks[sym] = Decimal(str(px))
        if set(session["positions"]) - marks.keys():
            raise ValueError("missing live reference for held securities")
        live_rules = copy(rules)
        live_rules.price_config = {"model": "tick", "params": {"ticks": 0, "tick": rules.check_config["params"]["tick"]}}
        prior = [t for t in session["trades"] if t["order_id"] == order["order_id"]]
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
            order["reason"] = fill.reason
            continue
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
    for order in session["pending"]:
        if order.get("reason") != previous_reasons[order["order_id"]]:
            plan.setdefault("events", []).append({"at": current_now.isoformat(), "symbol": order["symbol"],
                "order_id": order["order_id"], "reason": order["reason"], "shares": order["shares"]})
    if not updated:
        return _summary(document)
    session["open_marks"].update({sym: float(mark) for sym, mark in marks.items() if sym not in session["open_marks"]})
    _write(root, document)
    return _summary(document)


def compare_close(root, previous, row, rules, limits, daily, previous_closes):
    """Replay the same intents with the configured backtest fill and fee models."""
    from decimal import Decimal
    document = _read(root)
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
    document = _read(root)
    if document["rows"][-1] != row:
        raise ValueError("account changed during reconciliation")
    document["rows"][-1]["backtest"] = result
    _write(root, document)
    return result


def close_observed(root, book, day, marks, *, allow_hold_only: bool = False):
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
    append_close(root, row, plan)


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
        cost_basis = {}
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


def accounts(root: Path, days: list[str]) -> dict[str, dict]:
    """账本在每一个指定日期收盘时的账户状态。

    ``predict`` 要求决策日之前每一天都有一份真实账户，而账本是从开户那天开始
    记的：更早的日子账户还不存在，它当然也没有持仓、没有花掉一分钱。所以早于
    开户日的日期一律返回开户时的状态，这不是填补，是"那时账户确实是空的"。
    """
    document = _read(root)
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


def archive_current(root: Path, *, tag: str = "") -> str | None:
    """Atomically back up the current paper ledger into data/paper/archive/ before replacing it."""
    root = Path(root)
    current = path(root)
    if not current.is_file():
        return None
    doc = _read(root)
    if not doc or (not doc.get("strategy") and not doc.get("rows")):
        return None
    folder = root / ARCHIVE_DIR
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    short = str(doc.get("strategy") or "empty").rsplit(".", 1)[-1]
    short = re.sub(r"[^A-Za-z0-9_-]", "", short)[:32] or "ledger"
    suffix = f"-{re.sub(r'[^A-Za-z0-9_-]', '', tag)[:20]}" if tag else ""
    name = f"ledger-{stamp}-{short}{suffix}.json"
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
