"""Owner decision 2026-12-02: the Provider routes grid drops the Sonar "Perplexity" card (removed) and hides
Codex API and Perplexity Orchestrator (retired indefinitely, kept as data). Z.ai and Grok stay gone (AS-24)."""
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("AESOP_PROBE_OFFLINE", "1")
os.environ.setdefault("AESOP_SIMULATED_ROUTE", "1")

from aesop_studio import browse_agent, lanes, prompt_generator, providers, team
from aesop_studio.store import Store

ROOT = Path(__file__).resolve().parent.parent
REMOVED = ("zai", "grok", "perplexity")
HIDDEN = ("openai-api", "perplexity-orchestrator")


class RetiredRouteCards(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.store = Store(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_removed_routes_are_not_probed(self):
        probed = providers.probe(self.store)
        for rid in REMOVED:
            self.assertNotIn(rid, probed)
        for rid in HIDDEN:
            self.assertIn(rid, probed)

    def test_hidden_flag_marks_exactly_the_retired_routes(self):
        routes = providers.refresh(self.store)
        for rid in REMOVED:
            self.assertNotIn(rid, routes)
        self.assertEqual({rid for rid, r in routes.items() if r["hidden"]}, set(HIDDEN))
        self.assertEqual(routes["openai-api"]["display_name"], "Codex API")
        self.assertEqual(routes["perplexity-orchestrator"]["display_name"], "Perplexity Orchestrator")

    def test_snapshot_from_an_older_build_is_filtered_but_never_deleted(self):
        stale = {rid: {"state": "UNVERIFIED", "supported_modes": ["chat"], "billing_basis": "metered",
                       "incremental_cost_status": "metered; x"} for rid in (*REMOVED, *HIDDEN, "claude")}
        self.store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(stale),))
        shown = providers.cached(self.store)
        for rid in REMOVED:
            self.assertNotIn(rid, shown)
        self.assertTrue(shown["openai-api"]["hidden"])
        self.assertTrue(shown["perplexity-orchestrator"]["hidden"])
        self.assertFalse(shown["claude"]["hidden"])
        kept = json.loads(self.store.one("SELECT v FROM kv WHERE k='routes'")["v"])
        self.assertEqual(set(kept), set(stale))

    def test_provider_grid_draws_only_visible_routes(self):
        text = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        start = text.index("async function renderProviders()")
        end = text.index("async function postBudget", start)
        grid = text[start:end]
        self.assertIn("filter(([, r]) => !r.hidden)", grid)
        self.assertIn('class: "card route"', grid)
        self.assertNotIn("S.routes)", grid.replace("Object.entries(S.routes).filter(([, r]) => !r.hidden)", ""))

    def _ready_hidden(self):
        routes = providers.refresh(self.store)
        for rid in HIDDEN:
            routes[rid] = dict(routes[rid], state="READY_METERED", hidden=True, supported_modes=["chat"])
        self.store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))
        return routes

    def test_hidden_routes_do_not_leak_into_lanes_reviewers_or_recommendations(self):
        self._ready_hidden()
        found = lanes.discover(self.store)["lanes"]
        ids = [lane["id"] for lane in found]
        self.assertNotIn("route:perplexity-orchestrator", ids)
        self.assertNotIn("route:openai-api", ids)
        openai = next(lane for lane in found if lane["id"] == "openai")
        self.assertNotIn("openai-api", openai.get("verified_routes") or [])
        self.assertNotEqual(openai.get("route_id"), "openai-api")
        reviewers = team.reviewers(self.store, "simulated")
        for rid in HIDDEN:
            self.assertNotIn(rid, reviewers)
        recs = [row["id"] for row in prompt_generator.recommend_routes(self.store, "research")]
        recs += [row["id"] for row in prompt_generator.recommend_routes(self.store, "image")]
        recs += [row["id"] for row in prompt_generator.recommend_routes(self.store, "writing")]
        for rid in HIDDEN:
            self.assertNotIn(rid, recs)
        drive = browse_agent.Drive(self.store, None, None)
        self.assertNotIn("openai-api", drive.vision_routes())

    def test_composer_and_arena_pickers_skip_hidden_routes(self):
        text = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn("const routeOffered = (id, r) => !r.hidden || (S.project && id === S.project.provider_default);", text)
        self.assertIn("USABLE.includes(r.state) && routeOffered(id, r)", text)
        self.assertIn("routeOffered(id, r)", text[text.index("function arenaRouteOptions"):text.index("function arenaDefaultLanes")])
        self.assertIn('p.provider_default === "perplexity-orchestrator"', text)


if __name__ == "__main__":
    unittest.main()
