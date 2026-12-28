"""Arena compare shell: demos, cost estimates, free-route dual-run, static fixtures."""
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
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio import arena  # noqa: E402
from aesop_studio.server import make_server  # noqa: E402
from aesop_studio.store import Store  # noqa: E402
from aesop_studio import providers  # noqa: E402
from aesop_studio.services import Services  # noqa: E402
from aesop_studio.tasks import Supervisor, TERMINAL, remove_tree  # noqa: E402


class TestArenaUnit(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="aesop-arena-"))
        self.store = Store(self.tmp / "data")
        providers.refresh(self.store)

    def tearDown(self):
        self.store.close()
        remove_tree(self.tmp)

    def test_demo_catalog(self):
        ids = {d["id"] for d in arena.demos()}
        self.assertEqual(ids, {"alpine", "lost-valley", "deep-time", "optical"})

    def test_estimate_simulated_is_zero(self):
        est = arena.estimate(self.store, "simulated", "alpine")
        self.assertEqual(est["estimate_usd"], 0.0)
        self.assertEqual(est["estimate_kind"], "included_or_local")
        self.assertTrue(est["live_dispatch"])

    def test_lane_allows_live_dispatch_simulated(self):
        route = providers.cached(self.store)["simulated"]
        self.assertTrue(arena.lane_allows_live_dispatch(route))

    def test_lane_refuses_metered_disabled(self):
        route = {
            "id": "codex",
            "state": "READY_METERED_DISABLED",
            "billing_basis": "subscription_included",
        }
        self.assertFalse(arena.lane_allows_live_dispatch(route))

    def test_estimate_unknown_route(self):
        with self.assertRaises(ValueError):
            arena.estimate(self.store, "no-such-route", "alpine")

    def test_estimate_unknown_demo(self):
        with self.assertRaises(ValueError):
            arena.estimate(self.store, "simulated", "nope")

    def test_compare_payload_free_lanes_enables_dual(self):
        p = arena.compare_payload(self.store, "simulated", "simulated", "optical")
        self.assertTrue(p["live_dual_generation"])
        self.assertEqual(p["lanes"]["a"]["demo_id"], "optical")
        self.assertIn("free-route", p["live_note"])

    def test_metered_disabled_not_reported_as_free(self):
        """Codex CLI on API-key auth keeps billing_basis=subscription_included but state is metered."""
        routes = providers.cached(self.store)
        routes["codex"] = {
            **routes.get("codex", {}),
            "id": "codex",
            "state": "READY_METERED_DISABLED",
            "billing_basis": "subscription_included",
            "display_name": "Codex",
            "incremental_cost_status": "metered; disabled until owner sets operating limits",
        }
        self.store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))
        est = arena.estimate(self.store, "codex", "alpine")
        self.assertNotEqual(est["estimate_kind"], "included_or_local")
        self.assertIsNone(est["estimate_usd"])
        self.assertEqual(est["estimate_kind"], "metered_unknown")
        self.assertIn("METERED", est["state"])
        self.assertFalse(est["live_dispatch"])
        cmp_ = arena.compare_payload(self.store, "simulated", "codex", "alpine")
        self.assertFalse(cmp_["live_dual_generation"])

    def test_openai_api_metered_ceiling(self):
        routes = providers.cached(self.store)
        routes["openai-api"] = {
            **routes.get("openai-api", {}),
            "id": "openai-api",
            "state": "READY_METERED_DISABLED",
            "billing_basis": "metered",
            "display_name": "Codex API",
            "incremental_cost_status": "metered; prices: test",
        }
        self.store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))
        est = arena.estimate(self.store, "openai-api", "alpine")
        self.assertEqual(est["estimate_kind"], "metered_ceiling")
        self.assertIsInstance(est["estimate_usd"], float)
        self.assertGreater(est["estimate_usd"], 0)
        self.assertFalse(est["live_dispatch"])

    def test_run_both_simulated_ok(self):
        root = self.tmp / "proj"
        root.mkdir()
        sup = Supervisor(self.store)
        svc = Services(self.store, sup)
        p = svc.create_project("Arena", str(root), "simulated")
        before = self.store.one(
            "SELECT count(*) n FROM ledger WHERE status IN ('reserved','settled','ambiguous')")["n"]
        out = arena.run_both(self.store, svc, p["id"], "simulated", "simulated", "alpine")
        self.assertTrue(out["live_dual_generation"])
        self.assertEqual(out["lanes"]["a"]["route_id"], "simulated")
        self.assertEqual(out["lanes"]["b"]["route_id"], "simulated")
        self.assertTrue(out["lanes"]["a"]["task_id"])
        self.assertTrue(out["lanes"]["b"]["task_id"])
        # Wait for both chat tasks so ledger settles; free routes reserve $0 only.
        for side in ("a", "b"):
            tid = out["lanes"][side]["task_id"]
            end = time.time() + 20
            while time.time() < end:
                t = sup.final(tid)
                if t and t["state"] in TERMINAL:
                    break
                time.sleep(0.05)
            self.assertIn(sup.final(tid)["state"], TERMINAL)
        after = self.store.one(
            "SELECT count(*) n FROM ledger WHERE status IN ('reserved','settled','ambiguous')")["n"]
        self.assertGreaterEqual(after, before)  # included ledger rows may appear at $0
        metered = self.store.one(
            "SELECT count(*) n FROM ledger WHERE billing_basis='metered' AND reservation_usd > 0")["n"]
        self.assertEqual(metered, 0)

    def test_run_both_refuses_metered_without_reserve(self):
        root = self.tmp / "proj-m"
        root.mkdir()
        routes = providers.cached(self.store)
        routes["codex"] = {
            **routes.get("codex", {}),
            "id": "codex",
            "state": "READY_METERED_DISABLED",
            "billing_basis": "subscription_included",
            "display_name": "Codex",
            "supported_modes": ["chat", "agent"],
        }
        self.store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (json.dumps(routes),))
        sup = Supervisor(self.store)
        svc = Services(self.store, sup)
        p = svc.create_project("ArenaM", str(root), "simulated")
        before = self.store.one("SELECT count(*) n FROM ledger")["n"]
        with self.assertRaises(ValueError) as ctx:
            arena.run_both(self.store, svc, p["id"], "simulated", "codex", "alpine")
        self.assertIn("Metered", str(ctx.exception))
        after = self.store.one("SELECT count(*) n FROM ledger")["n"]
        self.assertEqual(before, after)

    def test_run_both_cancels_first_lane_if_second_send_fails(self):
        """Partial dual-dispatch must not orphan the first task (Copilot medium)."""
        root = self.tmp / "proj-partial"
        root.mkdir()
        sup = Supervisor(self.store)
        svc = Services(self.store, sup)
        p = svc.create_project("ArenaPartial", str(root), "simulated")
        calls = {"n": 0}
        real_send = svc.send
        first_tid = {"id": None}

        def flaky_send(pid, cid, text, attachment_ids, provider, confirm_switch=False):
            calls["n"] += 1
            if calls["n"] >= 2:
                raise ValueError("second lane refused after first dispatch")
            out = real_send(pid, cid, text, attachment_ids, provider, confirm_switch)
            first_tid["id"] = out["task_id"]
            return out

        cancelled = []
        real_cancel = sup.cancel

        def track_cancel(tid):
            cancelled.append(tid)
            return real_cancel(tid)

        svc.send = flaky_send
        sup.cancel = track_cancel
        with self.assertRaises(ValueError) as ctx:
            arena.run_both(self.store, svc, p["id"], "simulated", "simulated", "alpine")
        self.assertIn("second lane refused", str(ctx.exception))
        self.assertEqual(cancelled, [first_tid["id"]])
        self.assertTrue(first_tid["id"])


class TestArenaHttp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="aesop-arena-http-"))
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
        if "|KEY|" in h.get("Cookie", ""):
            h["Cookie"], h["X-Aesop-Key"] = h["Cookie"].split("|KEY|")
        c.request(method, path, body=json.dumps(body) if body is not None else None, headers=h)
        r = c.getresponse()
        return r.status, dict(r.getheaders()), r.read()

    def login(self):
        code = self.srv.app.login_code
        if not code:
            return self.__class__._cookie, self.__class__._csrf
        st, hd, _ = self.req("GET", f"/login?code={code}")
        self.assertEqual(st, 303)
        cookie = hd["Set-Cookie"].split(";")[0] + "|KEY|" + hd["Location"].split("#k=")[1]
        _, _, d = self.req("GET", "/api/session", headers={"Cookie": cookie})
        self.__class__._cookie, self.__class__._csrf = cookie, json.loads(d)["csrf"]
        return cookie, self.__class__._csrf

    def auth_headers(self, cookie, csrf, extra=None):
        h = {
            "Cookie": cookie,
            "Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{self.port}",
            "X-CSRF-Token": csrf,
        }
        if extra:
            h.update(extra)
        return h

    def test_arena_apis_and_static(self):
        cookie, csrf = self.login()
        st, _, body = self.req("GET", "/api/arena/demos", headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        data = json.loads(body)
        self.assertEqual(len(data["demos"]), 4)
        self.assertTrue(data["live_dual_generation"])
        self.assertIn("free-route", data["live_note"])

        st, _, body = self.req("GET", "/api/arena/estimate?route=simulated&demo=deep-time",
                               headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        est = json.loads(body)
        self.assertEqual(est["estimate_usd"], 0.0)
        self.assertEqual(est["demo_id"], "deep-time")
        self.assertTrue(est["live_dispatch"])

        st, _, body = self.req("GET", "/api/arena/compare?demo=alpine&a=simulated&b=simulated",
                               headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        cmp_ = json.loads(body)
        self.assertIn("lanes", cmp_)
        self.assertTrue(cmp_["live_dual_generation"])

        st, _, body = self.req("GET", "/api/arena/compare?demo=alpine&a=openai-api&b=simulated",
                               headers={"Cookie": cookie})
        self.assertEqual(st, 200)
        named_hidden = json.loads(body)
        self.assertEqual(named_hidden["lanes"]["a"]["route_id"], "openai-api")

        st, _, body = self.req("GET", "/arena/demos.js")
        self.assertEqual(st, 200)
        self.assertIn(b"AesopArenaDemos", body)
        self.assertNotIn(b"innerHTML", body)

        st, _, body = self.req("GET", "/arena/arena.css")
        self.assertEqual(st, 200)
        self.assertIn(b".arena-split", body)
        self.assertIn(b".arena-result", body)

        st, _, html = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertIn(b'data-tab="arena"', html)
        self.assertIn(b"/arena/demos.js", html)

        # estimate never invents a fake metered price for unknown routes
        st, _, body = self.req("GET", "/api/arena/estimate?route=missing&demo=alpine",
                               headers={"Cookie": cookie})
        self.assertEqual(st, 400)

        original = self.srv.app.store.one("SELECT v FROM kv WHERE k='routes'")["v"]
        routes = providers.cached(self.srv.app.store)
        for rid in ("openai-api", "perplexity-orchestrator"):
            routes[rid] = dict(routes[rid], state="READY_METERED_DISABLED", hidden=True)
        for rid in routes.keys() - {"openai-api", "perplexity-orchestrator", "simulated"}:
            routes[rid] = dict(routes[rid], state="AUTH_REQUIRED")  # whatever this computer has signed in
        routes["codex"] = dict(routes.get("codex", {}), state="READY_METERED_DISABLED", hidden=False)
        self.srv.app.store.x(
            "INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (json.dumps(routes),))
        try:
            st, _, body = self.req("GET", "/api/arena/compare?demo=alpine", headers={"Cookie": cookie})
            self.assertEqual(st, 200)
            cmp_hidden = json.loads(body)
            self.assertNotIn(cmp_hidden["lanes"]["a"]["route_id"], ("openai-api", "perplexity-orchestrator"))
            self.assertNotIn(cmp_hidden["lanes"]["b"]["route_id"], ("openai-api", "perplexity-orchestrator"))
            self.assertEqual(cmp_hidden["lanes"]["a"]["route_id"], "simulated")
            self.assertNotEqual(cmp_hidden["lanes"]["a"]["route_id"], "codex")
        finally:
            self.srv.app.store.x(
                "INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (original,))

    def test_arena_run_simulated_and_refuse_metered(self):
        cookie, csrf = self.login()
        app = self.srv.app
        root = self.tmp / "http-proj"
        root.mkdir(exist_ok=True)
        p = app.svc.create_project("ArenaHttp", str(root), "simulated")
        hdr = self.auth_headers(cookie, csrf)

        st, _, body = self.req(
            "POST", f"/api/projects/{p['id']}/arena/run",
            {"a": "simulated", "b": "simulated", "demo": "optical"}, hdr)
        self.assertEqual(st, 202, body)
        data = json.loads(body)
        self.assertTrue(data["live_dual_generation"])
        self.assertEqual(data["lanes"]["a"]["route_id"], "simulated")
        self.assertTrue(data["lanes"]["a"]["task_id"])
        self.assertTrue(data["lanes"]["b"]["task_id"])

        # Inject a metered-disabled route and refuse without growing metered ledger spend.
        routes = providers.cached(app.store)
        routes["codex"] = {
            **routes.get("codex", {}),
            "id": "codex",
            "state": "READY_METERED_DISABLED",
            "billing_basis": "subscription_included",
            "display_name": "Codex",
            "supported_modes": ["chat", "agent"],
        }
        app.store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                    (json.dumps(routes),))
        before = app.store.one(
            "SELECT count(*) n FROM ledger WHERE billing_basis='metered' AND reservation_usd > 0")["n"]
        st, _, body = self.req(
            "POST", f"/api/projects/{p['id']}/arena/run",
            {"a": "simulated", "b": "codex", "demo": "alpine"}, hdr)
        self.assertEqual(st, 400, body)
        self.assertIn(b"Metered", body)
        after = app.store.one(
            "SELECT count(*) n FROM ledger WHERE billing_basis='metered' AND reservation_usd > 0")["n"]
        self.assertEqual(before, after)

    def test_demos_js_parses(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        import subprocess
        root = Path(__file__).resolve().parent.parent
        for rel in ("static/app.js", "static/arena/demos.js"):
            r = subprocess.run([node, "--check", str(root / rel)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, f"{rel}: {r.stderr}")

    def test_app_js_guards_stale_arena_responses(self):
        st, _, body = self.req("GET", "/app.js")
        self.assertEqual(st, 200)
        text = body.decode("utf-8")
        self.assertIn("ARENA_PICKABLE", text)
        self.assertIn("READY_METERED_DISABLED", text)
        self.assertIn("costGen", text)
        self.assertIn("runGen", text)
        self.assertIn("arenaLaneEligible", text)
        self.assertIn("arenaRunBoth", text)
        self.assertIn("arenaStopBoth", text)
        self.assertIn("gen !== S.viewGen", text)
        # cost refresh must ignore stale success and error paths
        self.assertRegex(text, r"async function arenaRefreshCosts\(\)[\s\S]*?stale\(\)")
        self.assertRegex(text, r"catch \(e\) \{\s*if \(stale\(\)\) return;")
        # run path uses runGen (not viewGen) so tab remounts do not abandon a live dispatch
        self.assertRegex(text, r"async function arenaRunBoth\(\)[\s\S]*?runGen !== ARENA\.runGen")

    def test_top_bar_arena_control_works_without_a_project(self):
        st, _, body = self.req("GET", "/")
        self.assertEqual(st, 200)
        html = body.decode("utf-8")
        self.assertRegex(html, r'<button id="arenaBtn"[^>]*>\s*<span class="arena-top-t">Arena</span>')
        self.assertLess(html.index('id="arenaBtn"'), html.index('id="tabs"'))
        self.assertIn('data-tab="arena"', html)
        st, _, body = self.req("GET", "/app.js")
        text = body.decode("utf-8")
        self.assertRegex(text, r"function openArena\(\)[\s\S]*?if \(S\.project\) return setTab\(\"arena\"\)")
        self.assertRegex(text, r"async function renderArena\(\) \{\s*if \(S\.global \|\| S\.tab !== \"arena\"\) return;")
        self.assertIn("arenaStartCard", text)
        self.assertRegex(text, r"runBtn\.disabled = busy \|\| !ARENA\.eligible \|\| !S\.project")
        self.assertIn('e.key === "4") { openArena()', text)

    def test_prompt_shaper_top_bar_and_global_route(self):
        cookie, csrf = self.login()
        hdr = self.auth_headers(cookie, csrf)
        st, _, body = self.req("POST", "/api/prompt-generator",
                               {"idea": "Summarize a research paper for a newsletter", "mode": "research"}, hdr)
        self.assertEqual(st, 201, body)
        out = json.loads(body)
        self.assertEqual(out["spend"], "none")
        self.assertIn("newsletter", out["prompt"])
        st, _, body = self.req("POST", "/api/prompt-generator", {"idea": "hi"}, hdr)
        self.assertEqual(st, 400)
        st, _, html = self.req("GET", "/")
        html = html.decode("utf-8")
        self.assertRegex(html, r'<button id="promptBtn"[^>]*>\s*<span class="arena-top-t">Prompt</span>')
        self.assertLess(html.index('id="promptBtn"'), html.index('id="tabs"'))
        st, _, body = self.req("GET", "/app.js")
        text = body.decode("utf-8")
        self.assertRegex(text, r"function openPromptShaper\(\)[\s\S]*?shapePromptStandalone\(\)")
        self.assertIn('"/api/prompt-generator"', text)
        self.assertIn("/prompt-generator/enhance", text)
        self.assertIn("function enhancePrompt(", text)
        self.assertIn('label: "Shape a prompt"', text)
        self.assertIn('label: "Enhance the composer prompt"', text)
        # Review fixes: a detached composer is never written to; dialog edits survive Enhance; Use in Chat
        # stages the text as the draft of a picked or newly created conversation.
        self.assertRegex(text, r"async function enhancePrompt\([\s\S]*?if \(!ta\.isConnected\)[\s\S]*?if \(ta\.value !== before\)")
        self.assertRegex(text, r"const sent = ta\.value;[\s\S]*?if \(ta\.value !== sent\)[\s\S]*?your edit was kept")
        self.assertRegex(text, r"async function shapePromptStandalone\(\)[\s\S]*?/conversations`, \{\}\)[\s\S]*?"
                               r'ssSet\("aesop\.draft\.chat\." \+ cid, out\.text\);[\s\S]*?await setTab\("chat"\)')

    def test_boot_keeps_arena_opened_during_startup_and_arena_view_scrolls(self):
        st, _, body = self.req("GET", "/app.js")
        text = body.decode("utf-8")
        self.assertRegex(
            text,
            r"async function bootData\(\)[\s\S]*?await loadProjects\(\);[\s\S]*?"
            r'if \(!S\.global && S\.tab === "arena"\) await openArena\(\);[\s\S]*?'
            r"else \{[\s\S]*?renderWelcome\(\)[\s\S]*?openProject\(S\.projects\[0\]\.id\)",
        )
        st, _, body = self.req("GET", "/arena/arena.css")
        css = body.decode("utf-8")
        self.assertNotRegex(css, r"\.view:has\(\.arena\)[^}]*overflow:\s*hidden")
        self.assertNotRegex(css, r"\.canvas \.view:has\(\.arena\)[^}]*overflow:\s*hidden")
        self.assertRegex(css, r"\.view:has\(\.arena\) \{[^}]*min-height: min-content")

    def test_app_js_honors_stop_while_run_pending(self):
        """Stop before /arena/run returns must cancel returned task IDs (Codex/Copilot)."""
        st, _, body = self.req("GET", "/app.js")
        self.assertEqual(st, 200)
        text = body.decode("utf-8")
        self.assertIn("cancelPending", text)
        self.assertIn("arenaCancelTasksFromLanes", text)
        self.assertIn("cancel_signalled", text)
        self.assertRegex(
            text,
            r"async function arenaStopBoth\(\)[\s\S]*?cancelPending\s*=\s*true[\s\S]*?"
            r"will cancel tasks when dispatch returns",
        )
        self.assertRegex(
            text,
            r"async function arenaAcceptReturnedLanes\([\s\S]*?if \(ARENA\.cancelPending\)[\s\S]*?"
            r"arenaCancelTasksFromLanes\(returned",
        )
        # Run both stays disabled while stopping; cancel_signalled false keeps the handle.
        self.assertRegex(text, r"function arenaRunActive\(\)[\s\S]*?cancelPending")
        self.assertRegex(text, r"cancel_signalled[\s\S]*?cancelSignalled\s*=\s*true")

    def test_app_js_preserves_active_run_across_render(self):
        """Tab switch/return must resume polling, not clear task IDs (Codex/Copilot)."""
        st, _, body = self.req("GET", "/app.js")
        self.assertEqual(st, 200)
        text = body.decode("utf-8")
        self.assertIn("runPid", text)
        self.assertRegex(
            text,
            r"async function renderArena\(\)[\s\S]*?const resume = !!\(ARENA\.runPid === pid && arenaRunActive\(\)[\s\S]*?"
            r"arenaStartPoll\(ARENA\.runGen, gen\)",
        )
        self.assertRegex(
            text,
            r"async function renderArena\(\)[\s\S]*?ARENA\.runPid !== pid[\s\S]*?arenaClearRunState\(\)",
        )

    def test_app_js_poll_follows_retry_and_serializes(self):
        """retried_as follow + pollBusy serialization + HTTP errors ≠ task failed."""
        st, _, body = self.req("GET", "/app.js")
        self.assertEqual(st, 200)
        text = body.decode("utf-8")
        self.assertIn("pollBusy", text)
        self.assertIn("retried_as", text)
        self.assertRegex(text, r"async function arenaPollTick\([\s\S]*?pollBusy")
        self.assertRegex(text, r"cp\.retried_as[\s\S]*?lane\.offset = 0")
        self.assertRegex(text, r"Poll error \(retrying\)")
        self.assertNotRegex(
            text,
            r"async function arenaPollTick\([\s\S]*?catch \(e\) \{[\s\S]*?lane\.state = \"FAILED\";\s*lane\.done = true;",
        )


if __name__ == "__main__":
    unittest.main()
