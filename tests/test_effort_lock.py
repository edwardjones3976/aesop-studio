"""Owner decision 2026-12-28: every provider with an effort setting runs at medium, whatever its own settings say."""
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

os.environ.setdefault("AESOP_PROBE_OFFLINE", "1")
os.environ.setdefault("AESOP_SIMULATED_ROUTE", "1")

from aesop_studio import perplexity_api, providers  # noqa: E402
from aesop_studio.services import Services  # noqa: E402
from aesop_studio.store import Store  # noqa: E402
from aesop_studio.tasks import TERMINAL, Supervisor  # noqa: E402

# what `agy models` printed on the owner's PC on 2026-12-28
LISTED = [f"gemini-{family}-{level}" for family in ("4-neon", "4-carbon", "helium", "4-hydrogen")
          for level in ("high", "xhigh", "medium", "low")] + ["gemini-pro-orchestrator-neon", "gemini-pro-orchestrator"] + [
          f"claude-{family}-5-5-{level}" for family in ("opus", "sonnet") for level in ("low", "medium", "high")]


class EffortLock(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-effort-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.store = Store(self.tmp / "data")
        self.addCleanup(self.store.close)

    def argv(self, route, mode="chat", **kw):
        with mock.patch.multiple(providers, _codex_cmd=lambda: ["codex"], _claude_cmd=lambda: ["claude"],
                                 _cursor_cmd=lambda: ["cursor"], _agy_cmd=lambda: ["agy"]):
            return providers.build_argv(route, mode, "C:/t", "C:/t/o.txt", prompt="hi", **kw)

    def test_codex_and_claude_get_medium_in_every_mode(self):
        study = {"mcp_config": "m.json", "ref_path": "C:/ref"}
        for route in ("codex", "claude"):
            for mode in ("chat", "agent", "study"):
                with self.subTest(route=route, mode=mode):
                    argv = self.argv(route, mode, model="some-model", study=study if mode == "study" else None)
                    self.assertEqual(argv.count("--effort"), 1)
                    self.assertEqual(argv[argv.index("--effort") + 1], "medium")

    def test_a_level_in_a_model_name_becomes_medium(self):
        for name, want in {
            "claude-opus-4-7-thinking-high": "claude-opus-4-7-thinking-medium",
            "gpt-5.3-codex-xhigh-fast": "gpt-5.3-codex-medium-fast",
            "claude-opus-5-high-thinking": "claude-opus-5-medium-thinking",
            "claude-opus-5-5-max": "claude-opus-5-5-medium",
            "claude-opus-4-8[context=1m,effort=high,fast=false]": "claude-opus-4-8[context=1m,effort=medium,fast=false]",
            "grok-4.7[reasoning_effort=max]": "grok-4.7[reasoning_effort=medium]",
            "gpt-5.1-codex-max": "gpt-5.1-codex-max", "gpt-5.1-codex-max-high": "gpt-5.1-codex-max-medium",
            "composer-2.5": "composer-2.5", "composer-2.5-fast": "composer-2.5-fast",
            "gemini-4-neon-medium": "gemini-4-neon-medium",
        }.items():
            with self.subTest(name=name):
                self.assertEqual(providers.at_medium(name), want)
                argv = self.argv("cursor", model=name)
                self.assertEqual(argv[argv.index("--model") + 1], want)
        self.assertNotIn("--model", self.argv("cursor"))

    def catalog(self, models):
        self.store.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     ("models:antigravity", json.dumps({"at": time.time(), "models": models})))

    def test_antigravity_only_runs_medium_variants_then_models_without_a_level(self):
        self.catalog(LISTED)
        want = ["gemini-4-neon-medium", "gemini-4-carbon-medium", "gemini-helium-medium", "gemini-4-hydrogen-medium",
                "claude-opus-5-5-medium", "claude-sonnet-5-5-medium", "gemini-pro-orchestrator-neon",
                "gemini-pro-orchestrator"]
        self.assertEqual(providers.available_models(self.store, "antigravity"), want)
        # neither a project's model nor a saved preference gets around it
        self.assertEqual(providers.available_models(self.store, "antigravity", "gemini-helium-xhigh")[0],
                         "gemini-helium-medium")
        self.store.x("INSERT INTO kv(k,v) VALUES(?,?)",
                     ("model-preferences:antigravity", json.dumps(["gemini-4-neon-high"])))
        self.assertEqual(providers.available_models(self.store, "antigravity"), want)

    def test_antigravity_without_a_medium_model_says_so(self):
        self.catalog(["gemini-4-neon-high", "gemini-4-neon-low"])
        with self.assertRaisesRegex(RuntimeError, "no model at medium effort"):
            providers.available_models(self.store, "antigravity")

    def test_claude_child_gets_the_variable_that_outranks_its_settings(self):
        sup = Supervisor(self.store)
        providers.refresh(self.store)
        (self.tmp / "p").mkdir()
        project = Services(self.store, sup).create_project("Demo", str(self.tmp / "p"), "simulated")
        self.store.x("INSERT INTO kv(k,v) VALUES(?,?)", (f"agent_ack:{project['id']}", "on"))
        routes = providers.cached(self.store)
        for rid in ("claude", "codex"):
            routes[rid].update(state="READY_INCLUDED", supported_modes=["chat", "agent"])
        self.store.x("UPDATE kv SET v=? WHERE k='routes'", (json.dumps(routes),))
        child = [sys.executable, "-c", "import os,sys; sys.stdin.read(); print(os.environ.get('CLAUDE_CODE_EFFORT_LEVEL'))"]
        with mock.patch.dict(os.environ, {"CLAUDE_CODE_EFFORT_LEVEL": "xhigh"}), \
                mock.patch.object(providers, "build_argv", lambda *a, **k: child):
            for mode in ("chat", "agent"):
                tid = sup.create(project, "claude", "hi", mode=mode, timeout=30)
                end = time.time() + 30
                while sup.get(tid)["state"] not in TERMINAL and time.time() < end:
                    time.sleep(0.05)
                self.assertEqual(sup.get(tid)["state"], "COMPLETED", sup.get(tid)["error"])
                self.assertEqual(sup.output(tid)[0].strip(), "medium")

    def test_orchestrator_model_without_medium_is_asked_again_without_it(self):
        sent = []

        def refuse(code):
            def http(req, timeout):
                sent.append(json.loads(req.data))
                if "reasoning_effort" in sent[-1]:
                    raise urllib.error.HTTPError(req.full_url, code, "no", {}, io.BytesIO())
                return io.BytesIO(b'data: {"choices":[{"delta":{"content":"ok"},"finish_reason":"stop"}]}\n\ndata: [DONE]\n')
            return http

        def ask():
            return perplexity_api.stream("hi", "a/b", 9, lambda d: None, threading.Event(), key="test-key")

        with mock.patch.object(perplexity_api, "_urlopen", side_effect=refuse(400)):
            self.assertEqual(ask()["text"], "ok")
        self.assertEqual(["reasoning_effort" in body for body in sent], [True, False])
        sent.clear()
        with mock.patch.object(perplexity_api, "_urlopen", side_effect=refuse(402)), \
                self.assertRaises(perplexity_api.ApiError):
            ask()
        self.assertEqual(len(sent), 1)

    def test_every_provider_card_says_its_effort(self):
        for rid, route in providers.refresh(self.store).items():
            if rid != "simulated":
                self.assertTrue(route["effort"], rid)


if __name__ == "__main__":
    unittest.main()
