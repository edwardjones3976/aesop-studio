"""Owner decision 2026-12-02: the Provider routes grid drops the Sonar "Perplexity" card (removed) and hides
Codex API and Perplexity Orchestrator (retired indefinitely, kept as data). Z.ai and Grok stay gone (AS-24)."""
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("AESOP_PROBE_OFFLINE", "1")
os.environ.setdefault("AESOP_SIMULATED_ROUTE", "1")

from aesop_studio import providers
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


if __name__ == "__main__":
    unittest.main()
