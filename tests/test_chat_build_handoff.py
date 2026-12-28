"""A build request typed in Chat can be moved to Build, and the provider knows a chat cannot build."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

ROOT = Path(__file__).resolve().parents[1]


class ChatBuildHandoffTest(unittest.TestCase):
    def test_provider_is_told_a_chat_cannot_build(self):
        from aesop_studio.services import Services
        from aesop_studio.store import Store
        from aesop_studio.tasks import Supervisor
        with tempfile.TemporaryDirectory() as tmp:
            store = Store(Path(tmp) / "data")
            try:
                root = Path(tmp) / "project"
                root.mkdir()
                svc = Services(store, Supervisor(store))
                project = svc.create_project("P", str(root), "simulated")
                context = svc.build_context(project["id"], None, "build me a game", [], "simulated")
            finally:
                store.close()
        self.assertIn("Your working folder in this chat is temporary", context)
        self.assertIn('"Build this" under their message', context)
        self.assertIn("show code when the user asks for it", context)
        self.assertTrue(context.endswith("[user]\nbuild me a game"))

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_moving_a_message_keeps_an_unsent_build_draft(self):
        text = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        helper = text[text.index("function buildDraft"):text.index("function ssGet")]
        script = helper + """
process.stdout.write(JSON.stringify([buildDraft(null, "go"), buildDraft("  ", "go"), buildDraft("mine\\n", "go"),
  buildDraft("mine\\n\\ngo", "go")]));"""
        ran = subprocess.run([shutil.which("node"), "-e", script], capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(ran.stdout), ["go", "go", "mine\n\ngo", "mine\n\ngo"])


if __name__ == "__main__":
    unittest.main()
