"""The Local Brain page and route, against a stand-in Local Brain: nothing here needs the real one or a graphics card."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from aesop_studio import ledger, local_brain_client, providers
from aesop_studio.server import Handler
from aesop_studio.store import Store

FAKE = {
    "__init__.py": "",
    "agents_registry.py": """
from types import SimpleNamespace as N
def load_registry():
    return {"lb-brain": N(agent_id="lb-brain", title="Front Door", front_door=True),
            "lb-coder": N(agent_id="lb-coder", title="Coder", front_door=False)}
def education_state():
    return {"agents": {"lb-brain": {"updated": "x", "certificates": {"chat": {"active": True}, "old": {"active": False}}}}}
def is_certified(agent, cap, *, state):
    return state["agents"][agent]["certificates"][cap]["active"]
""",
    "approvals_client.py": """
import os
class ApprovalsClient:
    def __init__(self, *, timeout_s): pass
    def _request(self, method, path):
        if os.environ.get("FAKE_OFFLINE"): raise ConnectionRefusedError("down")
        return {"ok": True, "csrf": "SECRET-CSRF", "requests": [{"summary": "SECRET-SUMMARY"}], "gui_state": {"stopped": 1},
                "elevation": {"ok": True, "pid": 7}, "t7_conduct": {"online": True, "standings": [
                    {"provider": "p@x", "standing": "clean", "strikes": 0, "note": "SECRET-NOTE"}], "recent_events": []}}
""",
    "engine.py": """
import io, os, urllib.error
from pathlib import Path
LOG = Path(__file__).with_name("log.txt")
def log(word):
    with LOG.open("a") as f: f.write(word + " ")
class DualGpuBrainEngine:
    def __init__(self, *, provider): log(provider)
    def health(self): return {"ok": bool(os.environ.get("FAKE_BUSY"))}
    def start(self): log("start")
    def stop(self): log("stop")
    def chat(self, messages, *, max_tokens):
        if os.environ.get("FAKE_LONG"):
            raise urllib.error.HTTPError("http://127.0.0.1", 400, "Bad Request", {}, io.BytesIO())
        return {"content": "Caf\u00e9: " + messages[1]["content"] + " | " + messages[0]["content"],
                "finish_reason": os.environ.get("FAKE_FINISH", "stop")}
""",
}


class LocalBrain(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.brain = self.tmp / "LocalBrain"
        self.brain.mkdir()
        for name, text in FAKE.items():
            (self.brain / name).write_text(text, encoding="utf-8")
        self.model = self.tmp / "model.gguf"
        self.model.write_bytes(b"x")
        (self.brain / "brain_config.json").write_text(json.dumps({"model_name": "M", "model_path": str(self.model)}))
        self.enterContext(mock.patch.dict(os.environ, {"AESOP_LOCAL_BRAIN_ROOT": str(self.brain)}))

    def run_client(self, *args, prompt="", **env):
        return subprocess.run(local_brain_client.argv(*args), input=prompt, capture_output=True, text=True,
                              encoding="utf-8", env={**os.environ, **env}, timeout=30)

    def log(self):
        path = self.brain / "log.txt"
        return path.read_text().split() if path.exists() else []

    def test_chat_answers_as_the_front_door_and_always_unloads(self):
        out = self.tmp / "answer.txt"
        proc = self.run_client("chat", str(out), prompt="na\u00efve?")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        answer = out.read_text(encoding="utf-8")
        self.assertIn("Caf\u00e9: na\u00efve? | You are lb-brain", answer)
        self.assertIn("lb-coder (Coder)", answer)
        self.assertEqual(self.log(), ["lb-brain", "start", "stop"])

        proc = self.run_client("chat", str(out), prompt="x", FAKE_FINISH="length")
        self.assertIn("length limit", out.read_text(encoding="utf-8"))
        out.unlink()
        proc = self.run_client("chat", str(out), prompt="x", FAKE_LONG="1")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("too long for Local Brain", proc.stderr)
        self.assertEqual(self.log()[-2:], ["start", "stop"])
        self.assertFalse(out.exists())

    def test_a_job_that_is_already_running_is_left_alone(self):
        proc = self.run_client("chat", str(self.tmp / "a.txt"), prompt="x", FAKE_BUSY="1")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("busy with another job", proc.stderr)
        self.assertEqual(self.log(), ["lb-brain"])  # neither started nor stopped

    def test_overview_counts_certificates_and_passes_on_no_secrets(self):
        proc = self.run_client("overview", AESOP_LOCAL_BRAIN_APPROVALS_PAGE="javascript:alert(1)")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNotIn("SECRET", proc.stdout)
        data = json.loads(proc.stdout)
        self.assertEqual([(a["id"], a["passing"], a["certificates"]) for a in data["agents"]],
                         [("lb-brain", 1, 2), ("lb-coder", 0, 0)])
        self.assertEqual(data["approvals"], {"online": True, "waiting": 1, "gui_stopped": True, "page": None})
        data = json.loads(self.run_client("overview", FAKE_OFFLINE="1").stdout)
        self.assertEqual((data["approvals"]["online"], data["t7"]["online"], len(data["agents"])), (False, False, 2))

    def test_page_request_returns_the_overview_or_the_reason(self):
        handler = SimpleNamespace(json=mock.Mock())
        Handler.local_brain(handler, None)
        self.assertEqual(handler.json.call_args.args[0]["model"], "M")
        with mock.patch.dict(os.environ, {"AESOP_LOCAL_BRAIN_ROOT": str(self.tmp / "none")}), \
                self.assertRaisesRegex(ValueError, "not found on this PC"):
            Handler.local_brain(handler, None)

    def test_route_is_ready_only_with_local_brain_and_its_model(self):
        self.assertEqual(local_brain_client.installed()[0], "M")
        self.model.unlink()
        self.assertEqual(local_brain_client.installed(), (None, "Local Brain is on this PC, but its model file is missing"))
        with mock.patch.dict(os.environ, {"AESOP_LOCAL_BRAIN_ROOT": str(self.tmp / "none")}):
            self.assertEqual(local_brain_client.installed(), (None, "Local Brain was not found on this PC"))
            self.assertIn("not found on this PC", self.run_client("overview").stderr)

    def test_chat_is_the_only_mode_and_it_costs_nothing(self):
        argv = providers.build_argv("local-brain", "chat", "cwd", "out.txt", prompt="hi")
        self.assertEqual(argv[-2:], ["chat", "out.txt"])
        self.assertNotIn("hi", argv)
        for mode, kw in (("agent", {}), ("chat", {"model": "opus"}), ("chat", {"prompt": "x" * 12_001})):
            with self.subTest(mode=mode, kw=list(kw)), self.assertRaises(RuntimeError):
                providers.build_argv("local-brain", mode, "cwd", "out.txt", **kw)
        with mock.patch.dict(os.environ, {"AESOP_PROBE_OFFLINE": "1"}):
            store = Store(self.tmp / "data")
            self.addCleanup(store.close)
            route = providers.refresh(store)["local-brain"]
            self.assertEqual((route["display_name"], route["state"], route["supported_modes"]),
                             ("Local Brain", "UNVERIFIED", ["chat"]))
            self.assertTrue(ledger.reserve(store, route["provider"], "local-brain", route["billing_basis"], None))
