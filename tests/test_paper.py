"""账本只记开户之后的日子，且只追加；这两条是"实盘"两个字的全部含义。"""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from core import paper


def points(*rows):
    return [{"at": at, "equity": equity} for at, equity in rows]


def execute_at_touch(root, *, now, quotes, **kwargs):
    from datetime import timedelta
    quotes = {k: {**q, "bid": (q["open"], 2000), "ask": (q["open"], 2000),
                  "data_at": now.isoformat()} for k, q in quotes.items()}
    admission = paper.execute_open_quotes(root, now=now, quotes=quotes, **kwargs)
    assert admission["session"] is None and "submission" in admission["plan"]
    repeated = paper.execute_open_quotes(root, now=now, quotes=quotes, **kwargs)
    assert repeated["session"] is None
    later = now + timedelta(seconds=3)
    return paper.execute_open_quotes(root, now=later,
        quotes={k: {**q, "data_at": later.isoformat()} for k, q in quotes.items()}, **kwargs)


class PaperLedgerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_resume_stops_after_close_comparison_and_next_plan(self):
        from datetime import datetime
        now = datetime.fromisoformat("2026-12-10T21:00:00+08:00")
        old = {"at": "2026-12-09"}
        plan = {"as_of": old["at"], "next_session": "2026-12-10"}
        book = {"rows": [old], "session": {"at": plan["next_session"]}}
        self.assertIsNone(paper.due_close(book, now.replace(hour=10)))
        self.assertEqual(paper.due_close(book, now), "2026-12-10")
        book.pop("session")
        book["plan"] = plan
        self.assertEqual(paper.due_close(book, now.replace(day=11)), "2026-12-10")
        book.pop("plan")
        row = {"at": "2026-12-10", "source": "sina_best_quote",
               "executed_plan": {**plan, "submission": {"orders": []}}}
        book["rows"].append(row)
        self.assertEqual(paper.due_close(book, now), row["at"])
        book["plan"] = {"as_of": row["at"], "next_session": "2026-12-11"}
        self.assertEqual(paper.due_close(book, now), row["at"])
        row["backtest"] = {"quantity": 0}
        self.assertIsNone(paper.due_close(book, now))
        self.assertIsNone(paper.due_close({"rows": []}, now))

    def test_watcher_resumes_a_closed_session_once_at_login(self):
        from datetime import datetime
        from threading import RLock
        from unittest.mock import Mock, patch
        from backend import CommandPort
        port = CommandPort.__new__(CommandPort)
        port._root = self.root.resolve()
        port._paper_lock = RLock()
        port._stop_console = Mock()
        port._stop_console.wait.side_effect = [False, False, True]
        port._paper_execute_open = Mock()
        self.record(start="2026-12-09", last_at="2026-12-09",
                    equity=points(("2026-12-09", 1_000_000.0)))
        plan = {"as_of": "2026-12-09", "next_session": "2026-12-10", "orders": []}
        paper.save_plan(self.root, plan)

        def settle(config, day):
            self.assertEqual(config, port._root / "a.json")
            self.assertEqual(day, plan["next_session"])
            paper.close_observed(self.root, paper.report(self.root), day, {})
            paper.save_plan(self.root, {"as_of": day, "next_session": "2026-12-11", "orders": []})

        port._advance_account = Mock(side_effect=settle)
        with patch("backend.datetime") as clock, patch("backend.time.monotonic", side_effect=[0, 0, 61, 61]):
            clock.now.return_value = datetime.fromisoformat("2026-12-10T21:00:00+08:00")
            port._watch_paper()
        port._advance_account.assert_called_once()
        port._paper_execute_open.assert_not_called()
        self.assertEqual(len(paper.report(self.root)["rows"]), 2)

    def record(self, **overrides):
        values = {"config": "a.json", "strategy": "s", "start": "2026-12-02",
                  "run_id": "r1", "last_at": "2026-12-02", "final_equity": 1_000_000.0,
                  "equity": points(("2026-12-02", 1_000_000.0)), "initial_cash": 1_000_000.0}
        values.update(overrides)
        return paper.record(self.root, **values)

    def test_mark_reads_quotes_only_until_the_shanghai_session_is_settled(self):
        from datetime import datetime
        from unittest.mock import Mock, patch
        from backend import CommandPort
        port = object.__new__(CommandPort)
        port._root, port._data, port._paper_job = self.root, object(), {}
        port._paper_quotes = Mock(return_value={})
        (self.root / "strategy.json").touch()
        row = {"at": "2026-12-08", "positions": {"sh.600000": 100}}
        report = {"config": "strategy.json", "today": row, "rows": [row]}
        with patch("backend.paper.report", return_value=report), patch("backend.datetime") as clock:
            clock.now.return_value = datetime.fromisoformat("2026-12-08T16:30:00+08:00")
            self.assertIsNone(port._paper_state()["live"])
            port._paper_quotes.assert_not_called()
            clock.now.return_value = datetime.fromisoformat("2026-12-09T10:00:00+08:00")
            self.assertIsNone(port._paper_state()["live"])
            port._paper_quotes.assert_called_once_with(["sh.600000"])

    def test_opening_day_is_the_first_row(self):
        report = self.record()
        self.assertEqual(report["paper_start"], "2026-12-02")
        self.assertEqual([row["at"] for row in report["rows"]], ["2026-12-02"])
        self.assertEqual(report["baseline"], 1_000_000.0)
        self.assertIsNone(report["change"])

    def test_days_before_opening_are_never_written(self):
        report = self.record(equity=points(("2026-11-30", 900_000.0),
                                           ("2026-12-01", 950_000.0),
                                           ("2026-12-02", 1_000_000.0)))
        self.assertEqual([row["at"] for row in report["rows"]], ["2026-12-02"])

    def test_open_wait_preserves_reservation_until_day_expires(self):
        from datetime import datetime, timedelta
        from tests.fee_fixture import settlement
        now = datetime.fromisoformat("2026-12-03T09:30:01+08:00")
        sym = "sh.600000"
        self.record(plan={"as_of": "2026-12-02", "next_session": "2026-12-03",
                          "created_at": "2026-12-02T18:00:00+08:00",
                          "orders": [{"side": "buy", "symbol": sym, "shares": 100}]})
        engine = settlement(1_000_000)
        args = dict(rules=engine.trade_rules, limits=engine.limits,
                    liquidity_as_of=now.date() - timedelta(days=1), amount20={sym: 1e8},
                    volume20={sym: 1e7})
        waiting = paper.execute_open_quotes(self.root, quotes={}, now=now, **args)
        self.assertIn("waiting_since", waiting["plan"])
        later = now + timedelta(seconds=2)
        admitted = paper.execute_open_quotes(self.root, now=later, quotes={sym: {
            "date": "2026-12-03", "previous_close": 10, "price": 10, "volume": 5000,
            "data_at": later.isoformat(), "ask": [10.01, 1000]}}, **args)
        self.assertGreater(float(admitted["plan"]["submission"]["reserved_cash"]), 1001)
        expired = paper.execute_open_quotes(self.root, quotes={}, now=later + timedelta(seconds=16), **args)
        self.assertEqual(expired["session"]["pending"][0]["reason"], "no_fresh_opposite_quote")
        paper.expire_orders(self.root, later.replace(hour=15))
        expired = paper.report(self.root)
        self.assertEqual(expired["session"]["cancelled"][0]["reason"], "day_expired")
        self.assertEqual(expired["session"]["trades"], [])
        self.assertEqual(expired["session"]["cash"], 1_000_000)

    def test_missed_sessions_are_filled_from_the_next_replay(self):
        self.record()
        report = self.record(last_at="2026-12-04", final_equity=1_030_000.0,
                             equity=points(("2026-12-02", 1_000_000.0),
                                           ("2026-12-03", 1_010_000.0),
                                           ("2026-12-04", 1_030_000.0)))
        self.assertEqual([row["at"] for row in report["rows"]],
                         ["2026-12-02", "2026-12-03", "2026-12-04"])
        # 12-02 was already recorded and keeps its first value.
        self.assertEqual(report["rows"][0]["equity"], 1_000_000.0)
        self.assertEqual(report["change_pct"], (1_030_000.0 - 1_010_000.0) / 1_010_000.0)

    def test_same_day_twice_writes_one_row(self):
        self.record()
        report = self.record(final_equity=1_050_000.0,
                             equity=points(("2026-12-02", 1_050_000.0)))
        self.assertEqual(len(report["rows"]), 1)
        self.assertEqual(report["rows"][0]["equity"], 1_000_000.0)

    def test_a_past_day_cannot_be_inserted(self):
        self.record(last_at="2026-12-04", final_equity=1_030_000.0,
                    equity=points(("2026-12-02", 1_000_000.0), ("2026-12-04", 1_030_000.0)))
        with self.assertRaises(ValueError):
            self.record(last_at="2026-12-03", final_equity=1_010_000.0,
                        equity=points(("2026-12-03", 1_010_000.0)))

    def test_a_frozen_method_cannot_be_swapped(self):
        self.record()
        with self.assertRaises(ValueError):
            self.record(config="b.json")

    def test_an_empty_ledger_reads_instead_of_raising(self):
        report = paper.report(self.root)
        self.assertEqual(report["rows"], [])
        self.assertEqual(report["days"], 0)
        self.assertFalse((self.root / paper.LEDGER).exists())

    def test_the_file_records_the_opening_cash(self):
        self.record()
        document = json.loads((self.root / paper.LEDGER).read_text(encoding="utf-8"))
        self.assertEqual(document["initial_cash"], 1_000_000.0)
        self.assertEqual(document["paper_start"], "2026-12-02")

    def test_trades_land_on_the_day_they_settled(self):
        report = self.record(trades=[
            {"trade_date": "2026-12-02", "symbol": "sh.600000", "side": "buy",
             "shares": 100, "price": 10.0, "gross_amount": 1000.0},
            {"trade_date": "2026-12-01", "symbol": "sh.600000", "side": "buy",
             "shares": 100, "price": 9.0, "gross_amount": 900.0},
        ])
        # A trade settled before opening is not part of this book.
        self.assertEqual([t["symbol"] for t in report["today"]["trades"]], ["sh.600000"])
        self.assertEqual(report["rows"][0]["trades"][0]["shares"], 100)

    def test_replay_does_not_duplicate_todays_trades(self):
        self.record(trades=[{"trade_date": "2026-12-02", "symbol": "sh.600000",
                             "side": "buy", "shares": 100, "price": 10.0,
                             "gross_amount": 1000.0}])
        report = self.record(final_equity=1_050_000.0,
                             equity=points(("2026-12-02", 1_050_000.0)),
                             trades=[{"trade_date": "2026-12-02", "symbol": "sh.600000",
                                      "side": "buy", "shares": 100, "price": 10.0,
                                      "gross_amount": 1000.0}])
        self.assertEqual(len(report["rows"]), 1)
        self.assertEqual(len(report["today"]["trades"]), 1)

    def test_cash_and_positions_come_from_the_fills(self):
        report = self.record(trades=[
            {"trade_date": "2026-12-02", "symbol": "sh.600000", "side": "buy",
             "shares": 100, "price": 10.0, "gross_amount": 1000.0,
             "commission": 5.0, "stamp_duty": 0.0, "transfer_fee": 0.1},
        ])
        row = report["rows"][0]
        self.assertAlmostEqual(row["cash"], 1_000_000.0 - 1000.0 - 5.1)
        self.assertEqual(row["positions"], {"sh.600000": 100})

    def test_a_sale_returns_the_proceeds_after_fees(self):
        report = self.record(trades=[
            {"trade_date": "2026-12-02", "symbol": "sh.600000", "side": "buy",
             "shares": 100, "price": 10.0, "gross_amount": 1000.0},
            {"trade_date": "2026-12-02", "symbol": "sh.600000", "side": "sell",
             "shares": 100, "price": 11.0, "gross_amount": 1100.0,
             "stamp_duty": 1.0},
        ])
        row = report["rows"][0]
        self.assertAlmostEqual(row["cash"], 1_000_000.0 - 1000.0 + 1100.0 - 1.0)
        self.assertEqual(row["positions"], {})

    def test_days_before_opening_get_the_opening_account(self):
        self.record(trades=[{"trade_date": "2026-12-02", "symbol": "sh.600000",
                             "side": "buy", "shares": 100, "price": 10.0,
                             "gross_amount": 1000.0}])
        account = paper.accounts(self.root, ["2026-11-30", "2026-12-02"])
        # Before the book opened the account did not exist, so it held nothing.
        self.assertEqual(account["2026-11-30"]["positions"], {})
        self.assertEqual(account["2026-11-30"]["cash"], 1_000_000.0)
        self.assertEqual(account["2026-12-02"]["positions"], {"sh.600000": 100})

    def test_saved_order_is_filled_once_at_the_next_open(self):
        from types import SimpleNamespace
        from tests.fee_fixture import settlement
        from tests.settlement_fixture import SettlementFixture
        case = SettlementFixture()
        data = SimpleNamespace(records=case.inputs()[:2], calendar=case.calendar[:3])
        days = [d.isoformat() for d in data.calendar]
        rows = [{"at": days[0], "cash": 100000, "equity": 100000, "positions": {}}]
        plan = {"as_of": days[0], "created_at": days[0] + "T18:00:00+08:00",
                "next_session": days[1], "orders": []}
        flat = paper.settle(data, settlement(100000), rows, plan, days[1])
        self.assertEqual((flat["equity"], flat["trades"]), (100000, []))
        plan["orders"] = [{"symbol": "000001", "shares": 100, "side": "buy"}]
        bought = paper.settle(data, settlement(100000), rows, plan, days[1])
        self.assertEqual(bought["positions"], {"000001": 100})
        self.assertEqual(len(bought["trades"]), 1)
        self.assertLess(bought["equity"], flat["equity"])
        plan["orders"] = [{"symbol": "000001", "shares": 100, "side": "sell"}]
        rejected = paper.settle(data, settlement(100000), rows, plan, days[1])
        self.assertEqual(rejected["trades"], [])
        self.assertEqual(rejected["cancelled"][0]["shares"], 100)
        self.assertTrue(rejected["cancelled"][0]["reason"])
        plan["created_at"] = days[1] + "T10:00:00+08:00"
        with self.assertRaisesRegex(ValueError, "before the session"):
            paper.settle(data, settlement(100000), rows, plan, days[1])

    def test_plan_uses_the_settled_account(self):
        self.record()
        with self.assertRaisesRegex(ValueError, "missing the account"):
            paper.accounts(self.root, ["2026-12-03"])
        paper.save_plan(self.root, {"as_of": "2026-12-02", "orders": []})
        self.record(last_at="2026-12-03", equity=points(("2026-12-03", 999000)))
        self.assertIsNone(paper.report(self.root)["plan"])
        with self.assertRaisesRegex(ValueError, "plan date"):
            paper.save_plan(self.root, {"as_of": "2026-12-02", "orders": []})

    def test_the_plan_is_reported_with_the_book(self):
        plan = {"as_of": "2026-12-02", "next_session": "2026-12-03",
                "orders": [{"symbol": "sh.600000", "side": "buy", "shares": 200}]}
        report = self.record(plan=plan)
        self.assertEqual(report["plan"]["orders"][0]["shares"], 200)
        reopened = paper.report(self.root)
        self.assertEqual(reopened["plan"]["next_session"], "2026-12-03")

    def test_live_open_executes_at_0930_marks_intraday_and_reconciles_at_close(self):
        from datetime import date, datetime
        from zoneinfo import ZoneInfo
        from tests.fee_fixture import settlement

        zone = ZoneInfo("Asia/Shanghai")
        plan = {
            "as_of": "2026-12-02",
            "next_session": "2026-12-03",
            "created_at": "2026-12-02T18:00:00+08:00",
            "orders": [
                {"symbol": "sh.600000", "side": "buy", "shares": 1000, "reason": "regime_h8"},
                {"symbol": "sz.000001", "side": "buy", "shares": 1000, "reason": "regime_h8"},
            ],
        }
        self.record(plan=plan)
        book_rules = settlement(1_000_000)
        quotes = {
            "sh.600000": {
                "code": "sh.600000", "name": "浦发银行", "open": 10.0, "previous_close": 9.9,
                "price": 10.5, "high": 10.6, "low": 9.95, "volume": 500_000, "amount": 5_100_000.0,
                "date": "2026-12-03", "time": "09:31:00", "data_at": "2026-12-03T09:31:00+08:00",
            },
            "sz.000001": {
                "code": "sz.000001", "name": "平安银行", "open": 0.0, "previous_close": 12.0,
                "price": 12.0, "high": 0.0, "low": 0.0, "volume": 0, "amount": 0.0,
                "date": "2026-12-03", "time": "09:31:00", "data_at": "2026-12-03T09:31:00+08:00",
            },
        }
        kwargs = dict(
            rules=book_rules.trade_rules, limits=book_rules.limits,
            liquidity_as_of=date(2026, 12, 2),
            amount20={"sh.600000": 100_000_000.0, "sz.000001": 100_000_000.0},
            volume20={"sh.600000": 10_000_000.0, "sz.000001": 10_000_000.0},
            quotes=quotes,
        )
        # Refuses before 09:30 open.
        with self.assertRaisesRegex(ValueError, "has not opened"):
            paper.execute_open_quotes(self.root, now=datetime(2026, 12, 3, 9, 24, tzinfo=zone), **kwargs)

        # Executes immediately at 09:31 using live opening quote (no EOD download needed).
        summary = execute_at_touch(self.root, now=datetime(2026, 12, 3, 9, 31, tzinfo=zone), **kwargs)
        self.assertIsNone(summary["plan"])
        session = summary["session"]
        self.assertEqual(session["at"], "2026-12-03")
        self.assertEqual(session["positions"], {"sh.600000": 1000})
        self.assertEqual(len(session["trades"]), 1)
        self.assertEqual(session["cancelled"][0]["symbol"], "sz.000001")
        self.assertEqual(session["cancelled"][0]["reason"], "suspended_or_zero_volume")

        # Live intraday MTM reflects price rising to 10.50 without mutating rows.
        live = paper.mark_live(summary, quotes, now=datetime(2026, 12, 3, 10, 15, tzinfo=zone))
        self.assertEqual(live["phase"], "trading")
        mark = live["marks"]["sh.600000"]
        self.assertEqual(mark["price"], 10.5)
        self.assertAlmostEqual(mark["cost"], 10.0, delta=0.05)
        self.assertAlmostEqual(mark["pnl"], live["change"], places=2)
        self.assertGreater(live["change"], 400.0)
        self.assertEqual(len(paper.report(self.root)["rows"]), 1)

        # EOD reconciliation appends close row and clears intraday session.
        paper.close_observed(self.root, summary, session["at"], {"sh.600000": 10.5})
        self.assertEqual(paper.report(self.root)["rows"][-1]["trades"], session["trades"])
        closed = paper.report(self.root)
        self.assertIsNone(closed["session"])
        self.assertEqual([r["at"] for r in closed["rows"]], ["2026-12-02", "2026-12-03"])

    def test_reserved_order_uses_only_post_submission_depth_and_never_replays_at_close(self):
        from datetime import datetime, timedelta
        from tests.fee_fixture import settlement

        sym = "sh.600000"
        now = datetime.fromisoformat("2026-12-03T10:30:00+08:00")
        intent = {"symbol": sym, "side": "buy", "shares": 1000}
        plan = {"as_of": "2026-12-02", "next_session": "2026-12-03",
                "created_at": "2026-12-02T20:00:00+08:00", "orders": [intent]}
        self.record(plan=plan)
        engine = settlement(1_000_000)
        quote = {"date": plan["next_session"], "open": 9.80, "previous_close": 10,
                 "price": 10.02, "volume": 10000, "ask": [10.03, 350], "bid": [10.02, 1000]}
        def tick(at, received):
            return paper.execute_open_quotes(self.root, rules=engine.trade_rules, limits=engine.limits,
                    liquidity_as_of=now.date() - timedelta(days=1), amount20={sym: 1e8},
                    volume20={sym: 1e7}, quotes={sym: {**quote, "data_at": at.isoformat()}}, now=received)
        admitted = tick(now, now)
        self.assertGreater(float(admitted["plan"]["submission"]["reserved_cash"]), 10030)
        later = now + timedelta(seconds=2)
        self.assertIsNone(tick(now, later)["session"])
        ready = tick(later, later)
        session = ready["session"]
        self.assertEqual([(t["shares"], t["price"]) for t in session["trades"]], [(300, 10.03)])
        self.assertEqual(session["pending"][0]["shares"], 700)
        self.assertFalse(session["cancelled"])
        self.assertEqual(float(session["pending"][0]["reserved_cash"]), 7021)
        self.assertEqual(tick(later, later)["session"]["cash"], session["cash"])
        later += timedelta(minutes=10)
        self.assertEqual(len(tick(later, later)["session"]["trades"]), 1)
        quote["ask"] = [10.04, 900]
        later += timedelta(seconds=3)
        self.assertEqual(tick(later, later)["session"]["pending"][0]["reason"], "limit_not_marketable")
        quote["ask"] = [10.01, 400]
        later += timedelta(seconds=3)
        ready = tick(later, later)
        session = ready["session"]
        self.assertEqual(session["pending"][0]["shares"], 300)
        self.assertEqual(session["trades"][-1]["shares"], 400)
        self.assertEqual(session["trades"][-1]["commission"], 0)
        paper.close_observed(self.root, ready, session["at"], {sym: 11.0})
        closed = paper.report(self.root)["rows"][-1]
        self.assertEqual(closed["equity"], session["cash"] + 7700)
        self.assertEqual(closed["trades"], session["trades"])
        self.assertEqual(closed["cancelled"][-1]["shares"], 300)
        from protocol import Bar
        bars = {sym: Bar(sym, now.date(), 9.80, 11.0, 9.80, 11.0, 100000, 1e6)}
        previous = paper.report(self.root)["rows"][-2]
        result = paper.compare_close(self.root, previous, closed, engine.trade_rules, engine.limits,
                                     bars, {sym: 10.0})
        self.assertEqual(result["fills"], 1)
        self.assertLess(result["quantity"], 0)
        self.assertAlmostEqual(result["quantity"] + result["price"] + result["fees"], result["delta"])


    def test_missed_session_expires_without_a_fill(self):
        plan = {"as_of": "2026-12-02", "next_session": "2026-12-03",
                "orders": [{"symbol": "sh.600000", "side": "buy", "shares": 100}]}
        self.record(plan=plan)
        book = paper.report(self.root)
        paper.close_observed(self.root, book, plan["next_session"], {})
        row = paper.report(self.root)["rows"][-1]
        self.assertEqual((row["cash"], row["trades"]), (book["today"]["cash"], []))
        self.assertEqual(row["cancelled"][0]["reason"], "execution_window_missed")

    def test_is_st_name_recognizes_a_share_risk_warning_and_delisting_tags(self):
        for tag in ("*ST尼雅", "ST惠程", "*ST 帅电", "S*ST前锋", "SST万鸿", "PT水仙", "退市商城", "海润退"):
            self.assertTrue(paper.is_st_name(tag), tag)
        for normal in ("浦发银行", "华泰股份", "中国石油", "", None):
            self.assertFalse(paper.is_st_name(normal), repr(normal))

    def test_execute_open_quotes_st_gate_is_opt_in_and_never_blocks_sells(self):
        from datetime import date, datetime
        from zoneinfo import ZoneInfo
        from tests.fee_fixture import settlement

        zone = ZoneInfo("Asia/Shanghai")
        # Default exclude_st=False keeps frozen strategies faithful to their backtest.
        plan_buy = {
            "as_of": "2026-12-02", "next_session": "2026-12-03",
            "created_at": "2026-12-02T18:00:00+08:00",
            "orders": [
                {"symbol": "sh.600084", "side": "buy", "shares": 1000, "reason": "test"},
                {"symbol": "sh.600000", "side": "buy", "shares": 1000, "reason": "test"},
            ],
        }
        self.record(plan=plan_buy)
        book_rules = settlement(1_000_000)
        quotes = {
            "sh.600084": {
                "code": "sh.600084", "name": "*ST尼雅", "open": 3.5, "previous_close": 3.5,
                "price": 3.55, "high": 3.6, "low": 3.45, "volume": 500_000, "amount": 1_750_000.0,
                "date": "2026-12-03", "time": "09:31:00", "data_at": "2026-12-03T09:31:00+08:00",
            },
            "sh.600000": {
                "code": "sh.600000", "name": "浦发银行", "open": 10.0, "previous_close": 10.0,
                "price": 10.1, "high": 10.2, "low": 9.9, "volume": 500_000, "amount": 5_000_000.0,
                "date": "2026-12-03", "time": "09:31:00", "data_at": "2026-12-03T09:31:00+08:00",
            },
        }
        common = dict(
            rules=book_rules.trade_rules, limits=book_rules.limits,
            liquidity_as_of=date(2026, 12, 2),
            amount20={"sh.600084": 50_000_000.0, "sh.600000": 100_000_000.0},
            volume20={"sh.600084": 10_000_000.0, "sh.600000": 10_000_000.0},
            quotes=quotes, now=datetime(2026, 12, 3, 9, 31, tzinfo=zone),
        )
        # Opt-in exclude_st=True blocks ST buy, fills normal buy.
        summary = execute_at_touch(self.root, exclude_st=True, **common)
        self.assertEqual(summary["session"]["positions"], {"sh.600000": 1000})
        self.assertEqual(summary["session"]["cancelled"], [{
            "symbol": "sh.600084", "side": "buy", "shares": 1000, "reason": "st_risk_warning",
        }])

        # Even with exclude_st=True, selling an already-held ST position must execute.
        with TemporaryDirectory() as tmp2:
            root2 = Path(tmp2)
            paper.record(
                root2, config="a.json", strategy="s", start="2026-12-02", run_id="r1",
                last_at="2026-12-02", final_equity=1_000_000.0, initial_cash=1_000_000.0,
                equity=points(("2026-12-02", 1_000_000.0)),
                trades=[{"trade_date": "2026-12-02", "symbol": "sh.600084", "side": "buy",
                         "shares": 1000, "price": 3.5, "gross_amount": 3500.0}],
                plan={
                    "as_of": "2026-12-02", "next_session": "2026-12-03",
                    "created_at": "2026-12-02T18:00:00+08:00",
                    "orders": [{"symbol": "sh.600084", "side": "sell", "shares": 1000, "reason": "exit"}],
                },
            )
            sold = execute_at_touch(root2, exclude_st=True, **common)
            self.assertEqual(sold["session"]["positions"], {})
            self.assertEqual(len(sold["session"]["trades"]), 1)
            self.assertEqual(sold["session"]["trades"][0]["side"], "sell")
            self.assertEqual(sold["session"]["cancelled"], [])

    def test_market_excludes_st_reads_market_filters_not_strategy_params(self):
        from backend import _market_excludes_st

        # Strategy params must never couple to framework execution gates.
        self.assertFalse(_market_excludes_st({"params": {"exclude_st": 1}, "market": {"scope": "CN_A_SH_SZ"}}))
        self.assertFalse(_market_excludes_st({"market": {"scope": "CN_A_SH_SZ"}}))
        # Market contract filters are the single source of truth across backtest & paper.
        self.assertTrue(_market_excludes_st({
            "market": {"scope": "CN_A_SH_SZ", "filters": [{"field": "isST", "op": "eq", "value": 0}]},
        }))
        self.assertTrue(_market_excludes_st({
            "market": {"scope": "CN_A_SH_SZ", "filters": [{"field": "isST", "op": "ne", "value": 1}]},
        }))
        self.assertTrue(_market_excludes_st({
            "market": {"scope": "CN_A_SH_SZ", "filters": [{"field": "isST", "op": "lt", "value": 1}]},
        }))
        self.assertFalse(_market_excludes_st({
            "market": {"scope": "CN_A_SH_SZ", "filters": [{"field": "isST", "op": "eq", "value": 1}]},
        }))

    def test_hold_only_catchup_after_strategy_switch(self):
        from datetime import datetime
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paper.record(
                root, config="configs/s1.json", strategy="s1", start="2026-12-15", run_id="r1",
                last_at="2026-12-15", final_equity=1_000_000.0, initial_cash=1_000_000.0,
                equity=points(("2026-12-15", 1_000_000.0)),
                trades=[{"trade_date": "2026-12-15", "symbol": "sh.600000", "side": "buy",
                         "shares": 1000, "price": 10.0, "gross_amount": 10000.0}],
            )
            paper.switch_selection(root, [{"module": "plugins.strategies.s2", "config": "configs/s2.json"}])
            book = paper.report(root)
            self.assertIsNone(book["plan"])
            # Same-day evening: still due on 12-15 to build 12-16 plan
            self.assertEqual(paper.due_close(book, datetime.fromisoformat("2026-12-15T20:00:00+08:00")), "2026-12-15")
            # Next-day intraday after 09:25: wait calmly for close
            self.assertIsNone(paper.due_close(book, datetime.fromisoformat("2026-12-16T11:00:00+08:00")))
            # Next-day post-close >= 16:30: settle 12-16 hold-only
            self.assertEqual(paper.due_close(book, datetime.fromisoformat("2026-12-16T23:30:00+08:00")), "2026-12-16")
            paper.close_observed(root, book, "2026-12-16", {"sh.600000": 11.0}, allow_hold_only=True)
            after = paper.report(root)
            self.assertEqual(after["today"]["at"], "2026-12-16")
            self.assertEqual(after["rows"][-1]["source"], "hold_only")
            self.assertEqual(after["today"]["equity"], 990_000.0 + 1000 * 11.0)


class DualTrackArenaTest(unittest.TestCase):
    def test_graduation_schedule_scales_with_rebalance_frequency(self):
        daily = paper.graduation_schedule(1)
        weekly = paper.graduation_schedule(5)
        biweekly = paper.graduation_schedule(10)
        monthly = paper.graduation_schedule(21)
        quarterly = paper.graduation_schedule(63)
        self.assertEqual((daily["frequency_label"], daily["min_days"], daily["min_rebalances"]), ("日频", 30, 20))
        self.assertEqual((weekly["frequency_label"], weekly["min_days"], weekly["min_rebalances"]), ("周频", 63, 12))
        self.assertEqual((biweekly["frequency_label"], biweekly["min_days"], biweekly["min_rebalances"]), ("双周频", 89, 8))
        self.assertEqual((monthly["frequency_label"], monthly["min_days"], monthly["min_rebalances"]), ("月频", 129, 6))
        self.assertEqual((quarterly["frequency_label"], quarterly["min_days"], quarterly["min_rebalances"]), ("季频", 189, 3))

    def test_dual_track_migration_standby_and_twr_cashflow(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Legacy paper ledger running alpha158_dynamic_ridge
            paper.record(
                root, config="configs/alpha158_dynamic_ridge.json",
                strategy="plugins.strategies.alpha158_dynamic_ridge",
                start="2026-12-16", run_id="r1", last_at="2026-12-18",
                final_equity=1_005_000.0, initial_cash=1_000_000.0,
                equity=points(("2026-12-16", 1_000_000.0), ("2026-12-17", 1_002_000.0), ("2026-12-18", 1_005_000.0)),
            )
            mig = paper.ensure_dual_track(root, opening_day="2026-12-18")
            self.assertEqual(mig["migrated_arena"], "alpha158_dynamic_ridge")
            live = paper.report(root, ledger_id="live")
            self.assertEqual(live["mode"], "live")
            self.assertEqual(live["status"], "standby")
            self.assertIsNone(live["strategy"])
            self.assertEqual(live["today"]["equity"], 1_000_000.0)
            self.assertAlmostEqual(live["nav"], 1.0)

            # Standby cash advances flat on subsequent trading days
            live2 = paper.record_standby_day(root, "2026-12-21", ledger_id="live")
            self.assertEqual(live2["days"], 2)
            self.assertEqual(live2["today"]["equity"], 1_000_000.0)
            self.assertAlmostEqual(live2["nav"], 1.0)

            # Deposit +200,000 via unitized TWR NAV: NAV must NOT jump!
            after_dep = paper.record_cashflow(root, 200_000.0, note="定投追加")
            self.assertEqual(after_dep["today"]["equity"], 1_200_000.0)
            self.assertAlmostEqual(after_dep["nav"], 1.0, places=6)
            self.assertAlmostEqual(after_dep["twr_pct"], 0.0, places=6)
            self.assertEqual(after_dep["net_invested"], 1_200_000.0)

            # Withdraw -50,000 preserves NAV; over-withdrawal fails cleanly
            after_wd = paper.record_cashflow(root, -50_000.0, note="取出")
            self.assertEqual(after_wd["today"]["equity"], 1_150_000.0)
            self.assertAlmostEqual(after_wd["nav"], 1.0, places=6)
            with self.assertRaises(ValueError):
                paper.record_cashflow(root, -2_000_000.0)

            # Legacy history survived intact in Paper Arena
            arenas = paper.list_arenas(root)
            self.assertEqual(len(arenas), 1)
            self.assertEqual(arenas[0]["arena_id"], "alpha158_dynamic_ridge")
            self.assertEqual(arenas[0]["days"], 3)

    def test_arena_graduation_proposal_and_confirmed_promotion(self):
        from datetime import date, timedelta
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paper.ensure_dual_track(root, opening_day="2026-12-18")
            cfg_rel = paper.freeze_strategy_config(
                root, arena_id="fast_daily", module="plugins.strategies.multi_factor",
                params={"factors": "dedup_12_ml", "horizon": 1},
            )
            paper.register_arena(
                root, arena_id="fast_daily", module="plugins.strategies.multi_factor",
                config_rel=cfg_rel, label="multi_factor (daily)",
            )
            lid = paper.arena_ledger_id("fast_daily")
            doc = paper._read(root, lid)
            assert doc is not None
            # Simulate 32 trading days with 22 rebalances, steady positive curve, tiny 8 bps execution drift
            start = date(2026, 1, 2)
            rows = []
            eq = 1_000_000.0
            for i in range(32):
                d = (start + timedelta(days=i)).isoformat()
                eq = eq * (1.0025 if i % 3 != 0 else 0.999)
                row = {
                    "at": d, "equity": round(eq, 2), "cash": 100_000.0, "positions": {"sh.600000": 1000},
                    "trades": [{"symbol": "sh.600000", "side": "buy", "shares": 1000, "gross_amount": 500_000.0}] if i < 22 else [],
                    "backtest": {"delta_bps": 8.0} if i < 10 else None,
                }
                if row["backtest"] is None:
                    row.pop("backtest")
                rows.append(row)
            doc["paper_start"] = rows[0]["at"]
            doc["rows"] = rows
            paper._write(root, doc, lid)

            grad = paper.evaluate_graduation(doc, root)
            self.assertTrue(grad["ready"])
            self.assertEqual(grad["stage"], "graduated")
            self.assertTrue(all(grad["gates"].values()))

            # Propose promotion: Real Live stays standby until user confirms!
            prop = paper.propose_promotion(root, "fast_daily")
            self.assertEqual(prop["arena_id"], "fast_daily")
            live_before = paper.report(root, ledger_id="live")
            self.assertIsNone(live_before["strategy"])
            self.assertEqual(live_before["pending_promotion"]["arena_id"], "fast_daily")

            # Confirm promotion: binds strategy, archives old live, sets strategy_started_at, clears proposal
            promoted = paper.confirm_promotion(root, "fast_daily")
            self.assertEqual(promoted["status"], "active")
            self.assertEqual(promoted["strategy"], "plugins.strategies.multi_factor")
            self.assertEqual(promoted["promoted_from"], "fast_daily")
            self.assertIsNone(promoted["pending_promotion"])
            self.assertIsNotNone(promoted["strategy_started_at"])

    def test_arena_circuit_breaker_disqualifies_crash_or_severe_drift(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            cfg_rel = paper.freeze_strategy_config(
                root, arena_id="broken_strat", module="plugins.strategies.multi_factor",
                params={"horizon": 5},
            )
            paper.register_arena(
                root, arena_id="broken_strat", module="plugins.strategies.multi_factor",
                config_rel=cfg_rel,
            )
            lid = paper.arena_ledger_id("broken_strat")
            doc = paper._read(root, lid)
            assert doc is not None
            doc["rows"] = [
                {"at": "2026-01-02", "equity": 1_000_000.0, "cash": 0.0, "positions": {}, "trades": [], "backtest": {"delta_bps": 180.0}},
                {"at": "2026-01-03", "equity": 980_000.0, "cash": 0.0, "positions": {}, "trades": [], "backtest": {"delta_bps": 210.0}},
                {"at": "2026-01-04", "equity": 700_000.0, "cash": 0.0, "positions": {}, "trades": [], "backtest": {"delta_bps": 195.0}},
            ]
            grad = paper.evaluate_graduation(doc, root)
            self.assertTrue(grad["disqualified"])
            self.assertEqual(grad["stage"], "disqualified")
            self.assertFalse(grad["ready"])

    def test_unfilled_limit_order_does_not_flap_or_amplify_disk_writes(self):
        from datetime import datetime, timedelta
        from unittest import mock
        from tests.fee_fixture import settlement

        sym = "sh.600000"
        now = datetime.fromisoformat("2026-12-03T09:30:01+08:00")
        plan = {
            "as_of": "2026-12-02", "next_session": "2026-12-03",
            "created_at": "2026-12-02T20:00:00+08:00",
            "orders": [{"symbol": sym, "side": "buy", "shares": 1000}],
        }
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            paper.record(
                root, config="configs/demo.json", strategy="plugins.strategies.demo",
                start="2026-12-02", run_id="r1", last_at="2026-12-02",
                final_equity=1_000_000.0, initial_cash=1_000_000.0,
                equity=[{"at": "2026-12-02", "equity": 1_000_000.0}], plan=plan,
            )
            engine = settlement(1_000_000)
            args = dict(
                rules=engine.trade_rules, limits=engine.limits,
                liquidity_as_of=now.date() - timedelta(days=1),
                amount20={sym: 1e8}, volume20={sym: 1e7},
            )
            admit_quote = {"date": "2026-12-03", "open": 10.0, "previous_close": 10.0, "price": 10.0,
                           "volume": 10000, "data_at": now.isoformat(), "ask": [10.01, 1000], "bid": [10.0, 1000]}
            paper.execute_open_quotes(root, quotes={sym: admit_quote}, now=now, **args)

            # Price moves above limit (10.05 > 10.01) and ticks every 15s (crossing 10s quote_time boundary repeatedly).
            # Must NOT flap limit_not_marketable <-> no_fresh_opposite_quote and must NOT rewrite ledger on every tick!
            writes = 0
            real_write = paper._write
            def counted_write(*a, **kw):
                nonlocal writes
                writes += 1
                return real_write(*a, **kw)

            cur = now + timedelta(seconds=3)
            last_tick = cur
            with mock.patch.object(paper, "_write", side_effect=counted_write):
                for i in range(120):
                    cur += timedelta(seconds=3)
                    if i % 5 == 0:
                        last_tick = cur
                    q = {**admit_quote, "ask": [10.05 + (i % 3) * 0.01, 500], "price": 10.05, "data_at": last_tick.isoformat()}
                    paper.execute_open_quotes(root, quotes={sym: q}, now=cur, **args)

            doc = paper._read(root)
            assert doc is not None
            events = doc["session"]["executed_plan"].get("events") or []
            self.assertEqual(writes, 1)  # Only the initial transition writes; subsequent 119 ticks do ZERO disk writes!
            self.assertEqual(len(events), 1)
            self.assertEqual(events[0]["reason"], "limit_not_marketable")
            self.assertEqual(doc["session"]["pending"][0]["reason"], "limit_not_marketable")

        # Legacy compaction collapses historical flapping pairs cleanly
        flapping = {
            "rows": [{
                "at": "2026-12-21",
                "executed_plan": {
                    "events": [
                        {"order_id": "o1", "symbol": sym, "reason": "limit_not_marketable" if i % 2 == 0 else "no_fresh_opposite_quote", "shares": 1000}
                        for i in range(200)
                    ]
                },
            }]
        }
        removed = paper.compact_plan_events(flapping)
        self.assertEqual(removed, 199)
        self.assertEqual(len(flapping["rows"][0]["executed_plan"]["events"]), 1)

    def test_freeze_strategy_config_applies_default_cn_a_st_filter(self):
        from backend import _market_excludes_st
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            rel = paper.freeze_strategy_config(
                root, arena_id="mf_clean", module="plugins.strategies.multi_factor", params={"horizon": 5},
            )
            cfg = json.loads((root / rel).read_text(encoding="utf-8"))
            self.assertTrue(_market_excludes_st(cfg))

    def test_resolve_arena_slot_distinguishes_market_filters_and_persists_reconcile_state(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            # Register arena without ST filter
            raw_cfg = root / "configs" / "demo.json"
            raw_cfg.parent.mkdir(parents=True, exist_ok=True)
            raw_cfg.write_text(json.dumps({
                "module": "plugins.strategies.demo",
                "params": {"horizon": 5},
                "dataset_id": "cn_a",
                "market": {"scope": "CN_A_SH_SZ"},
            }), encoding="utf-8")
            paper.register_arena(
                root, arena_id="demo", module="plugins.strategies.demo", config_rel="configs/demo.json",
            )
            # Resolving the same strategy WITH isST==0 must NOT collide into legacy slot
            slot, enrolled, tag = paper.resolve_arena_slot(
                root, arena_id="demo", module="plugins.strategies.demo",
                params={"horizon": 5}, market_filters=[{"field": "isST", "op": "eq", "value": 0}],
            )
            self.assertEqual((slot, enrolled, tag), ("demo_nost", False, "去ST"))

            # Freeze and register challenger -> re-resolving is idempotent
            frozen = paper.freeze_strategy_config(
                root, arena_id=slot, module="plugins.strategies.demo",
                params={"horizon": 5}, market_filters=[{"field": "isST", "op": "eq", "value": 0}],
            )
            paper.register_arena(root, arena_id=slot, module="plugins.strategies.demo", config_rel=frozen)
            slot2, enrolled2, tag2 = paper.resolve_arena_slot(
                root, arena_id="demo", module="plugins.strategies.demo",
                params={"horizon": 5}, market_filters=[{"field": "isST", "op": "eq", "value": 0}],
            )
            self.assertEqual((slot2, enrolled2, tag2), ("demo_nost", True, None))

            # Reconcile state persistence round-trips cleanly
            paper.save_reconcile_state(root, {"ok": False, "error": "boom", "arenas_enrolled": []})
            st = paper.read_reconcile_state(root)
            self.assertIsNotNone(st)
            self.assertFalse(st["ok"])
            self.assertEqual(st["error"], "boom")

    def test_paper_auto_work_reports_partial_status_when_reconcile_fails(self):
        from unittest import mock
        from backend import CommandPort

        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = mock.MagicMock()
            data.transaction.return_value.__enter__.return_value = None
            data.transaction.return_value.__exit__.return_value = False
            backtests = mock.MagicMock()
            cmd = CommandPort(root, backtests, data)
            with (
                mock.patch.object(cmd, "_latest_dataset_session", return_value="2026-12-24"),
                mock.patch("core.reconciler.reconcile", side_effect=RuntimeError("synthetic_oom")),
            ):
                cmd._paper_auto_work("2026-12-24")
            self.assertEqual(cmd._paper_job["status"], "partial")
            self.assertIn("synthetic_oom", cmd._paper_job["error"])
            state = paper.read_reconcile_state(root)
            self.assertIsNotNone(state)
            self.assertFalse(state["ok"])
            self.assertIn("synthetic_oom", state["error"])


if __name__ == "__main__":
    unittest.main()
