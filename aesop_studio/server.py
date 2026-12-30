"""Loopback-only HTTP server with session cookie, Host/Origin checks and CSRF tokens."""
from __future__ import annotations

import argparse
import faulthandler
import hmac
import json
import mimetypes
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import traceback
import urllib.parse
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import (
    arena,
    awake,
    backup,
    browse_agent,
    cost_planner,
    study,
    browser as browser_mod,
    deletion,
    plan,
    derive,
    evidence,
    followup,
    lanes,
    team,
    ledger,
    local_brain_client,
    providers,
    prompt_generator,
    researcher,
    roundtable,
    roundtable_compare,
    safety,
)
from .security import MAX_UPLOAD_BYTES, ScopeError, atomic_write, profile_user, redact
from .services import Conflict, Services
from .sessions import SESSION_DAYS, Sessions
from .store import Store, disk_full
from . import tasks as tasks_mod
from .tasks import BUILD_TIMEOUT, Supervisor

STATIC = Path(__file__).resolve().parent.parent / "static"
HOST = "127.0.0.1"


def arena_fallback_lane(routes: dict, skip: str = "") -> str:
    """Pick a visible Arena lane for empty a/b. Hidden routes stay out unless the caller names them.

    Prefer providers.READY_STATES. READY_METERED_DISABLED is an explicit estimate pick, never a silent
    default over a later free or ready route. A substring match on "READY" would also accept DISABLED.
    """
    visible = [(rid, route) for rid, route in routes.items() if rid != skip and not route.get("hidden")]
    for rid, route in visible:
        if route.get("state") in providers.READY_STATES:
            return rid
    for rid, route in visible:
        if route.get("state") == "READY_METERED_DISABLED":
            return rid
    if visible:
        return visible[0][0]
    return skip


CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data: blob:; connect-src 'self'; "
       "frame-src 'none'; object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")


class InstanceLockError(RuntimeError):
    pass


def _lock_data_dir(data_dir: str):
    """Exclusive, process-lifetime lock on the data directory: a second server must never reconcile (and so
    mislabel) the first server's live tasks. The OS releases the lock when the process exits."""
    d = Path(data_dir)
    d.mkdir(parents=True, exist_ok=True)
    profile_user(d)
    fh = open(d / "server.lock", "a+b")
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        fh.close()
        raise InstanceLockError(f"another Aesop Studio instance owns the data directory {d}") from e
    return fh


class App:
    def __init__(self, data_dir: str, port: int):
        self.port = port
        self._instance_lock = _lock_data_dir(data_dir)
        try:
            safety.check(Path(data_dir).resolve())
            self.store = Store(data_dir)
        except BaseException:
            self._instance_lock.close()
            raise
        self.sup = Supervisor(self.store)
        self.svc = Services(self.store, self.sup)
        self.sessions = Sessions(self.store.data_dir)  # persistent: survives restarts (30-day sliding)
        self.login_code = self.sessions.issue_link()
        self.reconciled = self.sup.reconcile()
        self.browser = browser_mod.Browser()
        self.drive = browse_agent.Drive(self.store, self.sup, self.browser)
        from .roundtable_live import Broker
        self.broker = Broker(self.store, self.sup)
        self.broker.svc = self.svc  # lets the room's Researcher run reference studies (study.start needs services)
        self.reconciled += self.broker.reconcile()
        team.resume(self.store, self.sup, self.svc)
        providers.refresh(self.store)
        # The mission permit is the owner's switch (Evidence -> Spend controls). It survives restarts (owner request
        # 2026-10-23: "switch all API routes to on"); a fresh install starts off, and the $165 mission ceiling
        # still bounds every reservation.

    def allowed_hosts(self) -> set[str]:
        return {f"127.0.0.1:{self.port}", f"localhost:{self.port}"}


ROUTES: list[tuple[str, re.Pattern, str]] = []


def route(method: str, pattern: str):
    def deco(fn):
        ROUTES.append((method, re.compile("^" + pattern + "$"), fn.__name__))
        return fn
    return deco


def _sendable(value):
    """What the page sent, without null characters and halves of characters (a cut emoji, for example). No command line
    can hold the first and no database or pipe the second, so one of them would fail the whole request later."""
    if isinstance(value, str):
        return re.sub("[\0\ud800-\udfff]", "\ufffd", value)
    if isinstance(value, list):
        return [_sendable(v) for v in value]
    if isinstance(value, dict):
        return {_sendable(k): _sendable(v) for k, v in value.items()}
    return value


class Handler(BaseHTTPRequestHandler):
    app: App
    server_version = "AesopStudio"
    sys_version = ""

    def finish(self):
        try:
            super().finish()
        finally:
            self.app.store.close_thread()

    def log_message(self, fmt, *args):
        # What follows a "?" in an address can hold a sign-in code, so it is left out; the answer's status stays.
        line = re.sub(r'\?.*?(?= HTTP/[\d.]+" |$)', "", redact(fmt % args), count=1, flags=re.S)
        self._log("%s %s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), line))

    @staticmethod
    def _log(text: str) -> None:
        """The log file is on the data disk. If that is full, the page must still get its answer."""
        try:
            sys.stderr.write(text)
        except (OSError, ValueError):
            pass

    # ---------- plumbing ----------
    def _send(self, code: int, body: bytes, ctype: str, extra: dict | None = None):
        self._replied = True
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Security-Policy", CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, obj, code: int = 200):
        self._send(code, json.dumps(obj, default=str).encode(), "application/json")

    def err(self, code: int, msg: str):
        if code not in (401, 404):  # why something was refused, or the log shows it as any other request
            self._log(f"  refused ({code}): {redact(' '.join(str(msg).split()))[:300]}\n")
        self.json({"error": msg}, code)

    def _session(self) -> str | None:
        c = cookies.SimpleCookie(self.headers.get("Cookie", ""))
        tok = c.get("aesop_session")
        self._sitem = self.app.sessions.get(tok.value if tok else None, key=self.headers.get("X-Aesop-Key", ""))
        return tok.value if self._sitem else None

    def _host_ok(self) -> bool:
        return self.headers.get("Host", "") in self.app.allowed_hosts()

    def body(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0 or n > 1_000_000:
            raise ValueError("request too large")
        raw = self.rfile.read(n) if n else b"{}"
        data = _sendable(json.loads(raw or b"{}"))
        if not isinstance(data, dict):
            raise ValueError("the request body must be a JSON object")
        return data

    # ---------- dispatch ----------
    def do_GET(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PATCH(self):
        self._dispatch("PATCH")

    def _refuse(self, code: int, msg: str):
        """Reply immediately. Unread POST data can reset a Windows socket before delivery."""
        self.close_connection = True
        self.err(code, msg)
        if self.command not in ("POST", "PATCH"):
            return
        try:
            left = min(int(self.headers.get("Content-Length", "0")), 65536)
            end = time.monotonic() + 0.25
            while left > 0 and (remaining := end - time.monotonic()) > 0:
                self.connection.settimeout(remaining)
                part = self.rfile.read1(left)
                if not part:
                    break
                left -= len(part)
        except (ValueError, OSError):
            pass  # Already refused. Do not parse or dispatch the body.

    def _dispatch(self, method: str):
        """Every request gets an answer. Without one the page can't tell a failed request from a dead server."""
        self._replied = False
        try:
            return self._handle(method)
        except ConnectionError:
            raise  # the browser went away: nobody is left to answer
        except Exception as e:  # noqa: BLE001 - recorded in the server log, and the page is told
            self._log(redact(traceback.format_exc()))
            self.close_connection = True  # an unread body must not be parsed as the next request
            if self._replied:
                return
            if isinstance(e, sqlite3.OperationalError) and re.search("locked|busy", str(e)):
                return self._refuse(503, "Studio's database is busy. Wait a moment, then try again.")
            if disk_full(e):
                return self._refuse(507, "The disk is full. Free some space, then try again.")
            self._refuse(500, f"Studio hit an internal error ({type(e).__name__}). "
                              "Check whether the action took effect before you repeat it. Details are in the server log.")

    def _handle(self, method: str):
        if not self._host_ok():
            return self._refuse(421, "unexpected Host header")
        url = urllib.parse.urlsplit(self.path)
        self.query = urllib.parse.parse_qs(url.query)
        path = url.path
        if method == "GET" and path == "/login":
            return self._login()
        if method == "GET" and not path.startswith("/api/"):
            return self._static(path)
        sess = self._session()
        if not sess:
            return self._refuse(401, "not signed in to this Studio session; use the launch link printed at startup")
        if method != "GET":
            origin = self.headers.get("Origin")
            if origin not in {f"http://{h}" for h in self.app.allowed_hosts()}:
                return self._refuse(403, "cross-origin request rejected")
            if not hmac.compare_digest(self.headers.get("X-CSRF-Token", ""), self._sitem["csrf"]):
                return self._refuse(403, "missing or invalid CSRF token")
        for m, pat, name in ROUTES:
            if m == method:
                mt = pat.match(path)
                if mt:
                    try:
                        return getattr(self, name)(sess, *mt.groups())
                    except KeyError as e:
                        return self.err(404, str(e).strip("'"))
                    except PermissionError as e:
                        return self.err(403, str(e))
                    except Conflict as e:
                        return self.err(409, str(e))
                    except (ValueError, ScopeError, ledger.BudgetError) as e:
                        return self.err(400, str(e))
        return self.err(404, "no such endpoint")

    def _login(self):
        code = (self.query.get("code") or [""])[0]
        try:
            sess, _csrf, key = self.app.sessions.create(code)
        except PermissionError:
            return self._send(403, b"Launch link expired. Open Studio for a fresh one.", "text/plain")
        if self.app.login_code == code:
            self.app.login_code = ""
        self._send(303, b"", "text/plain", {
            "Location": f"/#k={key}",
            "Set-Cookie": f"aesop_session={sess}; HttpOnly; SameSite=Strict; Path=/; Max-Age={SESSION_DAYS * 86400}"})

    def _static(self, path: str):
        if path == "/favicon.ico":
            icon = STATIC.parent / "tools" / "aesop.ico"
            if not icon.is_file():
                return self.err(404, "not found")
            return self._send(200, icon.read_bytes(), "image/x-icon")
        if path == "/":
            path = "/index.html"
        f = (STATIC / path.lstrip("/")).resolve()
        if STATIC not in f.parents or not f.is_file():
            return self.err(404, "not found")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype.endswith("javascript"):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype)

    # ---------- API ----------
    @route("GET", r"/api/session")
    def session(self, sess):
        self.json({"csrf": self._sitem["csrf"], "profile": self.app.store.profile, "reconciled": self.app.reconciled, "port": self.app.port})

    @route("POST", r"/api/signout")
    def signout(self, sess):
        """Ends the sign-in everywhere. Running tasks go on. Studio's shortcut issues the next one-time link."""
        self.app.sessions.revoke_all()
        self._send(200, b'{"ok": true}', "application/json",
                   {"Set-Cookie": "aesop_session=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})

    @route("GET", r"/api/routes")
    def routes(self, sess):
        self.json(providers.cached(self.app.store))

    @route("GET", r"/api/local-brain")
    def local_brain(self, sess):
        code, out = providers._run(local_brain_client.argv("overview"), timeout=20)
        last = (out.strip().splitlines() or ["no answer"])[-1]
        if code:
            raise ValueError(redact(last)[:300])
        self.json(json.loads(last))

    @route("GET", r"/api/arena/demos")
    def arena_demos(self, sess):
        # Feature is available for free routes; per-lane eligibility is on estimate/compare/run.
        self.json({"demos": arena.demos(), "live_dual_generation": True, "live_note": arena.LIVE_NOTE})

    @route("GET", r"/api/arena/estimate")
    def arena_estimate(self, sess):
        """Read-only lane cost readout. Never reserves ledger funds or dispatches providers."""
        q = self.query
        route_id = (q.get("route") or [""])[0]
        demo_id = (q.get("demo") or ["alpine"])[0]
        if not route_id:
            raise ValueError("route query parameter is required")
        self.json(arena.estimate(self.app.store, route_id, demo_id))

    @route("GET", r"/api/arena/compare")
    def arena_compare(self, sess):
        """Bundle demo catalog + estimates for lanes A/B. Read-only; no dispatch."""
        q = self.query
        demo_id = (q.get("demo") or ["alpine"])[0]
        lane_a = (q.get("a") or [""])[0]
        lane_b = (q.get("b") or [""])[0]
        routes = providers.cached(self.app.store)
        if not lane_a or lane_a not in routes:
            lane_a = arena_fallback_lane(routes)
        if not lane_b or lane_b not in routes:
            lane_b = arena_fallback_lane(routes, skip=lane_a) or lane_a
        if not lane_a:
            raise ValueError("no Studio routes available for Arena")
        self.json(arena.compare_payload(self.app.store, lane_a, lane_b, demo_id))

    @route("GET", r"/api/projects/(\w+)/arena/reconnect/([0-9a-f]{32})")
    def reconnect_sources(self, sess, pid, run):
        from . import comparison
        self.app.svc.project(pid)
        self.json(comparison.bundle(self.app.store, pid, run))

    @route("GET", r"/api/projects/(\w+)/arena/reconnect")
    def reconnect_history(self, sess, pid):
        from . import comparison
        self.app.svc.project(pid)
        self.json(comparison.history(self.app.store, pid))

    @route("POST", r"/api/projects/(\w+)/arena/reconnect")
    def reconnect_action(self, sess, pid):
        from . import comparison
        self.app.svc.project(pid)
        self.json(comparison.action(self.app.store, pid, self.body(), lambda: self.app.sessions.active(sess)))

    @route("POST", r"/api/projects/(\w+)/arena/run")
    def arena_run(self, sess, pid):
        """Dispatch dual-lane Run both for included/local/simulated routes only.

        Reuses Services.send (same reserve/settle path as Chat). Metered lanes are refused
        with 400 before any ledger reserve.
        """
        b = self.body()
        self.json(arena.run_both(
            self.app.store, self.app.svc, pid,
            b.get("a") or "", b.get("b") or "",
            b.get("demo") or "alpine",
            b.get("prompt") or b.get("text"),
        ), 202)

    @route("POST", r"/api/routes/refresh")
    def routes_refresh(self, sess):
        self.json(providers.overlay_spend(self.app.store, providers.refresh(self.app.store)))

    @route("POST", r"/api/routes/reverify")
    def routes_reverify(self, sess):
        """The Re-verify button: probe all routes, and test again those whose last live check failed or expired."""
        self.json(providers.overlay_spend(self.app.store, providers.reverify(self.app.store)))

    @route("GET", r"/api/perplexity-orchestrator/models")
    def perplexity_models(self, sess):
        from . import perplexity_api
        try:
            self.json({"models": perplexity_api.catalog(refresh=self.query.get("refresh") == ["1"])})
        except perplexity_api.ApiError as e:
            self.err(503, str(e))

    @route("POST", r"/api/routes/([\w-]+)/verify")
    def route_verify(self, sess, rid):
        """Owner-triggered: one minimal read-only call to a single CLI route proves sign-in and remaining quota."""
        rec = providers.verify_live(self.app.store, rid)
        self.json({"verification": rec,
                   "routes": providers.overlay_spend(self.app.store, providers.refresh(self.app.store))})

    # ---------- roundtables: drafts, compare, and live broker (gated by owner "Live roundtables" switch) ----------
    @route("GET", r"/api/roundtable/lanes")
    def rt_lanes(self, sess):
        self.json(lanes.discover(self.app.store))

    @route("GET", r"/api/projects/(\w+)/roundtables")
    def rt_list(self, sess, pid):
        self.app.svc.project(pid)
        self.json(roundtable.list_for(self.app.store, pid))

    @route("POST", r"/api/projects/(\w+)/roundtables")
    def rt_save(self, sess, pid):
        self.app.svc.project(pid)
        self.json(roundtable.save(self.app.store, pid, self.body()), 201)

    def _rt(self, rid):
        rec = roundtable.get(self.app.store, rid)
        if not rec:
            raise KeyError("roundtable not found")
        return rec

    @route("GET", r"/api/roundtables/(\w+)")
    def rt_get(self, sess, rid):
        self.json(self._rt(rid))

    @route("POST", r"/api/roundtables/(\w+)/preflight")
    def rt_preflight(self, sess, rid):
        self.json(roundtable.preflight(self.app.store, self._rt(rid)))

    @route("POST", r"/api/roundtables/(\w+)/compare")
    def rt_compare(self, sess, rid):
        rec = self._rt(rid)
        b = self.body()
        out = roundtable_compare.start(self.app.store, self.app.sup, self.app.svc, rec,
                                       confirm=bool(b.get("confirm")))
        code = 202 if out.get("status") == "RUNNING" else (409 if out.get("status") == "BLOCKED" else 200)
        self.json(out, code)

    @route("GET", r"/api/roundtable/live-authorization")
    def rt_live_auth_get(self, sess):
        self.json({"live_authorized": lanes.live_authorized(self.app.store)})

    @route("POST", r"/api/roundtable/live-authorization")
    def rt_live_auth(self, sess):
        lanes.set_live_authorized(self.app.store, bool(self.body().get("enabled")))
        self.json({"live_authorized": lanes.live_authorized(self.app.store)})

    @route("POST", r"/api/roundtables/(\w+)/start")
    def rt_start(self, sess, rid):
        rec = self._rt(rid)
        res = self.app.broker.start(rec, self.app.svc.project(rec["project_id"]))
        if not res["started"]:
            return self.json({"error": "Preflight did not pass.", "block_reasons": res["block_reasons"]}, 409)
        self.json(res, 202)

    @route("POST", r"/api/roundtables/(\w+)/(pause|resume|stop)")
    def rt_control(self, sess, rid, op):
        self._rt(rid)
        self.json(getattr(self.app.broker, op)(rid))

    @route("POST", r"/api/roundtables/(\w+)/research")
    def rt_research(self, sess, rid):
        self._rt(rid)
        self.json(self.app.broker.ask_research(rid, self.body().get("query") or ""), 202)

    @route("GET", r"/api/roundtables/(\w+)/followup")
    def rt_followup(self, sess, rid):
        rec = self._rt(rid)
        refresh = (self.query.get("refresh") or ["0"])[0] == "1"
        self.json(followup.prepare(self.app.store, self.app.sup, self.app.broker, rec,
                                   self.app.svc.project(rec["project_id"]), refresh=refresh))

    @route("POST", r"/api/roundtables/(\w+)/followup")
    def rt_followup_save(self, sess, rid):
        rec = self._rt(rid)
        self.json(followup.complete(self.app.store, self.app.broker, rec, self.app.svc.project(rec["project_id"]),
                                    self.body()))

    @route("GET", r"/api/roundtable/researcher")
    def rt_researcher(self, sess):
        self.json({**researcher.status(), "used_today": researcher.daily_used(self.app.store)})

    @route("GET", r"/api/roundtables")
    def rt_history(self, sess):
        """History of every roundtable across projects (newest first)."""
        rows = self.app.store.q("SELECT r.id, r.project_id, p.name AS project, r.mode, r.objective, r.live_status, "
                                "r.started, r.ended, r.coverage, r.updated, (SELECT COUNT(*) FROM roundtable_events e "
                                "WHERE e.rt_id = r.id AND e.kind IN ('opening','message','closing')) AS messages "
                                "FROM roundtables r JOIN projects p ON p.id = r.project_id ORDER BY r.updated DESC LIMIT 200")
        for r in rows:
            r["coverage"] = json.loads(r["coverage"]) if r["coverage"] else None
        self.json(rows)

    @route("POST", r"/api/projects/(\w+)/conversations/(\w+)/delete")
    def conv_delete(self, sess, pid, cid):
        self.json(deletion.delete_conversation(self.app.store, self.app.svc, pid, cid))

    @route("POST", r"/api/roundtables/(\w+)/delete")
    def rt_delete(self, sess, rid):
        rec = self._rt(rid)
        live = self.app.broker.sessions.get(rid)
        if (rec.get("live_status") in ("RUNNING", "PAUSED")) or (live and live["thread"].is_alive()):
            raise Conflict("stop this session before deleting it")
        self.json(deletion.delete_roundtable(self.app.store, rid))

    @route("GET", r"/api/roundtables/(\w+)/live")
    def rt_live(self, sess, rid):
        self._rt(rid)
        after = int((self.query.get("after") or ["0"])[0])
        self.json({"status": self.app.broker.status(rid), "events": self.app.broker.events(rid, after)})

    @route("GET", r"/api/roundtables/(\w+)/record")
    def rt_record(self, sess, rid):
        self._rt(rid)
        body = redact(json.dumps(self.app.broker.export(rid), indent=1, default=str)).encode()
        self._send(200, body, "application/json", {"Content-Disposition": f'attachment; filename="roundtable-record-{rid}.json"'})

    @route("GET", r"/api/roundtables/(\w+)/export")
    def rt_export(self, sess, rid):
        rec = self._rt(rid)
        packet = roundtable.export_packet(self.app.store, rec, self.app.svc.project(rec["project_id"]))
        self._send(200, redact(json.dumps(packet, indent=1, default=str)).encode(), "application/json",
                   {"Content-Disposition": f'attachment; filename="roundtable-{rid}.json"'})

    @route("GET", r"/api/projects")
    def projects(self, sess):
        self.json(self.app.svc.projects())

    @route("POST", r"/api/projects")
    def project_create(self, sess):
        b = self.body()
        self.json(self.app.svc.create_project(b.get("name", ""), b.get("root", ""), b.get("provider_default"),
                                              bool(b.get("create_missing"))), 201)

    @route("GET", r"/api/fs/dirs")
    def fs_dirs(self, sess):
        self.json(self.app.svc.folder_suggestions((self.query.get("q") or [""])[0]))

    @route("GET", r"/api/projects/(\w+)")
    def project_get(self, sess, pid):
        self.json(self.app.svc.project(pid))

    @route("PATCH", r"/api/projects/(\w+)")
    def project_patch(self, sess, pid):
        self.json(self.app.svc.update_project(pid, self.body()))

    @route("POST", r"/api/projects/(\w+)/archive")
    def project_archive(self, sess, pid):
        self.app.svc.archive_project(pid)
        self.json({"archived": pid, "note": "Project hidden. Files in the project root and stored attachments "
                                            "were not deleted."})

    @route("GET", r"/api/projects/(\w+)/attachments")
    def attachments(self, sess, pid):
        self.json(self.app.svc.attachments(pid))

    @route("GET", r"/api/browser")
    def browser_status(self, sess):
        self.json(self.app.browser.status())

    @route("POST", r"/api/browser/navigate")
    def browser_navigate(self, sess):
        self.json(self.app.browser.cmd("navigate", url=self.body().get("url") or ""))

    @route("POST", r"/api/browser/act")
    def browser_act(self, sess):
        b = self.body(); op = b.get("op")
        if op not in ("click", "scroll", "type", "key", "back", "forward", "reload"):
            raise ValueError("unknown browser action")
        args = {k: b[k] for k in ("x", "y", "dy", "text", "key") if k in b}
        self.json(self.app.browser.cmd(op, **args))

    @route("GET", r"/api/browser/shot")
    def browser_shot(self, sess):
        full = (self.query.get("full") or ["0"])[0] == "1"
        sh = self.app.browser.shot(full)
        self._send(200, sh["png"], "image/png", {"Cache-Control": "no-store",
                                                 "X-Browser-W": str(sh["vw"]), "X-Browser-H": str(sh["vh"])})

    @route("GET", r"/api/browser/text")
    def browser_text(self, sess):
        self.json(self.app.browser.cmd("text"))

    @route("GET", r"/api/browser/links")
    def browser_links(self, sess):
        self.json(self.app.browser.cmd("links"))

    @route("GET", r"/api/browser/drive")
    def browser_drive_status(self, sess):
        self.json(self.app.drive.status())

    @route("POST", r"/api/projects/(\w+)/browser/drive")
    def browser_drive_start(self, sess, pid):
        b = self.body()
        self.json(self.app.drive.start(self.app.svc.project(pid), b.get("provider") or "", b.get("goal") or "",
                                       int(b.get("max_steps") or 6)), 202)

    @route("POST", r"/api/browser/drive/stop")
    def browser_drive_stop(self, sess):
        self.json(self.app.drive.stop())

    @route("POST", r"/api/browser/connect")
    def browser_connect(self, sess):
        self.json(self.app.browser.connect(bool(self.body().get("confirm"))), 202)

    @route("POST", r"/api/browser/stop")
    def browser_stop(self, sess):
        self.app.browser.stop()
        self.json({"stopped": True})

    @route("POST", r"/api/projects/(\w+)/browser/attach")
    def browser_attach(self, sess, pid):
        self.app.svc.project(pid)
        png = self.app.browser.shot_png(False)
        info = self.app.browser.cmd("text")
        host = re.sub(r"^https?://(www\.)?", "", info.get("url") or "page").split("/")[0][:40] or "page"
        stamp = time.strftime("%H%M%S")
        img = self.app.svc.attach(pid, f"browser-{host}-{stamp}.png", png)
        page = f"Page: {info.get('title') or ''}\nURL: {info.get('url') or ''}\n\n{info.get('text') or ''}"
        txt = self.app.svc.attach(pid, f"browser-{host}-{stamp}.md", page.encode("utf-8"))
        self.json({"image_id": img["id"], "text_id": txt["id"], "url": info.get("url"), "title": info.get("title")})

    @route("POST", r"/api/attachments/(\w+)/discard")
    def attachment_discard(self, sess, aid):
        self.json(self.app.svc.discard_unsent(aid))

    @route("GET", r"/api/attachments/(\w+)/image")
    def attachment_image(self, sess, aid):
        try:
            path, mime = self.app.svc.image_file(aid)
        except KeyError:  # not a photo (a text file, or already removed): nothing to show, not an error
            return self._send(204, b"", "text/plain")
        self._send(200, path.read_bytes(), mime, {"Cache-Control": "private, max-age=86400"})

    @route("POST", r"/api/projects/(\w+)/attachments")
    def attach(self, sess, pid):
        n = int(self.headers.get("Content-Length") or 0)
        if n < 0:
            raise ValueError("invalid Content-Length")
        name = urllib.parse.unquote(self.headers.get("X-Filename", "file"))
        if n > MAX_UPLOAD_BYTES:
            self.rfile.read(min(n, MAX_UPLOAD_BYTES + 1))  # drain bounded
            self.app.svc.project(pid)
            return self.json({"name": name, "extract_status": "too_large",
                              "extract_note": "File exceeds the 5 MB limit and was not stored."}, 413)
        self.json(self.app.svc.attach(pid, name, self.rfile.read(n)), 201)

    @route("GET", r"/api/projects/(\w+)/conversations")
    def convs(self, sess, pid):
        self.json(self.app.svc.conversations(pid))

    @route("POST", r"/api/projects/(\w+)/conversations")
    def conv_new(self, sess, pid):
        self.json(self.app.svc.new_conversation(pid, self.body().get("title", "")), 201)

    @route("GET", r"/api/projects/(\w+)/conversations/(\w+)/messages")
    def msgs(self, sess, pid, cid):
        self.json(self.app.svc.messages(pid, cid))

    @route("POST", r"/api/projects/(\w+)/conversations/(\w+)/messages/(\w+)/redo")
    def message_redo(self, sess, pid, cid, mid):
        b = self.body()
        self.json(self.app.svc.redo(pid, cid, mid, b.get("provider") or None, b.get("text")), 202)

    @route("POST", r"/api/projects/(\w+)/conversations/(\w+)/preview")
    def preview(self, sess, pid, cid):
        b = self.body()
        p = self.app.svc.project(pid)
        prov = b.get("provider") or p["provider_default"]
        ctx = self.app.svc.build_context(pid, cid, b.get("text", ""), b.get("attachment_ids", []), prov)
        self.json({"provider": prov, "context": ctx, "chars": len(ctx)})

    @route("POST", r"/api/projects/(\w+)/conversations/(\w+)/messages")
    def send(self, sess, pid, cid):
        b = self.body()
        self.json(self.app.svc.send(pid, cid, b.get("text", ""), b.get("attachment_ids", []), b.get("provider"),
                                    bool(b.get("confirm_switch"))), 202)

    @route("POST", r"/api/projects/(\w+)/conversations/(\w+)/stop")
    def conversation_stop(self, sess, pid, cid):
        self.json(self.app.svc.stop(pid, cid))

    @route("GET", r"/api/projects/(\w+)/artifacts")
    def artifacts(self, sess, pid):
        self.json(self.app.svc.artifacts(pid))

    @route("POST", r"/api/projects/(\w+)/artifacts")
    def artifact_new(self, sess, pid):
        b = self.body()
        self.json(self.app.svc.save_artifact(pid, b.get("kind", "note"), b.get("title", ""), b.get("content", ""),
                                             b.get("source_ref")), 201)

    @route("GET", r"/api/projects/(\w+)/export")
    def export(self, sess, pid):
        svc = self.app.svc
        p = svc.project(pid)
        data = {"project": p, "artifacts": svc.artifacts(pid), "attachments": svc.attachments(pid),
                "conversations": [{"conversation": c, "messages": svc.messages(pid, c["id"])}
                                  for c in svc.conversations(pid)],
                "notebook": svc.notebook(pid), "memory": svc.memory(pid), "exported_at": time.time()}
        body = redact(json.dumps(data, default=str, indent=1)).encode()
        self._send(200, body, "application/json", {
            "Content-Disposition": f'attachment; filename="aesop-{pid}.json"'})

    @route("GET", r"/api/projects/(\w+)/tasks")
    def tasks(self, sess, pid):
        self.app.svc.project(pid)
        self.json(self.app.store.q("SELECT id,provider,state,prompt,error,exit_code,created,started,ended,"
                                   "changed_files,checkpoint FROM tasks WHERE project_id=? AND checkpoint LIKE '%\"mode\": \"agent\"%' "
                                   "ORDER BY created DESC LIMIT 50", (pid,)))

    @route("POST", r"/api/projects/(\w+)/tasks")
    def task_new(self, sess, pid):
        b = self.body()
        p = self.app.svc.project(pid)
        prov = b.get("provider") or p["provider_default"]
        # an explicit provider in the request is the owner's choice; no extra confirmation
        if not (b.get("prompt") or "").strip():
            raise ValueError("task prompt is empty")
        reviewer = b.get("reviewer") or None
        if reviewer and reviewer not in team.reviewers(self.app.store, prov):
            raise ValueError(f"{reviewer} can't review right now; pick another reviewer or none")
        tid = self.app.sup.create(p, prov, b["prompt"].strip(), mode="agent",
                                  timeout=max(30, min(3600, int(b.get("timeout", BUILD_TIMEOUT)))))
        try:
            plan.add_for_task(self.app.store, pid, tid, b["prompt"])
        except ValueError:
            pass  # a full plan never blocks a build
        # every build gets its tests run by Studio afterwards; a reviewer (optional) then sees the results
        team.plan(self.app.store, tid, reviewer)
        team.watch(self.app.store, self.app.sup, self.app.svc, tid)
        self.json(self.app.sup.get(tid), 202)

    @route("GET", r"/api/projects/(\w+)/typing-corpus")
    def typing_corpus(self, sess, pid):
        self.json({"texts": self.app.svc.typing_corpus(pid)})

    @route("GET", r"/api/projects/(\w+)/plan")
    def plan_list(self, sess, pid):
        self.app.svc.project(pid)
        self.json({"items": plan.list_items(self.app.store, self.app.sup, pid),
                   "activity": plan.activity(self.app.store, pid)})

    @route("POST", r"/api/projects/(\w+)/plan")
    def plan_add(self, sess, pid):
        self.app.svc.project(pid)
        self.json(plan.add(self.app.store, pid, self.body().get("content") or ""), 201)

    @route("PATCH", r"/api/projects/(\w+)/plan/(\w+)")
    def plan_update(self, sess, pid, iid):
        self.app.svc.project(pid)
        b = self.body()
        self.json(plan.update(self.app.store, pid, iid, b.get("status"), b.get("content")))

    @route("POST", r"/api/projects/(\w+)/plan/(\w+)/delete")
    def plan_delete(self, sess, pid, iid):
        self.app.svc.project(pid)
        self.json(plan.remove(self.app.store, pid, iid))

    @route("POST", r"/api/projects/(\w+)/plan/clear-done")
    def plan_clear(self, sess, pid):
        self.app.svc.project(pid)
        self.json(plan.clear_done(self.app.store, pid))

    @route("POST", r"/api/projects/(\w+)/plan/draft")
    def plan_draft(self, sess, pid):
        self.json(plan.draft(self.app.store, self.app.sup, self.app.svc, pid), 202)

    # ---- prompt generator (offline scaffolds; optional included-route enhance) ----
    @route("GET", r"/api/prompt-generator/schema")
    def prompt_generator_schema(self, sess):
        self.json(prompt_generator.schema())

    @route("POST", r"/api/prompt-generator")
    def prompt_generator_build_global(self, sess):
        self._prompt_generator_build(None)

    @route("POST", r"/api/projects/(\w+)/prompt-generator")
    def prompt_generator_build(self, sess, pid):
        self.app.svc.project(pid)
        self._prompt_generator_build(pid)

    def _prompt_generator_build(self, pid):
        b = self.body()
        self.json(prompt_generator.generate(
            self.app.store, pid,
            idea=b.get("idea") or "",
            mode=b.get("mode") or "auto",
            target=b.get("target") or "universal",
            language=b.get("language") or "en",
            output_kind=b.get("output_kind") or "ready",
            audience=b.get("audience") or "",
            output_format=b.get("format") or b.get("output_format") or "",
            constraints=b.get("constraints") or "",
            context=b.get("context") or "",
        ), 201)

    @route("POST", r"/api/projects/(\w+)/prompt-generator/enhance")
    def prompt_generator_enhance(self, sess, pid):
        self.app.svc.project(pid)
        b = self.body()
        self.json(prompt_generator.enhance(
            self.app.store, self.app.sup, self.app.svc, pid,
            b.get("prompt") or "", b.get("provider") or None,
        ), 202)

    # ---- reference studies (R.E.A.) ----
    @route("GET", r"/api/study/refs")
    def study_refs(self, sess):
        self.json(study.status(self.app.store))

    @route("POST", r"/api/study/refs")
    def study_ref_add(self, sess):
        b = self.body()
        self.json(study.add_ref(self.app.store, b.get("path") or "", b.get("name") or "", b.get("note") or ""), 201)

    @route("POST", r"/api/study/ack")
    def study_ack(self, sess):
        on = bool(self.body().get("ack"))
        study.set_ack(self.app.store, on)
        self.json({"ack": on})

    @route("POST", r"/api/projects/(\w+)/study")
    def study_start(self, sess, pid):
        b = self.body()
        self.json(study.start(self.app.store, self.app.sup, self.app.svc, pid, b.get("ref_id") or "",
                              b.get("topic") or "", b.get("provider") or None), 202)

    @route("GET", r"/api/projects/(\w+)/studies")
    def study_list(self, sess, pid):
        self.app.svc.project(pid)
        self.json({"studies": study.list_studies(self.app.store, pid, sup=self.app.sup, svc=self.app.svc)})

    @route("GET", r"/api/projects/(\w+)/reviewers")
    def task_reviewers(self, sess, pid):
        p = self.app.svc.project(pid)
        self.json({"builder": p["provider_default"], "reviewers": team.reviewers(self.app.store, p["provider_default"]),
                   "max_rounds": team.MAX_ROUNDS})

    @route("GET", r"/api/tasks/(\w+)/review")
    def task_review(self, sess, tid):
        self._task(tid)
        self.json(team.get(self.app.store, tid) or {"state": "NONE"})

    @route("POST", r"/api/tasks/(\w+)/review")
    def task_review_again(self, sess, tid):
        self._task(tid)
        b = self.body()
        self.json(team.retry(self.app.store, self.app.sup, self.app.svc, tid, b.get("reviewer"), bool(b.get("continue"))), 202)

    @route("POST", r"/api/tasks/(\w+)/review/stop")
    def task_review_stop(self, sess, tid):
        self._task(tid)
        self.json(team.stop(self.app.store, self.app.sup, tid), 202)

    @route("POST", r"/api/tasks/(\w+)/tests")
    def task_tests(self, sess, tid):
        t = self._task(tid)
        if t["state"] != "COMPLETED":
            raise ValueError("tests run on completed builds only")
        threading.Thread(target=self.app.store.background(team.run_tests), args=(self.app.store, self.app.sup, self.app.svc, tid), daemon=True).start()
        self.json({"started": True}, 202)

    @route("POST", r"/api/tasks/(\w+)/tests/stop")
    def task_tests_stop(self, sess, tid):
        self._task(tid)
        self.json(team.stop_tests(self.app.store, tid), 202)

    @route("POST", r"/api/tasks/(\w+)/fixes")
    def task_fixes(self, sess, tid):
        self._task(tid)
        b = self.body()
        picked = b.get("issues")
        self.json(team.send_fixes(self.app.store, self.app.sup, self.app.svc, tid,
                                  [int(x) for x in picked] if isinstance(picked, list) else None, b.get("note") or ""), 202)

    @route("POST", r"/api/tasks/(\w+)/continue")
    def task_continue(self, sess, tid):
        self._task(tid)
        self.json(team.go_on(self.app.store, self.app.sup, self.app.svc, tid), 202)

    @route("POST", r"/api/tasks/(\w+)/accept")
    def task_accept(self, sess, tid):
        self._task(tid)
        self.json(team.accept(self.app.store, self.app.sup, self.app.svc, tid))

    def _task(self, tid):
        t = self.app.sup.get(tid)
        if not t:
            raise KeyError("task not found")
        return t

    @route("GET", r"/api/tasks/(\w+)")
    def task_get(self, sess, tid):
        t = self._task(tid)
        off = int((self.query.get("offset") or ["0"])[0])
        out, new_off = self.app.sup.output(tid, off)
        cp = json.loads(t["checkpoint"] or "{}")
        # Metered API tasks stream answer text; CLI task logs echo prompts and banners and are not the answer.
        self.json({"task": t, "output": out, "offset": new_off,
                   "stream_is_answer": bool(cp.get("model") and "reservation_usd" in cp)})

    @route("POST", r"/api/tasks/(\w+)/cancel")
    def task_cancel(self, sess, tid):
        self._task(tid)
        ok = self.app.sup.cancel(tid)
        self.json({"cancel_signalled": ok, "note": "Local process tree terminated; remote work stop is not provable."})

    @route("POST", r"/api/tasks/(\w+)/save")
    def task_save(self, sess, tid):
        t = self._task(tid)
        cp = json.loads(t["checkpoint"] or "{}")
        content = cp.get("result") or self.app.sup.output(tid)[0]
        content += "\n\nChanged files: " + (t["changed_files"] or "n/a")
        self.json(self.app.svc.save_artifact(t["project_id"], "task_result", f"Task {tid} ({t['state']})",
                                             content, tid), 201)

    @route("GET", r"/api/projects/(\w+)/notebook")
    def notebook(self, sess, pid):
        self.json(self.app.svc.notebook(pid))

    @route("POST", r"/api/projects/(\w+)/notebook/sources")
    def source_new(self, sess, pid):
        b = self.body()
        if b.get("attachment_id"):
            return self.json(self.app.svc.add_local_source(pid, b["attachment_id"]), 201)
        self.json(self.app.svc.add_public_source(pid, b.get("url", "")), 201)

    @route("POST", r"/api/projects/(\w+)/notebook/findings")
    def finding_new(self, sess, pid):
        b = self.body()
        self.json(self.app.svc.add_finding(pid, b.get("claim", ""), b.get("source_id"), b.get("locator", ""),
                                           b.get("limitation", "")), 201)

    # ---------- model-assisted proposals (one provider: the project's route; owner accepts or rejects) ----------
    @route("POST", r"/api/projects/(\w+)/notebook/draft-findings")
    def draft_findings(self, sess, pid):
        b = self.body()
        self.json(derive.draft_findings(self.app.store, self.app.svc, self.app.sup, pid, b.get("source_ids") or [],
                                        b.get("provider"), bool(b.get("confirm_switch"))), 202)

    @route("POST", r"/api/projects/(\w+)/conversations/(\w+)/summarize")
    def summarize(self, sess, pid, cid):
        b = self.body()
        self.json(derive.summarize_conversation(self.app.store, self.app.svc, self.app.sup, pid, cid,
                                                b.get("provider"), bool(b.get("confirm_switch"))), 202)

    @route("GET", r"/api/derivations/(\w+)")
    def derivation(self, sess, did):
        self.json(derive.get(self.app.store, self.app.svc, self.app.sup, did))

    @route("POST", r"/api/projects/(\w+)/notebook/findings/(\w+)/(accept|reject)")
    def finding_decide(self, sess, pid, fid, op):
        self.json(derive.decide_finding(self.app.store, pid, fid, op == "accept"))

    @route("POST", r"/api/projects/(\w+)/memory/(\w+)/(accept|reject)")
    def memory_decide(self, sess, pid, mid, op):
        self.json(derive.decide_memory(self.app.store, pid, mid, op == "accept"))

    @route("GET", r"/api/projects/(\w+)/notebook/export")
    def notebook_export(self, sess, pid):
        md = self.app.svc.export_notebook(pid, (self.query.get("private") or ["0"])[0] == "1")
        self._send(200, md.encode(), "text/markdown; charset=utf-8",
                   {"Content-Disposition": f'attachment; filename="notebook-{pid}.md"'})

    @route("GET", r"/api/projects/(\w+)/search")
    def search(self, sess, pid):
        self.json(self.app.svc.search(pid, (self.query.get("q") or [""])[0][:200]))

    @route("GET", r"/api/projects/(\w+)/memory")
    def memory(self, sess, pid):
        self.json(self.app.svc.memory(pid))

    @route("POST", r"/api/projects/(\w+)/memory")
    def memory_new(self, sess, pid):
        b = self.body()
        self.json(self.app.svc.add_memory(pid, b.get("layer", "authoritative"), b.get("kind", "note"),
                                          b.get("content", ""), b.get("source_ids", [])), 201)

    @route("POST", r"/api/projects/(\w+)/memory/(\w+)/(correct|mark|promote)")
    def memory_op(self, sess, pid, mid, op):
        b = self.body()
        if op == "correct":
            return self.json(self.app.svc.correct_memory(pid, mid, b.get("content", "")))
        if op == "mark":
            self.app.svc.mark_memory(pid, mid, b.get("status", ""))
            return self.json({"ok": True})
        self.json(self.app.svc.promote_memory(pid, mid))

    @route("GET", r"/api/projects/(\w+)/context-packet")
    def packet(self, sess, pid):
        self.json(self.app.svc.context_packet(pid))

    @route("POST", r"/api/repairs/(\w+)/resolve")
    def repair_resolve(self, sess, rid):
        """Owner: uncertain effects were reviewed; releases the project's agent-writer lock held by that task."""
        self.json(self.app.sup.resolve_repair(rid, str(self.body().get("note", ""))))

    @route("POST", r"/api/projects/(\w+)/agent-ack")
    def agent_ack(self, sess, pid):
        """Owner acknowledgement required before agent tasks run in this project (see filesystem_scope)."""
        self.app.svc.project(pid)
        on = bool(self.body().get("ack"))
        self.app.store.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                         (f"agent_ack:{pid}", "on" if on else "off"))
        self.app.store.event("agent_ack", pid, ack=on)
        self.json({"project_id": pid, "agent_ack": on})

    @route("GET", r"/api/projects/(\w+)/agent-ack")
    def agent_ack_get(self, sess, pid):
        self.app.svc.project(pid)
        row = self.app.store.one("SELECT v FROM kv WHERE k=?", (f"agent_ack:{pid}",))
        self.json({"project_id": pid, "agent_ack": bool(row and row["v"] == "on"),
                   "statement": tasks_mod.AGENT_ACK_STATEMENT})

    @route("POST", r"/api/repairs/(\w+)/export")
    def repair_export(self, sess, rid):
        self.json({"packet": str(self.app.sup.export_repair(rid)),
                   "note": "Packet written locally for the Foreman; Studio does not dispatch repairs itself."})

    @route("GET", r"/api/evidence")
    def evidence_get(self, sess):
        self.json(evidence.collect(self.app.store))

    @route("GET", r"/api/cost-plan/overview")
    def cost_plan_overview(self, sess):
        self.json(cost_planner.overview(self.app.store))

    @route("POST", r"/api/cost-plan/estimate")
    def cost_plan_estimate(self, sess):
        self.json(cost_planner.estimate(self.app.store, self.body()))

    @route("GET", r"/api/cost-plan/scenarios")
    def cost_plan_scenarios(self, sess):
        inc = self.query.get("include_archived", [""])[0] in ("1", "true", "yes")
        self.json({"scenarios": cost_planner.list_scenarios(self.app.store, include_archived=inc)})

    @route("POST", r"/api/cost-plan/scenarios")
    def cost_plan_save(self, sess):
        self.json(cost_planner.save_scenario(self.app.store, self.body()), 201)

    @route("POST", r"/api/cost-plan/scenarios/(\w+)/archive")
    def cost_plan_archive(self, sess, sid):
        self.json(cost_planner.archive_scenario(self.app.store, sid))

    @route("POST", r"/api/budget")
    def budget_set(self, sess):
        """Owner spend controls. The mission permit is forced off again at every server start."""
        b = self.body()
        if "runtime_limit_usd" in b:
            ledger.set_runtime_limit(self.app.store, float(b["runtime_limit_usd"] or 0))
        if "mission_permit" in b:
            ledger.set_permit(self.app.store, bool(b["mission_permit"]))
        self.app.store.event("budget_change", None, **{k: b[k] for k in ("runtime_limit_usd", "mission_permit")
                                                        if k in b})
        self.json({"budget": ledger.totals(self.app.store), "routes": providers.cached(self.app.store)})

    @route("POST", r"/api/ledger/(\w+)/resolve")
    def ledger_resolve(self, sess, lid):
        b = self.body()
        ledger.resolve(self.app.store, lid, float(b.get("actual_usd", "nan")), str(b.get("note", "")))
        self.json({"budget": ledger.totals(self.app.store)})

    @route("POST", r"/api/workflow-measure")
    def workflow_measure(self, sess):
        b = self.body()
        rec = {k: b.get(k) for k in ("label", "workflow", "elapsed_s", "manual_steps", "app_switches",
                                     "provider", "persisted", "notes")}
        self.app.store.event("workflow_measure", None, **rec)
        self.json(rec, 201)

    @route("POST", r"/api/backup")
    def do_backup(self, sess):
        out = backup.create_backup(self.app.store, self.app.store.data_dir / "backups")
        self.json({"archive": str(out)}, 201)

    @route("POST", r"/api/backup/verify")
    def backup_verify(self, sess):
        backups = sorted((self.app.store.data_dir / "backups").glob("aesop-backup-*.zip"))
        if not backups:
            raise ValueError("no backup exists yet")
        target = self.app.store.data_dir / "restore-tests" / time.strftime("%Y%m%d-%H%M%S")
        res = backup.restore_backup(backups[-1], target, self.app.store.data_dir)
        self.app.store.event("restore_test", None, ok=res["ok"], archive=backups[-1].name)
        self.json(res)


class PortUnavailableError(RuntimeError):
    pass


class StudioHTTPServer(ThreadingHTTPServer):
    # On Windows SO_REUSEADDR lets a second socket bind a port another program already listens on; requests then land
    # on either server at random (seen 2026-10-26: a stray `python -m http.server 8765` swallowed Studio's requests).
    # Claim the port exclusively so a busy port fails the bind instead.
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(data_dir: str, port: int, tries: int = 1, fallback_ephemeral: bool = False) -> ThreadingHTTPServer:
    """Bind the first free port in [port, port + tries). The data-directory lock is taken first, as before.

    On Windows, advance past both in-use ports and excluded ranges (Hyper-V / HTTP.sys): those fail the
    exclusive bind with WinError 10013 ("access permissions") rather than address-in-use. Attempts never
    exceed TCP port 65535. When fallback_ephemeral is True and every port in the scan window fails, ask
    the OS for any free loopback port (127.0.0.1:0) instead of failing startup.
    """
    app = App(data_dir, port)
    handler = type("BoundHandler", (Handler,), {"app": app})
    errors = []
    start = max(0, int(port))
    stop = min(start + max(1, tries), 65536)
    srv = None
    for p in range(start, stop):
        try:
            srv = StudioHTTPServer((HOST, p), handler)
            break
        except OSError as e:
            errors.append(f"{p}: {e.strerror or e}")
    if srv is None and fallback_ephemeral and start != 0:
        try:
            srv = StudioHTTPServer((HOST, 0), handler)
        except OSError as e:
            errors.append(f"0: {e.strerror or e}")
    if srv is None:
        app._instance_lock.close()
        raise PortUnavailableError("no free loopback port (" + "; ".join(errors) + ")")
    app.port = srv.server_address[1]
    srv.daemon_threads = True
    srv.app = app
    return srv


def note_start(data: Path, store) -> Path:
    """Write server.running, which only a wanted stop removes. When it is still there, the last run ended some other
    way. Windows shutting down normally is one of them, so the words must not claim a crash."""
    running, stamp = data / "server.running", "%Y-%m-%d %H:%M:%S"
    try:
        began = running.read_text(encoding="utf-8").strip()[:40]
        seen = time.strftime(stamp, time.localtime(running.stat().st_mtime))
        went_down = time.time() - awake.uptime() > running.stat().st_mtime
        Handler._log(f"The last run ended without Studio's own stop: started {began}, last seen running {seen}. "
                     + ("The PC itself has been off or restarted since.\n" if went_down else "Windows shutting down or "
                        "restarting, a power loss, a forced close and a crash all look like this.\n"))
        store.event("studio_ended_without_stop", None, started=began, last_seen=seen)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        Handler._log(f"Could not read {running}: {type(e).__name__}\n")
    now = time.strftime(stamp)
    try:
        running.write_text(now, encoding="utf-8")
    except OSError:
        pass  # only a note; it must not stop Studio from starting
    Handler._log(f"Aesop Studio started {now}\n")
    return running


def main(argv=None):
    ap = argparse.ArgumentParser(description="Aesop Studio (loopback only)")
    ap.add_argument("--port", type=int, default=int(os.environ.get("AESOP_PORT", 8765)))
    ap.add_argument("--data", default=os.environ.get("AESOP_DATA",
                                                     str(Path(os.environ.get("LOCALAPPDATA", ".")) / "AesopStudio")))
    ap.add_argument("--port-tries", type=int, default=int(os.environ.get("AESOP_PORT_TRIES", 10)),
                    help="if --port is busy, try this many consecutive ports in total")
    a = ap.parse_args(argv)
    try:
        srv = make_server(a.data, a.port, a.port_tries, fallback_ephemeral=a.port_tries > 1)
    except (InstanceLockError, PortUnavailableError, PermissionError, safety.DataDamagedError) as e:
        print(f"Aesop Studio not started: {e}", file=sys.stderr)
        raise SystemExit(2)
    except (OSError, sqlite3.OperationalError) as e:
        if not disk_full(e):
            raise
        print(f"Aesop Studio not started: the disk that holds {a.data} is full. Free some space, then start it again.",
              file=sys.stderr)
        raise SystemExit(2)
    a.port = srv.app.port
    try:
        faulthandler.enable()  # when Python itself crashes, the log says where
    except (AttributeError, OSError, ValueError, RuntimeError):
        pass  # no usable log to write to
    running = note_start(Path(a.data), srv.app.store)
    # The launchers read these instead of netstat: Windows sometimes hides a listener's owner, and the Store python
    # alias is a launcher stub whose pid is not the server's.
    data_path = Path(a.data)
    pid_file, port_file = data_path / "server.pid", data_path / "server.port"
    link_file, relogin_file = data_path / "launch-link.txt", data_path / "relogin.request"
    # Clear any stale relogin.request before writing launch-link.txt so relogin_watch cannot invalidate the fresh code.
    relogin_file.unlink(missing_ok=True)
    pid_file.write_text(str(os.getpid()), encoding="utf-8")
    port_file.write_text(str(a.port), encoding="utf-8")
    url = f"http://127.0.0.1:{a.port}/login?code={srv.app.login_code}"
    link_file.write_text(url, encoding="utf-8")
    print(f"Aesop Studio listening on http://127.0.0.1:{a.port} (loopback only)")
    print(f"One-time launch link written to {link_file}")

    awake.log = Handler._log

    def relogin_watch():
        noted, asleep = time.monotonic(), awake.uptime() - awake.now()
        wanted = False
        while True:
            time.sleep(0.5)
            if time.monotonic() - noted > 60:
                noted = time.monotonic()
                try:
                    os.utime(running)  # tells the next run how long this one lived
                except OSError:
                    pass
                slept, asleep = awake.uptime() - awake.now() - asleep, awake.uptime() - awake.now()
                if slept > 60:
                    Handler._log(f"The PC slept for about {round(slept / 60)} min and is awake again since "
                                 f"{time.strftime('%Y-%m-%d %H:%M')}\n")
            if relogin_file.exists():
                try:
                    relogin_file.unlink()
                except OSError:
                    continue
                wanted = True
            if wanted:
                try:
                    srv.app.login_code = srv.app.sessions.issue_link(lambda code: atomic_write(
                        link_file, f"http://127.0.0.1:{a.port}/login?code={code}".encode()))
                    wanted = False
                except OSError:
                    pass  # a full disk: the watcher goes on and writes it once there is room

    def reverify_watch():
        while True:
            try:
                providers.reverify_once(srv.app.store)
            except Exception as e:  # noqa: BLE001 - never let a provider hiccup stop the watcher
                print(f"background verification pass failed: {type(e).__name__}")
            time.sleep(600)

    def copy_watch():
        while True:
            try:
                safety.daily_copy(srv.app.store.data_dir)
            except Exception as e:  # noqa: BLE001 - a full disk must not end the watcher; the log says why
                Handler._log(f"The daily copy of the database was not made: {type(e).__name__}: {redact(str(e))}\n")
            time.sleep(3600)

    threading.Thread(target=srv.app.store.background(srv.app.sup.note_changes), args=(srv.app.reconciled,), daemon=True).start()
    threading.Thread(target=relogin_watch, daemon=True).start()
    threading.Thread(target=copy_watch, daemon=True).start()
    threading.Thread(target=reverify_watch, daemon=True).start()
    if srv.app.reconciled:
        print(f"Reconciled {len(srv.app.reconciled)} unfinished task(s) from the previous run.")
    try:
        srv.serve_forever()
        running.unlink(missing_ok=True)
    except KeyboardInterrupt:
        running.unlink(missing_ok=True)
        srv.app.browser.stop()
    finally:
        for f in (link_file, pid_file, port_file, relogin_file):
            f.unlink(missing_ok=True)


if __name__ == "__main__":
    main()
