"""Owner decision 2026-12-27: the local Director routes (LM Studio and Ollama) are not part of Studio."""
import json
import os
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("AESOP_PROBE_OFFLINE", "1")

from aesop_studio import lanes, prompt_generator, providers
from aesop_studio.store import Store

ROOT = Path(__file__).resolve().parent.parent
REMOVED = ("director-lmstudio", "director-ollama")


class NoDirectorRoutes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.store = Store(Path(self.tmp.name))
        self.addCleanup(self.store.close)

    def test_no_route_is_probed_named_or_preferred(self):
        probed = providers.probe(self.store)
        for rid in REMOVED:
            self.assertNotIn(rid, probed)
            self.assertNotIn(rid, providers.DISPLAY)
            self.assertNotIn(rid, prompt_generator.ENHANCE_PREFERRED)
        self.assertIn("local-brain", probed)

    def test_no_command_line_can_be_built(self):
        for rid in REMOVED:
            with self.assertRaises(RuntimeError):
                providers.build_argv(rid, "chat", self.tmp.name, str(Path(self.tmp.name) / "last.txt"))

    def test_snapshot_from_an_older_build_shows_no_card_or_lane(self):
        stale = {rid: {"state": "UNAVAILABLE", "supported_modes": ["chat"], "billing_basis": "local",
                       "route_type": "local_model", "incremental_cost_status": "$0", "limitations": ""}
                 for rid in (*REMOVED, "local-brain")}
        self.store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(stale),))
        self.assertEqual(set(providers.cached(self.store)), {"local-brain"})
        self.assertFalse([x["id"] for x in lanes.discover(self.store)["lanes"] if "director" in x["id"]])
        self.assertEqual(set(json.loads(self.store.one("SELECT v FROM kv WHERE k='routes'")["v"])), set(stale))

    def test_package_and_page_do_not_mention_them(self):
        for path in [ROOT / "static" / "app.js", *sorted((ROOT / "aesop_studio").glob("*.py"))]:
            text = path.read_text(encoding="utf-8")
            for word in (*REMOVED, "Director (local)", "local_director"):
                self.assertNotIn(word, text, path.name)


if __name__ == "__main__":
    unittest.main()
