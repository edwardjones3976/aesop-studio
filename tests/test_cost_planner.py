"""Tests for the dynamic plan & goal cost planner backend and Evidence integration."""
from __future__ import annotations

import http.client
import json
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

from aesop_studio import cost_planner, evidence, ledger, plan, report
from aesop_studio.server import make_server
from aesop_studio.services import Services
from aesop_studio.store import Store
from aesop_studio.tasks import Supervisor


class TestCostPlannerEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-cplan-"))
        self.store = Store(self.tmp / "data")
        self.svc = Services(self.store, Supervisor(self.store))

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_no_static_allocation_on_fresh_store(self):
        ev = evidence.collect(self.store)
        self.assertEqual(ev["allocation"], [])
        self.assertIn("planner", ev)
        self.assertEqual(ev["planner"]["calibration"]["source"], "prior")
        self.assertEqual(ev["planner"]["project_forecasts"], [])
        # Report builder handles empty dynamic allocation cleanly
        html_out = report.build(ev, {"status": "OK"})
        self.assertIn("Dynamic plan cost forecasts", html_out)
        self.assertNotIn("Audit, research, foundation, visual direction", html_out)

    def test_quadratic_context_vs_isolation_and_caching(self):
        steps = [
            "Audit authentication middleware and token handling",
            "Implement sliding-window rate limiter in backend",
            "Add unit and HTTP integration tests for edge cases",
            "Security review and diff hardening",
        ]
        naive = cost_planner.estimate(self.store, {
            "steps": steps,
            "strategy": "api_frontier",
            "context_strategy": "naive_full",
            "cache_hit_rate": 0.0,
        })
        iso_nocache = cost_planner.estimate(self.store, {
            "steps": steps,
            "strategy": "api_frontier",
            "context_strategy": "step_isolation",
            "cache_hit_rate": 0.0,
        })
        iso_cached = cost_planner.estimate(self.store, {
            "steps": steps,
            "strategy": "api_frontier",
            "context_strategy": "step_isolation",
            "cache_hit_rate": 0.80,
        })
        windowed = cost_planner.estimate(self.store, {
            "steps": steps,
            "strategy": "api_frontier",
            "context_strategy": "sliding_window",
            "cache_hit_rate": 0.75,
        })

        # Naive shared session carries O(N^2) context across all steps -> highest multiplier & spend
        self.assertGreater(naive["totals"]["loop_context_multiplier"], iso_nocache["totals"]["loop_context_multiplier"])
        self.assertGreater(naive["totals"]["p50_usd"], iso_nocache["totals"]["p50_usd"])
        self.assertGreater(iso_nocache["totals"]["p50_usd"], iso_cached["totals"]["p50_usd"])
        self.assertGreater(naive["totals"]["tokens_p50"]["total"], windowed["totals"]["tokens_p50"]["total"])
        self.assertGreater(iso_cached["totals"]["tokens_p50"]["cached_in"], 0)
        self.assertEqual(naive["totals"]["tokens_p50"]["cached_in"], 0)

    def test_uncertainty_bands_retries_and_cheap_model_trap(self):
        steps = [
            {"title": "Debug flaky race condition in scheduler", "kind": "debug_fix"},
            {"title": "Design distributed lock architecture", "kind": "plan_design"},
        ]
        fast = cost_planner.estimate(self.store, {
            "steps": steps,
            "strategy": "api_fast",
            "context_strategy": "step_isolation",
        })
        frontier = cost_planner.estimate(self.store, {
            "steps": steps,
            "strategy": "api_frontier",
            "context_strategy": "step_isolation",
        })
        for est in (fast, frontier):
            t = est["totals"]
            self.assertLessEqual(t["p10_usd"], t["p50_usd"])
            self.assertLessEqual(t["p50_usd"], t["p90_usd"])
            self.assertGreaterEqual(t["cost_per_success_usd"], t["p50_usd"])
        # Fast model on frontier-preferred steps incurs higher retry risk and triggers a warning
        self.assertGreater(fast["steps"][0]["retry_risk"], frontier["steps"][0]["retry_risk"])
        self.assertTrue(any("Retry trap" in r for r in fast["recommendations"]))

    def test_subscription_route_is_zero_incremental_and_never_touches_ledger(self):
        before = ledger.totals(self.store)
        est = cost_planner.estimate(self.store, {
            "goal": "Revamp cost planner backend and add interactive charts",
            "strategy": "subscription_local",
        })
        self.assertTrue(est["non_binding"])
        self.assertEqual(est["totals"]["p10_usd"], 0.0)
        self.assertEqual(est["totals"]["p50_usd"], 0.0)
        self.assertEqual(est["totals"]["p90_usd"], 0.0)
        self.assertEqual(est["totals"]["cost_per_success_usd"], 0.0)
        self.assertGreater(est["totals"]["api_equiv_p50_usd"], 0.0)
        self.assertEqual(est["budget_fit"]["status"], "zero_incremental")
        # Ledger remains completely untouched by non-binding estimates
        self.assertEqual(ledger.totals(self.store), before)

    def test_empirical_calibration_and_project_plan_ingestion(self):
        root = self.tmp / "proj"
        root.mkdir()
        pr = self.svc.create_project("Alpha", str(root), "simulated")
        plan.add(self.store, pr["id"], "Design schema for billing forecast", status="todo")
        plan.add(self.store, pr["id"], "Implement backend endpoints and SQLite tables", status="doing")
        plan.add(self.store, pr["id"], "Write unit test suite", status="done")

        # Seed project memory to verify dynamic context sizing
        self.store.x(
            "INSERT INTO memory(id,project_id,layer,kind,content,status,created) VALUES(?,?,?,?,?,?,?)",
            ("mem_1", pr["id"], "project", "fact", "x" * 12000, "confirmed", time.time()),
        )

        # Seed 6 terminal tasks (4 completed, 2 failed) and 1 settled metered ledger row
        now = time.time()
        for i in range(6):
            tid = f"task_cal_{i}"
            st = "COMPLETED" if i < 4 else "FAILED"
            self.store.x(
                "INSERT INTO tasks(id,project_id,provider,prompt,state,created,started,ended) VALUES(?,?,?,?,?,?,?,?)",
                (tid, pr["id"], "simulated", "work", st, now - 100, now - 50, now - 10),
            )
        self.store.x(
            "INSERT INTO ledger(id,provider,route,billing_basis,task_ref,reservation_usd,settled_usd,status,"
            "price_source,created,settled,purpose) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            ("led_1", "openai", "openai-api/gpt-6.1-sol", "metered", "task_cal_0",
             0.50, 0.20, "settled", "test", now - 20, now - 10, "chat"),
        )

        cal = cost_planner.calibrate(self.store)
        self.assertEqual(cal["source"], "empirical")
        self.assertEqual(cal["terminal_tasks"], 6)
        self.assertAlmostEqual(cal["observed_failure_rate"], 2 / 6, places=2)
        self.assertAlmostEqual(cal["median_task_s"], 40.0, places=1)
        self.assertAlmostEqual(cal["settled_to_reserved_ratio"], 0.4, places=2)

        est = cost_planner.estimate(self.store, {"project_id": pr["id"], "strategy": "api_cascade"})
        self.assertEqual(est["steps_source"], "project_plan")
        self.assertEqual(len(est["steps"]), 2)  # excludes done item by default
        self.assertEqual(est["done_steps_count"], 1)
        self.assertGreater(est["config"]["base_context_tokens"], 3500)
        self.assertAlmostEqual(est["actual_project_spend_usd"], 0.20, places=4)

        ev = evidence.collect(self.store)
        self.assertEqual(len(ev["planner"]["project_forecasts"]), 1)
        self.assertEqual(len(ev["allocation"]), 1)
        self.assertIn("Alpha", ev["allocation"][0]["envelope"])
        self.assertAlmostEqual(ev["allocation"][0]["spent"], 0.20, places=4)

    def test_budget_fit_and_custom_rates(self):
        ledger.set_runtime_limit(self.store, 5.0)
        est = cost_planner.estimate(self.store, {
            "goal": "Build a clean cost planner",
            "strategy": "api_balanced",
            "custom_rates": {"label": "custom-fast", "input_per_m": 1.0, "output_per_m": 4.0, "cache_discount": 0.1},
        })
        self.assertEqual(est["steps"][0]["model"], "custom-fast")
        self.assertEqual(est["budget_fit"]["cap_source"], "runtime_remaining")
        self.assertEqual(est["budget_fit"]["status"], "fits_comfortably")

        tight = cost_planner.estimate(self.store, {
            "goal": "Build a clean cost planner",
            "strategy": "api_frontier",
            "budget_usd": 0.01,
        })
        self.assertEqual(tight["budget_fit"]["cap_source"], "target_budget")
        self.assertEqual(tight["budget_fit"]["status"], "exceeds_expected")

    def test_saved_scenarios_archive_never_delete(self):
        saved = cost_planner.save_scenario(self.store, {
            "title": "Q4 Auth Hardening",
            "goal": "- Audit sessions\n- Add CSRF tests\n- Security review",
            "strategy": "hybrid_cascade",
            "budget_usd": 2.50,
        })
        self.assertTrue(saved["id"].startswith("cpl_"))
        self.assertEqual(saved["step_count"], 3)
        self.assertFalse(saved["archived"])

        active = cost_planner.list_scenarios(self.store)
        self.assertEqual([s["id"] for s in active], [saved["id"]])

        archived = cost_planner.archive_scenario(self.store, saved["id"])
        self.assertTrue(archived["archived"])
        self.assertEqual(cost_planner.list_scenarios(self.store), [])
        all_rows = cost_planner.list_scenarios(self.store, include_archived=True)
        self.assertEqual([s["id"] for s in all_rows], [saved["id"]])

    def test_credentials_redacted_in_generated_steps_and_saved_scenarios(self):
        secret = "sk" + "-" + "AbCdEfGhIjKlMnOpQrStUvWxYz1234"
        saved = cost_planner.save_scenario(self.store, {
            "goal": f"Fix auth bug with key {secret}",
            "strategy": "api_balanced",
        })
        blob = json.dumps(saved)
        self.assertNotIn(secret, blob)
        self.assertIn("[REDACTED]", blob)

        checklist_est = cost_planner.estimate(self.store, {
            "goal": f"- Audit key {secret}\n- Rotate token {secret}",
            "strategy": "api_balanced",
        })
        self.assertNotIn(secret, json.dumps(checklist_est))

        custom_est = cost_planner.estimate(self.store, {
            "steps": [{"title": f"Inspect {secret}"}],
            "custom_rates": {"label": f"model-{secret}", "input_per_m": 1.0, "output_per_m": 2.0},
            "strategy": "api_balanced",
        })
        self.assertNotIn(secret, json.dumps(custom_est))
        self.assertNotIn(secret, json.dumps(evidence.collect(self.store)))

    def test_calibration_includes_effect_unknown_and_interrupted_tasks(self):
        root = self.tmp / "calproj"
        root.mkdir()
        pr = self.svc.create_project("Cal", str(root), "simulated")
        now = time.time()
        states = ["COMPLETED"] * 5 + ["EFFECT_UNKNOWN"] * 3 + ["INTERRUPTED"] * 2
        for i, st in enumerate(states):
            self.store.x(
                "INSERT INTO tasks(id,project_id,provider,prompt,state,created,started,ended) VALUES(?,?,?,?,?,?,?,?)",
                (f"task_st_{i}", pr["id"], "simulated", "work", st, now - 100, now - 30, now - 10),
            )
        cal = cost_planner.calibrate(self.store)
        self.assertEqual(cal["source"], "empirical")
        self.assertEqual(cal["terminal_tasks"], 10)
        self.assertEqual(cal["completed_tasks"], 5)
        self.assertEqual(cal["failed_tasks"], 5)
        self.assertAlmostEqual(cal["observed_failure_rate"], 0.5, places=3)

    def test_custom_rates_preserve_strategy_billing_and_tier_penalties(self):
        custom = {"label": "custom-api", "input_per_m": 3.0, "output_per_m": 12.0, "cache_discount": 0.2}
        steps = [
            {"title": "Design schema architecture", "kind": "plan_design"},
            {"title": "Run unit test suite", "kind": "verify_test"},
            {"title": "Debug flaky race condition", "kind": "debug_fix"},
        ]
        hyb = cost_planner.estimate(self.store, {
            "steps": steps,
            "strategy": "hybrid_cascade",
            "custom_rates": custom,
        })
        # Frontier-preferred steps billed at custom rate; routine verify_test stays $0 subscription/local
        by_kind = {s["kind"]: s for s in hyb["steps"]}
        self.assertTrue(by_kind["plan_design"]["billed"])
        self.assertEqual(by_kind["plan_design"]["model"], "custom-api")
        self.assertFalse(by_kind["verify_test"]["billed"])
        self.assertEqual(by_kind["verify_test"]["p50_usd"], 0.0)
        self.assertEqual(by_kind["verify_test"]["model"], "subscription/local")

        fast = cost_planner.estimate(self.store, {
            "steps": [{"title": "Debug flaky race condition", "kind": "debug_fix"}],
            "strategy": "api_fast",
            "custom_rates": custom,
        })
        frontier = cost_planner.estimate(self.store, {
            "steps": [{"title": "Debug flaky race condition", "kind": "debug_fix"}],
            "strategy": "api_frontier",
            "custom_rates": custom,
        })
        self.assertEqual(fast["steps"][0]["tier"], "fast")
        self.assertEqual(frontier["steps"][0]["tier"], "frontier")
        self.assertGreater(fast["steps"][0]["retry_risk"], frontier["steps"][0]["retry_risk"])

    def test_retry_cost_per_success_normalized_by_batch_success_prob(self):
        est = cost_planner.estimate(self.store, {
            "steps": [{"title": "Debug flaky race condition", "kind": "debug_fix"}],
            "strategy": "api_fast",
            "retry_rate": 0.4,
        })
        s = est["steps"][0]
        p = s["retry_risk"]
        expected_mult = (1.0 + 0.75 * p + 0.75 * (p ** 2)) / (1.0 - (p ** 3))
        self.assertAlmostEqual(s["expected_attempts"], round(expected_mult, 2), places=2)
        self.assertAlmostEqual(s["cost_per_success_usd"], round(s["p50_usd"] * expected_mult, 4), places=3)

    def test_zero_dollar_budget_cap_is_honored_over_runtime_headroom(self):
        ledger.set_runtime_limit(self.store, 100.0)
        est = cost_planner.estimate(self.store, {
            "goal": "Implement backend billing dashboard",
            "strategy": "api_balanced",
            "budget_usd": 0,
        })
        self.assertEqual(est["budget_fit"]["cap_source"], "target_budget")
        self.assertEqual(est["budget_fit"]["cap_usd"], 0.0)
        self.assertEqual(est["budget_fit"]["status"], "exceeds_expected")

    def test_live_plan_reconciles_completed_and_retried_tasks(self):
        root = self.tmp / "recproj"
        root.mkdir()
        pr = self.svc.create_project("Rec", str(root), "simulated")
        now = time.time()
        self.store.x(
            "INSERT INTO tasks(id,project_id,provider,prompt,state,created,checkpoint) VALUES(?,?,?,?,?,?,?)",
            ("task_orig", pr["id"], "simulated", "build", "FAILED", now - 20, json.dumps({"retried_as": "task_retry"})),
        )
        self.store.x(
            "INSERT INTO tasks(id,project_id,provider,prompt,state,created,checkpoint) VALUES(?,?,?,?,?,?,?)",
            ("task_retry", pr["id"], "simulated", "build", "COMPLETED", now - 10, json.dumps({"retry_of": "task_orig"})),
        )
        # Linked item still stored as 'doing' until reconciled
        plan.add(self.store, pr["id"], "Build: linked step", source="build", task_ref="task_orig", status="doing")
        plan.add(self.store, pr["id"], "Remaining open step", status="todo")

        est = cost_planner.estimate(self.store, {"project_id": pr["id"], "strategy": "api_cascade"})
        self.assertEqual(len(est["steps"]), 1)
        self.assertEqual(est["done_steps_count"], 1)
        self.assertEqual(est["steps"][0]["title"], "Remaining open step")

        pfs = cost_planner.project_forecasts(self.store)
        self.assertEqual(len(pfs), 1)
        self.assertEqual(pfs[0]["open_steps"], 1)
        self.assertEqual(pfs[0]["done_steps"], 1)

    def test_live_plan_estimates_more_than_40_items(self):
        root = self.tmp / "bigproj"
        root.mkdir()
        pr = self.svc.create_project("BigPlan", str(root), "simulated")
        for i in range(55):
            plan.add(self.store, pr["id"], f"Implement module part {i + 1}", status="todo")

        est = cost_planner.estimate(self.store, {"project_id": pr["id"], "strategy": "api_cascade"})
        self.assertEqual(len(est["steps"]), 55)

        pfs = cost_planner.project_forecasts(self.store)
        self.assertEqual(len(pfs), 1)
        self.assertEqual(pfs[0]["open_steps"], 55)
        self.assertAlmostEqual(pfs[0]["api_cascade_p50_usd"], est["totals"]["cost_per_success_usd"], places=4)


class TestCostPlannerHTTP(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="aesop-cplan-http-"))
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.port = s.getsockname()[1]
        s.close()
        cls.srv = make_server(str(cls.tmp / "data"), cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.srv.app.store.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        if "|KEY|" in h.get("Cookie", ""):
            h["Cookie"], h["X-Aesop-Key"] = h["Cookie"].split("|KEY|")
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()

    def login(self):
        code = self.srv.app.login_code
        if not code:
            return self.__class__._cookie, self.__class__._csrf
        st, hd, _ = self.req("GET", f"/login?code={code}")
        self.assertEqual(st, 303)
        cookie = hd["Set-Cookie"].split(";")[0] + "|KEY|" + hd["Location"].split("#k=")[1]
        _, _, d = self.req("GET", "/api/session", headers={"Cookie": cookie})
        self.__class__._cookie, self.__class__._csrf = cookie, json.loads(d)["csrf"]
        return cookie, self.__class__._csrf

    def test_cost_plan_endpoints_end_to_end(self):
        cookie, csrf = self.login()
        post_h = {
            "Cookie": cookie,
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
            "X-CSRF-Token": csrf,
        }

        # Unauthenticated request rejected
        self.assertEqual(self.req("GET", "/api/cost-plan/overview")[0], 401)

        # Overview returns live pricing & strategies
        st, _, raw = self.req("GET", "/api/cost-plan/overview", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        ov = json.loads(raw)
        self.assertIn("pricing", ov)
        self.assertIn("hybrid_cascade", ov["strategies"])
        self.assertIn("step_isolation", ov["context_strategies"])

        # Estimate endpoint returns full waterfall, comparisons, and step breakdown
        st, _, raw = self.req("POST", "/api/cost-plan/estimate", {
            "goal": "Refactor SQLite queries and add benchmark tests",
            "strategy": "api_cascade",
            "context_strategy": "step_isolation",
            "budget_usd": 3.0,
        }, post_h)
        self.assertEqual(st, 200)
        est = json.loads(raw)
        self.assertTrue(est["non_binding"])
        self.assertEqual(len(est["waterfall"]), 5)
        self.assertEqual(len(est["comparisons"]), 6)
        self.assertGreater(len(est["steps"]), 0)

        # Invalid strategy returns 400
        st, _, _ = self.req("POST", "/api/cost-plan/estimate", {"strategy": "bogus"}, post_h)
        self.assertEqual(st, 400)

        # Save, list, evidence check, and archive
        st, _, raw = self.req("POST", "/api/cost-plan/scenarios", {
            "title": "SQLite Refactor Budget",
            "goal": "Refactor SQLite queries and add benchmark tests",
            "strategy": "hybrid_cascade",
            "budget_usd": 2.0,
        }, post_h)
        self.assertEqual(st, 201)
        sid = json.loads(raw)["id"]

        st, _, raw = self.req("GET", "/api/evidence", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        ev = json.loads(raw)
        self.assertTrue(any(s["id"] == sid for s in ev["planner"]["saved_plans"]))
        self.assertTrue(any("SQLite Refactor Budget" in a["envelope"] for a in ev["allocation"]))

        st, _, raw = self.req("POST", f"/api/cost-plan/scenarios/{sid}/archive", {}, post_h)
        self.assertEqual(st, 200)
        self.assertTrue(json.loads(raw)["archived"])

        st, _, raw = self.req("GET", "/api/cost-plan/scenarios", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        self.assertEqual(json.loads(raw)["scenarios"], [])


if __name__ == "__main__":
    unittest.main()
