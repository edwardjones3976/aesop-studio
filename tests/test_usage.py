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
from aesop_studio.store import Store  # noqa: E402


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

    def test_included_route_counts_runs_and_estimates_the_reset(self):
        rid = "codex"
        routes = providers.cached(self.store)
        routes[rid] = dict(routes[rid], state="READY_INCLUDED")
        self.store.x("INSERT INTO kv(k,v) VALUES('routes', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))
        ledger.reserve(self.store, "x", rid, "subscription_included", None)
        p = self.panels()[rid]
        self.assertEqual(p["runs"], 1)
        self.assertIsNone(p["window"]["remaining"])
        self.assertEqual(p["window"]["reset_kind"], "estimate")

    def test_metered_route_is_off_until_a_limit_exists_then_shows_remaining(self):
        rid = "openai-api"
        routes = providers.cached(self.store)
        routes[rid] = dict(routes[rid], state="READY_METERED_DISABLED", billing_basis="metered",
                           incremental_cost_status="metered; disabled until a limit is set")
        self.store.x("INSERT INTO kv(k,v) VALUES('routes', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))
        with mock.patch.object(providers, "HIDDEN_ROUTES", frozenset()):
            off = self.panels()[rid]
            self.assertIsNotNone(off["off_reason"])
            self.assertIsNone(off["window"]["remaining"])
            ledger.set_runtime_limit(self.store, 10.0)
            lid = ledger.reserve(self.store, "openai", rid, "metered", 1.0, price_source="test")
            ledger.settle(self.store, lid, 2.5)
            on = self.panels()[rid]
        self.assertIsNone(on["off_reason"])
        self.assertEqual(on["window"]["used"], 2.5)
        self.assertEqual(on["window"]["limit"], 10.0)
        self.assertEqual(on["window"]["remaining"], 7.5)
        self.assertEqual(on["window"]["reset_kind"], "estimate")

    def test_exhausted_model_shows_its_reported_reset(self):
        rid = "antigravity"
        routes = providers.cached(self.store)
        routes[rid] = dict(routes[rid], state="READY_INCLUDED")
        self.store.x("INSERT INTO kv(k,v) VALUES('routes', ?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))
        providers._save_model_state(self.store, rid, {"model_in_use": "model-b", "models_exhausted": [
            {"model": "model-a", "reset_text": "Resets in 2h", "at": self.now, "expires_at": self.now + 7200 + 30}]})
        models = {m["model"]: m for m in self.panels()[rid]["models"]}
        self.assertTrue(models["model-a"]["exhausted"])
        self.assertEqual(models["model-a"]["window"]["reset_kind"], "reported")
        self.assertEqual(models["model-a"]["window"]["resets_in_text"], "2h 0m")
        self.assertTrue(models["model-b"]["in_use"])
        self.assertEqual(models["model-b"]["window"]["reset_kind"], "estimate")

    def test_evidence_payload_leads_with_usage_and_keeps_previous_data(self):
        e = evidence.collect(self.store)
        self.assertIn("panels", e["usage"])
        for key in ("budget", "acceptance", "tasks", "latency", "workflow", "routes"):
            self.assertIn(key, e)


if __name__ == "__main__":
    unittest.main()
