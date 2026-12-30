"""Offline tests. The SIMULATED route is an adapter simulation and never counts as a live provider."""
import http.client
import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"  # never launch real provider CLIs in tests

from aesop_studio import backup, ledger  # noqa: E402
from aesop_studio.security import ScopeError, contained_path, extract, redact, safe_fetch, FetchError  # noqa: E402
from aesop_studio.server import make_server  # noqa: E402
from aesop_studio.services import Services  # noqa: E402
from aesop_studio.store import Store  # noqa: E402
from aesop_studio.tasks import Supervisor, TERMINAL, remove_tree  # noqa: E402


def wait_state(sup, tid, states=TERMINAL, timeout=30):
    end = time.time() + timeout
    while time.time() < end:
        t = sup.get(tid)
        if t["state"] in states:
            return t
        time.sleep(0.1)
    raise AssertionError(f"task stuck in {sup.get(tid)['state']}")


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-test-"))
        self.root = self.tmp / "proj"
        self.root.mkdir()
        self.store = Store(self.tmp / "data")
        self.sup = Supervisor(self.store)
        self.svc = Services(self.store, self.sup)
        from aesop_studio import providers
        providers.refresh(self.store)
        self.p = self.svc.create_project("Demo", str(self.root), "simulated")
        self.store.x("INSERT INTO kv(k,v) VALUES(?, 'on')", (f"agent_ack:{self.p['id']}",))

    def tearDown(self):
        self.store.close()
        remove_tree(self.tmp)


class TestWorkflow(Base):
    def test_chat_answer_single_save_after_lost_reply(self):
        from concurrent.futures import ThreadPoolExecutor
        pid = self.p["id"]
        def create():
            try:
                return self.svc.save_artifact(pid, "chat_answer", "Title", "Body", "m123")
            finally:
                self.store.close_thread()
        with ThreadPoolExecutor(max_workers=4) as group:
            answers = list(group.map(lambda _: create(), range(8)))
        self.assertEqual(len({a["id"] for a in answers}), 1)
        self.assertEqual(self.svc.artifacts(pid), [answers[0]])
        self.assertEqual(len(self.store.q("SELECT * FROM events WHERE kind='artifact_saved' AND project_id=?", (pid,))), 1)
        other = self.tmp / "another"
        other.mkdir()
        pid2 = self.svc.create_project("Second", str(other), "simulated")["id"]
        a = self.svc.save_artifact(pid2, "chat_answer", "Title", "Body", "m123")
        self.assertNotEqual(a["id"], answers[0]["id"])
        self.assertEqual(self.svc.artifacts(pid2), [a])
        for body, source in (("Changed", "m123"), ("Body", "m124")):
            self.svc.save_artifact(pid, "chat_answer", "Title", body, source)
        for _ in range(2):
            self.svc.save_artifact(pid, "note", "Title", "Body", None)
        self.assertEqual(len(self.svc.artifacts(pid)), 5)
        self.assertEqual(*(self.svc.save_artifact(pid, "task_result", "Task", "Done", "tsk1") for _ in range(2)))

    def test_chat_answer_and_receipt_commit_together(self):
        import sqlite3
        self.store.x("CREATE TEMP TRIGGER fail_event BEFORE INSERT ON events "
                     "WHEN new.kind='artifact_saved' BEGIN SELECT RAISE(ABORT,'test'); END")
        with self.assertRaises(sqlite3.IntegrityError):
            self.svc.save_artifact(self.p["id"], "chat_answer", "T", "B", "m123")
        self.assertEqual(self.svc.artifacts(self.p["id"]), [])

    def test_ac01_chat_save_restart_resume(self):
        a = self.svc.attach(self.p["id"], "notes.md", b"# Synthetic\nThe launch code is AURORA.")
        self.assertEqual(a["extract_status"], "extracted")
        c = self.svc.new_conversation(self.p["id"])
        with self.assertRaises(PermissionError):
            self.svc.send(self.p["id"], c["id"], "summarize", [a["id"]], None)
        self.svc.update_project(self.p["id"], {"transfer_policy": {"simulated": True}})
        r = self.svc.send(self.p["id"], c["id"], "summarize", [a["id"]], None)
        wait_state(self.sup, r["task_id"])
        msgs = self.svc.messages(self.p["id"], c["id"])
        self.assertEqual(msgs[-1]["status"], "generated")
        self.assertIn("[REDACTED]", msgs[-1]["content"])  # provider output is redacted
        self.svc.save_artifact(self.p["id"], "chat_answer", "t", msgs[-1]["content"], msgs[-1]["id"])
        # restart: new store/services on the same data dir
        self.store.close()
        s2 = Store(self.tmp / "data")
        svc2 = Services(s2, Supervisor(s2))
        self.assertEqual(len(svc2.messages(self.p["id"], c["id"])), 2)
        self.assertEqual(len(svc2.artifacts(self.p["id"])), 1)
        s2.close()

    def test_chat_send_switch_needs_no_confirm_and_still_accepts_the_flag(self):
        self.svc.update_project(self.p["id"], {"provider_default": "claude"})
        c = self.svc.new_conversation(self.p["id"])
        switched = self.svc.send(self.p["id"], c["id"], "hello from a non-default route", [], "simulated")
        t = wait_state(self.sup, switched["task_id"])
        self.assertEqual(t["provider"], "simulated")
        again = self.svc.send(self.p["id"], c["id"], "old clients may still send confirm_switch", [], "simulated",
                              confirm_switch=True)
        wait_state(self.sup, again["task_id"])

    def test_preview_cannot_read_other_project_conversation(self):
        other_root = self.tmp / "o"
        other_root.mkdir()
        other = self.svc.create_project("O", str(other_root), "simulated")
        oc = self.svc.new_conversation(other["id"])
        with self.assertRaises(KeyError):
            self.svc.build_context(self.p["id"], oc["id"], "x", [], "simulated")

    def test_ac02_explicit_provider_pick_is_enough(self):
        # owner rule 2026-10-23: switching provider mid-chat is the point of Studio; the composer pick needs no confirm
        c = self.svc.new_conversation(self.p["id"])
        r = self.svc.send(self.p["id"], c["id"], "hi", [], "codex")
        self.assertTrue(r["task_id"])

    def test_unsupported_files_honest(self):
        self.assertEqual(extract("a.pdf", b"%PDF-1.4 /Encrypt")[0], "encrypted")
        self.assertEqual(extract("a.docx", b"PK")[0], "unsupported")
        self.assertEqual(extract("a.txt", b"\xff\xfe\x00bad")[0], "malformed")
        self.assertEqual(extract("a.txt", b"x" * (6 * 1024 * 1024))[0], "too_large")


class TestAgent(Base):
    def test_ac03_agent_run_and_changed_files(self):
        tid = self.sup.create(self.p, "simulated", "WRITE a file", mode="agent")
        t = wait_state(self.sup, tid)
        self.assertEqual(t["state"], "COMPLETED")
        self.assertIn("sim_output.txt", json.loads(t["changed_files"])["added"])

    @unittest.skipUnless(os.name == "nt", "process-tree cancel uses Windows Job Objects / taskkill")
    def test_ac03_cancel_kills_owned_tree(self):
        tid = self.sup.create(self.p, "simulated", "SLEEP", mode="agent")
        wait_state(self.sup, tid, {"RUNNING"})
        time.sleep(0.5)
        pid = self.sup.get(tid)["pid"]
        second = self.sup.get(self.sup.create(self.p, "simulated", "x", mode="agent"))
        self.assertEqual(second["state"], "BLOCKED_OWNER")  # one writer per project
        self.assertTrue(self.sup.cancel(tid))
        t = wait_state(self.sup, tid)
        self.assertEqual(t["state"], "CANCELLED")
        from aesop_studio.tasks import pid_alive
        self.assertFalse(pid_alive(pid))

    @unittest.skipUnless(os.name == "nt", "ORPHAN/job-object grandchild cleanup is Windows-specific")
    def test_detached_descendant_terminated_via_job(self):
        import re
        from aesop_studio.tasks import pid_alive
        start = time.time()
        tid = self.sup.create(self.p, "simulated", "ORPHAN", mode="agent")
        t = wait_state(self.sup, tid, timeout=40)
        self.assertLess(time.time() - start, 30)  # did not wait for the 120s grandchild
        out, _ = self.sup.output(tid)
        gpid = int(re.search(r"grandchild (\d+)", out).group(1))
        self.assertFalse(pid_alive(gpid))
        if os.name == "nt":
            self.assertEqual(t["state"], "COMPLETED")
            self.assertIn("job object", t["error"])

    def test_failure_recorded(self):
        t = wait_state(self.sup, self.sup.create(self.p, "simulated", "FAIL", mode="agent"))
        self.assertEqual(t["state"], "FAILED")
        self.assertEqual(t["exit_code"], 3)

    def test_unusable_route_blocked(self):
        t = self.sup.get(self.sup.create(self.p, "perplexity", "x", mode="agent"))
        self.assertEqual(t["state"], "BLOCKED_OWNER")

    def test_ac04_restart_reconciliation_no_replay(self):
        now = time.time()
        for tid, st, pid in (("task_a", "RUNNING", 999999), ("task_b", "RESERVED", None)):
            self.store.x("INSERT INTO tasks(id,project_id,provider,prompt,state,pid,created,checkpoint) VALUES(?,?,?,?,?,?,?,?)",
                         (tid, self.p["id"], "simulated", "x", st, pid, now, "{}"))
        out = {o["task_id"]: o["to"] for o in Supervisor(self.store).reconcile()}
        self.assertEqual(out, {"task_a": "INTERRUPTED", "task_b": "INTERRUPTED"})
        rep = self.store.q("SELECT * FROM repairs WHERE task_id='task_a'")
        self.assertEqual(len(rep), 1)
        pkt = json.loads(Supervisor(self.store).export_repair(rep[0]["id"]).read_text(encoding="utf-8"))
        for k in ("failure_signature", "reproducer", "affected_contract", "allowed_paths", "required_tests",
                  "scope", "budget_usd", "rollback", "owner"):
            self.assertIn(k, pkt)
        self.assertEqual(self.store.one("SELECT status FROM repairs WHERE id=?", (rep[0]["id"],))["status"],
                         "EXPORTED_FOR_FOREMAN")
        self.assertEqual(self.store.one("SELECT count(*) n FROM tasks WHERE state='RUNNING'")["n"], 0)


class TestResearchMemory(Base):
    def test_ac05_local_citations_and_export(self):
        a = self.svc.attach(self.p["id"], "synthetic.txt", b"Synthetic study: widgets improved 3%.")
        s = self.svc.add_local_source(self.p["id"], a["id"])
        f = self.svc.add_finding(self.p["id"], "Widgets improved 3%", s["id"], "line 1")
        self.assertEqual(f["status"], "cited")
        self.assertEqual(self.svc.add_finding(self.p["id"], "Unsupported claim", None, "")["status"], "unsupported")
        pub = self.svc.export_notebook(self.p["id"], include_private=False)
        self.assertNotIn("Widgets improved", pub)  # private source not leaked
        self.assertIn("Widgets improved", self.svc.export_notebook(self.p["id"], include_private=True))

    def test_ac06_memory_isolation_and_correction(self):
        other_root = self.tmp / "other"
        other_root.mkdir()
        other = self.svc.create_project("Other", str(other_root), "simulated")
        m = self.svc.add_memory(other["id"], "authoritative", "note", "SECRET-OTHER", [])
        self.assertFalse(any("SECRET-OTHER" in x["content"] for x in self.svc.memory(self.p["id"])))
        self.assertEqual(self.svc.search(self.p["id"], "SECRET-OTHER"), [])
        with self.assertRaises(KeyError):
            self.svc.correct_memory(self.p["id"], m["id"], "x")
        with self.assertRaises(ValueError):
            self.svc.add_memory(self.p["id"], "derived", "summary", "no sources", [])
        mine = self.svc.add_memory(self.p["id"], "derived", "summary", "Old summary", ["att_x"])
        new = self.svc.correct_memory(self.p["id"], mine["id"], "Corrected")
        states = {x["id"]: x["status"] for x in self.svc.memory(self.p["id"])}
        self.assertEqual(states[mine["id"]], "superseded")
        self.assertEqual(states[new["id"]], "current")


class TestLedger(Base):
    def test_ac07_ceiling_and_billers(self):
        with self.assertRaises(ledger.BudgetError):
            ledger.reserve(self.store, "openai", "api", "metered", 10)  # permit off
        ledger.set_permit(self.store, True)
        with self.assertRaises(ledger.BudgetError):
            ledger.reserve(self.store, "anthropic", "api", "metered", 1)
        with self.assertRaises(ledger.BudgetError):
            ledger.reserve(self.store, "openai", "api", "metered", None)
        ok, errs = [], []

        def worker():
            try:
                ok.append(ledger.reserve(self.store, "openai", "api", "metered", 10))
            except ledger.BudgetError:
                errs.append(1)
        th = [threading.Thread(target=worker) for _ in range(30)]
        [t.start() for t in th]
        [t.join() for t in th]
        self.assertEqual(len(ok), 16)
        self.assertLessEqual(ledger.totals(self.store)["committed"], 165)
        ledger.settle(self.store, ok[0], None)  # timeout -> ambiguous exposure retained
        self.assertEqual(ledger.totals(self.store)["ambiguous"], 10)
        with self.assertRaises(ledger.BudgetError):
            ledger.reserve(self.store, "openai", "api", "metered", 5.01)


class TestBoundaries(unittest.TestCase):
    def test_ac08_paths(self):
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a").mkdir()
            self.assertTrue(str(contained_path(d, "a/x.txt")).startswith(str(Path(d).resolve())))
            bad = ["../x", "a/../../x", "/etc/passwd"]
            if os.name == "nt":
                bad.extend(["..\\x", r"C:\Windows\x"])
            for rel in bad:
                with self.assertRaises(ScopeError):
                    contained_path(d, rel)
            link = Path(d) / "lnk"
            try:
                os.symlink(tempfile.gettempdir(), link, target_is_directory=True)
            except OSError as exc:
                if getattr(exc, "winerror", None) != 1314:
                    raise
                import _winapi
                _winapi.CreateJunction(str(Path(d) / "a"), str(link))
            with self.assertRaises(ScopeError):
                contained_path(d, "lnk/x")

    def test_ac08_ssrf(self):
        for u in ("http://127.0.0.1/", "http://localhost:8765/", "http://169.254.169.254/latest", "http://10.0.0.1/",
                  "file:///C:/Windows/win.ini", "http://user:pw@example.com/"):
            with self.assertRaises(FetchError):
                safe_fetch(u)

    def test_ac09_redaction(self):
        s = redact("key sk-proj-abcdefghijklmnopqrstu and ghp_abcdefghijklmnopqrstuvwxyz12 api_key=supersecretvalue")
        self.assertNotIn("abcdefghijklmnop", s)
        self.assertNotIn("supersecretvalue", s)
        for secret, probe in (("Authorization: Bearer abcdefghijklmnop1234", "abcdefghijklmnop1234"),
                              ('{"password": "hunter2hunter2"}', "hunter2hunter2"),
                              ("AIza" + "A" * 35, "A" * 35),
                              ("-----" + "BEGIN RSA " + "PRIVATE KEY-----\nMIIBOgIBAAJB\n-----" + "END RSA " + "PRIVATE KEY-----", "MIIBOgIBAAJB")):
            self.assertNotIn(probe, redact(secret))

    def test_ac08_ssrf_cgnat(self):
        with self.assertRaises(FetchError):
            safe_fetch("http://100.64.0.1/")


class TestBackup(Base):
    def test_ac10_backup_restore_separate_dir(self):
        self.svc.attach(self.p["id"], "n.txt", b"synthetic")
        self.svc.save_artifact(self.p["id"], "note", "t", "c", None)
        arc = backup.create_backup(self.store, self.tmp / "bk")
        with self.assertRaises(ValueError):
            backup.restore_backup(arc, self.store.data_dir, self.store.data_dir)
        res = backup.restore_backup(arc, self.tmp / "restored", self.store.data_dir)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["counts"]["artifacts"], 1)
        self.assertIn("login", res["reauth"])


class TestHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="aesop-http-"))
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        cls.port = s.getsockname()[1]
        s.close()
        cls.srv = make_server(str(cls.tmp / "data"), cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.srv.app.store.close()
        cls.srv.app._instance_lock.close()
        remove_tree(cls.tmp)

    def req(self, method, path, body=None, headers=None):
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}"}
        h.update(headers or {})
        if "|KEY|" in h.get("Cookie", ""):  # test helper: cookie + origin key travel together
            h["Cookie"], h["X-Aesop-Key"] = h["Cookie"].split("|KEY|")
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        data = r.read()
        return r.status, dict(r.getheaders()), data

    def login(self):
        code = self.srv.app.login_code
        if not code:
            return self.__class__._cookie, self.__class__._csrf
        st, hd, _ = self.req("GET", f"/login?code={code}")
        self.assertEqual(st, 303)
        cookie = hd["Set-Cookie"].split(";")[0] + "|KEY|" + hd["Location"].split("#k=")[1]
        self.assertIn("HttpOnly", hd["Set-Cookie"])
        _, _, d = self.req("GET", "/api/session", headers={"Cookie": cookie})
        self.__class__._cookie, self.__class__._csrf = cookie, json.loads(d)["csrf"]
        return cookie, self.__class__._csrf

    def test_unexpected_errors_are_answered_and_logged(self):
        import contextlib, errno, io, sqlite3
        from unittest import mock
        cookie, csrf = self.login()
        h = {"Cookie": cookie, "Origin": f"http://127.0.0.1:{self.port}", "X-CSRF-Token": csrf}
        self.assertEqual(self.req("POST", "/api/projects", [1], h)[0], 400)
        secret = "sk-" + "abcdefghijklmnopqrstuvwx"  # split: the diff secret scan reads this file
        for error, code, words in ((sqlite3.OperationalError("database is locked"), 503, "busy"),
                                   (OSError(errno.ENOSPC, "No space left on device"), 507, "disk is full"),
                                   (AttributeError("boom " + secret), 500, "internal error (AttributeError)")):
            log = io.StringIO()
            with mock.patch.object(self.srv.app.svc, "projects", side_effect=error), contextlib.redirect_stderr(log):
                st, _, data = self.req("GET", "/api/projects", headers=h)
            self.assertEqual(st, code)
            self.assertIn(words, json.loads(data)["error"])
            self.assertIn("Traceback", log.getvalue())
            self.assertNotIn(secret, log.getvalue() + data.decode())
        full = mock.Mock(write=mock.Mock(side_effect=OSError(errno.ENOSPC, "No space left on device")))
        with mock.patch.object(self.srv.app.svc, "projects", side_effect=OSError(errno.ENOSPC, "full")), \
                contextlib.redirect_stderr(full):  # the log is on the same full disk
            self.assertEqual(self.req("GET", "/api/projects", headers=h)[0], 507)
        self.assertEqual(self.req("GET", "/api/projects", headers=h)[0], 200)

    def test_the_log_keeps_the_date_and_status_but_not_what_was_asked(self):
        import contextlib, io
        log = io.StringIO()
        with contextlib.redirect_stderr(log):
            self.req("GET", "/api/projects?code=hidden-code")
            self.req("GET", "/api/ping")
            handler = self.srv.RequestHandlerClass
            handler.log_message(handler, "code %d, message %s", 400, "Bad request syntax ('GET /login?code=hidden code')")
        stamp = r"\d{4}-\d\d-\d\d \d\d:\d\d:\d\d "
        self.assertRegex(log.getvalue(), stamp + '"GET /api/projects HTTP/1.1" 401 -\n' + stamp + '"GET /api/ping HTTP/1.1" \\d+ -\n')
        self.assertNotIn("hidden", log.getvalue())

    def test_a_build_gets_an_hour(self):
        from unittest import mock
        cookie, csrf = self.login()
        h = {"Cookie": cookie, "Origin": f"http://127.0.0.1:{self.port}", "X-CSRF-Token": csrf}
        with tempfile.TemporaryDirectory() as root:
            _, _, d = self.req("POST", "/api/projects", {"name": "hour", "root": root, "provider": "simulated"}, h)
            pid = json.loads(d)["id"]
            with mock.patch.object(self.srv.app.sup, "create", side_effect=ValueError("seen")) as create:
                self.req("POST", f"/api/projects/{pid}/tasks", {"prompt": "x"}, h)
        self.assertEqual(create.call_args.kwargs["timeout"], 3600)

    def test_ac08_listener_loopback_only(self):
        self.assertEqual(self.srv.server_address[0], "127.0.0.1")

    def test_ac08_auth_origin_csrf_host(self):
        cookie, csrf = self.login()
        self.assertEqual(self.req("GET", "/api/projects")[0], 401)
        self.assertEqual(self.req("GET", "/api/projects", headers={"Cookie": cookie, "Host": "evil.com"})[0], 421)
        base = {"Cookie": cookie, "Content-Type": "application/json"}
        workspace = self.tmp / "public-work"
        workspace.mkdir(exist_ok=True)
        body = {"name": "x", "root": str(workspace)}
        self.assertEqual(self.req("POST", "/api/projects", body, {**base, "Origin": "http://evil.com",
                                                                   "X-CSRF-Token": csrf})[0], 403)
        self.assertEqual(self.req("POST", "/api/projects", body, {**base, "Origin": f"http://127.0.0.1:{self.port}"})[0], 403)
        st, hd, _ = self.req("POST", "/api/projects", body, {**base, "Origin": f"http://127.0.0.1:{self.port}",
                                                              "X-CSRF-Token": csrf})
        self.assertEqual(st, 201)
        # A valid login must still be refused a project containing its private profile.
        self.assertEqual(self.req("POST", "/api/projects", {**body, "root": str(self.tmp)},
                                  {**base, "Origin": f"http://127.0.0.1:{self.port}", "X-CSRF-Token": csrf})[0], 400)
        self.assertNotIn("Access-Control-Allow-Origin", hd)
        self.assertIn("default-src 'self'", hd["Content-Security-Policy"])
        self.assertEqual(self.req("GET", f"/login?code=reused")[0], 403)

    def test_frontend_parses(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        import subprocess
        r = subprocess.run([node, "--check", str(Path(__file__).resolve().parent.parent / "static" / "app.js")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_save_button_after_a_lost_reply(self):
        """Runs the real Save handler against a server that loses replies, before or after it stored the answer."""
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        import subprocess
        src = (Path(__file__).resolve().parent.parent / "static" / "app.js").read_text(encoding="utf-8")
        start = src.index('save = h("button", { type: "button", class: "linkish msave", "aria-label": "Save this answer')
        handler = src[start:src.index('return h("article", { class: "msg " + m.role }', start)].rstrip().removesuffix("}")
        script = """
const assert = require("node:assert/strict");
const tab = new Map(), sessionStorage = { getItem: k => tab.get(k) ?? null, setItem: (k, v) => tab.set(k, v), removeItem: k => tab.delete(k) };
const S = { profile: "p", project: { id: "prj" } }, pid = "prj", m = { id: "m1", content: "Answer" };
const h = () => ({ isConnected: true, disabled: false, lastChild: { textContent: "Save" }, setAttribute() {} });
const icon = () => null, renderInspector = () => {};
let said, stored, posts, fault;
const banner = (msg, kind) => { said = [msg, kind]; };
async function api(method, path, body) {
  const f = fault; fault = "";
  if (f === "down") throw new TypeError("Failed to fetch");
  if (method === "GET") return stored;
  posts++;
  if (!stored.length) stored.push({ id: "art1", project_id: pid, ...body });
  if (f === "lost") throw new TypeError("Failed to fetch");
  return stored[0];
}
function button() { let save = null; HANDLER; return save; }
const label = b => b.lastChild.textContent;
(async () => {
  for (const kind of ["lost", "down"]) {
    tab.clear(); stored = []; posts = 0; fault = kind;
    let b = button(); await b.onclick();
    assert.equal(label(b), "Check save"); assert.equal(said[1], "bad");
    b = button(); assert.equal(label(b), "Check save");  // a reload remembers the open question
    fault = "down"; await b.onclick(); assert.equal(label(b), "Check save");
    await b.onclick();
    if (kind === "down") { assert.equal(label(b), "Save"); assert.equal(b.disabled, false); await b.onclick(); }
    assert.equal(label(b), "Saved"); assert.equal(said[1], "ok");
    assert.equal(posts, 1); assert.equal(stored.length, 1); assert.equal(tab.size, 0);
  }
  console.log("ok");
})();""".replace("HANDLER", handler)
        r = subprocess.run([node, "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr[-1500:])

    def test_build_list_excludes_chat_tasks(self):
        cookie, csrf = self.login()
        app = self.srv.app
        root = self.tmp / "buildlist"
        root.mkdir(exist_ok=True)
        p = app.svc.create_project("B", str(root), "simulated")
        now = time.time()
        for tid, mode in (("task_chatx", "chat"), ("task_agentx", "agent")):
            app.store.x("INSERT INTO tasks(id,project_id,provider,prompt,state,created,checkpoint) VALUES(?,?,?,?,?,?,?)",
                        (tid, p["id"], "simulated", "x", "COMPLETED", now, json.dumps({"mode": mode})))
        st, _, body = self.req("GET", f"/api/projects/{p['id']}/tasks", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        self.assertEqual([t["id"] for t in json.loads(body)], ["task_agentx"])

    def test_studio_icons(self):
        _, _, page = self.req("GET", "/")
        self.assertIn(b'href="/favicon.ico"', page)
        self.assertIn(b'src="/aesop.svg"', page)
        status, headers, icon = self.req("GET", "/favicon.ico")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "image/x-icon")
        self.assertEqual(icon, (Path(__file__).resolve().parents[1] / "tools" / "aesop.ico").read_bytes())
        self.assertEqual(self.req("GET", "/aesop.svg")[0], 200)
        self.assertEqual(self.req("GET", "/favicon.ico", headers={"Host": "evil.com"})[0], 421)
        self.assertEqual(self.req("GET", "/tools/login_app.py")[0], 404)

    def test_static_and_no_secrets_in_bundle(self):
        st, _, body = self.req("GET", "/app.js")
        self.assertEqual(st, 200)
        self.assertNotIn(b"innerHTML", body)
        self.assertEqual(self.req("GET", "/../aesop_studio/server.py")[0], 404)


if __name__ == "__main__":
    unittest.main()
