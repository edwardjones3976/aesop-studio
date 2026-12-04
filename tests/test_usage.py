"""Usage tracking and reset estimation for the Evidence view (offline; no provider CLI is launched)."""
import json
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio import evidence, ledger, providers, usage  # noqa: E402
from aesop_studio.services import Services  # noqa: E402
from aesop_studio.store import Store, new_id  # noqa: E402
from aesop_studio.tasks import Supervisor  # noqa: E402


def local(y, mo, d, h=0, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


class TestEstimate(unittest.TestCase):
    NOW = local(2026, 12, 10, 12)
    START, END = local(2026, 12, 1), local(2027, 1, 1)

    def test_month_window_is_the_local_calendar_month(self):
        self.assertEqual(usage.month_window(self.NOW), (self.START, self.END))
        self.assertEqual(usage.month_window(local(2026, 1, 31, 23, 59))[1], local(2026, 2, 1))

    def test_known_spend_gives_remaining_and_estimated_reset(self):
        e = usage.estimate(used=60, limit=100, window_start=self.START, window_end=self.END, now=self.NOW)
        self.assertEqual(e["remaining"], 40)
        self.assertEqual(e["percent_used"], 60.0)
        self.assertEqual(e["reset_kind"], "estimate")
        self.assertEqual(e["resets_at"], self.END)
        self.assertEqual(e["resets_in_text"], "21d 12h")
        self.assertEqual(e["resets_at_text"], time.strftime("%a %b %d, %I:%M %p", time.localtime(self.END)).replace(" 0", " "))
        self.assertIn("Jan 1", e["resets_at_text"])

    def test_pace_forecast_before_and_after_reset(self):
        fast = usage.estimate(used=60, limit=100, window_start=self.START, window_end=self.END, now=self.NOW)
        self.assertEqual(fast["pace"], "At this pace: full in 6d 8h, before the reset")
        slow = usage.estimate(used=10, limit=100, window_start=self.START, window_end=self.END, now=self.NOW)
        self.assertEqual(slow["pace"], "At this pace: lasts until the reset")
        spent = usage.estimate(used=100, limit=100, window_start=self.START, window_end=self.END, now=self.NOW)
        self.assertEqual((spent["remaining"], spent["pace"]), (0, "Allowance used up"))

    def test_no_pace_without_enough_history_or_a_limit(self):
        early = usage.estimate(used=5, limit=100, window_start=self.NOW - 600, window_end=self.END, now=self.NOW)
        self.assertIsNone(early["pace"])
        unlimited = usage.estimate(used=5, limit=None, window_start=self.START, window_end=self.END, now=self.NOW)
        self.assertIsNone(unlimited["remaining"])
        self.assertIsNone(unlimited["pace"])

    def test_reported_reset_beats_the_window_estimate(self):
        reported = self.NOW + 3 * 3600 + 20 * 60
        e = usage.estimate(used=0, limit=None, window_start=self.START, window_end=self.END, now=self.NOW,
                           reset_at=reported)
        self.assertEqual((e["reset_kind"], e["resets_in_text"], e["resets_at"]), ("reported", "3h 20m", reported))
        stale = usage.estimate(used=0, limit=None, window_start=self.START, window_end=self.END, now=self.NOW,
                               reset_at=self.NOW - 5)
        self.assertEqual(stale["reset_kind"], "estimate")

    def test_allowance_that_never_resets_has_no_reset_text(self):
        e = usage.estimate(used=12, limit=165, window_start=self.START, window_end=None, now=self.NOW)
        self.assertEqual(e["remaining"], 153)
        self.assertIsNone(e["resets_at"])
        self.assertIsNone(e["reset_kind"])

    def test_time_left_text(self):
        self.assertEqual(usage.fmt_left(30), "under 1m")
        self.assertEqual(usage.fmt_left(5 * 60), "5m")
        self.assertEqual(usage.fmt_left(2 * 3600 + 5 * 60), "2h 5m")
        self.assertEqual(usage.fmt_left(3 * 86400 + 4 * 3600), "3d 4h")


class TestCollect(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-usage-"))
        self.store = Store(self.tmp / "data")
        providers.refresh(self.store)
        self.now = time.time()
        root = self.tmp / "proj"
        root.mkdir()
        self.project = Services(self.store, Supervisor(self.store)).create_project("Demo", str(root), "simulated")

    def set_routes(self, **states):
        routes = providers.cached(self.store)
        for rid, extra in states.items():
            routes[rid] = dict(routes[rid], **extra)
        self.store.x("INSERT INTO kv(k,v) VALUES('routes', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))

    def task(self, route, started=True, checkpoint=None):
        tid = new_id("task")
        self.store.x("INSERT INTO tasks(id,project_id,provider,prompt,state,checkpoint,created,started) "
                     "VALUES(?,?,?,?,?,?,?,?)", (tid, self.project["id"], route, "x",
                                                  "COMPLETED" if started else "FAILED", json.dumps(checkpoint or {}),
                                                  self.now, self.now if started else None))
        return tid

    def tearDown(self):
        self.store.close()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def panels(self):
        return {p["route"]: p for p in usage.collect(self.store, self.now)["panels"]}

    def test_empty_state_still_lists_panels_and_hides_the_simulated_route(self):
        panels = self.panels()
        self.assertNotIn("simulated", panels)
        self.assertTrue(all(p["runs"] == 0 for p in panels.values()))
        self.assertTrue(all(p["window"]["used"] == 0 for p in panels.values()))

    def test_included_route_counts_dispatched_runs_and_estimates_the_reset(self):
        self.set_routes(codex={"state": "READY_INCLUDED"})
        ledger.reserve(self.store, "x", "codex", "subscription_included", None, task_ref=self.task("codex"))
        p = self.panels()["codex"]
        self.assertEqual(p["runs"], 1)
        self.assertIsNone(p["window"]["remaining"])
        self.assertEqual(p["window"]["reset_kind"], "estimate")

    def test_undispatched_reservation_is_not_a_run(self):
        self.set_routes(codex={"state": "READY_INCLUDED"}, antigravity={"state": "READY_INCLUDED"})
        refused = self.task("antigravity", started=False, checkpoint={"model": "gemini-x"})
        lid = ledger.reserve(self.store, "x", "antigravity", "subscription_included", None, task_ref=refused)
        ledger.settle(self.store, lid, 0)
        panels = self.panels()
        self.assertEqual(panels["antigravity"]["runs"], 0)
        self.assertEqual(panels["antigravity"]["models"], [])
        self.assertTrue(all(p["runs"] == 0 for p in panels.values()))
        usage_view = usage.collect(self.store, self.now)
        self.assertTrue(all(not p["runs"] for p in usage_view["panels"]))

    def test_outstanding_reservation_counts_as_spend_exposure_but_not_a_run(self):
        rid = "openai-api"
        self.set_routes(**{rid: {"state": "READY_METERED_DISABLED", "billing_basis": "metered",
                                 "incremental_cost_status": "metered; disabled until a limit is set"}})
        ledger.set_runtime_limit(self.store, 10.0)
        ledger.reserve(self.store, "openai", rid, "metered", 2.0, task_ref=self.task(rid, started=False),
                       price_source="test")
        with mock.patch.object(providers, "HIDDEN_ROUTES", frozenset()):
            p = self.panels()[rid]
        self.assertEqual(p["runs"], 0)
        self.assertEqual(p["window"]["used"], 2.0)
        self.assertEqual(p["allowance"]["remaining"], 8.0)

    def metered_routes(self):
        meta = {"state": "READY_METERED_DISABLED", "billing_basis": "metered",
                "incremental_cost_status": "metered; disabled until a limit is set"}
        self.set_routes(**{"openai-api": meta, "perplexity-orchestrator": meta})

    def test_metered_route_is_off_until_a_limit_exists(self):
        self.metered_routes()
        with mock.patch.object(providers, "HIDDEN_ROUTES", frozenset()):
            off = self.panels()["openai-api"]
        self.assertIsNotNone(off["off_reason"])
        self.assertIsNone(off["allowance"])

    def test_shared_limit_percent_and_remaining_include_spend_on_other_routes(self):
        self.metered_routes()
        ledger.set_runtime_limit(self.store, 10.0)
        here = ledger.reserve(self.store, "openai", "openai-api", "metered", 1.0, price_source="test")
        ledger.settle(self.store, here, 1.0)
        there = ledger.reserve(self.store, "perplexity", "perplexity-orchestrator", "metered", 9.0, price_source="test")
        ledger.settle(self.store, there, 9.0)
        with mock.patch.object(providers, "HIDDEN_ROUTES", frozenset()):
            p = self.panels()["openai-api"]
        self.assertEqual(p["window"]["used"], 1.0)  # route-local usage stays separate
        al = p["allowance"]
        self.assertEqual((al["used"], al["limit"], al["remaining"], al["percent_used"]), (10.0, 10.0, 0.0, 100.0))
        self.assertEqual(al["reset_kind"], "estimate")
        self.assertEqual(al["pace"], "Allowance used up")

    def test_runtime_allowance_ignores_mission_spend(self):
        self.metered_routes()
        ledger.set_permit(self.store, True)
        m = ledger.reserve(self.store, "openai", "openai-api", "metered", 5.0, price_source="test", purpose="mission")
        ledger.settle(self.store, m, 5.0)
        ledger.set_permit(self.store, False)
        ledger.set_runtime_limit(self.store, 10.0)
        r = ledger.reserve(self.store, "openai", "openai-api", "metered", 2.0, price_source="test")
        ledger.settle(self.store, r, 2.0)
        with mock.patch.object(providers, "HIDDEN_ROUTES", frozenset()):
            p = self.panels()["openai-api"]
        self.assertEqual(p["window"]["used"], 7.0)  # route-local: every purpose this month
        self.assertEqual((p["allowance"]["used"], p["allowance"]["remaining"]), (2.0, 8.0))

    def test_mission_allowance_spans_earlier_months_and_never_resets(self):
        self.metered_routes()
        ledger.set_permit(self.store, True)
        old = ledger.reserve(self.store, "openai", "openai-api", "metered", 20.0, price_source="test")
        ledger.settle(self.store, old, 20.0)
        self.store.x("UPDATE ledger SET created=? WHERE id=?", (self.now - 70 * 86400, old))
        new = ledger.reserve(self.store, "openai", "openai-api", "metered", 5.0, price_source="test")
        ledger.settle(self.store, new, 5.0)
        with mock.patch.object(providers, "HIDDEN_ROUTES", frozenset()):
            p = self.panels()["openai-api"]
        self.assertEqual(p["window"]["used"], 5.0)
        al = p["allowance"]
        self.assertEqual((al["used"], al["remaining"], al["percent_used"]), (25.0, 140.0, 15.2))
        self.assertIsNone(al["resets_at"])

    def test_bare_429_shows_unknown_reset(self):
        rid = "antigravity"
        self.set_routes(**{rid: {"state": "READY_INCLUDED"}})
        providers.record_model_quota(self.store, rid, "model-a", 1, "429 RESOURCE_EXHAUSTED")
        models = {m["model"]: m for m in self.panels()[rid]["models"]}
        self.assertTrue(models["model-a"]["exhausted"])
        self.assertIsNone(models["model-a"]["window"]["resets_at"])
        self.assertIsNone(models["model-a"]["window"]["reset_kind"])
        self.assertEqual(models["model-a"]["reset_text"], "")

    def test_parsed_reset_is_reported(self):
        rid = "antigravity"
        self.set_routes(**{rid: {"state": "READY_INCLUDED"}})
        providers.record_model_quota(self.store, rid, "model-a", 1, "Individual quota reached. Resets in 2h")
        providers._save_model_state(self.store, rid, dict(
            providers._model_state(self.store, rid), model_in_use="model-b"))
        models = {m["model"]: m for m in self.panels()[rid]["models"]}
        w = models["model-a"]["window"]
        self.assertEqual(w["reset_kind"], "reported")
        self.assertIn(w["resets_in_text"], ("2h 0m", "1h 59m"))
        self.assertTrue(models["model-b"]["in_use"])
        self.assertEqual(models["model-b"]["window"]["reset_kind"], "estimate")

    def test_evidence_payload_leads_with_usage_and_keeps_previous_data(self):
        e = evidence.collect(self.store)
        self.assertIn("panels", e["usage"])
        for key in ("budget", "acceptance", "tasks", "latency", "workflow", "routes"):
            self.assertIn(key, e)


if __name__ == "__main__":
    unittest.main()
