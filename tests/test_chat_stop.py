"""Chat Stop: the composer's Send turns into Stop while a provider works, and Stop ends the running task."""
import http.client
import json
import os
import re
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio.server import make_server  # noqa: E402
from aesop_studio.tasks import TERMINAL  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class ChatStop(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="aesop-chat-stop-"))
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.port = s.getsockname()[1]
        s.close()
        cls.srv = make_server(str(cls.tmp / "data"), cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.root = cls.tmp / "proj"
        cls.root.mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.srv.app.store.close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def call(self, method, path, body=None):
        app = self.srv.app
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        h = {"Host": f"127.0.0.1:{self.port}"}
        if not hasattr(self.__class__, "_auth"):
            c.request("GET", f"/login?code={app.login_code}", headers=h)
            r = c.getresponse()
            r.read()
            cookie = r.getheader("Set-Cookie").split(";")[0]
            key = r.getheader("Location").split("#k=")[1]
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
            c.request("GET", "/api/session", headers={**h, "Cookie": cookie, "X-Aesop-Key": key})
            sess = json.loads(c.getresponse().read())
            self.__class__._auth = {"Cookie": cookie, "X-Aesop-Key": key, "X-CSRF-Token": sess["csrf"],
                                    "Origin": f"http://127.0.0.1:{self.port}", "Content-Type": "application/json"}
            c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=15)
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers={**h, **self._auth})
        r = c.getresponse()
        data = r.read()
        return r.status, (json.loads(data) if data else None)

    def test_stop_ends_the_running_provider_and_resolves_the_message(self):
        st, p = self.call("POST", "/api/projects", {"name": "Stopper", "root": str(self.root),
                                                    "provider_default": "simulated"})
        self.assertIn(st, (200, 201), p)
        pid = p["id"]
        st, c = self.call("POST", f"/api/projects/{pid}/conversations", {"title": "t"})
        cid = c["id"]
        st, sent = self.call("POST", f"/api/projects/{pid}/conversations/{cid}/messages",
                             {"text": "SLEEP for a long while", "provider": "simulated"})
        self.assertEqual(st, 202, sent)
        tid = sent["task_id"]
        end = time.time() + 15
        while time.time() < end and self.srv.app.sup.get(tid)["state"] != "RUNNING":
            time.sleep(0.05)
        self.assertEqual(self.srv.app.sup.get(tid)["state"], "RUNNING")
        _, msgs = self.call("GET", f"/api/projects/{pid}/conversations/{cid}/messages")
        self.assertEqual([m["status"] for m in msgs if m["role"] == "assistant"], ["submitted"])

        st, out = self.call("POST", f"/api/projects/{pid}/conversations/{cid}/stop")
        self.assertEqual(st, 200, out)
        self.assertEqual([x["task_id"] for x in out["stopped"]], [tid])
        self.assertTrue(out["stopped"][0]["cancel_signalled"])

        end = time.time() + 15
        while time.time() < end and self.srv.app.sup.get(tid)["state"] not in TERMINAL:
            time.sleep(0.05)
        self.assertEqual(self.srv.app.sup.get(tid)["state"], "CANCELLED")
        _, msgs = self.call("GET", f"/api/projects/{pid}/conversations/{cid}/messages")
        self.assertEqual([m["status"] for m in msgs if m["role"] == "assistant"], ["failed"])

        st, again = self.call("POST", f"/api/projects/{pid}/conversations/{cid}/stop")
        self.assertEqual((st, again["stopped"]), (200, []))

    def test_stop_with_nothing_running_is_a_noop(self):
        st, p = self.call("POST", "/api/projects", {"name": "Idle", "root": str(self.root),
                                                    "provider_default": "simulated"})
        _, c = self.call("POST", f"/api/projects/{p['id']}/conversations", {"title": "t"})
        st, out = self.call("POST", f"/api/projects/{p['id']}/conversations/{c['id']}/stop")
        self.assertEqual((st, out["stopped"]), (200, []))


class ChatStopUi(unittest.TestCase):
    def test_send_button_becomes_stop_while_a_provider_works(self):
        js = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        self.assertRegex(js, r'const sendBtn = btn\("Send", \(\) => \(working \? stopWork\(\) : send\(false\)\)')
        self.assertRegex(js, r"function paintSend\(\)[\s\S]*?\(working \|\| stopping\) && !sending[\s\S]*?\"Stop\"")
        self.assertRegex(js, r'api\("POST", `/api/projects/\$\{pid\}/conversations/\$\{cid\}/stop`\)')
        self.assertRegex(js, r"working = pending\.length > 0;[^\n]*paintSend\(\)")
        self.assertRegex(js, r'case "stop"|\bstop:\s*[`"\']')


if __name__ == "__main__":
    unittest.main()
