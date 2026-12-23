"""Owner decision 2026-12-02: the Provider routes grid drops the Sonar "Perplexity" card (removed) and hides
Codex API and Perplexity Orchestrator (retired indefinitely, kept as data). Z.ai and Grok stay gone (AS-24)."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("AESOP_PROBE_OFFLINE", "1")
os.environ.setdefault("AESOP_SIMULATED_ROUTE", "1")

from aesop_studio import browse_agent, lanes, prompt_generator, providers, team
from aesop_studio.server import arena_fallback_lane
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
        opts = text[text.index("function arenaRouteOptions"):text.index("function arenaDefaultLanes")]
        self.assertIn("routeOffered(id, r)", opts)
        self.assertNotIn("arenaLaneKept", opts)
        self.assertIn("arenaLaneKept", text[text.index("function arenaDefaultLanes"):text.index("function arenaCostText")])
        self.assertIn('p.provider_default === "perplexity-orchestrator"', text)
        self.assertIn("newProjectChoices(S.routes)", text[text.index("async function newProject"):text.index("function newProjectDialog")])

    def test_new_project_list_ignores_open_hidden_default(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        text = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        start = text.index("const USABLE")
        end = text.index("const isMetered")
        helpers = text[start:end]
        script = helpers + """
const S = {
  project: { provider_default: "openai-api" },
  routes: {
    simulated: { hidden: false, state: "SIMULATED" },
    "openai-api": { hidden: true, state: "READY_METERED" },
    "perplexity-orchestrator": { hidden: true, state: "READY_METERED_DISABLED" },
    claude: { hidden: false, state: "READY_METERED_DISABLED" },
  },
};
const choices = newProjectChoices(S.routes);
const offered = usableRoutes().map(([id]) => id);
process.stdout.write(JSON.stringify({
  usable: choices.usable.map(([id]) => id),
  disabled: choices.disabled,
  offered,
}));
"""
        ran = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        data = json.loads(ran.stdout)
        self.assertEqual(data["usable"], ["simulated"])
        self.assertEqual(data["disabled"], ["claude"])
        self.assertIn("openai-api", data["offered"])
        self.assertNotIn("openai-api", data["usable"])
        self.assertNotIn("perplexity-orchestrator", data["usable"] + data["disabled"])

    def test_arena_defaults_drop_hidden_lanes_that_are_not_the_open_default(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        text = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        start = text.index("const USABLE")
        end = text.index("const isMetered")
        helpers = text[start:end]
        arena = text[text.index("const ARENA_PICKABLE"):text.index("function arenaCostText")]
        script = helpers + arena + """
const S = { project: { provider_default: "claude" }, routes: {} };
S.routes = {
  simulated: { hidden: false, state: "SIMULATED", billing_basis: "subscription_included" },
  claude: { hidden: false, state: "READY_INCLUDED", billing_basis: "subscription_included" },
  "openai-api": { hidden: true, state: "READY_METERED", billing_basis: "metered" },
};
ARENA.a = "openai-api";
ARENA.b = "simulated";
const dropped = arenaDefaultLanes();
S.project = { provider_default: "openai-api" };
ARENA.a = "openai-api";
ARENA.b = "simulated";
const kept = arenaDefaultLanes();
process.stdout.write(JSON.stringify({ dropped, kept }));
"""
        ran = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
        self.assertEqual(ran.returncode, 0, ran.stderr)
        data = json.loads(ran.stdout)
        self.assertNotEqual(data["dropped"]["a"], "openai-api")
        self.assertNotEqual(data["dropped"]["b"], "openai-api")
        self.assertEqual(data["kept"]["a"], "openai-api")

    def test_arena_compare_fallback_skips_hidden_ready_routes(self):
        routes = {
            "openai-api": {"hidden": True, "state": "READY_METERED_DISABLED"},
            "perplexity-orchestrator": {"hidden": True, "state": "READY_METERED"},
            "claude": {"hidden": False, "state": "UNAVAILABLE"},
            "simulated": {"hidden": False, "state": "SIMULATED"},
        }
        self.assertEqual(arena_fallback_lane(routes), "simulated")
        self.assertEqual(arena_fallback_lane(routes, skip="simulated"), "claude")
        self.assertNotIn(arena_fallback_lane(routes), HIDDEN)
        self.assertNotIn(arena_fallback_lane(routes, skip="simulated"), HIDDEN)
        disabled_first = {
            "codex": {"hidden": False, "state": "READY_METERED_DISABLED"},
            "simulated": {"hidden": False, "state": "SIMULATED"},
            "openai-api": {"hidden": True, "state": "READY_METERED"},
        }
        self.assertEqual(arena_fallback_lane(disabled_first), "simulated")
        self.assertEqual(arena_fallback_lane({"openai-api": {"hidden": True, "state": "READY_METERED"}}), "")

    def test_followup_copy_and_dead_ui_filters_are_gone(self):
        html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Research notebook (in Chat)", html)
        self.assertNotIn("Chat / Build / Research", html)
        app = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertNotIn('review: "review-only"', app)
        self.assertNotIn('["review", "Review"]', app)
        self.assertNotIn('lane_class !== "review"', app)
        self.assertNotIn('id === "openai-api"', app)
        journey = (ROOT / "tools" / "ui_journey.py").read_text(encoding="utf-8")
        self.assertIn('stored_default == "openai-api"', journey)

    def test_palette_send_dialog_and_provider_note_leftovers(self):
        app = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        pal = app[app.index("function paletteItems"):app.index("function openPalette")]
        self.assertNotIn('"logs"', pal)
        self.assertIn('"preview", "files", "changes", "terminal", "plan", "browser"', pal)
        self.assertNotIn("Use a different provider for this message?", app)
        self.assertNotIn("confirm_switch: !!confirm", app)
        self.assertNotIn("and task log here", app)
        self.assertNotIn("Not selectable until a monthly operating limit is set.", app)
        self.assertIn("A monthly operating limit or mission permit does not enable this card.", app)
        send = (ROOT / "aesop_studio" / "server.py").read_text(encoding="utf-8")
        self.assertIn('bool(b.get("confirm_switch"))', send)


if __name__ == "__main__":
    unittest.main()
