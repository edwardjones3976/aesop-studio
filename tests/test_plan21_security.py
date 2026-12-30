"""Plan 21 Step 17: Aesop Studio multi-project & session security suite.

Uses disposable TemporaryDirectory storage, synthetic credentials only, and
AESOP_PROBE_OFFLINE=1 / AESOP_SIMULATED_ROUTE=1. Never touches owner data.
"""
from __future__ import annotations

import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from aesop_studio import backup, comparison, security
from aesop_studio.sessions import Sessions
from aesop_studio.store import Store
from tests import test_arena as arena


class Plan21StudioSecurity(unittest.TestCase):
    setUpClass = classmethod(arena.TestArenaHttp.setUpClass.__func__)

    @classmethod
    def tearDownClass(cls):
        cls.srv.app._instance_lock.close()
        arena.TestArenaHttp.tearDownClass.__func__(cls)

    req = arena.TestArenaHttp.req
    login = arena.TestArenaHttp.login
    auth_headers = arena.TestArenaHttp.auth_headers

    def setUp(self):
        self.root_a = self.tmp / f"{self._testMethodName}_alpha"
        self.root_b = self.tmp / f"{self._testMethodName}_beta"
        self.root_a.mkdir(exist_ok=True)
        self.root_b.mkdir(exist_ok=True)
        self.pid_a = self.srv.app.svc.create_project("proj_alpha", str(self.root_a), "simulated")["id"]
        self.pid_b = self.srv.app.svc.create_project("proj_beta", str(self.root_b), "simulated")["id"]
        self.cookie_a, self.csrf_a = self.login()
        self.headers_a = self.auth_headers(self.cookie_a, self.csrf_a)

    def test_auth_csrf_origin_and_revoked_session_enforced(self):
        url_a = f"/api/projects/{self.pid_a}/arena/reconnect"
        # Unauthenticated GET & POST denied
        st_get, _, _ = self.req("GET", url_a)
        self.assertIn(st_get, (401, 403))
        st_post, _, _ = self.req("POST", url_a, {"action": "run", "version": 0})
        self.assertIn(st_post, (401, 403))

        # Missing or wrong CSRF token denied
        bad_csrf = dict(self.headers_a)
        bad_csrf["X-CSRF-Token"] = "wrong-csrf-token"
        st_bad_csrf, _, _ = self.req("POST", url_a, {"action": "run", "version": 0}, bad_csrf)
        self.assertIn(st_bad_csrf, (401, 403))

        # Foreign Origin denied even with valid session & CSRF
        foreign_origin = dict(self.headers_a)
        foreign_origin["Origin"] = "https://evil.example"
        st_origin, _, _ = self.req("POST", url_a, {"action": "run", "version": 0}, foreign_origin)
        self.assertIn(st_origin, (401, 403))

        # Revoked / stale session cookie denied (temporarily pop only this session hash)
        import hashlib
        raw_cookie = self.cookie_a.split("|KEY|", 1)[0]
        tok = raw_cookie.split("=", 1)[1].split(";", 1)[0]
        tok_h = hashlib.sha256(tok.encode("utf-8")).hexdigest()
        with self.srv.app.sessions.lock:
            saved_item = self.srv.app.sessions.items.pop(tok_h, None)
        try:
            st_revoked_get, _, _ = self.req("GET", url_a, headers=self.headers_a)
            self.assertIn(st_revoked_get, (401, 403))
            st_revoked_post, _, _ = self.req("POST", url_a, {"action": "run", "version": 0}, self.headers_a)
            self.assertIn(st_revoked_post, (401, 403))
        finally:
            if saved_item is not None:
                with self.srv.app.sessions.lock:
                    self.srv.app.sessions.items[tok_h] = saved_item

    def test_cross_project_isolation_for_reconnect_and_restore(self):
        # Seed a completed comparison event in proj_alpha only
        fake_rec = {
            "schema": 2,
            "status": "complete",
            "baseVersion": 0,
            "run": "run_alpha_001",
            "selected": "snapshot",
            "receipts": {
                "snapshot": {"execution": "11111111-1111-4111-8111-111111111111", "backend": "docker-js"},
                "delta": {"execution": "22222222-2222-4222-8222-222222222222", "backend": "docker-js"},
            },
        }
        ev_id = comparison.append(self.srv.app.store, self.pid_a, 0, fake_rec, {"secret_marker": "alpha-only"})

        # proj_beta must NOT see proj_alpha's entries
        st_b, _, raw_b = self.req("GET", f"/api/projects/{self.pid_b}/arena/reconnect", headers=self.headers_a)
        self.assertEqual(st_b, 200)
        self.assertEqual(json.loads(raw_b)["entries"], [])

        # proj_beta must NOT be able to restore proj_alpha's event ID
        st_cross, _, _ = self.req(
            "POST",
            f"/api/projects/{self.pid_b}/arena/reconnect",
            {"action": "restore", "version": 0, "event": ev_id},
            self.headers_a,
        )
        self.assertNotEqual(st_cross, 200)

        # proj_beta must NOT read proj_alpha's bundle directly
        with self.assertRaises(KeyError):
            comparison.bundle(self.srv.app.store, self.pid_b, "run_alpha_001")

        # Authorized proj_alpha still reads its own event & bundle intact
        st_a, _, raw_a = self.req("GET", f"/api/projects/{self.pid_a}/arena/reconnect", headers=self.headers_a)
        self.assertEqual(st_a, 200)
        entries_a = json.loads(raw_a)["entries"]
        self.assertEqual(len(entries_a), 1)
        self.assertEqual(entries_a[0]["run"], "run_alpha_001")
        self.assertEqual(comparison.bundle(self.srv.app.store, self.pid_a, "run_alpha_001")["secret_marker"], "alpha-only")

    def save(self, pid, headers, content="Answer", source="m1"):
        st, _, raw = self.req("POST", f"/api/projects/{pid}/artifacts",
                              {"kind": "chat_answer", "title": "T", "content": content, "source_ref": source}, headers)
        return st, json.loads(raw)

    def test_saved_answer_stays_in_its_project(self):
        first = self.save(self.pid_a, self.headers_a, "alpha only")
        self.assertEqual(first[0], 201)
        self.assertEqual(self.save(self.pid_a, self.headers_a, "alpha only"), first)  # repeated request, one copy
        self.assertEqual(self.save("prj_missing", self.headers_a)[0], 404)
        for view in ("artifacts", "export"):
            st, _, raw = self.req("GET", f"/api/projects/{self.pid_b}/{view}", headers=self.headers_a)
            self.assertEqual(st, 200)
            self.assertNotIn(b"alpha only", raw)
            self.assertIn(b"alpha only", self.req("GET", f"/api/projects/{self.pid_a}/{view}", headers=self.headers_a)[2])

    def test_signed_out_browser_can_neither_save_nor_export(self):
        sessions = self.srv.app.sessions
        saved = self.save(self.pid_a, self.headers_a)[1]
        # Opening a fresh desktop link signs the previous browser out.
        self.srv.app.login_code = sessions.issue_link()
        cookie, csrf = self.login()
        fresh = self.auth_headers(cookie, csrf)
        old = self.headers_a
        for method, path in (("GET", f"/api/projects/{self.pid_a}/artifacts"), ("GET", f"/api/projects/{self.pid_a}/export"),
                             ("GET", "/api/session"), ("POST", "/api/backup"), ("POST", "/api/backup/verify")):
            self.assertEqual(self.req(method, path, {} if method == "POST" else None, old)[0], 401, path)
        self.assertEqual(self.save(self.pid_a, old, "late")[0], 401)
        self.assertEqual(self.srv.app.svc.artifacts(self.pid_a), [saved])
        self.assertEqual(self.save(self.pid_a, fresh), (201, saved))  # the new sign-in finds the same copy

    def test_sign_out_ends_the_session_until_a_fresh_link(self):
        app, before = self.srv.app, self.headers_a
        for bad in ({k: v for k, v in before.items() if k != "X-CSRF-Token"}, {**before, "Origin": "https://evil.example"}):
            self.assertEqual(self.req("POST", "/api/signout", {}, bad)[0], 403)
        self.assertEqual(self.req("GET", "/api/session", headers=before)[0], 200)
        status, headers, _ = self.req("POST", "/api/signout", {}, before)
        self.assertEqual(status, 200)
        self.assertIn("Max-Age=0", dict(headers)["Set-Cookie"])
        self.assertEqual(self.req("GET", "/api/session", headers=before)[0], 401)
        self.assertEqual(self.req("GET", "/login?code=")[0], 403)  # no way back in without a fresh link
        self.assertEqual(Sessions(app.store.data_dir).items, {})  # and a restart does not bring it back
        app.login_code = app.sessions.issue_link()
        self.assertEqual(self.req("GET", "/api/session", headers=self.auth_headers(*self.login()))[0], 200)

    def test_choice_on_an_old_revision_is_refused(self):
        store, url = self.srv.app.store, f"/api/projects/{self.pid_a}/arena/reconnect"
        record = dict(status="complete", scope=comparison.digest(store.profile + "\0" + self.pid_a), run="run1", selected=None,
                      receipts={"snapshot": {"execution": "a"}, "delta": {"execution": "b"}})
        old = comparison.append(store, self.pid_a, 0, record, {})
        pick = lambda op, version: self.req("POST", url, {"action": op, "version": version}, self.headers_a)
        self.assertEqual(pick("snapshot", old)[0], 200)
        before = comparison.history(store, self.pid_a)["entries"]
        for op in ("delta", "clear"):
            self.assertEqual(pick(op, old)[0], 400)
        self.assertEqual(comparison.history(store, self.pid_a)["entries"], before)
        self.assertEqual(before[0]["selected"], "snapshot")

    def test_project_path_traversal_and_symlink_escape_refused(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "proj"
            outside = Path(td) / "outside"
            root.mkdir()
            outside.mkdir()
            secret = outside / "private.txt"
            secret.write_text("do-not-read", encoding="utf-8")
            link = root / "escape"
            if os.name == "nt":  # an ordinary Windows account may make a junction but not a symlink
                import _winapi
                _winapi.CreateJunction(str(outside), str(link))
            else:
                link.symlink_to(outside, target_is_directory=True)
            self.assertEqual((link / "private.txt").read_text(encoding="utf-8"), "do-not-read")
            for bad in ("../outside/private.txt", str(secret), "escape/private.txt", "a\x00b"):
                with self.assertRaises(security.ScopeError):
                    security.contained_path(root, bad)
            self.assertEqual(security.contained_path(root, "ok/file.py"), (root / "ok/file.py").resolve())

    def test_secret_redaction_covers_all_provider_shapes(self):
        # Split so the diff secret scan does not take these made-up keys for real ones.
        samples = [
            "sk-" + "1234567890abcdef1234567890abcdef",
            "sk-" + "ant-1234567890abcdef1234567890",
            "AIza" + "SyA123456789012345678901234567890123",
            "ghp_" + "1234567890123456789012345678901234",
            "pplx-" + "12345678901234567890123456",
            "fc-" + "live-123456789012345678901234",
            "Bearer abcdefghijklmnopqrstuvwxyz12345",
            "https://user:supersecret@example.com/path?api_key=mysecretval",
        ]
        for s in samples:
            out = security.redact(s) if "://" not in s else security.sanitize_url(s)
            self.assertNotIn("12345678901234567890", out, f"leaked in: {out}")
            self.assertNotIn("supersecret", out)
            self.assertNotIn("mysecretval", out)
            self.assertIn("REDACTED", out)


class ProfileChecks(unittest.TestCase):
    """One desktop sign-in at a time, one desktop account per profile, and only this profile's own unchanged backups."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.data = self.tmp / "data"
        self.data.mkdir()

    def test_the_last_link_stays_valid_until_the_next_one_could_be_written(self):
        sessions, link = Sessions(self.data), self.data / "link.txt"
        old = sessions.issue_link()

        def full(code):
            raise OSError(28, "No space left on device")
        for _ in range(2):
            with self.assertRaises(OSError):
                sessions.issue_link(full)
        first, _, _ = sessions.create(old)
        self.assertIsNotNone(sessions.get(first))
        new = sessions.issue_link(link.write_text)
        self.assertEqual(link.read_text(), new)
        sessions.create(new)

    def test_sign_in_needs_a_fresh_link_and_replaces_the_last_one(self):
        sessions = Sessions(self.data)
        link = sessions.issue_link()
        for bad in ("", "wrong", "\u00e9"):
            with self.assertRaises(PermissionError):
                sessions.create(bad)
        first, _, key = sessions.create(link)
        for used in (link, ""):
            with self.assertRaises(PermissionError):
                sessions.create(used)
        self.assertIsNone(sessions.get(first, key="wrong"))
        self.assertIsNotNone(sessions.get(first, key=key))
        second, _, _ = sessions.create(sessions.issue_link())
        self.assertIsNone(sessions.get(first))
        self.assertIsNone(Sessions(self.data).get(first))
        self.assertIsNotNone(Sessions(self.data).get(second))
        sessions.revoke_all()
        self.assertIsNone(Sessions(self.data).get(second))

    def test_saved_answer_survives_restart_and_restore_once(self):
        from aesop_studio.services import Services
        from aesop_studio.tasks import Supervisor
        def reopen(folder):
            store = Store(folder)
            self.addCleanup(store.close)
            return store, Services(store, Supervisor(store))
        sessions = Sessions(self.data)
        cookie, _, _ = sessions.create(sessions.issue_link())
        store, svc = reopen(self.data)
        (self.tmp / "proj").mkdir()
        pid = svc.create_project("P", str(self.tmp / "proj"), "simulated")["id"]
        answer = (pid, "chat_answer", "T", "Answer", "m1")
        saved = svc.save_artifact(*answer)
        with self.assertRaises(InterruptedError), store.tx() as c:  # stopped partway through a write
            c.execute("UPDATE artifacts SET content='half'")
            raise InterruptedError
        archive = backup.create_backup(store, self.tmp / "out")
        store.close()
        self.assertTrue(backup.restore_backup(archive, self.tmp / "copy", self.data)["ok"])
        for folder in (self.data, self.tmp / "copy"):
            _, again = reopen(folder)
            self.assertEqual(again.save_artifact(*answer), saved)
            self.assertEqual(again.artifacts(pid), [saved])
        self.assertIsNotNone(Sessions(self.data).get(cookie))
        self.assertIsNone(Sessions(self.tmp / "copy").get(cookie))  # a restored copy never carries the sign-in

    def test_two_connections_save_one_answer_once(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from aesop_studio.services import Services
        first = Store(self.data)
        self.addCleanup(first.close)
        (self.tmp / "proj").mkdir()
        pid = Services(first, None).create_project("P", str(self.tmp / "proj"), "simulated")["id"]
        gate = Barrier(4, timeout=10)
        def save(_):
            store = Store(self.data)  # its own lock and connection, as a second process would have
            try:
                gate.wait()
                return Services(store, None).save_artifact(pid, "chat_answer", "T", "Answer", "m1")["id"]
            finally:
                store.close()
        with ThreadPoolExecutor(4) as pool:
            self.assertEqual(len(set(pool.map(save, range(4)))), 1)
        self.assertEqual(len(first.q("SELECT id FROM artifacts")), 1)

    def test_profile_of_another_account_is_refused(self):
        store = Store(self.data)
        store.x("UPDATE kv SET v='someone else' WHERE k='profile.owner'")
        store.close()
        with self.assertRaises(PermissionError):
            Store(self.data)

    def test_only_an_unchanged_backup_of_this_profile_restores(self):
        store = Store(self.data)
        good = backup.create_backup(store, self.tmp / "out")
        store.close()
        other = Store(self.tmp / "other")
        foreign = backup.create_backup(other, self.tmp / "out2")
        other.close()
        changed = self.tmp / "changed.zip"
        with zipfile.ZipFile(good) as src, zipfile.ZipFile(changed, "w") as out:
            for name in src.namelist():
                out.writestr(name, src.read(name))
            out.writestr("files/extra/note.txt", "added")
        for n, archive in enumerate((foreign, changed)):
            with self.assertRaises(ValueError):
                backup.restore_backup(archive, self.tmp / f"no{n}", self.data)
            self.assertFalse((self.tmp / f"no{n}").exists())
        with self.assertRaises(ValueError):  # refused on its contents too, without the live profile's record
            backup.restore_backup(changed, self.tmp / "no2")
        self.assertTrue(backup.restore_backup(good, self.tmp / "yes", self.data)["ok"])

    def test_backup_moves_to_a_new_windows_account_only_by_hand(self):
        store = Store(self.data)
        mine = store.owner
        store.x("UPDATE kv SET v='old account' WHERE k='profile.owner'")
        saved = backup.create_backup(store, self.tmp / "out")
        store.close()
        with self.assertRaises(ValueError):
            backup.restore_backup(saved, self.tmp / "strict", self.data)
        self.assertTrue(backup.restore_backup(saved, self.tmp / "moved")["ok"])
        moved = Store(self.tmp / "moved")
        self.assertEqual(moved.owner, mine)
        moved.close()


if __name__ == "__main__":
    unittest.main()
