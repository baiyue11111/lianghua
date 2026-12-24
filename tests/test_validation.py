import json
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from math import sqrt
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

import numpy as np

from backend import BacktestError, Research
from core import validation as check
from core.holdout import Holdout, request_hash
from market import build_data
from protocol import BacktestRequest


class Statistics(TestCase):
    def test_expected_max_sharpe(self):
        self.assertEqual(check.expected_max_sharpe(1.0, 1), 0.0)
        self.assertAlmostEqual(check.expected_max_sharpe(1.0, 1000), 3.26, delta=0.02)

    def test_probabilistic_sharpe_at_benchmark_is_half(self):
        self.assertAlmostEqual(check.probabilistic_sharpe(0, 0, 100, 0, 3), 0.5)

    def test_more_trials_lower_the_deflated_sharpe(self):
        rng = np.random.default_rng(1)
        previous = 1.0
        for count in (2, 10, 100, 1000):
            pool = list(rng.normal(0, 0.05, count))
            value = check.deflated_sharpe(0.1, 500, 0, 3, pool)["dsr"]
            self.assertLessEqual(value, previous)
            previous = value

    def test_pbo_noise_is_near_half_and_real_edge_is_low(self):
        # One noise draw has a wide PBO spread; the average over draws is ~0.5.
        draws = [np.random.default_rng(seed).normal(0, 0.01, (2000, 20)) for seed in range(6)]
        mean = sum(check.pbo(draw)["pbo"] for draw in draws) / len(draws)
        self.assertTrue(0.3 <= mean <= 0.7)
        noise = draws[0]
        noise[:, 0] += 0.002
        self.assertLess(check.pbo(noise)["pbo"], 0.1)

    def test_pbo_rejects_short_or_single(self):
        with self.assertRaises(ValueError):
            check.pbo(np.zeros((10, 3)))
        with self.assertRaises(ValueError):
            check.pbo(np.zeros((200, 1)))

    def test_stability_years_and_split(self):
        dates = ["2020-06-01", "2020-06-02", "2021-01-04", "2021-01-05"]
        returns = np.array([0.1, 0.1, -0.1, -0.1])
        report = check.stability(dates, returns, split="2021-01-01")
        self.assertEqual([y["year"] for y in report["years"]], ["2020", "2021"])
        self.assertAlmostEqual(report["years"][0]["return"], 0.21)
        self.assertEqual(report["positive_years"], 1)
        self.assertAlmostEqual(report["split"]["before"]["return"], 0.21)
        self.assertAlmostEqual(report["split"]["after"]["return"], -0.19)

    def test_returns_from_equity(self):
        dates, returns = check.returns_from_equity(
            [{"at": "2020-01-02", "equity": 110.0}, {"at": "2020-01-01", "equity": 100.0}])
        self.assertEqual(dates, ["2020-01-02"])
        self.assertAlmostEqual(returns[0], 0.1)


def request(end, run_id="r1", strategy="s"):
    return BacktestRequest(run_id, strategy, {}, "d", datetime(2020, 1, 1, tzinfo=timezone.utc),
                           end, Decimal("1000"))


class HoldoutLock(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.data = build_data(self.root)
        self.addCleanup(self.data.close)

    def lock(self, start="2025-07-01"):
        path = self.root / "holdout.json"
        if start:
            path.write_text(json.dumps({"start": start}))
        return Holdout(path, self.data)

    def test_absent_file_never_locks(self):
        lock = self.lock(None)
        lock.check(request(datetime(2026, 1, 1, tzinfo=timezone.utc)), "h", False, True)

    def test_before_holdout_passes_without_opt_in(self):
        self.lock().check(request(datetime(2025, 6, 30, tzinfo=timezone.utc)), "h", False, True)

    def test_touching_requires_opt_in_and_spends_once(self):
        lock = self.lock()
        late = request(datetime(2026, 1, 1, tzinfo=timezone.utc))
        with self.assertRaises(BacktestError) as raised:
            lock.check(late, request_hash(late), False, False)
        self.assertEqual(raised.exception.code, "holdout_locked")
        lock.check(late, request_hash(late), True, False)
        with self.assertRaises(BacktestError) as raised:
            lock.check(late, request_hash(late), True, False)
        self.assertEqual(raised.exception.code, "holdout_spent")
        self.assertEqual(len(lock.spends()), 1)

    def test_search_never_touches_holdout(self):
        late = request(datetime(2026, 1, 1, tzinfo=timezone.utc))
        with self.assertRaises(BacktestError) as raised:
            self.lock().check(late, request_hash(late), True, True)
        self.assertEqual(raised.exception.code, "holdout_locked")

    def test_hash_ignores_run_id(self):
        end = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.assertEqual(request_hash(request(end, "a")), request_hash(request(end, "b")))


class ValidationOperation(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.data = build_data(root)
        self.addCleanup(self.data.close)
        self.research = Research(self.data)
        rng = np.random.default_rng(3)
        start = date(2020, 1, 1)
        self.days = [(start + timedelta(days=i)).isoformat() for i in range(600)]
        for index, drift in enumerate((0.0008, 0.0, -0.0002)):
            self.add_run(f"run-{index}", {"n": index}, rng.normal(drift, 0.01, 600))

    def add_run(self, run_id, parameters, returns):
        equity = 1000.0 * np.cumprod(1 + returns)
        moments = check.moments(returns)
        metrics = {"sharpe": moments["sharpe"] * sqrt(252), "observations": len(returns)}
        manifest = {"run_id": run_id, "strategy_id": "s", "status": "succeeded",
                    "parameters": parameters, "effective_config": {"module": "m"}}
        row = {"run_id": run_id, "strategy_id": "s", "dataset_id": "d", "status": "succeeded",
               "first_at": self.days[0], "last_at": self.days[-1], "steps": 600, "fills": 0,
               "final_cash": "0", "final_equity": str(equity[-1]), "pending_orders": 0,
               "manifest": manifest, "metadata": {"metrics": metrics}, "trace_sections": [],
               "result_fields": [], "hashes": {"manifest": "x", "metrics": "y"}}
        with self.data.transaction():
            self.research.write("runs", [row])
            self.research.write("run_equity", [
                {"run_id": run_id, "position": i, "at": day, "equity": float(value)}
                for i, (day, value) in enumerate(zip(self.days, [1000.0, *equity[:-1]]))])

    def test_report_shape(self):
        with self.data.transaction(readonly=True):
            report = self.research.validation("run-0", holdout_start="2021-06-01")
        self.assertEqual(report["ledger"]["trials"], 3)
        self.assertEqual(report["moments_basis"], "observed")
        self.assertTrue(0 <= report["dsr_global"]["dsr"] <= 1)
        self.assertIn(report["verdict"], {"pass", "weak", "fail"})
        self.assertTrue(report["pbo"] is not None or report["pbo_reason"])
        self.assertTrue(report["stability"]["years"])
        self.assertEqual(report["holdout"]["touched_runs"], 3)

    def test_unknown_run(self):
        with self.assertRaises(KeyError):
            with self.data.transaction(readonly=True):
                self.research.validation("missing")


class StrategyGateTests(TestCase):
    def test_static_gate_passes_clean_strategy_and_blocks_nav_feedback(self):
        from core.gate import static_gate, static_gate_batch

        root = Path(self.enterContext(TemporaryDirectory()))
        clean = root / "clean_strat.py"
        clean.write_text(
            "class Strategy:\n"
            "    def generate(self, frame, account):\n"
            "        return {'weights': {'000001': 1.0}}\n",
            encoding="utf-8",
        )
        dirty = root / "dirty_strat.py"
        dirty.write_text(
            "class Strategy:\n"
            "    def generate(self, frame, account):\n"
            "        acct = account\n"
            "        exposure = 0.5 if acct.equity > 100 else 1.0\n"
            "        return TargetSet('s', frame.at, equal_weights(('A',), 1, exposure), {})\n",
            encoding="utf-8",
        )
        r_clean = static_gate(clean)
        r_dirty = static_gate(dirty)
        self.assertTrue(r_clean["passed"])
        self.assertFalse(r_dirty["passed"])
        self.assertGreaterEqual(r_dirty["high"], 1)

        batch = static_gate_batch([clean, dirty], workers=2)
        self.assertEqual(batch["total"], 2)
        self.assertEqual(batch["passed_count"], 1)
        self.assertEqual(batch["failed_count"], 1)
        self.assertFalse(batch["passed"])

    def test_pluggable_gate_discovery_and_non_blocking_pipeline(self):
        from core.gate import GateContext, discover_gates, initial_gate_steps, run_gate_phase

        plugins = discover_gates()
        ids = [p["id"] for p in plugins]
        self.assertIn("static_ast", ids)
        self.assertIn("walk_forward", ids)
        self.assertIn("overfitting", ids)
        self.assertIn("stability", ids)

        root = Path(self.enterContext(TemporaryDirectory()))
        dirty = root / "dirty.py"
        dirty.write_text(
            "class Strategy:\n"
            "    def generate(self, frame, account):\n"
            "        return TargetSet('s', frame.at, equal_weights(('A',), 1, account.equity), {})\n",
            encoding="utf-8",
        )
        steps = initial_gate_steps()
        ctx = GateContext(
            strategy_id="dirty", strategy_path=dirty, end_date="2025-01-01",
            validation_report={"walk_forward": {"is_sharpe": 0.5, "oos_sharpe": 1.2, "wfe": 2.4, "oos_return": 1.5, "beats_nasdaq": True, "passed": True, "span": ["2020-01-01", "2025-01-01"]}},
        )
        run_gate_phase("pre", ctx, steps)
        by_id = {s["id"]: s for s in steps}
        self.assertEqual(by_id["static_ast"]["status"], "fail")
        self.assertEqual(by_id["overfitting"]["status"], "pending")
        run_gate_phase("post", ctx, steps)
        by_id = {s["id"]: s for s in steps}
        self.assertEqual(by_id["walk_forward"]["status"], "pass")

    def test_paper_selection_switch_archives_and_rolls_back(self):
        from core import paper

        root = Path(self.enterContext(TemporaryDirectory()))
        paper.record(
            root, config="a.json", strategy="plugins.strategies.a", start="2026-12-01",
            run_id="r1", last_at="2026-12-01", final_equity=1010000.0,
            initial_cash=1000000.0, equity=[{"at": "2026-12-01", "equity": 1010000.0}],
        )
        state = paper.selection_state(root)
        self.assertEqual(state["active"]["strategy"], "plugins.strategies.a")
        self.assertEqual(len(state["archives"]), 0)

        # Switch to a 2-strategy portfolio -> old ledger backed up, history preserved, weights normalized
        switched = paper.switch_selection(
            root,
            [{"module": "plugins.strategies.b", "weight": 3}, {"module": "plugins.strategies.c", "weight": 1}],
            reason="test_switch",
        )
        self.assertEqual(len(switched["active"]["strategies"]), 2)
        self.assertAlmostEqual(switched["active"]["strategies"][0]["weight"], 0.75)
        self.assertAlmostEqual(switched["active"]["strategies"][1]["weight"], 0.25)
        self.assertEqual(switched["active"]["days"], 1)
        self.assertAlmostEqual(switched["active"]["equity"], 1010000.0)
        self.assertEqual(len(switched["archives"]), 1)
        backup_id = switched["archives"][0]["id"]

        # Explicit reset clears history after backing up
        reset = paper.reset_ledger(root, reason="test_reset")
        self.assertEqual(reset["active"]["days"], 0)
        self.assertEqual(reset["active"]["strategy"], "plugins.strategies.b")
        reopened = paper.record(
            root, config=reset["active"]["config"], strategy="plugins.strategies.b",
            start="2026-12-16", run_id="r_new", last_at="2026-12-16",
            final_equity=1000000.0, initial_cash=1000000.0,
            equity=[{"at": "2026-12-16", "equity": 1000000.0}],
        )
        self.assertEqual(reopened["paper_start"], "2026-12-16")
        self.assertEqual(len(reopened["rows"]), 1)
        self.assertEqual(reopened["today"]["equity"], 1000000.0)

        # Rollback restores original strategy and preserves previous state in archive
        rolled = paper.rollback_selection(root, backup_id)
        self.assertEqual(rolled["active"]["strategy"], "plugins.strategies.a")
        self.assertEqual(rolled["active"]["days"], 1)
        self.assertGreaterEqual(len(rolled["archives"]), 2)

    def test_pluggable_factor_registry_discovery_and_presets(self):
        from core.factor import discover_factors, resolve_factors

        reg = discover_factors()
        self.assertGreaterEqual(len(reg), 16)
        self.assertIn("ep_value", reg)
        self.assertIn("clv", reg)
        self.assertIn("ml_kmeans_center", reg)
        self.assertIn("ml_anticrowd_trend", reg)
        dedup12 = resolve_factors("dedup_12")
        self.assertEqual(len(dedup12), 12)
        self.assertNotIn("amplitude_5d", [f["id"] for f in dedup12])
        self.assertNotIn("intraday_5d", [f["id"] for f in dedup12])
        dedup12_ml = resolve_factors("dedup_12_ml")
        self.assertEqual(len(dedup12_ml), 14)
        self.assertIn("ml_kmeans_center", [f["id"] for f in dedup12_ml])
        pv = resolve_factors("price_volume")
        fq = resolve_factors("fundamental_quality")
        self.assertTrue(all(f["category"] != "fundamental" for f in pv))
        self.assertTrue(any(f["id"] == "ep_value" for f in fq))
        custom = resolve_factors("ret_5d,clv,ep_value")
        self.assertEqual([f["id"] for f in custom], ["ret_5d", "clv", "ep_value"])
        with self.assertRaises(ValueError):
            resolve_factors("nonexistent_factor_xyz")

    def test_pluggable_allocators_discovery_and_strict_causality(self):
        from core.allocator import discover_allocators, simulate_portfolio

        ids = [a["id"] for a in discover_allocators()]
        self.assertIn("equal_weight", ids)
        self.assertIn("inverse_vol", ids)
        self.assertIn("vol_managed_mom", ids)

        rng = np.random.default_rng(11)
        t = 200
        start = date(2023, 1, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(t)]
        mat = np.column_stack([rng.normal(0.0005, 0.005, t), rng.normal(0.0005, 0.025, t)])

        # Low-vol pillar must receive higher average weight under inverse_vol
        res = simulate_portfolio(days, mat, "inverse_vol", rebalance="weekly", window=40)
        self.assertGreater(res["mean_weights"][0], res["mean_weights"][1])

        # Strict causality: corrupting returns after day 120 must NOT change portfolio returns before day 120
        shocked = mat.copy()
        shocked[120:, :] = 0.50
        for alloc_id in ("equal_weight", "inverse_vol", "vol_managed_mom"):
            base_r = simulate_portfolio(days, mat, alloc_id, window=40)["returns"]
            shock_r = simulate_portfolio(days, shocked, alloc_id, window=40)["returns"]
            np.testing.assert_allclose(base_r[:120], shock_r[:120], rtol=0, atol=1e-15)

    def test_walk_forward_validation_is_strictly_causal_and_computes_wfe(self):
        from core.reconciler import walk_forward_evaluate

        rng = np.random.default_rng(42)
        t, k = 450, 5
        start = date(2022, 1, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(t)]
        # Two genuine positive-drift low-correlation pillars + three pure-noise pillars
        mat = rng.normal(0.0, 0.010, (t, k))
        mat[:, 0] += 0.0030
        mat[:, 1] += 0.0025
        res = walk_forward_evaluate(days, mat, "inverse_vol", is_window=180, oos_window=45, max_pillars=3)
        self.assertGreaterEqual(res["folds"], 5)
        self.assertGreater(res["wfe"], 0.3)
        self.assertEqual(len(res["oos_dates"]), res["oos_returns"].size)

        # Strict causality: corrupting data in the final fold must NOT alter earlier OOS folds
        shocked = mat.copy()
        shocked[360:, :] = -0.30
        res_shock = walk_forward_evaluate(days, shocked, "inverse_vol", is_window=180, oos_window=45, max_pillars=3)
        np.testing.assert_allclose(res["oos_returns"][:180], res_shock["oos_returns"][:180], rtol=0, atol=1e-15)

    def test_effective_corr_catches_downside_tail_and_ignores_tied_zeros(self):
        from core.reconciler import _effective_corr

        rng = np.random.default_rng(9)
        # Uncorrelated on up-days, crash together on 30 downside days
        a = np.abs(rng.normal(0.0, 0.01, 200))
        b = np.abs(rng.normal(0.0, 0.01, 200))
        crash = -np.abs(rng.normal(0.03, 0.01, 30))
        a[:30] = crash
        b[:30] = crash + rng.normal(0.0, 0.002, 30)
        self.assertGreater(_effective_corr(a, b), 0.70)

        # Tied zeros (cash-holding days) must not produce fake correlation
        zeros = np.zeros(100)
        self.assertEqual(_effective_corr(zeros, rng.normal(0, 0.01, 100)), 0.0)

    def test_entry_risk_underwater_and_gate_plugin(self):
        from core.gate import GateContext, discover_gates, initial_gate_steps, run_gate_phase
        from core.validation import entry_risk, stability

        # Synthetic 320-day series: rallies, then drops -20% and stays underwater for 40 days, then recovers
        start = date(2022, 1, 1)
        days = [(start + timedelta(days=i)).isoformat() for i in range(320)]
        rets = np.full(320, 0.001, dtype=float)
        rets[100] = -0.20
        rets[101:140] = 0.0
        rets[140] = 0.30  # recovers above prior peak on day 140 -> 40 underwater days (100..139)

        er = entry_risk(days, rets)
        self.assertEqual(er["max_underwater_days"], 40)
        self.assertTrue(er["recovered"])
        self.assertEqual(er["max_underwater_span"], [days[99], days[140]])
        self.assertIn("252", er["horizons"])
        self.assertGreater(er["horizons"]["252"]["win_rate"], 0.90)

        # Gate plugin is auto-discovered and evaluates pass/fail cleanly
        gate_ids = [g["id"] for g in discover_gates()]
        self.assertIn("entry_risk", gate_ids)
        stab = stability(days, rets)
        ctx = GateContext(strategy_id="test_entry", validation_report={"stability": stab})
        steps = initial_gate_steps()
        run_gate_phase("post", ctx, steps)
        by_id = {s["id"]: s for s in steps}
        self.assertEqual(by_id["entry_risk"]["status"], "pass")

        # Severe prolonged drawdown must fail entry_risk gate
        bad_rets = np.full(600, -0.001, dtype=float)
        bad_days = [(start + timedelta(days=i)).isoformat() for i in range(600)]
        bad_ctx = GateContext(strategy_id="test_bad", validation_report={"stability": stability(bad_days, bad_rets)})
        bad_steps = initial_gate_steps()
        run_gate_phase("post", bad_ctx, bad_steps)
        self.assertEqual({s["id"]: s for s in bad_steps}["entry_risk"]["status"], "fail")

    def test_credentials_store_and_fred_official_json_api(self):
        from core.credentials import get_key, list_providers, mask_secret, save_key
        from collect.methods import FredSeries

        root = Path(self.enterContext(TemporaryDirectory()))
        self.assertEqual(mask_secret("abcdef1234567890"), "abcd••••7890")
        self.assertEqual(mask_secret("short"), "•••••")

        # Save, read, mask, and clear cleanly in isolated temp root
        items = save_key("fred", "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6", root=root)
        fred_item = next(p for p in items if p["id"] == "fred")
        self.assertTrue(fred_item["configured"])
        self.assertEqual(fred_item["source"], "file")
        self.assertEqual(fred_item["masked"], "a1b2••••o5p6")
        self.assertEqual(get_key("fred", root=root), "a1b2c3d4e5f6g7h8i9j0k1l2m3n4o5p6")

        # Official FRED JSON URL, redaction, and observation parsing
        url = FredSeries.url("NASDAQCOM", "2026-12-01", "2026-12-19", api_key="secret1234567890")
        self.assertIn("https://api.stlouisfed.org/fred/series/observations?", url)
        self.assertIn("file_type=json", url)
        self.assertNotIn("secret1234567890", FredSeries.redact_url(url))

        sample_json = json.dumps({
            "observations": [
                {"date": "2026-12-16", "value": "23448.50"},
                {"date": "2026-12-17", "value": "."},
                {"date": "2026-12-18", "value": "24420.18"},
            ]
        })
        collector = FredSeries({}, transport=lambda _u: sample_json)
        res = collector.collect({
            "codes": ["fred.nasdaqcom"],
            "start": "2026-12-16",
            "end": "2026-12-18",
            "api_key": "secret1234567890",
        })
        self.assertEqual(len(res["records"]), 2)
        self.assertEqual(res["records"][0]["close"], 23448.50)
        self.assertNotIn("secret1234567890", res["raw"][0]["request"]["url"])

        # A failing request must not leak the key through the exception text
        import requests
        from unittest import mock

        class _Boom:
            def get(self, *_a, **_k):
                raise requests.HTTPError("403 Client Error: Forbidden for url: " + url)

        with mock.patch("collect.methods.session", return_value=_Boom()):
            with self.assertRaises(requests.HTTPError) as caught:
                FredSeries.response(url)
        self.assertNotIn("secret1234567890", str(caught.exception))

        # Clear key restores unconfigured state
        cleared = save_key("fred", "", root=root)
        self.assertFalse(next(p for p in cleared if p["id"] == "fred")["configured"])
        self.assertGreaterEqual(len(list_providers(root=root)), 2)

    def test_run_headers_index_backfill_and_market_projection(self):
        from protocol import TableQuery
        root = Path(self.enterContext(TemporaryDirectory()))
        data = build_data(root)
        self.addCleanup(data.close)
        research = Research(data)
        row = {
            "run_id": "run-st-1", "strategy_id": "plugins.strategies.multi_factor", "dataset_id": "cn_a",
            "status": "succeeded", "first_at": "2024-01-02", "last_at": "2026-12-22", "steps": 600,
            "fills": 10, "final_cash": "100000", "final_equity": "1600000", "pending_orders": 0,
            "manifest": {
                "run_id": "run-st-1", "strategy_id": "plugins.strategies.multi_factor", "status": "succeeded",
                "parameters": {"factors": "dedup_12_ml", "horizon": 5},
                "effective_config": {
                    "module": "plugins.strategies.multi_factor",
                    "market": {"scope": "CN_A_SH_SZ", "filters": [{"field": "isST", "op": "eq", "value": 0}]},
                },
            },
            "metadata": {
                "provenance": {"source_hashes": {f"k{i}": "x" * 64 for i in range(200)}},
                "metrics": {"sharpe": 1.42, "observations": 600, "total_return": 0.60, "max_drawdown": -0.12},
            },
            "trace_sections": [], "result_fields": [],
            "hashes": {"manifest": "hm1", "metrics": "ht1"},
        }
        with data.transaction():
            research.write("runs", [row])

        # Write-through populated run_headers immediately
        hdr_rows = research.rows("run_headers")
        self.assertEqual(len(hdr_rows), 1)
        self.assertAlmostEqual(hdr_rows[0]["sharpe"], 1.42)
        self.assertEqual(hdr_rows[0]["market"]["filters"], [{"field": "isST", "op": "eq", "value": 0}])

        # Delete run_headers to simulate pre-upgrade lake and verify streaming Parquet backfill
        data.delete(TableQuery("run_headers"))
        research._header_cache.clear()
        self.assertEqual(research.rows("run_headers"), [])

        items, lake = research._validation_ledger()
        self.assertIn("run-st-1", lake)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["market"]["filters"], [{"field": "isST", "op": "eq", "value": 0}])
        self.assertAlmostEqual(items[0]["metrics"]["sharpe"], 1.42)

        listed = research.list()
        self.assertEqual(listed["total"], 1)
        self.assertEqual(listed["items"][0]["id"], "run-st-1")
        self.assertEqual(listed["items"][0]["manifest_sha256"], "hm1")
        # Backfill persisted into catalog native table
        self.assertEqual(len(research.rows("run_headers")), 1)

    def test_reconcile_rejects_cherry_picked_codes_and_enrolls_challenger_variant(self):
        from unittest import mock
        from core import paper
        from core.reconciler import reconcile

        root = Path(self.enterContext(TemporaryDirectory()))
        start = date(2023, 1, 2)
        days = [(start + timedelta(days=i)).isoformat() for i in range(700)]
        rng = np.random.default_rng(7)
        strong_ret = rng.normal(0.0014, 0.007, 700)
        weak_short_ret = rng.normal(-0.0005, 0.01, 520)

        # Pre-seed an existing legacy arena WITHOUT isST filter
        legacy_cfg = root / "configs" / "alpha158_dynamic_ridge.json"
        legacy_cfg.parent.mkdir(parents=True, exist_ok=True)
        legacy_cfg.write_text(json.dumps({
            "module": "plugins.strategies.alpha158_dynamic_ridge",
            "params": {"positions": 15, "horizon": 5},
            "dataset_id": "cn_a",
            "market": {"scope": "CN_A_SH_SZ"},
        }), encoding="utf-8")
        paper.register_arena(
            root,
            arena_id="alpha158_dynamic_ridge",
            module="plugins.strategies.alpha158_dynamic_ridge",
            config_rel="configs/alpha158_dynamic_ridge.json",
            label="alpha158_dynamic_ridge",
        )

        # Fake research ledger with:
        # 1) cherry-picked 5-stock run (must be REJECTED!)
        # 2) unrelated weak shorter run (must NOT truncate healthy strategy's history!)
        # 3) healthy full-market alpha158 run with isST==0 (must auto-enroll as Challenger!)
        items = [
            {
                "id": "cherry-1", "strategy_id": "plugins.strategies.moving_average_cross",
                "status": "succeeded", "parameters": {"fast_window": 60, "slow_window": 150},
                "market": {"scope": "CN_A", "codes": ["sh.600036", "sh.601318"]},
                "metrics": {"sharpe": 2.5, "observations": 700},
            },
            {
                "id": "short-loser", "strategy_id": "plugins.strategies.quality_value",
                "status": "succeeded", "parameters": {"positions": 10},
                "market": {"scope": "CN_A_SH_SZ"},
                "metrics": {"sharpe": -0.3, "observations": 520},
            },
            {
                "id": "alpha-nost", "strategy_id": "plugins.strategies.alpha158_dynamic_ridge",
                "status": "succeeded", "parameters": {"positions": 15, "horizon": 5},
                "market": {"scope": "CN_A_SH_SZ", "filters": [{"field": "isST", "op": "eq", "value": 0}]},
                "metrics": {"sharpe": 2.4, "observations": 700},
            },
        ]

        class _FakeResearch:
            def _validation_ledger(self):
                return items, {"cherry-1", "short-loser", "alpha-nost"}

            def _equity_series_batch(self, rids):
                m = {
                    "cherry-1": (days, strong_ret),
                    "short-loser": (days[-520:], weak_short_ret),
                    "alpha-nost": (days, strong_ret),
                }
                return {r: m[r] for r in rids if r in m}

        # Benchmark with FX lag (stops 5 days early, raises on ranged query, succeeds on chart query)
        class _LaggedBench:
            def series(self, bid, start_d=None, end_d=None):
                if start_d is not None or end_d is not None:
                    raise ValueError("benchmark dates exceed requested interval")
                pts = [{"at": d, "close": 100.0 * (1.0002 ** i)} for i, d in enumerate(days[:-5])]
                return {"points": pts}

        with mock.patch("core.reconciler._is_clean_strategy", return_value=(True, "ok")):
            res = reconcile(root, _FakeResearch(), _LaggedBench(), dry_run=False)

        cands = [c["arena_id"] for c in res["healthy_candidates"]]
        self.assertNotIn("moving_average_cross", cands)
        self.assertIn("alpha158_dynamic_ridge", cands)
        # Legacy arena was preserved untouched AND compliant challenger enrolled side-by-side!
        self.assertEqual(res["arenas_enrolled"], ["alpha158_dynamic_ridge_nost"])
        arenas = {a["arena_id"]: a for a in paper.list_arenas(root)}
        self.assertIn("alpha158_dynamic_ridge", arenas)
        self.assertIn("alpha158_dynamic_ridge_nost", arenas)
        self.assertEqual(arenas["alpha158_dynamic_ridge"]["config"], "configs/alpha158_dynamic_ridge.json")
        self.assertEqual(arenas["alpha158_dynamic_ridge_nost"]["config"], "data/paper/configs/alpha158_dynamic_ridge_nost.json")

        # Re-running reconcile is 100% idempotent (zero duplicate arenas created)
        with mock.patch("core.reconciler._is_clean_strategy", return_value=(True, "ok")):
            res2 = reconcile(root, _FakeResearch(), _LaggedBench(), dry_run=False)
        self.assertEqual(res2["arenas_enrolled"], [])
        self.assertEqual(len(paper.list_arenas(root)), 2)






