"""Opt-in live test. Only uses a disposable Studio project and fixed simulator inputs."""
import json
import os
import sys
import unittest
import uuid
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

from tests import test_arena as arena
from aesop_studio import comparison
from aesop_studio.store import Store


STANDIN = '''
class RoomMcpClient:
    def __init__(self, identity, chat_id):
        self.who, self.steps = [identity, chat_id], []
    def initialize(self): self.steps.append("initialize")
    def initialized(self): self.steps.append("initialized")
    def close(self): pass
    def call_tool(self, tool, args):
        if args.get("code") == "fail":
            raise RuntimeError("private detail")
        self.steps.append(tool)
        return dict(args, execution_id="3f2b8c1e-0000-4000-8000-000000000001", who=self.who, steps=list(self.steps))
'''


class FakeDesk:
    """Answers like Desk Code release d1c74f60 did on 22 December 2026. The first reply has no ok, lang or key."""

    def __init__(self, change=None):
        self.sent, self.receipts, self.change = [], {}, change

    def call(self, who, tool, args):
        if tool == "room_code":
            self.sent.append(args["idempotency_key"])
            reply = dict(status="completed", execution_id=str(uuid.uuid4()), backend="docker-js", unresolved_effects=False,
                         settlement="isolated-exit-zero-no-tools-v1",
                         result=dict(hands=8, samples=64, warmBytes=10, coldBytes=20, p95us=3, heapGrowth=4))
            self.receipts[reply["execution_id"]] = dict(
                reply, ok=True, lang="js", error=None, caller_identity=who[0],
                idempotency_key=comparison.digest(f"{who[0]}/{who[1]}\0{args['idempotency_key']}"))
        else:
            reply = dict(self.receipts[args["execution_id"]])
        if self.change:
            self.change(tool, reply)
        return reply

    @contextmanager
    def connected(self):
        def exchange(identity, chat_id, request, code):
            who = identity, chat_id
            response = self.call(who, "room_code", {"idempotency_key": request})
            return response, self.call(who, "room_code_status", {"execution_id": str(uuid.UUID(response["execution_id"]))})

        with patch.object(comparison, "exchange", exchange), patch.dict(os.environ, AESOP_DESK_IDENTITY="test@host", AESOP_DESK_CHAT_ID="test-chat-123456"):
            yield self


class ReconnectHTTP(unittest.TestCase):
    setUpClass = classmethod(arena.TestArenaHttp.setUpClass.__func__)
    @classmethod
    def tearDownClass(cls):
        cls.srv.app._instance_lock.close()
        arena.TestArenaHttp.tearDownClass.__func__(cls)
    req = arena.TestArenaHttp.req
    login = arena.TestArenaHttp.login
    auth_headers = arena.TestArenaHttp.auth_headers

    def setUp(self):
        root = self.tmp / self._testMethodName
        root.mkdir()
        app = root / "client" / "desk_code_app"
        app.mkdir(parents=True)
        (app / "room_client.py").write_text(STANDIN, encoding="utf-8")
        env = patch.dict(os.environ, AESOP_DESK_CLIENT=os.environ.get("AESOP_DESK_CLIENT") or str(app.parent))
        env.start()
        self.addCleanup(env.stop)
        self.standin = str(app.parent)
        self.pid = self.srv.app.svc.create_project(root.name, str(root), "simulated")["id"]
        self.url = f"/api/projects/{self.pid}/arena/reconnect"
        self.headers = self.auth_headers(*self.login())

    def post(self, op, version):
        st, _, raw = self.req("POST", self.url, {"action":op,"version":version}, self.headers)
        self.assertEqual(st, 200, raw[:300])
        return json.loads(raw)["entries"][0]

    @unittest.skipUnless(os.environ.get("CHECK_DESK_LIVE") == "1", "requires authorized Desk Code")
    def test_live(self):
        first = self.post("run", 0)
        print(json.dumps(first))
        self.assertEqual(first["status"], "complete")
        chosen = self.post("snapshot", first["id"])
        db = Store(self.tmp / "data")
        try:
            self.assertEqual(comparison.history(db,self.pid)["entries"][0]["selected"], "snapshot")
        finally:
            db.close()
        self.assertIsNone(self.post("clear", chosen["id"])["selected"])
        self.assertNotEqual(self.req("POST",self.url,{"action":"run","version":0},self.headers)[0],200)

    def test_reject_untrusted_and_fail_closed(self):
        self.assertNotEqual(self.req("GET", self.url)[0],200)
        with patch.dict(os.environ, AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456"), patch.object(comparison,"submit",return_value={"backend":"wrong"}) as submit:
            self.assertNotEqual(self.req("POST",self.url,{"action":"run","version":0,"code":"x"},self.headers)[0],200)
            self.assertNotEqual(self.req("POST",self.url,{"action":"delta","version":0},self.headers)[0],200)
            submit.assert_not_called()
            self.assertEqual(self.post("run",0)["status"],"unconfirmed")
            submit.assert_called_once()

    def test_stop_during_first_lane(self):
        def stop(job, code):
            row = comparison.history(self.srv.app.store, self.pid)["entries"][0]
            self.post("stop",row["id"])
            return {"backend":"test"}
        with patch.dict(os.environ,AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456"), patch.object(comparison,"measure",side_effect=stop) as measure:
            self.assertEqual(self.post("run",0)["status"],"stopped")
            measure.assert_called_once()

    def test_unavailable_keeps_prior_evidence(self):
        with patch.dict(os.environ,AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456"), patch.object(comparison,"measure",side_effect=[{"backend":"test"},TimeoutError()]):
            first = self.post("run",0)
        with patch.dict(os.environ,AESOP_DESK_IDENTITY=""):
            self.assertEqual(first["status"],"unconfirmed")
            self.assertEqual(list(first["receipts"]),["snapshot"])
            self.assertNotEqual(self.req("POST",self.url,{"action":"run","version":first["id"]},self.headers)[0],200)
            self.assertEqual(comparison.history(self.srv.app.store,self.pid)["entries"][0],first)

    def test_only_catalog_pair(self):
        with patch.dict(os.environ,AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456"), patch.object(comparison,"submit") as submit:
            for pair in [["snapshot","snapshot"],["snapshot","../delta"],["snapshot",{}],[],True,None,"snapshot"]:
                status, _, _ = self.req("POST",self.url,{"action":"run","version":0,"pair":pair},self.headers)
                self.assertEqual(status,400)
            submit.assert_not_called()

    def test_content_pin_before_dispatch(self):
        import tempfile
        from pathlib import Path
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            for fn in ["cases.json","bench.mjs","snapshot.mjs","delta.mjs"]:
                (root/fn).write_bytes((comparison.ROOT/fn).read_bytes())
            with patch.object(comparison,"ROOT",root):
                comparison.prepare(("snapshot","delta"))
                for fn in ["cases.json","bench.mjs","snapshot.mjs","delta.mjs"]:
                    path=root/fn
                    before=path.read_bytes()
                    path.write_bytes(before+b"x")
                    with self.assertRaises(ValueError):
                        comparison.prepare(("snapshot","delta"))
                    path.write_bytes(before)

    def test_lost_reply_closed_with_history(self):
        with patch.dict(os.environ,AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456"), patch.object(comparison,"submit",side_effect=TimeoutError) as submit:
            result = self.post("run",0)
            for op in ("run","delta","snapshot"):
                self.assertEqual(self.req("POST",self.url,{"action":op,"version":result["id"]},self.headers)[0],400)
            self.assertTrue(self.post("close",result["id"])["unresolved"])
            submit.assert_called_once()

    def test_racing_versions(self):
        import threading
        from concurrent.futures import ThreadPoolExecutor
        st=self.srv.app.store
        gate=threading.Barrier(2,timeout=4)
        def write(n):
            gate.wait()
            try:
                return comparison.append(st,self.pid,0,{"run":str(n),"status":"started"},{"sources":{}})
            except ValueError:
                return None
            finally:
                st.close_thread()
        with ThreadPoolExecutor(2) as pool:
            self.assertEqual(list(pool.map(write,[1,2])).count(None),1)
        self.assertEqual(len(comparison.history(st,self.pid)["entries"]),1)
        self.assertEqual(len(st.q("SELECT k FROM kv WHERE k LIKE ?",(comparison.bundle_key(self.pid,"")+chr(37),))),1)

    def test_duplicate_receipts_fail(self):
        with patch.dict(os.environ,AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456"), patch.object(comparison,"measure",return_value={"execution":"same"}):
            result=self.post("run",0)
            self.assertEqual(result["status"],"unconfirmed")
            self.assertEqual(len(result["receipts"]),1)

    def test_review_and_restore_only_own_completed_run(self):
        with patch.dict(os.environ,AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456"), patch.object(comparison,"measure",side_effect=[{"execution":"a"},{"execution":"b"}]):
            first=self.post("run",0)
        pick=self.post("snapshot",first["id"])
        cleared=self.post("clear",pick["id"])
        body={"action":"restore","version":cleared["id"],"event":pick["id"]}
        with patch.dict(os.environ,AESOP_DESK_IDENTITY=""), patch.object(comparison,"CATALOG",{}):
            s,_,r=self.req("POST",self.url,body,self.headers)
            self.assertEqual(s,200)
            self.assertEqual(json.loads(r)["entries"][0]["selected"],"snapshot")
            s,_,r=self.req("GET",self.url+"/"+first["run"],headers=self.headers)
            self.assertEqual(s,200)
            source=json.loads(r)["sources"]["snapshot"]
            self.assertEqual(comparison.digest(source),pick["candidates"]["snapshot"]["sha"])
        root=self.tmp/"other"
        root.mkdir()
        other=self.srv.app.svc.create_project("other",str(root),"simulated")["id"]
        url=self.url.replace(self.pid,other)
        self.assertEqual(self.req("GET",url+"/"+first["run"],headers=self.headers)[0],404)
        self.assertEqual(self.req("POST",url,dict(body,version=0),self.headers)[0],400)

    def test_chat_v1_env_validation(self):
        for bad in ("", "th-1795375528067-d40360", "room-12345678901234567890123456789012", "short", "bad id"):
            with patch.dict(os.environ, AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID=bad):
                self.assertFalse(comparison.history(self.srv.app.store, self.pid)["enabled"], bad)
                with self.assertRaises(ValueError):
                    comparison.submit("studio.v2.test.snapshot", "return {};")

    def test_client_runs_in_a_helper_process(self):
        with patch.dict(os.environ, AESOP_DESK_CLIENT=self.standin):
            reply, receipt = comparison.exchange("me@host", "chat-12345678", "studio.v2.x", "return '\u00e9';")
            self.assertEqual((reply["who"], reply["code"], reply["idempotency_key"]), (["me@host", "chat-12345678"], "return '\u00e9';", "studio.v2.x"))
            self.assertEqual(receipt["steps"], ["initialize", "initialized", "room_code", "room_code_status"])
            self.assertNotIn("desk_code_app", sys.modules)
            with self.assertRaisesRegex(RuntimeError, "^Desk Code client failed$"):
                comparison.exchange("me@host", "chat-12345678", "studio.v2.x", "fail")
        for bad in ("", "client", str(Path(self.standin) / "absent")):
            with patch.dict(os.environ, AESOP_DESK_IDENTITY="test", AESOP_DESK_CHAT_ID="test-chat-123456", AESOP_DESK_CLIENT=bad):
                self.assertFalse(comparison.history(self.srv.app.store, self.pid)["enabled"], bad)
                with self.assertRaises(ValueError):
                    comparison.submit("studio.v2.test.snapshot", "return {};")

    def test_antigravity_candidate_prepared(self):
        programs, archive = comparison.prepare(("snapshot", "antigravity"))
        self.assertEqual(set(programs), {"snapshot", "antigravity"})
        self.assertEqual(comparison.digest(archive["sources"]["antigravity"]), comparison.CATALOG["antigravity"]["sha"])

    def status(self, op, version, headers=None):
        return self.req("POST", self.url, {"action": op, "version": version}, headers or self.headers)[0]

    def test_matching_receipts_complete(self):
        with FakeDesk().connected() as desk:
            done = self.post("run", 0)
        self.assertEqual(done["status"], "complete", done.get("fault"))
        self.assertEqual({r["execution"] for r in done["receipts"].values()}, set(desk.receipts))
        self.assertEqual(len(desk.sent), 2)

    def test_mismatched_or_unsettled_results_are_refused(self):
        gone = object()
        faults = {
            "room_code": [("status", "error"), ("status", "rejected"), ("backend", "host"), ("error", "x"),
                          ("unresolved_effects", True), ("unresolved_effects", gone), ("execution_id", None), ("result", {}),
                          ("settlement", gone), ("settlement", "simulation-pair-closed-v1"), ("chat_id", "other-chat-123456")],
            "room_code_status": [("status", "running"), ("backend", "host"), ("error", "x"), ("unresolved_effects", True),
                                 ("unresolved_effects", gone), ("ok", False), ("ok", gone), ("receipt_conflict", True),
                                 ("idempotency_key", "0" * 64), ("caller_identity", "other@host"), ("lang", "python"),
                                 ("execution_id", str(uuid.uuid4())), ("result", dict(hands=8)), ("settlement", gone),
                                 ("settlement", "simulation-pair-closed-v1"), ("chat_id", "other-chat-123456"), ("code_sha256", "0" * 64)]}
        for tool, field, value in ((t, f, v) for t, rows in faults.items() for f, v in rows):
            def change(called, reply):
                if called == tool:
                    reply.pop(field, None) if value is gone else reply.update({field: value})
            with self.subTest(tool=tool, field=field, value=value), FakeDesk(change).connected() as desk:
                with self.assertRaises((ValueError, TypeError)):
                    comparison.submit("studio.v2.test.snapshot", "return {};")
                self.assertEqual(len(desk.sent), 1)

    def test_desk_access_revoked_between_tests(self):
        def change(tool, reply):
            if len(desk.sent) == 2:
                raise RuntimeError("MCP tool reported an error")
        desk = FakeDesk(change)
        with desk.connected():
            row = self.post("run", 0)
            self.assertEqual((row["status"], list(row["receipts"])), ("unconfirmed", ["snapshot"]))
            for op in ("run", "snapshot", "delta"):
                self.assertEqual(self.status(op, row["id"]), 400)
            self.assertEqual(len(desk.sent), 2)

    def test_studio_login_revoked_during_a_run(self):
        self.addCleanup(setattr, self.srv.app.sessions, "items", self.srv.app.sessions.items)
        def change(tool, reply):
            self.srv.app.sessions.revoke_all()
        with FakeDesk(change).connected() as desk:
            self.req("POST", self.url, {"action": "run", "version": 0}, self.headers)
            row = comparison.history(self.srv.app.store, self.pid)["entries"][0]
            self.assertEqual((row["status"], row["receipts"]), ("unconfirmed", {}))
            self.assertNotEqual(self.req("GET", self.url, headers=self.headers)[0], 200)
            self.assertNotEqual(self.status("snapshot", row["id"]), 200)
            self.assertEqual(comparison.history(self.srv.app.store, self.pid)["entries"][0], row)
            self.assertEqual(len(desk.sent), 1)  # the second test is never sent

    def test_project_belongs_to_the_chat_that_ran_it(self):
        with FakeDesk().connected():
            row = self.post("run", 0)
            with patch.dict(os.environ, AESOP_DESK_CHAT_ID="other-chat-123456"):
                self.assertEqual(self.req("GET", self.url, headers=self.headers)[0], 403)
                self.assertEqual(self.req("GET", self.url + "/" + row["run"], headers=self.headers)[0], 403)
                for op in ("run", "snapshot"):
                    self.assertEqual(self.status(op, row["id"]), 403)
        self.assertEqual(self.req("GET", self.url, headers=self.headers)[0], 200)  # offline review stays open

    def test_chat_changed_during_a_run(self):
        def switch(tool, reply):
            os.environ["AESOP_DESK_CHAT_ID"] = "other-chat-123456"
        with FakeDesk(switch).connected() as desk:
            self.assertEqual(self.status("run", 0), 403)
        row = comparison.history(self.srv.app.store, self.pid)["entries"][0]
        self.assertEqual((row["status"], row["receipts"], len(desk.sent)), ("unconfirmed", {}, 1))

    def test_restart_during_a_run_never_resends(self):
        lost = dict(status="started", run="a" * 32, receipts={}, selected=None, lane="snapshot", request="studio.v2.lost.snapshot")
        version = comparison.append(self.srv.app.store, self.pid, 0, lost, {"sources": {}})
        with FakeDesk().connected() as desk:
            self.assertEqual(self.status("run", version), 400)
            closed = self.post("close", self.post("stop", version)["id"])
            self.assertEqual((closed["status"], closed["unresolved"], desk.sent), ("closed", True, []))
            with self.assertRaises(ValueError):  # the old run's late answer cannot reopen a closed record
                comparison.append(self.srv.app.store, self.pid, version, dict(lost, status="complete"))
            self.assertEqual(self.post("run", closed["id"])["status"], "complete")
            self.assertNotIn(lost["request"], desk.sent)

    def test_duplicate_delivery_runs_once(self):
        second = []
        def again(tool, reply):
            if not second:
                second.append(None)
                second[0] = self.status("run", 0)
        with FakeDesk(again).connected() as desk:
            self.assertEqual(self.post("run", 0)["status"], "complete")
            self.assertEqual((second, len(desk.sent), len(set(desk.sent))), ([400], 2, 2))

    def test_first_answer_delivered_for_second_test(self):
        def replay(tool, reply):
            if tool == "room_code" and len(desk.sent) == 2:
                reply["execution_id"] = next(iter(desk.receipts))
        desk = FakeDesk(replay)
        with desk.connected():
            row = self.post("run", 0)
        self.assertEqual((row["status"], list(row["receipts"])), ("unconfirmed", ["snapshot"]))
