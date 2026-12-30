"""Supervised execution of official provider runtimes with a persisted state machine.

CREATED -> RESERVED -> STARTING -> RUNNING -> COMPLETED | FAILED | CANCELLED | INTERRUPTED
| BLOCKED_OWNER | EFFECT_UNKNOWN

Crash-safety rules used throughout:
- a ledger reservation is always settled *before* its task is marked terminal, so a crash leaves the task
  non-terminal and the next reconcile() settles it (settling is idempotent);
- reconcile() also sweeps reservations whose task is terminal or missing, so no reservation is orphaned;
- every worker thread ends in a terminal state, even on unexpected exceptions.
"""
from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import shutil
import sqlite3
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import awake, ledger, locks, openai_api, perplexity_api, providers, winjob
from .security import log, redact, validate_root
from .store import Store, disk_full, new_id

TERMINAL = {"COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED", "BLOCKED_OWNER", "EFFECT_UNKNOWN"}
MAX_OUTPUT_BYTES = 2 * 1024 * 1024  # production full-reply capture ceiling (was 512 KiB; issue #8)
_TRUNCATED_SUFFIX = "\n[output truncated at limit]\n"
READ_CHUNK = 64 * 1024
DEFAULT_TIMEOUT = 15 * 60
BUILD_TIMEOUT = 60 * 60  # a real build ran into 15 minutes while it was still working; the owner can cancel at any time
# Past these a list of changed files is incomplete, and then Accept can't save the work. They only stop a runaway.
SNAPSHOT_LIMIT = 200_000
SNAPSHOT_SECONDS = 60
TAIL_CHARS = 32 * 1024  # the end of a longer output, where a CLI says why it failed
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".aesop"}
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)
CHAT_DIR_PREFIX = "aesop-chat-"
OPEN_REPAIR_STATES = ("OPEN_FOREMAN", "EXPORTED_FOR_FOREMAN")
# Read-only chat turns on these plan-quota routes are retried once on a transient provider/network error.
SEPARATE_STDERR_ROUTES = {"claude"}


def _err_tail(out_path: str, n: int = 300) -> str:
    """Last diagnostic line(s) a CLI wrote to stderr (redacted, bounded)."""
    try:
        with open(out_path + ".err", "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 8192))
            text = f.read().decode("utf-8", "replace")
    except OSError:
        return ""
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    return redact(" | ".join(lines[-3:]))[-n:]


def _cap_output(text: str) -> tuple[str, bool]:
    """Cap saved reply text at the production ceiling, marking truncation explicitly.

    Returns (capped_text, truncated). The persisted marker keeps a clipped reply from ever
    presenting as complete in checkpoint results, exports, or comparison snapshots (issue #8).
    """
    if len(text) <= MAX_OUTPUT_BYTES:
        return text, False
    return text[:MAX_OUTPUT_BYTES] + _TRUNCATED_SUFFIX, True


def _log_from(out_path: str, offset: int, limit: int = MAX_OUTPUT_BYTES) -> str:
    """Bytes written to the append-only task log from *offset* (already redacted by _RedactingLog).

    When the read window cuts across the production ceiling, the explicit truncation marker is
    appended so pollers never mistake a clipped stream for a complete reply.
    """
    try:
        with open(out_path, "rb") as f:
            f.seek(max(0, int(offset)))
            text = f.read(max(0, int(limit))).decode("utf-8", errors="replace")
            size = os.path.getsize(out_path)
    except OSError:
        return ""
    if size > max(0, int(offset)) + max(0, int(limit)) and text and not text.endswith("[output truncated at limit]"):
        text += _TRUNCATED_SUFFIX
    return text


def _codex_err_text(text: str, n: int = 300) -> str:
    """Extract failure reason from Codex JSON/plain text (redacted, bounded)."""
    last_turn_failed = None
    last_error = None
    last_plain_error = None
    for line in (text or "").splitlines():
        line = line.strip()
        if not line:
            continue
        if line.startswith("ERROR:"):
            msg = line[len("ERROR:"):].strip()
            if msg:
                last_plain_error = msg
            continue
        if line.lower().startswith(("warning:", "hook:")):
            continue
        try:
            ev = json.loads(line)
        except (json.JSONDecodeError, ValueError):
            start = line.find("{")
            end = line.rfind("}")
            if start != -1 and end > start:
                try:
                    ev = json.loads(line[start:end + 1])
                except (json.JSONDecodeError, ValueError):
                    continue
            else:
                continue
        if not isinstance(ev, dict):
            continue
        etype = ev.get("type")
        if etype == "turn.failed":
            err = ev.get("error")
            msg = None
            if isinstance(err, dict):
                m = err.get("message") or err.get("detail")
                if isinstance(m, str) and m.strip():
                    msg = m.strip()
            elif isinstance(err, str) and err.strip():
                msg = err.strip()
            if not msg:
                m = ev.get("message")
                if isinstance(m, str) and m.strip():
                    msg = m.strip()
            if msg:
                last_turn_failed = msg
        elif etype == "error":
            msg = None
            m = ev.get("message")
            if isinstance(m, str) and m.strip():
                msg = m.strip()
            if not msg:
                err = ev.get("error")
                if isinstance(err, dict):
                    m = err.get("message") or err.get("detail")
                    if isinstance(m, str) and m.strip():
                        msg = m.strip()
                elif isinstance(err, str) and err.strip():
                    msg = err.strip()
            if msg:
                last_error = msg
    raw = last_turn_failed or last_error or last_plain_error
    if not raw:
        return ""
    return redact(raw)[:n]


def _codex_err(out_path: str, n: int = 300) -> str:
    """Extract failure reason from Codex output in out_path (redacted, bounded)."""
    try:
        with open(out_path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return ""
    return _codex_err_text(text, n)


IMAGE_TOKEN_BOUND = 2_000
READ_TOOL_IMAGE_ROUTES = {"claude"}  # Claude Code opens staged photos with its Read tool


def _stage_images(cwd: str, images: list[str]) -> list[str]:
    """Copy the message's photos into the task's own folder; returns paths relative to it."""
    import shutil
    from .security import image_kind
    dest = Path(cwd) / "images"
    dest.mkdir(exist_ok=True)
    out = []
    for i, src in enumerate(images, 1):
        data = Path(src).read_bytes()
        kind = image_kind(data) or "png"
        name = f"photo{i}.{'jpg' if kind == 'jpeg' else kind}"
        shutil.copyfile(src, dest / name)
        out.append(f"images/{name}")
    return out


def _data_urls(images: list[str]) -> list[str]:
    import base64
    from .security import IMAGE_MIMES, image_kind
    out = []
    for src in images:
        data = Path(src).read_bytes()
        out.append(f"data:{IMAGE_MIMES[image_kind(data) or 'png']};base64," + base64.b64encode(data).decode("ascii"))
    return out


RETRY_ROUTES = {"cursor", "antigravity", "claude", "codex"}
TRANSIENT_MARKERS = ("429", "rate limit", "rate_limit", "overloaded", "503", "502", "504", "econnreset",
                     "etimedout", "socket hang up", "fetch failed", "network error", "temporarily unavailable",
                     "service unavailable", "bad gateway", "connection reset", "try again")
AGENT_ACK_STATEMENT = ("Agent tasks run the provider's official CLI as your Windows user. The project folder is its "
                       "working directory, not a sandbox: it can read files outside the folder that you can read. "
                       "Studio records the files it changed inside the folder.")


# No command line can hold a null character, and no pipe or database half a character; one of them fails the whole prompt.
_UNSENDABLE = re.compile("[\0\ud800-\udfff]")


def _is_link(path: str) -> bool:
    """Symlinks and Windows junctions/reparse points are never followed."""
    try:
        if os.path.islink(path) or (hasattr(os.path, "isjunction") and os.path.isjunction(path)):
            return True
        st = os.lstat(path)
        return bool(getattr(st, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))
    except OSError:
        return True


def snapshot(root: str) -> tuple[dict[str, str], bool]:
    """Bounded, deterministic mtime+size+executable fingerprint of a project root. Returns (entries, truncated)."""
    out: dict[str, str] = {}
    deadline = time.monotonic() + SNAPSHOT_SECONDS
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for d in [d for d in dirnames if _is_link(os.path.join(dirpath, d))]:  # listed itself, but never followed
            dirnames.remove(d)
            p = os.path.join(dirpath, d)
            try:
                out[os.path.relpath(p, root)] = "link:" + os.readlink(p)
            except OSError:
                out[os.path.relpath(p, root)] = "link:"
        for f in sorted(filenames):
            p = os.path.join(dirpath, f)
            try:
                st = os.stat(p, follow_symlinks=False)
            except OSError:
                continue
            # git records the executable permission, and changing it leaves time and size alone; Windows has none
            program = ":program" if os.name != "nt" and st.st_mode & 0o100 else ""
            out[os.path.relpath(p, root)] = f"{st.st_mtime_ns}:{st.st_size}{program}"
            if len(out) >= SNAPSHOT_LIMIT:
                return out, True
        if time.monotonic() > deadline:
            return out, True
    return out, False


def diff_snapshots(before: dict, after: dict, truncated: bool = False) -> dict:
    """When either snapshot was truncated, only files both sides saw are compared (no false adds/removes)."""
    if truncated:
        shared = set(before) & set(after)
        return {"added": [], "removed": [], "modified": sorted(k for k in shared if before[k] != after[k]),
                "incomplete": True}
    return {"added": sorted(set(after) - set(before)),
            "removed": sorted(set(before) - set(after)),
            "modified": sorted(k for k in set(before) & set(after) if before[k] != after[k])}


def kill_tree(pid: int) -> bool:
    """Terminate only the owned process tree by PID (never by image name)."""
    if os.name == "nt":
        try:
            r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=30,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return r.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    try:
        os.killpg(pid, 9)
        return True
    except OSError:
        return False


def pid_alive(pid: int) -> bool:
    if os.name == "nt":
        return winjob.process_running(pid) is not False  # A failed check cannot establish absence.
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _same_process(pid: int, identity: str | None) -> bool:
    """False only when the PID is free or provably belongs to a process that started at another time."""
    if not pid_alive(pid):
        return False
    now = winjob.process_identity(pid) if identity else None
    return not now or now == identity


def remove_tree(path, tries: int = 6) -> bool:
    """Delete a folder that Studio made, also where Windows refuses: read-only files (git makes them) and files that a
    process which just ended still holds. Links inside are removed, never followed. False when something is left."""
    def unlock(func, p, _err):
        try:
            os.chmod(p, stat.S_IRWXU)
            func(p)
        except OSError:
            pass  # still in use; the next try gets it
    for attempt in range(tries):
        shutil.rmtree(path, onerror=unlock)
        if not os.path.lexists(path):
            return True
        time.sleep(0.04 * (attempt + 1))
    return False


def _remove_chat_dir(cwd: str | None) -> None:
    """Delete a per-request chat sandbox — only ever a directory we created under the temp dir."""
    if not cwd:
        return
    p = Path(cwd).resolve()
    tmp = Path(tempfile.gettempdir()).resolve()
    if not p.name.startswith(CHAT_DIR_PREFIX):
        return
    try:
        p.relative_to(tmp)
    except ValueError:
        return
    remove_tree(p)


def later_build(store: Store, t: dict) -> bool:
    """Whether another build has worked in the project since this one."""
    return bool(store.one("SELECT id FROM tasks WHERE project_id=? AND created>? AND started IS NOT NULL AND checkpoint "
                          "LIKE '%\"mode\": \"agent\"%'", (t["project_id"], t["created"])))


class _RedactingLog:
    """Streams text to the task log with redaction over whole spans and a hard byte cap.

    Text arrives in fragments (API deltas, pipe chunks), so a secret can be split across several of them. The
    buffer is redacted as a whole and only its settled prefix (up to whitespace at least HOLD characters before
    the end) is written; the tail stays buffered until more text arrives or the stream ends. A buffer that
    grows past MAX_BUF without a safe boundary is redacted and flushed anyway (bounded memory).
    """
    HOLD = 160
    MAX_BUF = 64 * 1024

    def __init__(self, path: str, max_bytes: int = MAX_OUTPUT_BYTES, *, append: bool = False):
        # Append across model-fallback attempts so Terminal/chat poll offsets stay valid.
        size = os.path.getsize(path) if append and os.path.exists(path) else 0
        self.f = open(path, "a" if append else "w", encoding="utf-8")
        self.buf = ""
        self.left = max(0, max_bytes - size)
        self.truncated = False

    def _emit(self, text: str) -> None:
        if self.left <= 0:
            self.truncated = True
            return
        data = text.encode("utf-8")
        if len(data) > self.left:
            text = data[:self.left].decode("utf-8", errors="ignore")
            self.truncated = True
        try:
            self.f.write(text)
            self.f.flush()
        except OSError:  # a full disk: the program goes on, and what it says last is kept like that of a long output
            self.left, self.truncated = 0, True
            return
        self.left -= len(text.encode("utf-8"))

    def write(self, delta: str) -> None:
        if self.left <= 0:
            self.truncated = True
            return
        self.buf += delta
        if len(self.buf) < 2 * self.HOLD:
            return
        red = redact(self.buf)
        limit = len(red) - self.HOLD
        cut = max(red.rfind(" ", 0, limit), red.rfind("\n", 0, limit))
        if cut <= 0:
            if len(self.buf) < self.MAX_BUF:
                return  # no safe boundary yet (e.g. one long token): keep buffering, bounded
            cut = limit
        self._emit(red[:cut])
        self.buf = red[cut:]

    def close(self) -> None:
        if self.buf:
            self._emit(redact(self.buf))
            self.buf = ""
        try:
            with self.f:
                if self.truncated:
                    self.f.write("\n[output truncated at limit]\n")
        except OSError:
            self.truncated = True


class Supervisor:
    def __init__(self, store: Store):
        self.store = store
        self.procs: dict[str, subprocess.Popen] = {}
        self.jobs: dict[str, object] = {}
        self.api_cancel: dict[str, threading.Event] = {}
        self.cancel_flags: set[str] = set()
        self.saving: set[str] = set()  # projects whose accepted work is being committed; changed inside store.tx()
        self.retry_successors: dict[str, str] = {}  # original task id -> its automatic retry, so Stop reaches both
        self.lock = locks.Lock()

    # ---- state ----
    def _set(self, task_id: str, state: str, **fields) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        sql = f"UPDATE tasks SET state=?{', ' + cols if cols else ''} WHERE id=?"
        self.store.x(sql, (state, *fields.values(), task_id))
        t = self.store.one("SELECT project_id FROM tasks WHERE id=?", (task_id,))
        self.store.event("task_state", t and t["project_id"], task_id=task_id, state=state)

    def _end(self, tid: str, state: str, lid: str | None, billed, **fields) -> None:
        """Settle first, then go terminal: a crash between the two is repaired by reconcile()."""
        if lid:
            ledger.settle(self.store, lid, billed)
        self._set(tid, state, ended=time.time(), **fields)
        if state not in ("COMPLETED", "CANCELLED"):  # the page's request was answered long ago, so nothing else says it
            log(f"task {tid} ({(self.get(tid) or {}).get('provider')}) ended {state}: {str(fields.get('error') or '')[:300]}")

    def final(self, task_id: str) -> dict | None:
        """The task that finally answers a request: follows an automatic transient-error retry (at most 2 hops)."""
        t = self.get(task_id)
        for _ in range(2):
            nxt = json.loads((t or {}).get("checkpoint") or "{}").get("retried_as") if t else None
            if not nxt:
                break
            t = self.get(nxt) or t
        return t

    def _maybe_retry(self, tid: str, route_id: str, mode: str, state: str, cp: dict, output_tail: str) -> str | None:
        if mode != "chat" or state != "FAILED" or route_id not in RETRY_ROUTES or cp.get("retry_of"):
            return None
        if tid in self.cancel_flags or tid + ":timeout" in self.cancel_flags:
            return None
        # Only skip after a completed in-task quota-fallback pass (every eligible model tried).
        # A single-model non-quota transient (e.g. 503) must still get the usual one retry.
        if route_id in providers.MODEL_PREFERENCES and cp.get("quota_pass_complete"):
            return None
        low = output_tail.lower()
        if not any(m in low for m in TRANSIENT_MARKERS):
            return None
        t = self.get(tid)
        proj = self.store.one("SELECT * FROM projects WHERE id=?", (t["project_id"],))
        if not proj:
            return None
        time.sleep(2)  # brief back-off before the single retry
        if tid in self.cancel_flags or tid + ":timeout" in self.cancel_flags:
            return None  # Stop landed during the back-off: do not start the successor at all
        try:
            new = self.create(dict(proj), route_id, t["prompt"], mode="chat", timeout=cp.get("timeout") or DEFAULT_TIMEOUT,
                              images=cp.get("images"))
        except sqlite3.OperationalError as e:
            if not disk_full(e):
                raise
            return None  # no room for a second try: the first one ends with its own reason
        # Publish the successor, then re-read the flag; cancel() sets the flag, then reads the successor. Whichever
        # side runs second sees the other, so a Stop during creation can never leave the retry running.
        with self.lock:
            self.retry_successors[tid] = new
        if tid in self.cancel_flags:
            self.cancel(new)
        self.store.x("UPDATE tasks SET checkpoint=json_set(COALESCE(checkpoint,'{}'),'$.retry_of',?) WHERE id=?", (tid, new))
        self.store.event("task_retry", t["project_id"], task_id=tid, retry_task_id=new, route=route_id)
        return new

    def _chat_models(self, route_id: str, mode: str, requested: str | None) -> list[str | None]:
        """Ordered models for one chat send; non-preference routes keep a single requested/default slot."""
        if mode != "chat" or route_id not in providers.MODEL_PREFERENCES:
            return [requested]
        return providers.available_models(self.store, route_id, requested)

    def _record_send_verification(self, route_id: str, *, ok: bool, detail: str, complete: bool = False) -> dict | None:
        """Keep verify:{route} + routes blob aligned with verify_live after a chat send."""
        if route_id not in providers.LIVE_VERIFY_ROUTES:
            return None
        at = round(time.time(), 3)
        rec = {"at": at, "ok": ok, "detail": detail[:200], "latency_s": None, "source": "task"}
        if route_id in providers.MODEL_PREFERENCES:
            rec.update(providers._model_state(self.store, route_id))
            if ok:
                rec["state"] = "READY_INCLUDED"
            elif complete:
                rec["state"] = ("UNAVAILABLE" if not providers.available_models(self.store, route_id)
                                else "UNVERIFIED")
            else:
                rec["state"] = "UNVERIFIED"
        self.store.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                     (f"verify:{route_id}", json.dumps(rec)))
        path = '$."' + route_id + '"'
        evidence = f"live verification {providers._day_time(at)}: {detail[:120]}"
        if ok:
            # Refresh an already-ready card without touching install/auth parking.
            self.store.x("UPDATE kv SET v=json_set(v, ?, ?, ?, ?, ?, ?, ?, ?) WHERE k='routes' "
                         "AND json_extract(v, ?)='READY_INCLUDED'",
                         (path + ".last_verified_at", at, path + ".verified_at", at,
                          path + ".verify_expires_at", at + providers.VERIFY_MAX_AGE_S,
                          path + ".evidence", evidence, path + ".state"))
            # A concurrent send may have parked UNAVAILABLE after exhausting the catalog; a later
            # success must restore readiness (never clear install/login blocks).
            if route_id in providers.MODEL_PREFERENCES:
                self.store.x(
                    "UPDATE kv SET v=json_set(v, ?, 'READY_INCLUDED', ?, null, ?, ?, ?, ?, ?, ?, ?, ?) "
                    "WHERE k='routes' AND json_extract(v, ?)='UNAVAILABLE' "
                    "AND json_extract(v, ?)=1 "
                    "AND COALESCE(json_extract(v, ?), '') NOT IN ('install', 'login')",
                    (path + ".state", path + ".next_step",
                     path + ".last_verified_at", at, path + ".verified_at", at,
                     path + ".verify_expires_at", at + providers.VERIFY_MAX_AGE_S,
                     path + ".evidence", evidence,
                     path + ".state", path + ".installed", path + ".next_step"))
        elif rec.get("state") == "UNAVAILABLE":
            self.store.x("UPDATE kv SET v=json_set(v, ?, ?, ?, ?, ?, ?, ?, ?) WHERE k='routes'",
                         (path + ".state", "UNAVAILABLE", path + ".next_step", "verify",
                          path + ".evidence", (f"last live send failed: {detail}")[:300],
                          path + ".last_verified_at", at))
        return rec

    def get(self, task_id: str) -> dict | None:
        return self.store.one("SELECT * FROM tasks WHERE id=?", (task_id,))

    def _busy(self, c, project_id: str):
        """One agent writer per project. An EFFECT_UNKNOWN agent task with an unresolved repair still blocks:
        its process may survive, so a second writer could collide with it until the owner resolves the repair."""
        return c.execute(
            "SELECT id FROM tasks WHERE project_id=? AND checkpoint LIKE '%\"mode\": \"agent\"%' AND ("
            "state IN ('CREATED','RESERVED','STARTING','RUNNING') OR (state='EFFECT_UNKNOWN' AND id IN ("
            f"SELECT task_id FROM repairs WHERE status IN ({','.join('?' * len(OPEN_REPAIR_STATES))}))))",
            (project_id, *OPEN_REPAIR_STATES)).fetchone()

    # ---- lifecycle ----
    def create(self, project: dict, route_id: str, prompt: str, mode: str = "agent",
               timeout: int = DEFAULT_TIMEOUT, images: list[str] | None = None, research: dict | None = None,
               study: dict | None = None, continues: str | None = None) -> str:
        """mode: "agent" (writes in the project root), "chat" (temp sandbox), or "study" (read-only reference study in
        Studio's own studies/ folder with the R.E.A. MCP server attached; never counts as the project's writer).
        continues: the build that this one finishes. Its changes count from where that one began."""
        if mode == "agent":
            root = validate_root(project["root"], self.store.data_dir)
            saved = self.store.one("SELECT root FROM projects WHERE id=? AND archived=0", (project["id"],))
            if not saved or Path(saved["root"]) != root:
                raise PermissionError("This workspace does not match the project")
        prompt = _UNSENDABLE.sub("\ufffd", prompt)
        route = providers.recheck_sign_in(self.store, route_id)
        tid = new_id("task")
        now = time.time()
        out_path = str(self.store.data_dir / "task-output" / f"{tid}.log")
        with self.store.tx() as c:  # busy check + insert are atomic
            busy = mode == "agent" and (self._busy(c, project["id"])
                                        or project["id"] in self.saving and ("saving accepted work",))
            c.execute("INSERT INTO tasks(id,project_id,provider,prompt,state,cwd,output_path,created,checkpoint) "
                      "VALUES(?,?,?,?,?,?,?,?,?)",
                      (tid, project["id"], route_id, prompt, "CREATED", project["root"] if mode == "agent" else None,
                       out_path, now, json.dumps({"mode": mode, "timeout": timeout,
                                                  **({"images": images} if images else {}),
                                                  **({"study": study} if study else {}),
                                                  **({"continues": continues} if continues else {})})))
        try:
            return self._begin(tid, project, route_id, route, prompt, out_path, mode, timeout, images, research, study,
                               continues, busy)
        except sqlite3.OperationalError:  # nothing was started: end it as soon as it can be written down
            threading.Thread(target=self.store.background(self._give_up), args=(tid,), daemon=True).start()
            raise

    def _give_up(self, tid: str) -> None:
        for row in self.store.q("SELECT id FROM ledger WHERE task_ref=? AND status='reserved'", (tid,)):
            ledger.settle(self.store, row["id"], 0)
        t = self.get(tid)
        if t and t["state"] not in TERMINAL:
            if json.loads(t["checkpoint"] or "{}").get("mode") != "agent":
                _remove_chat_dir(t["cwd"])
            self._end(tid, "FAILED", None, 0, error="Studio could not write to its disk, so this was not started. "
                                                    "Free some space, then try again.")

    def _begin(self, tid, project, route_id, route, prompt, out_path, mode, timeout, images, research, study, continues,
               busy) -> str:
        self.store.event("task_state", project["id"], task_id=tid, state="CREATED", mode=mode)
        if busy:
            self._end(tid, "BLOCKED_OWNER", None, None,
                      error=f"one agent writer per project: {busy[0]} is still active or awaiting repair review")
            return tid
        if not route or not providers.usable(route, mode):
            self._end(tid, "BLOCKED_OWNER", None, None,
                      error=providers.why_not(route, route_id, mode))
            return tid
        if mode == "agent":
            ack = self.store.one("SELECT v FROM kv WHERE k=?", (f"agent_ack:{project['id']}",))
            if not (ack and ack["v"] == "on"):
                self._end(tid, "BLOCKED_OWNER", None, None,
                          error="acknowledge how agent tasks run before starting one: " + AGENT_ACK_STATEMENT)
                return tid
        if route.get("transport") == "research":
            return self._start_research(tid, route_id, route, research or {"question": prompt}, out_path)
        if route["billing_basis"] == "metered":
            return self._start_api(tid, project, route_id, route, prompt, out_path, timeout, images)
        try:
            lid = ledger.reserve(self.store, route["provider"], route_id, route["billing_basis"], None, task_ref=tid)
        except ledger.BudgetError as e:
            self._end(tid, "BLOCKED_OWNER", None, None, error=str(e))
            return tid
        try:
            if mode == "agent":
                cwd = project["root"]
                before, truncated = self._before(continues) or snapshot(cwd)
                Path(out_path + ".before.json").write_text(json.dumps({"entries": before, "truncated": truncated}),
                                                           encoding="utf-8")
            elif mode == "study":  # Studio's own folder for this study (holds mcp.json); the project is untouched
                cwd, before, truncated = str(Path((study or {})["folder"])), {}, False
                Path(cwd).mkdir(parents=True, exist_ok=True)
            else:  # created lazily: only requests that will really launch a CLI get a sandbox directory
                cwd, before, truncated = tempfile.mkdtemp(prefix=CHAT_DIR_PREFIX), {}, False
            cp = {"mode": mode, "timeout": timeout, "ledger_id": lid, "before_count": len(before),
                  "snapshot_truncated": truncated, **({"images": images} if images else {}),
                  **({"study": study} if study else {}), **({"continues": continues} if continues else {})}
            self._set(tid, "RESERVED", checkpoint=json.dumps(cp), cwd=cwd)
        except Exception as e:  # noqa: BLE001 - nothing was dispatched: release the reservation
            self._end(tid, "FAILED", lid, 0, error=f"could not prepare the task: {type(e).__name__}: {str(e)[:200]}")
            return tid
        threading.Thread(target=self.store.background(self._awake), args=(self._run, tid, route_id, mode, cwd, prompt, out_path, timeout, lid,
                                                 project.get("model"), images, study), daemon=True).start()
        return tid

    @staticmethod
    def _awake(work, *args) -> None:
        with awake.holding():
            work(*args)

    def _before(self, tid: str | None) -> tuple[dict, bool] | None:
        """How the project looked when that build began, or None."""
        t = self.get(tid) if tid else None
        try:
            saved = json.loads(Path(t["output_path"] + ".before.json").read_text(encoding="utf-8"))
            return saved["entries"], bool(saved.get("truncated"))
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def drop_snapshots(self) -> None:
        """Remove how projects looked before builds, except where a build still runs or can still be continued: over a
        megabyte for each build in a project with many files."""
        for f in (self.store.data_dir / "task-output").glob("*.log.before.json"):
            t = self.get(f.name.removesuffix(".log.before.json"))
            if not t or t["state"] not in TERMINAL:
                continue
            if t["state"] in ("FAILED", "INTERRUPTED") and not json.loads(t["checkpoint"] or "{}").get("continued_as") \
                    and not later_build(self.store, t):
                continue
            try:
                f.unlink()
            except OSError:
                pass  # the next build or start tries again

    def note_changes(self, outcomes: list[dict]) -> None:
        """After a restart: what an interrupted build had changed by then, so that the owner can see it."""
        for tid in [o["task_id"] for o in outcomes if o.get("to") == "INTERRUPTED" and "task_id" in o]:
            t = self.get(tid)
            before = self._before(tid)
            if before and t["cwd"] and not t["changed_files"] and Path(t["cwd"]).is_dir():
                after, cut = snapshot(t["cwd"])
                self.store.x("UPDATE tasks SET changed_files=? WHERE id=? AND changed_files IS NULL",
                             (json.dumps(diff_snapshots(before[0], after, before[1] or cut)), tid))
        self.drop_snapshots()

    # ---- research API route (Firecrawl): one bounded HTTPS call, no subprocess ----
    def _start_research(self, tid, route_id, route, payload, out_path) -> str:
        from . import research_routes
        try:
            lid = ledger.reserve(self.store, route["provider"], route_id, route["billing_basis"], None, task_ref=tid,
                                 price_source="Firecrawl plan credits")
        except ledger.BudgetError as e:
            self._end(tid, "BLOCKED_OWNER", None, None, error=str(e))
            return tid
        self._set(tid, "RUNNING", started=time.time(), checkpoint=json.dumps({"mode": "chat", "ledger_id": lid}),
                  argv_meta=json.dumps({"endpoint": route.get("executable"), "transport": "research"}))

        def go():
            try:
                out = research_routes.run(route_id, payload)
            except Exception as e:  # noqa: BLE001
                msg = redact(f"{type(e).__name__}: {e}")[:400]
                if str(e).startswith(("HTTP 401", "HTTP 403")):  # the key itself was refused: stop offering the route
                    research_routes.mark_rejected(route_id)
                    try:
                        providers.refresh(self.store)
                    except Exception:  # noqa: BLE001 - the refresh is a courtesy; the failure is still recorded
                        pass
                    msg = (f"{providers.display_name(route_id)} rejected the API key (invalid or inactive). "
                           f"{research_routes.key_problem(route_id) or ''} Nothing was charged.").strip()
                return self._end(tid, "FAILED", lid, 0, error=msg)
            text, text_truncated = _cap_output(out["text"])
            Path(out_path).parent.mkdir(parents=True, exist_ok=True)
            Path(out_path).write_text(text, encoding="utf-8")
            cp = {"mode": "chat", "ledger_id": lid, "result": text, "latency_s": out.get("latency_s"),
                  "credits_estimate": out.get("credits"), **({"output_truncated": True} if text_truncated else {})}
            self._end(tid, "COMPLETED", lid, 0.0, exit_code=0, checkpoint=json.dumps(cp))

        threading.Thread(target=self.store.background(self._awake), args=(go,), daemon=True).start()
        return tid

    # ---- metered API route (no subprocess; streamed, reserved, settled from real usage) ----
    def _start_api(self, tid, project, route_id, route, prompt, out_path, timeout, images=None) -> str:
        api = perplexity_api if route_id == "perplexity-orchestrator" else openai_api
        model = project.get("model") if api is perplexity_api else (
            project.get("model") if project.get("model") in openai_api.PRICES else openai_api.DEFAULT_MODEL)
        max_out = api.DEFAULT_MAX_OUTPUT
        rates = None
        try:  # each high-detail image is bounded at IMAGE_TOKEN_BOUND input tokens in the reservation
            if api is perplexity_api:
                if not ledger.active_purpose(self.store):
                    raise ledger.BudgetError("metered route disabled: mission permit off and no monthly operating limit set")
                rates = api.prices(model)
                cap = api.max_cost(model, len(prompt.encode("utf-8")), max_out, rates)
            else:
                cap = api.max_cost(model, len(prompt.encode("utf-8")) + IMAGE_TOKEN_BOUND * len(images or []), max_out)
            lid = ledger.reserve(self.store, route["provider"], route_id, "metered", cap, task_ref=tid,
                                 price_source=f"{model}: {api.PRICE_SOURCE}" + (f"; rates={json.dumps(rates)}" if rates else ""))
        except (ledger.BudgetError, openai_api.ApiError) as e:
            self._end(tid, "BLOCKED_OWNER", None, None, error=str(e))
            return tid
        cp = {"mode": "chat", "timeout": timeout, "ledger_id": lid, "model": model, "max_output_tokens": max_out,
              "reservation_usd": cap, **({"images": images} if images else {})}
        self._set(tid, "RESERVED", checkpoint=json.dumps(cp), reservation_usd=cap)
        ev = threading.Event()
        with self.lock:
            self.api_cancel[tid] = ev
        threading.Thread(target=self.store.background(self._awake), args=(self._run_api, tid, prompt, out_path, timeout, lid, model, max_out, ev, images, api, rates),
                         daemon=True).start()
        return tid

    def _run_api(self, tid, prompt, out_path, timeout, lid, model, max_out, ev, images=None, api=openai_api, rates=None):
        def release():
            with self.lock:
                self.api_cancel.pop(tid, None)

        try:  # pre-send: nothing can have been billed if anything here fails or the owner already cancelled
            if ev.is_set():
                release()
                return self._end(tid, "CANCELLED", lid, 0, error="cancelled before the request was sent")
            self._set(tid, "RUNNING", started=time.time(), argv_meta=json.dumps(
                {"endpoint": "POST /orchestrator/v1/chat/completions" if api is perplexity_api else "POST /v1/responses",
                 "model": model, "max_output_tokens": max_out}))
            urls = _data_urls(images) if images else None  # read before sending: a bad photo bills nothing
            key = api.resolve_key()
            log = _RedactingLog(out_path)
        except Exception as e:  # noqa: BLE001
            release()
            msg = str(e) if isinstance(e, openai_api.ApiError) else f"could not start: {type(e).__name__}"
            return self._end(tid, "FAILED", lid, 0, error=redact(msg)[:500])
        try:
            try:
                r = api.stream(prompt, model, max_out, log.write, ev, timeout, key=key, images=urls)
            finally:
                key = None
                log.close()
        except openai_api.ApiError as e:
            release()
            msg = str(e)
            return self._end(tid, "FAILED", lid, 0 if msg.startswith("HTTP 4") else None, error=redact(msg)[:500])
        except Exception as e:  # noqa: BLE001 - never leave a task RUNNING with a live reservation
            release()
            return self._end(tid, "EFFECT_UNKNOWN", lid, None, error=f"unexpected stream error: {type(e).__name__}")
        release()
        try:
            cp = json.loads(self.get(tid)["checkpoint"] or "{}")
            capped, capped_truncated = _cap_output(redact(r["text"]))
            cp["result"] = capped
            if capped_truncated:
                cp["output_truncated"] = True
            if r["status"] == "cancelled_presend":
                return self._end(tid, "CANCELLED", lid, 0, error="cancelled before the request was sent",
                                 checkpoint=json.dumps(cp))
            if r["status"] in ("cancelled", "deadline") or not r["usage"]:
                state = "CANCELLED" if r["status"] == "cancelled" else "EFFECT_UNKNOWN"
                note = ("timed out" if r["status"] == "deadline" else "stream stopped") + \
                       " before usage was reported; reservation kept as unresolved exposure"
                cp["cost_usd"] = None
                return self._end(tid, state, lid, None, error=note, checkpoint=json.dumps(cp))
            cost = api.actual_cost(model, r["usage"], rates) if rates is not None else api.actual_cost(model, r["usage"])
            cp.update(usage=r["usage"], cost_usd=cost)
            err = None if r["status"] == "completed" else f"response {r['status']} (output cap {max_out} tokens)"
            self._end(tid, "COMPLETED", lid, cost, exit_code=0, error=err, checkpoint=json.dumps(cp))
        except Exception as e:  # noqa: BLE001 - bookkeeping failed after a billed call: keep exposure
            self._end(tid, "EFFECT_UNKNOWN", lid, None, error=f"bookkeeping failed: {type(e).__name__}")

    # ---- CLI routes ----
    def _run(self, tid, route_id, mode, cwd, prompt, out_path, timeout, lid, model, images=None, study=None):
        last_file = out_path + ".last.txt"
        proc = job = end_watch = None
        multi = mode == "chat" and route_id in providers.MODEL_PREFERENCES
        limit = awake.Limit(timeout)
        try:
            try:
                rel = _stage_images(cwd, images) if images else []
                if rel and route_id in READ_TOOL_IMAGE_ROUTES:
                    prompt += ("\n\n[Attached photos are in your working folder: " + ", ".join(rel)
                               + ". Open each one with the Read tool before you answer.]")
                models = self._chat_models(route_id, mode, model)
            except RuntimeError as e:
                if mode == "chat":
                    _remove_chat_dir(cwd)
                return self._end(tid, "FAILED", lid, 0, error=str(e))
            # Stop during cold/expired catalog load must win before any model launch.
            if tid in self.cancel_flags:
                if mode == "chat":
                    _remove_chat_dir(cwd)
                return self._end(tid, "CANCELLED", lid, 0,
                                 error="cancelled by owner (local process tree terminated)")
            if multi and not models:
                detail = "all catalog models have recorded quota exhaustion"
                self._record_send_verification(route_id, ok=False, detail=detail, complete=True)
                if mode == "chat":
                    _remove_chat_dir(cwd)
                cp = json.loads(self.get(tid)["checkpoint"] or "{}")
                cp.update(providers._model_state(self.store, route_id), models_tried=[],
                          quota_pass_complete=True)
                return self._end(tid, "FAILED", lid, 0, error=detail, checkpoint=json.dumps(cp))

            state = err = result = changed = None
            code = -1
            tried: list[str | None] = []
            complete = False
            # Last attempt's stdout slice (shared log stays append-only for poll offsets).
            attempt_out = said_last = signed_out = ""
            env = {k: v for k, v in os.environ.items() if k.upper() not in providers.BILLING_ENV}
            if route_id == "claude":  # Claude Code puts this above --effort, saved settings, skills and subagents
                env["CLAUDE_CODE_EFFORT_LEVEL"] = providers.EFFORT

            for attempt_i, attempt_model in enumerate(models):
                proc = job = end_watch = None
                signed_out = ""
                if tid in self.cancel_flags:
                    state, err, code = "CANCELLED", "cancelled by owner (local process tree terminated)", -1
                    break
                if limit.left() <= 0:
                    state, err, code = "FAILED", f"timed out after {timeout}s", -1
                    break
                # Keep the task output stream append-only across model attempts (poll offsets stay valid).
                # Per-attempt last.txt / stderr files are still reset; they are not offset-polled.
                for path in (last_file, out_path + ".err"):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                try:
                    argv = providers.build_argv(route_id, mode, cwd, last_file, attempt_model,
                                                prompt=prompt, images=rel, study=study, timeout=timeout)
                except RuntimeError as e:
                    if mode == "chat":
                        _remove_chat_dir(cwd)
                    return self._end(tid, "FAILED", lid, 0, error=str(e))
                meta = {"executable": Path(argv[0]).name,  # never record the prompt (argv-prompt routes) or the cwd
                        "args": ["-p=<prompt>" if a.startswith("-p=") else a for a in argv[1:]
                                 if not a.startswith(cwd)][:20]}
                if attempt_model:
                    meta["model"] = attempt_model
                prev = self.get(tid) or {}
                started_at = prev["started"] if prev.get("started") else time.time()
                self._set(tid, "STARTING", argv_meta=json.dumps(meta), started=started_at)
                # Re-check after STARTING: Stop may have landed during the quota→fallback gap.
                if tid in self.cancel_flags:
                    state, err, code = "CANCELLED", "cancelled by owner (local process tree terminated)", -1
                    break
                try:
                    # Claude Code-based routes write banners/diagnostics to stderr: keep them out of the answer.
                    errf = open(out_path + ".err", "wb") if route_id in SEPARATE_STDERR_ROUTES else None
                    try:  # the job holds the whole tree, including detached descendants
                        proc, job = winjob.start(argv, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                                 stderr=errf if errf else subprocess.STDOUT, creationflags=NEW_GROUP,
                                                 start_new_session=os.name != "nt", env=env)
                    finally:
                        if errf:
                            errf.close()  # the child holds its own handle
                except OSError as e:
                    if mode == "chat":
                        _remove_chat_dir(cwd)
                    return self._end(tid, "FAILED", lid, 0, error=f"launch failed: {e}")
                # Register under the same lock we re-check cancel on, so Stop between check and
                # registration cannot leave a live child unmarked.
                with self.lock:
                    self.procs[tid] = proc
                    self.jobs[tid] = job
                    stop_now = tid in self.cancel_flags
                if stop_now:
                    winjob.terminate(job)
                    kill_tree(proc.pid)
                # watchdog and output drain start BEFORE the prompt is written: a child that never reads stdin or that
                # fills stdout first can no longer deadlock the supervisor outside the timeout
                end_watch = limit.watch(lambda: (self.cancel_flags.add(tid + ":timeout"),
                                                 winjob.terminate(job), kill_tree(proc.pid)))
                # Slice this attempt out of the shared poll log for quota/result classification.
                attempt_off = os.path.getsize(out_path) if attempt_i > 0 and os.path.exists(out_path) else 0
                log = _RedactingLog(out_path, append=attempt_i > 0)

                end = [""]  # the last of the output, which the log no longer holds once it is full

                def reader(proc=proc, log=log, end=end):
                    dec = codecs.getincrementaldecoder("utf-8")(errors="replace")
                    try:
                        while True:
                            chunk = proc.stdout.read1(READ_CHUNK) if hasattr(proc.stdout, "read1") else \
                                proc.stdout.read(READ_CHUNK)
                            if not chunk:
                                break
                            text = dec.decode(chunk)
                            end[0] = (end[0] + text)[-TAIL_CHARS:]
                            if log.left > 0:
                                log.write(text)
                            # past the cap: keep draining so the child never blocks on a full pipe
                        log.write(dec.decode(b"", final=True))
                    finally:
                        proc.stdout.close()
                        log.close()

                rt = threading.Thread(target=reader, daemon=True)
                rt.start()

                def writer(proc=proc):
                    try:
                        with proc.stdin:
                            if route_id not in providers.ARGV_PROMPT_ROUTES:
                                proc.stdin.write(prompt.encode("utf-8"))
                    except (OSError, ValueError):
                        pass  # child exited or was killed; the pipe is gone

                wt = threading.Thread(target=writer, daemon=True)
                wt.start()
                running_cp = json.loads(self.get(tid)["checkpoint"] or "{}")
                running_cp["process_identity"] = winjob.process_identity(proc.pid)  # reconcile(): PIDs get reused
                self._set(tid, "RUNNING", pid=proc.pid, checkpoint=json.dumps(running_cp))
                code = proc.wait()
                end_watch()
                wt.join(5)
                rt.join(10)
                descendants_killed, orphaned = False, False
                if rt.is_alive():  # a detached descendant still holds the output pipe: end the whole job
                    descendants_killed = winjob.terminate(job)
                    rt.join(5)
                    orphaned = rt.is_alive()
                with self.lock:  # unregister and close atomically so cancel() never uses a recycled handle
                    self.procs.pop(tid, None)
                    self.jobs.pop(tid, None)
                    winjob.close(job)
                    job = None
                changed = None
                if mode == "agent":
                    try:
                        saved = json.loads(Path(out_path + ".before.json").read_text(encoding="utf-8"))
                        after, trunc_after = snapshot(cwd)
                        changed = json.dumps(diff_snapshots(saved.get("entries", {}), after,
                                                            bool(saved.get("truncated")) or trunc_after))
                    except (OSError, ValueError):
                        changed = json.dumps({"added": [], "removed": [], "modified": [], "incomplete": True,
                                              "note": "change snapshot unavailable"})
                attempt_out = _log_from(out_path, attempt_off)
                said_last = attempt_out
                if log.truncated:  # its first line may have lost its start, and with it what marks a key: leave it out
                    said_last = redact(end[0].partition("\n")[2])
                result = ""
                try:
                    with open(last_file, "rb") as f:  # bounded read, then the raw (unredacted) file is removed
                        result = redact(f.read(MAX_OUTPUT_BYTES).decode("utf-8", errors="replace"))
                        if f.seek(0, 2) > MAX_OUTPUT_BYTES:
                            result += _TRUNCATED_SUFFIX
                except OSError:
                    pass
                finally:
                    try:
                        os.remove(last_file)
                    except OSError:
                        pass
                # Routes without last_file (e.g. Antigravity argv-prompt) use this attempt's stdout only.
                if not result:
                    result = attempt_out[:MAX_OUTPUT_BYTES] if not log.truncated else (
                        "[the output could not be kept whole; this is the end of it]\n" + said_last)
                tried.append(attempt_model)
                if tid in self.cancel_flags:
                    state, err = "CANCELLED", "cancelled by owner (local process tree terminated)"
                    break
                if tid + ":timeout" in self.cancel_flags:
                    state, err = "FAILED", f"timed out after {timeout}s"
                    break
                if orphaned:
                    state, err = "EFFECT_UNKNOWN", (
                        "main process exited but a descendant kept running; review before reuse")
                    break
                if code == 0:
                    state, err = "COMPLETED", (
                        "left-over descendant processes were terminated via the task's job object"
                        if descendants_killed else None)
                    if multi and attempt_model:
                        providers.record_model_success(self.store, route_id, attempt_model)
                    break
                state, err = "FAILED", f"exit code {code}"
                # Prefer this attempt's log slice for Codex JSON events; fall back to stderr tail.
                # Do not raw-last-line Codex stdout: _codex_err_text intentionally skips hooks /
                # item.completed warnings (test_codex_*_ignored). Argv-prompt routes still need
                # stdout-as-diag when .err is empty.
                if route_id == "codex":
                    diag = _codex_err_text(said_last) or _err_tail(out_path)
                else:
                    diag = _err_tail(out_path) or (said_last.strip().splitlines() or [""])[-1][:300]
                if diag:
                    err += f": {diag}"
                if providers.sign_in_fault(route_id, diag):
                    providers.mark_signed_out(self.store, route_id)
                    err = providers.CURSOR_SIGN_IN
                if hint := providers.sign_in_help(route_id, diag):
                    signed_out, err = diag, hint
                # Quota / fault classification must not see earlier attempts' append-only bytes.
                probe = (said_last[-4000:] + " " + _err_tail(out_path, 2000)
                         + " " + (result or "") + " " + err)
                if (multi and attempt_model
                        and providers.record_model_quota(self.store, route_id, attempt_model, code, probe)):
                    nxt = models[attempt_i + 1] if attempt_i + 1 < len(models) else None
                    if nxt:
                        self.store.event("task_model_fallback", self.get(tid)["project_id"], task_id=tid,
                                         route=route_id, from_model=attempt_model, to_model=nxt)
                    continue
                break
            else:
                complete = True

            cp = json.loads(self.get(tid)["checkpoint"] or "{}")
            capped, capped_truncated = _cap_output(result or "")
            cp["result"] = capped
            if capped_truncated:
                cp["output_truncated"] = True
            if multi:
                cp["models_tried"] = [m for m in tried if m]
                if tried and tried[-1]:
                    cp["model"] = tried[-1]
                cp.update(providers._model_state(self.store, route_id))
                if complete:
                    cp["quota_pass_complete"] = True
            if state == "COMPLETED" and route_id in providers.LIVE_VERIFY_ROUTES:
                self._record_send_verification(route_id, ok=True, detail="successful request")
            elif complete and multi:
                detail = err or "all catalog models have recorded quota exhaustion"
                self._record_send_verification(route_id, ok=False, detail=detail, complete=True)
                cp.update(providers._model_state(self.store, route_id))
            # Transient-retry classification: current attempt only (not the combined poll log).
            tail = said_last[-4000:] + " " + _err_tail(out_path, 2000)
            said = tail + " " + (err or "")
            if signed_out:  # only a fault of the service is worth a second try, not Studio's or the CLI's "sign in and try again"
                said = re.sub("try again", "", tail + " " + signed_out, flags=re.I)
            retry = None if err == providers.CURSOR_SIGN_IN else self._maybe_retry(tid, route_id, mode, state, cp, said)
            if not retry and state == "FAILED" and tid in self.cancel_flags:
                state, err = "CANCELLED", "cancelled by owner (stopped during the automatic retry back-off)"
            if retry:  # recorded before going terminal, so readers following final() never see a dead end
                cp["retried_as"] = retry
                err = f"{err}; transient provider error, retried automatically as {retry}"
            if state == "FAILED" and limit.slept() > 60:
                err = f"{err}; the PC slept for {round(limit.slept() / 60)} min while this ran, which can cut a connection"
            if mode == "chat":
                _remove_chat_dir(cwd)
            self._end(tid, state, lid, 0, exit_code=code, changed_files=changed, error=err, checkpoint=json.dumps(cp))
            if mode == "agent":
                self.drop_snapshots()
            if state == "EFFECT_UNKNOWN":
                self.open_repair(tid, f"RUNNING->{state}", "task supervision / descendant cleanup")
        except BaseException as e:  # noqa: BLE001 - supervision must always reach a terminal state
            try:
                if end_watch:
                    end_watch()
                if proc is not None:
                    winjob.terminate(job)
                    kill_tree(proc.pid)
                with self.lock:
                    self.procs.pop(tid, None)
                    self.jobs.pop(tid, None)
                    if job:
                        winjob.close(job)
                t = self.get(tid)
                if t and t["state"] not in TERMINAL:
                    started = proc is not None
                    if mode == "chat":
                        _remove_chat_dir(cwd)
                    self._end(tid, "EFFECT_UNKNOWN" if started else "FAILED", lid, None if started else 0,
                              error=f"supervisor error: {type(e).__name__}: {str(e)[:200]}")
                    if started:
                        self.open_repair(tid, "RUNNING->EFFECT_UNKNOWN", "task supervision / supervisor exception")
            except Exception:  # noqa: BLE001 - last resort; reconcile() repairs anything left behind
                pass
        finally:
            self.store.close_thread()
            if mode == "chat":
                _remove_chat_dir(cwd)

    def open_repair(self, tid: str, signature: str, contract: str) -> str:
        t = self.get(tid)
        rid = new_id("rep")
        self.store.x("INSERT INTO repairs(id,task_id,signature,reproducer,contract,status,created) VALUES(?,?,?,?,?,?,?)",
                     (rid, tid, signature,
                      f"task {tid} provider {t['provider']} prompt sha256 "
                      f"{hashlib.sha256(t['prompt'].encode()).hexdigest()[:16]}",
                      contract, "OPEN_FOREMAN", time.time()))
        return rid

    def resolve_repair(self, rid: str, note: str = "") -> dict:
        """Owner action: the uncertain effects were reviewed. Releases the project's agent-writer lock."""
        r = self.store.one("SELECT * FROM repairs WHERE id=?", (rid,))
        if not r:
            raise KeyError("repair not found")
        if r["status"] not in OPEN_REPAIR_STATES:
            raise ValueError("this repair is already resolved")
        self.store.x("UPDATE repairs SET status='RESOLVED_BY_OWNER' WHERE id=?", (rid,))
        self.store.event("repair_resolved", None, repair_id=rid, task_id=r["task_id"], note=note[:200])
        return self.store.one("SELECT * FROM repairs WHERE id=?", (rid,))

    def export_repair(self, rid: str) -> Path:
        """Write a formal, sanitized repair packet for the Foreman. Studio never dispatches it itself."""
        r = self.store.one("SELECT * FROM repairs WHERE id=?", (rid,))
        if not r:
            raise KeyError("repair not found")
        t = self.get(r["task_id"]) or {}
        packet = {
            "format": "aesop-repair-packet/1", "repair_id": rid, "status": "READY_FOR_FOREMAN",
            "failure_signature": r["signature"], "reproducer": r["reproducer"],
            "affected_contract": r["contract"], "task": {k: t.get(k) for k in (
                "id", "provider", "state", "exit_code", "error", "cwd", "created", "started", "ended")},
            "changed_files": json.loads(t.get("changed_files") or "null"),
            "allowed_paths": ["aesop_studio/tasks.py", "aesop_studio/winjob.py", "tests/test_studio.py"],
            "required_tests": ["python -W ignore -m unittest tests.test_studio"],
            "scope": "Fix the supervision fault only; no provider, billing or permission changes.",
            "budget_usd": 0, "rollback": "git revert of the repair commit; task records are append-only",
            "owner": "Foreman (Director-Orchestrator), via the owner's existing authorized workflow",
            "replay_policy": "Never replay the original task automatically; the owner resubmits after review.",
            "exported_at": time.time()}
        out_dir = self.store.data_dir / "foreman-outbox"
        out_dir.mkdir(exist_ok=True)
        out = out_dir / f"{rid}.json"
        out.write_text(redact(json.dumps(packet, indent=2, default=str)), encoding="utf-8")
        if r["status"] == "OPEN_FOREMAN":
            self.store.x("UPDATE repairs SET status='EXPORTED_FOR_FOREMAN' WHERE id=?", (rid,))
        return out

    def cancel(self, tid: str) -> bool:
        with self.lock:
            proc = self.procs.get(tid)
            api_ev = self.api_cancel.get(tid)
        if api_ev:
            api_ev.set()
            return True
        t = self.get(tid)
        if not t:
            return False
        if t["state"] in TERMINAL:  # it may have failed and be running again as its automatic retry
            with self.lock:
                successor = self.retry_successors.get(tid)
            return bool(successor) and self.cancel(successor)
        # Remember Stop even when no process is registered (multi-model quota→next-model gap).
        self.cancel_flags.add(tid)
        with self.lock:
            successor = self.retry_successors.get(tid)
        if successor:
            self.cancel(successor)
        if not proc:
            return True
        with self.lock:
            by_job = winjob.terminate(self.jobs.get(tid))
        return by_job or kill_tree(proc.pid)

    def output(self, tid: str, offset: int = 0) -> tuple[str, int]:
        t = self.get(tid)
        if not t or not t["output_path"] or not os.path.exists(t["output_path"]):
            return "", offset
        with open(t["output_path"], "r", encoding="utf-8", errors="replace") as f:
            f.seek(offset)
            data = f.read(64 * 1024)
            return data, f.tell()

    def reconcile(self) -> list[dict]:
        """On restart: any non-terminal task from a previous process is never replayed; orphaned reservations
        (crash between reserve/link or settle/terminal) are settled conservatively."""
        outcomes = []
        try:  # touched once a minute while Studio runs, so it says when the last run went down
            seen = (self.store.data_dir / "server.running").stat().st_mtime
        except OSError:
            seen = None
        for t in self.store.q("SELECT * FROM tasks WHERE state NOT IN (%s)" % ",".join("?" * len(TERMINAL)),
                              tuple(TERMINAL)):
            cp = json.loads(t["checkpoint"] or "{}")
            if t["state"] in ("CREATED", "RESERVED"):
                new_state, note = "INTERRUPTED", "Studio or the PC went down before this began; nothing was changed."
            elif t["pid"] and _same_process(t["pid"], cp.get("process_identity")):
                new_state, note = "EFFECT_UNKNOWN", "a process with the recorded PID is alive but ownership is unproven"
            else:
                down = max(seen, t["started"] or 0) if seen else None
                when = time.strftime(" at about %H:%M on %Y-%m-%d", time.localtime(down)) if down else ""
                new_state, note = "INTERRUPTED", f"Studio or the PC went down{when}, before this was finished."
            metered_started = bool(cp.get("reservation_usd")) and t["state"] in ("STARTING", "RUNNING")
            billed = None if (metered_started or new_state == "EFFECT_UNKNOWN") else 0
            self._end(t["id"], new_state, cp.get("ledger_id"), billed, error=note)
            if new_state == "INTERRUPTED" and t["started"] and seen:
                self.store.x("UPDATE tasks SET ended=? WHERE id=?", (max(seen, t["started"]), t["id"]))
            # Read-only chat and study turns have no side effects to review: only agent tasks get a repair packet.
            # An unknown mode stays conservative and opens a repair, matching the prior behavior.
            if t["state"] in ("STARTING", "RUNNING") and cp.get("mode") not in ("chat", "study"):
                self.open_repair(t["id"], f"{t['state']}->{new_state}", "task supervision / restart reconciliation")
            if cp.get("mode") != "agent":
                _remove_chat_dir(t["cwd"])
            outcomes.append({"task_id": t["id"], "from": t["state"], "to": new_state, "note": note})
        # sweep: chat/verify sandboxes left by crashes or older builds (only our own prefixes, older than 24h)
        tmp = Path(tempfile.gettempdir())
        cutoff = time.time() - 24 * 3600
        for d in list(tmp.glob(CHAT_DIR_PREFIX + "*")) + list(tmp.glob("aesop-verify-*")):
            try:
                if d.is_dir() and not _is_link(str(d)) and d.stat().st_mtime < cutoff:
                    remove_tree(d, 1)
            except OSError:
                pass
        # sweep: reservations still open whose task is terminal or unknown (crash between the two writes)
        for row in self.store.q("SELECT l.id, l.billing_basis, l.task_ref, t.state, t.started FROM ledger l "
                                "LEFT JOIN tasks t ON t.id = l.task_ref WHERE l.status='reserved' AND "
                                "l.task_ref LIKE 'task_%'"):
            if row["state"] is not None and row["state"] not in TERMINAL:
                continue
            metered_maybe_sent = row["billing_basis"] == "metered" and row["started"]
            ledger.settle(self.store, row["id"], None if metered_maybe_sent else 0)
            outcomes.append({"ledger_id": row["id"], "to": "ambiguous" if metered_maybe_sent else "settled_0",
                             "note": "orphaned reservation reconciled"})
        return outcomes
