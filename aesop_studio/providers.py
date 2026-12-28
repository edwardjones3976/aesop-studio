"""Provider registry: capability records verified by probing official, unmodified CLIs.

Routes never touch credential files; readiness comes from each CLI's own status command.
"""
from __future__ import annotations

import hashlib
import json
import re
import os
import shutil
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

from .store import Store

STATES = ("UNVERIFIED", "AUTH_REQUIRED", "READY_INCLUDED", "READY_LOCAL", "READY_METERED", "READY_METERED_DISABLED",
          "HANDOFF_ONLY", "UNAVAILABLE", "BLOCKED_POLICY", "SIMULATED")
READY_STATES = ("READY_INCLUDED", "READY_LOCAL", "READY_METERED", "SIMULATED")
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
# Variables that would redirect a CLI from subscription sign-in to a separately billed route.
BILLING_ENV = {"ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK",
               "CLAUDE_CODE_USE_VERTEX", "OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL", "AZURE_OPENAI_API_KEY",
               "PERPLEXITY_API_KEY"}


def _codex_cmd() -> list[str] | None:
    js = Path(os.environ.get("APPDATA", "")) / "npm" / "node_modules" / "@openai" / "codex" / "bin" / "codex.js"
    node = shutil.which("node")
    if js.is_file() and node:
        return [node, str(js)]  # avoid cmd.exe shim argument parsing
    exe = shutil.which("codex.exe")
    return [exe] if exe else None


def _claude_cmd() -> list[str] | None:
    exe = shutil.which("claude.exe") or shutil.which("claude")
    return [exe] if exe and exe.lower().endswith(".exe") else None


def _cursor_cmd() -> list[str] | None:
    """cursor-agent's own launcher is a .ps1; call its bundled node + index.js directly (no shell)."""
    base = Path(os.environ.get("LOCALAPPDATA", "")) / "cursor-agent" / "versions"
    try:
        dirs = [d for d in base.iterdir() if d.is_dir() and re.match(r"^\d{4}\.\d{1,2}\.\d{1,2}(-\d{2}-\d{2}-\d{2})?-[a-f0-9]+$", d.name)]
    except OSError:
        return None
    if not dirs:
        return None
    key = lambda d: tuple(int(x) for x in d.name.split("-")[0].split("."))
    d = max(dirs, key=key)
    node, js = d / "node.exe", d / "index.js"
    return [str(node), str(js)] if node.is_file() and js.is_file() else None


def _agy_cmd() -> list[str] | None:
    exe = shutil.which("agy.exe") or str(Path(os.environ.get("LOCALAPPDATA", "")) / "agy" / "bin" / "agy.exe")
    return [exe] if exe and Path(exe).is_file() else None


# Routes whose CLI only accepts the prompt as an argument (never via a shell; Windows caps a command line at
# 32,767 characters, so longer prompts are refused rather than truncated).
ARGV_PROMPT_ROUTES = {"antigravity"}
MAX_ARGV_PROMPT = 24_000
# Live-verified CLI routes: an owner-triggered minimal call is the only proof of usable access + quota.
LIVE_VERIFY_ROUTES = {"cursor", "antigravity"}
VERIFY_MAX_AGE_S = 7 * 24 * 3600
MODEL_CATALOG_TTL_S = 3600
MODEL_PREFERENCES = {"antigravity": ["gemini-4-argon-high", "gemini-4-argon-medium",
                                     "gemini-3.8-flash-high", "gemini-3.8-flash-medium",
                                     "gemini-3.8-flash-low"]}


def _model_state(store: Store, rid: str) -> dict:
    row = store.one("SELECT v FROM kv WHERE k=?", (f"model-state:{rid}",))
    state = json.loads(row["v"]) if row else {"model_in_use": None, "models_exhausted": []}
    state["models_exhausted"] = [e for e in state["models_exhausted"]
                                 if e.get("expires_at", e["at"] + 86400) > time.time()]
    return state


def _save_model_state(store: Store, rid: str, state: dict) -> None:
    store.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (f"model-state:{rid}", json.dumps(state)))


def model_catalog(store: Store, rid: str, *, refresh: bool = False) -> list[str]:
    """Only CLI-advertised model IDs are eligible; preferences never invent a model."""
    if rid not in MODEL_PREFERENCES:
        raise RuntimeError(f"{rid} has no model catalog adapter")
    row = store.one("SELECT v FROM kv WHERE k=?", (f"models:{rid}",))
    catalog = json.loads(row["v"]) if row else {}
    if refresh or time.time() - catalog.get("at", 0) >= MODEL_CATALOG_TTL_S:
        cmd = _agy_cmd() if rid == "antigravity" else None
        if not cmd:
            raise RuntimeError(f"{rid} CLI unavailable")
        code, out = _contained(cmd + ["models"], 30)
        # Extract IDs only, never persist the CLI's account details or diagnostic output.
        models = list(dict.fromkeys(re.findall(r"\b(?:gemini|claude|gpt)-[a-zA-Z0-9]+(?:[.\-][a-zA-Z0-9]+)+\b", out)))
        if code != 0 or not models:
            raise RuntimeError(f"{rid} model list unavailable; refresh before retrying")
        catalog = {"at": time.time(), "models": models}
        store.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (f"models:{rid}", json.dumps(catalog)))
    pref = store.one("SELECT v FROM kv WHERE k=?", (f"model-preferences:{rid}",))
    preferred = json.loads(pref["v"]) if pref else MODEL_PREFERENCES[rid]
    if not isinstance(preferred, list) or not all(isinstance(m, str) for m in preferred):
        raise RuntimeError(f"invalid model preferences for {rid}")
    # Google renames its models, so the preferred names may all be gone. What is left keeps the CLI's own order, with
    # the plan's Gemini models before the other makers' models, which have a smaller quota of their own.
    rest = sorted(catalog["models"], key=lambda m: not m.startswith("gemini-"))
    return list(dict.fromkeys(m for m in preferred + rest if m in catalog["models"]))


def available_models(store: Store, rid: str, requested: str | None = None) -> list[str]:
    models = model_catalog(store, rid)
    if requested and requested not in models:
        raise RuntimeError(f"requested {rid} model is not in the CLI catalog")
    exhausted = {e["model"] for e in _model_state(store, rid)["models_exhausted"]}
    return list(dict.fromkeys(m for m in ([requested] if requested else []) + models if m not in exhausted))


def record_model_quota(store: Store, rid: str, model: str, code: int, output: str) -> bool:
    """Record explicit quota rejection of a pinned model, never a timeout or a successful answer."""
    if code <= 0 or not re.search(r"\b429\b|RESOURCE_EXHAUSTED|quota reached|resets in", output, re.I):
        return False
    now = time.time()
    reset = re.search(r"resets?\s+in\s+((?:\d+(?:\.\d+)?\s*(?:days?|hours?|minutes?|seconds?|[dhms])\s*[, ]*)+)", output, re.I)
    reset_text = ""
    delay = 86400
    if reset:
        parts = re.findall(r"(\d+(?:\.\d+)?)\s*(days?|hours?|minutes?|seconds?|[dhms])", reset[1], re.I)
        delay = sum(float(n) * {"d": 86400, "h": 3600, "m": 60, "s": 1}[u[0].lower()] for n, u in parts)
        reset_text = "Resets in " + " ".join(n + u.lower() for n, u in parts)
    else:
        reset_at = re.search(r"resets?\s+at\s+(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2})?(?:Z|[+-]\d{2}:\d{2}))", output, re.I)
        if reset_at:
            try:
                delay = max(0, datetime.fromisoformat(reset_at[1].upper()).timestamp() - now)
                reset_text = "Resets at " + reset_at[1]
            except ValueError:
                pass  # unparseable reset: retry eligibility returns after the bounded 24-hour hold
    with store.write_lock:
        state = _model_state(store, rid)
        state["models_exhausted"] = [e for e in state["models_exhausted"] if e["model"] != model]
        state["models_exhausted"].append({"model": model, "reset_text": reset_text, "at": now,
                                          "expires_at": now + delay})
        if state["model_in_use"] == model:
            state["model_in_use"] = None
        _save_model_state(store, rid, state)
    return True


def record_model_success(store: Store, rid: str, model: str) -> None:
    with store.write_lock:
        state = _model_state(store, rid)
        state["model_in_use"] = model
        state["models_exhausted"] = [e for e in state["models_exhausted"] if e["model"] != model]
        _save_model_state(store, rid, state)


def _overlay_models(store: Store, routes: dict) -> dict:
    for rid in MODEL_PREFERENCES:
        if rid in routes:
            state = _model_state(store, rid)
            routes[rid].update(state)
            ver = _live_verification(store, rid) or {}
            # Relax verification-related UNAVAILABLE (expired/partial quota) to UNVERIFIED; never mask a missing CLI.
            if (routes[rid]["state"] == "UNAVAILABLE" and "models_exhausted" in ver
                    and routes[rid].get("installed") is not False
                    and routes[rid].get("next_step") != "install"):
                if ver.get("state") == "UNVERIFIED" or len(state["models_exhausted"]) < len(ver["models_exhausted"]):
                    routes[rid]["state"] = "UNVERIFIED"
    return routes


def _live_verification(store, rid: str) -> dict | None:
    if store is None:
        return None
    row = store.one("SELECT v FROM kv WHERE k=?", (f"verify:{rid}",))
    return json.loads(row["v"]) if row else None


VERIFY_TOKEN = "AESOP_VERIFY_OK"
# Paid-plan CLI lanes the owner uses day to day: keep their verification fresh in the background so they never drop
# out of the provider list after a quiet week. Cursor is a War Room administrator lane (lanes.ADMINS): owner
# decision 2026-11-11 to keep it fresh. A failed Cursor check may be one exhausted model (AGENTS.md: a model's
# quota is not the provider's), so it parks with its detail until the owner presses Verify — never auto-recheck.
AUTO_REVERIFY_ROUTES = {"cursor"}
AUTO_RECHECK_FAILED_ROUTES: frozenset[str] = frozenset()
REVERIFY_BEFORE_S = VERIFY_MAX_AGE_S - 24 * 3600
RECHECK_FAILED_S = 15 * 60


def due_reverify(store, now: float | None = None) -> list[str]:
    """Routes that were verified before and whose record is about to expire, or failed long enough ago to retry."""
    now = now or time.time()
    due = []
    for rid in sorted(AUTO_REVERIFY_ROUTES):
        ver = _live_verification(store, rid)
        if not ver:
            continue  # never verified: that first call stays an owner action
        age = now - ver.get("at", 0)
        stale_ok = ver.get("ok") and age > REVERIFY_BEFORE_S
        retry_failed = not ver.get("ok") and rid in AUTO_RECHECK_FAILED_ROUTES and age > RECHECK_FAILED_S
        if stale_ok or retry_failed:
            due.append(rid)
    return due


def reverify_once(store) -> list[str]:
    """One background pass: re-verify every due route, then rebuild the cached routes blob once."""
    done = []
    for rid in due_reverify(store):
        try:
            verify_live(store, rid, source="background")
            done.append(rid)
        except Exception as e:  # noqa: BLE001 - never let a provider hiccup stop the watcher
            print(f"background verification of {rid} failed: {type(e).__name__}")
    if done:
        refresh(store)
    return done


def reverify(store) -> dict[str, dict]:
    """The owner's Re-verify button: probe every route, then send one test message on each route whose last live check
    failed or expired, or it would keep showing that old result. A route never verified still waits for Verify."""
    routes = refresh(store)
    due = [rid for rid in sorted(LIVE_VERIFY_ROUTES)
           if routes.get(rid, {}).get("next_step") == "verify" and _live_verification(store, rid)]
    for rid in due:
        verify_live(store, rid)
    return refresh(store) if due else routes


_QUOTA_LINE = re.compile(r"limit|quota|usage|429|exhaust", re.IGNORECASE)


def _verify_detail(out: str, code: int) -> str:
    """Last output line, preferring the last one that names a limit/quota fault (it may not be the final line)."""
    lines = [l.strip() for l in out.strip().splitlines() if l.strip()]
    if not lines:
        return f"exit {code}"
    quota = [l for l in lines if _QUOTA_LINE.search(l)]
    return (quota or lines)[-1]


def verify_live(store, rid: str, source: str = "owner") -> dict:
    """Owner-triggered minimal chat; explicit model quota rejections can try the next listed model."""
    import tempfile
    from .security import redact
    if rid not in LIVE_VERIFY_ROUTES:
        raise ValueError(f"{rid} is not a live-verifiable CLI route")
    prompt = f"Reply with exactly: {VERIFY_TOKEN}"
    import shutil
    cwd = tempfile.mkdtemp(prefix="aesop-verify-")
    t0 = time.time()
    models, complete = [], False
    try:
        models = available_models(store, rid) if rid in MODEL_PREFERENCES else [None]
        ok, detail = False, "all catalog models have recorded quota exhaustion"
        for model in models:
            remaining = 180 - (time.time() - t0)
            if remaining <= 0:
                detail = "verification deadline reached; remaining models unverified"
                break
            argv = build_argv(rid, "chat", cwd, str(Path(cwd) / "last.txt"), model, prompt=prompt)
            code, out = _contained(argv, remaining, cwd=cwd, input_text=None if rid in ARGV_PROMPT_ROUTES else prompt)
            ok = code == 0 and VERIFY_TOKEN in out
            detail = "reply matched" if ok else redact(_verify_detail(out, code))
            if model and ok:
                record_model_success(store, rid, model)
            if ok or not model or not record_model_quota(store, rid, model, code, out):
                break
        else:
            complete = True
    except (OSError, RuntimeError) as e:
        ok, detail = False, f"{type(e).__name__}: {str(e)[:160]}"
    finally:
        shutil.rmtree(cwd, ignore_errors=True)
    rec = {"at": time.time(), "ok": ok, "detail": detail[:200], "latency_s": round(time.time() - t0, 1),
           "source": source}
    if rid in MODEL_PREFERENCES:
        rec.update(_model_state(store, rid))
        if ok:
            rec["state"] = "READY_INCLUDED"
        elif complete:
            # A model exhausted earlier in this pass may already be eligible again; do not park UNAVAILABLE.
            rec["state"] = "UNAVAILABLE" if not available_models(store, rid) else "UNVERIFIED"
        else:
            rec["state"] = "UNVERIFIED"
    store.x("INSERT INTO kv(k,v) VALUES(?,?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
            (f"verify:{rid}", json.dumps(rec)))
    store.event("route_live_verification", None, route=rid, ok=ok, latency_s=rec["latency_s"], source=source)
    return rec


def _sim_cmd() -> list[str]:
    return [sys.executable, "-I", str(Path(__file__).with_name("simulated_provider.py"))]


DIRECTOR_PROFILE_PATH = Path(__file__).with_name("director_profile.json")


def director_profile() -> dict:
    profile = json.loads(DIRECTOR_PROFILE_PATH.read_text(encoding="utf-8"))
    if hashlib.sha256(profile["system"].encode()).hexdigest() != profile["role_sha256"]:
        raise RuntimeError("Director role profile digest mismatch")
    return profile


def director_models(profile: dict | None = None) -> dict[str, str]:
    models = (profile or director_profile())["models"]
    return {f"director-{backend}": model for backend, model in models.items()}


def validate_director_prompt(route_id: str, prompt: str) -> None:
    profile = director_profile()
    if route_id not in director_models(profile):
        return
    budget = profile["context_tokens"] - profile["max_output_tokens"] - profile["input_overhead_tokens"]
    used = len(profile["system"].encode()) + len(prompt.encode())
    if used > budget:
        raise ValueError(f"local Director context has a {used:,}-token conservative upper bound; limit is "
                         f"{budget:,} after "
                         f"reserving {profile['max_output_tokens']:,} output tokens")


def _loopback_opener():
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None

    return urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())


def _local_models(url: str, key: str) -> list[str] | None:
    """Return loopback model ids, or None when the local server is unavailable."""
    import urllib.error
    import urllib.request
    try:
        with _loopback_opener().open(url, timeout=3) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        exc.close()
        return None
    except Exception:  # noqa: BLE001 - absence is route status, never an app failure
        return None
    rows = data.get(key, [])
    return [str(row.get("id") or row.get("name")) for row in rows if row.get("id") or row.get("name")]


MAX_PROBE_OUTPUT = 64 * 1024


def _contained(argv: list[str], timeout: int, cwd: str | None = None, input_text: str | None = None) -> tuple[int, str]:
    """Run a short provider command inside a kill-on-close Job Object with a bounded timeout and bounded cleanup,
    so a hung CLI (or a descendant holding its pipes) can never hang or leak past the timeout."""
    from . import winjob
    env = {k: v for k, v in os.environ.items() if k.upper() not in BILLING_ENV}
    try:
        p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
    except OSError as e:
        return -1, str(e)
    job = winjob.contain(p.pid)
    try:
        try:
            out, _ = p.communicate(input_text.encode("utf-8") if input_text is not None else None, timeout=timeout)
        except subprocess.TimeoutExpired:
            if not winjob.terminate(job):
                p.kill()
            try:
                out, _ = p.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                for f in (p.stdout, p.stdin):
                    try:
                        f and f.close()
                    except OSError:
                        pass
                out = b""
            return -1, f"timed out after {timeout}s " + (out or b"")[:MAX_PROBE_OUTPUT].decode("utf-8", "replace")
        return p.returncode, (out or b"")[:MAX_PROBE_OUTPUT].decode("utf-8", "replace")
    finally:
        winjob.close(job)


def _run(argv: list[str], timeout: int = 30) -> tuple[int, str]:
    return _contained(argv, timeout)


_LMSTUDIO_DIGESTS: dict[str, tuple[tuple[int, int, int, int, int], str]] = {}


def _lmstudio_digest(path: Path, stat: os.stat_result) -> str | None:
    fingerprint = (stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns)
    cached = _LMSTUDIO_DIGESTS.get(str(path))
    if cached and cached[0] == fingerprint:
        return cached[1]
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    after = path.stat()
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns, after.st_ctime_ns) != fingerprint:
        return None
    value = digest.hexdigest()
    _LMSTUDIO_DIGESTS[str(path)] = (fingerprint, value)
    return value


def _lmstudio_binding(model: str, binding: dict) -> tuple[bool, str]:
    exe = shutil.which("lms.exe") or shutil.which("lms")
    if not exe:
        return False, "LM Studio CLI is unavailable for artifact binding verification"
    try:
        code, out = _run([exe, "ps", "--json"], timeout=10)
        loaded = json.loads(out) if code == 0 else []
        instance = next((x for x in loaded if isinstance(x, dict) and x.get("identifier") == model), None)
        code, out = _run([exe, "ls", "--json"], timeout=10)
        catalog = json.loads(out) if code == 0 else []
        row = next((x for x in catalog
                    if isinstance(x, dict) and instance and x.get("path") == instance.get("path")), None)
    except (json.JSONDecodeError, TypeError):
        instance, row = None, None
    models_dir = Path(os.environ.get("AESOP_LMSTUDIO_MODELS_DIR", Path.home() / ".lmstudio" / "models"))
    path = models_dir.joinpath(*binding["catalog_path"].split("/"))
    try:
        stat = path.stat()
        digest = _lmstudio_digest(path, stat)
    except OSError:
        stat, digest = None, None
    try:
        exact = bool(instance and row and stat and instance.get("path") == binding["catalog_path"]
                     and row.get("path") == binding["catalog_path"]
                     and int(row.get("sizeBytes") or -1) == binding["size_bytes"]
                     and stat.st_size == binding["size_bytes"] and digest == binding["sha256"])
    except (TypeError, ValueError):
        exact = False
    return (exact, (f"LM Studio loaded identifier {model} binds to recorded GGUF {binding['sha256'][:12]}..."
                    if exact else "LM Studio model binding differs from the recorded GGUF receipt"))


def _ollama_binding(model: str, binding: dict) -> tuple[bool, str]:
    import urllib.error
    import urllib.request
    port = int(os.environ.get("AESOP_OLLAMA_PORT", 11434))
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/show",
                                 data=json.dumps({"model": model}).encode(),
                                 headers={"Content-Type": "application/json"})
    try:
        with _loopback_opener().open(req, timeout=3) as response:
            data = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        exc.close()
        return False, "Ollama model binding could not be read"
    except Exception:  # noqa: BLE001 - absence is route status, never an app failure
        return False, "Ollama model binding could not be read"
    digest = binding["blob_sha256"]
    exact = _ollama_from_digest(data.get("modelfile") or "", digest)
    return (exact, (f"Ollama manifest binds {model} to GGUF blob {digest[:12]}..."
                    if exact else "Ollama manifest does not bind the configured model to the recorded GGUF blob"))


def _ollama_from_digest(modelfile: str, digest: str) -> bool:
    for line in modelfile.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].upper() == "FROM":
            source = parts[1].strip().strip('"').replace("\\", "/").rsplit("/", 1)[-1]
            return source == f"sha256-{digest}"
    return False


def _director_binding(route_id: str, model: str) -> tuple[bool, str]:
    profile = director_profile()
    backend = route_id.removeprefix("director-")
    if route_id not in director_models(profile):
        return False, f"unknown local Director route {route_id}"
    binding = profile["bindings"][backend]
    return (_lmstudio_binding(model, binding) if backend == "lmstudio" else _ollama_binding(model, binding))


def _director_endpoints() -> tuple[tuple[str, str, str, str], ...]:
    lmstudio = int(os.environ.get("AESOP_LMSTUDIO_PORT", 1234))
    ollama = int(os.environ.get("AESOP_OLLAMA_PORT", 11434))
    if not all(1 <= port <= 65535 for port in (lmstudio, ollama)):
        raise ValueError("local Director port must be between 1 and 65535")
    return (("director-lmstudio", f"LM Studio 127.0.0.1:{lmstudio}",
             f"http://127.0.0.1:{lmstudio}/v1/models", "data"),
            ("director-ollama", f"Ollama 127.0.0.1:{ollama}",
             f"http://127.0.0.1:{ollama}/api/tags", "models"))


def _base(provider, route_type, endpoint, modes, auth_method, billing_basis, limitations):
    return {"provider": provider, "route_type": route_type, "executable": endpoint, "version": None,
            "supported_modes": modes, "auth_method": auth_method, "auth_status": "UNVERIFIED",
            "billing_basis": billing_basis, "incremental_cost_status": "unknown",
            "permitted_data_classes": ["synthetic", "project_approved"],
            "filesystem_scope": ("working directory only, NOT an isolation boundary: the CLI runs as your Windows "
                                 "user and can read any file you can (chat: empty temp dir; agent: project root)"),
            "cancellation_behavior": "local process-tree termination; remote job stop not provable",
            "output_format": "text", "last_verified_at": None, "evidence": "", "limitations": limitations,
            "state": "UNVERIFIED"}


def _day_time(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


_SIGNED_OUT = ("not logged in", "logged out", "not authenticated", "not signed in")


def _cursor_signed_in(code: int, out: str) -> tuple[bool | None, bool]:
    """(signed_in, timed_out) from `cursor-agent status`. "Not logged in" contains "logged in", so negatives are
    checked first; a timeout says nothing about sign-in and is reported separately."""
    if code == -1 and out.startswith("timed out"):
        return None, True
    low = out.lower()
    if any(n in low for n in _SIGNED_OUT):
        return False, False
    return code == 0 and "logged in" in low, False


CURSOR_SIGN_IN = ("Cursor is signed out on this PC. Open a terminal, run `cursor-agent login`, and finish the sign-in in "
                  "your browser. Then try again.")
_SIGN_IN_FAULT = re.compile(r"authentication required|not logged in|(cursor-)?agent login", re.IGNORECASE)


def sign_in_fault(rid: str, diag: str) -> bool:
    """True when a failed Cursor run says that nobody is signed in. `diag` is the CLI's own error, never an answer."""
    return rid == "cursor" and bool(_SIGN_IN_FAULT.search(diag or ""))


def mark_signed_out(store: Store, rid: str) -> None:
    """A run found the sign-in gone, so stop offering the route as ready. Its verification record stays: after a new
    sign-in the route is ready again without another test message."""
    with _REFRESH_LOCK:
        path = f'$."{rid}"'
        store.x("UPDATE kv SET v=json_set(v, ?, 'AUTH_REQUIRED', ?, 'not_signed_in', ?, 'login', ?, ?) "
                "WHERE k='routes' AND json_extract(v, ?) IS NOT NULL",
                (path + ".state", path + ".auth_status", path + ".next_step", path + ".evidence", CURSOR_SIGN_IN, path))
    store.event("route_signed_out", None, route=rid)


def recheck_sign_in(store: Store, rid: str) -> dict | None:
    """The cached route. If it waits for a Cursor sign-in, look whether that has happened by now (no model call)."""
    route = cached(store).get(rid)
    if rid != "cursor" or not route or route["state"] != "AUTH_REQUIRED" or os.environ.get("AESOP_PROBE_OFFLINE") == "1":
        return route
    cmd = _cursor_cmd()
    if cmd and _cursor_signed_in(*_run(cmd + ["status"], timeout=40))[0]:
        refresh(store)
        route = cached(store).get(rid)
    return route


def probe(store=None) -> dict[str, dict]:
    now = time.time()
    routes: dict[str, dict] = {}

    r = _base("openai", "official_cli", "codex exec", ["chat", "agent"], "ChatGPT sign-in (codex login)",
              "subscription_included", "Uses ChatGPT plan quota; generic chat runs as a read-only Codex exec.")
    cmd = _codex_cmd()
    if not cmd:
        r["state"] = "UNAVAILABLE"
        r["evidence"] = "codex CLI not found"
    else:
        r["executable"] = " ".join(Path(c).name for c in cmd)
        code, out = _run(cmd + ["--version"])
        r["version"] = out.strip().splitlines()[-1] if code == 0 and out.strip() else None
        code, out = _run(cmd + ["login", "status"])
        if code == 0 and "ChatGPT" in out:
            r.update(state="READY_INCLUDED", auth_status="signed_in_chatgpt", incremental_cost_status="$0 (plan quota)")
            r["evidence"] = "codex login status: Logged in using ChatGPT"
        elif code == 0 and "API key" in out:
            r.update(state="READY_METERED_DISABLED", auth_status="api_key",
                     incremental_cost_status="metered; disabled; a monthly operating limit or mission permit does not enable this path")
            r["evidence"] = "codex login status reports API-key auth (metered)"
        else:
            r.update(state="AUTH_REQUIRED", auth_status="not_signed_in")
            r["evidence"] = "codex login status did not report a sign-in; run `codex login`"
    r["last_verified_at"] = now
    routes["codex"] = r

    r = _base("anthropic", "official_cli", "claude -p", ["chat", "agent"], "claude.ai sign-in",
              "subscription_included", "Uses Claude plan quota. Not an authorized biller: metered auth is blocked.")
    cmd = _claude_cmd()
    if not cmd:
        r["state"] = "UNAVAILABLE"
        r["evidence"] = "claude CLI not found"
    else:
        r["executable"] = "claude.exe"
        code, out = _run(cmd + ["--version"])
        r["version"] = out.strip().split()[0] if code == 0 and out.strip() else None
        code, out = _run(cmd + ["auth", "status"])
        try:
            st = json.loads(out[out.index("{"):out.rindex("}") + 1])
        except ValueError:
            st = {}
        if any(os.environ.get(k) for k in BILLING_ENV if k.startswith(("ANTHROPIC", "CLAUDE"))):
            r.update(state="BLOCKED_POLICY", auth_status="api_key_env_present",
                     incremental_cost_status="metered (non-OpenAI biller not authorized)")
            r["evidence"] = "Anthropic API/Bedrock/Vertex variable set; stripped from children but route held for owner review"
        elif st.get("loggedIn") and st.get("authMethod") == "claude.ai":
            r.update(state="READY_INCLUDED", auth_status="signed_in_claude_ai", incremental_cost_status="$0 (plan quota)")
            r["evidence"] = "claude auth status: loggedIn=true authMethod=claude.ai"
        elif st.get("loggedIn"):
            r.update(state="BLOCKED_POLICY", auth_status=str(st.get("authMethod")),
                     incremental_cost_status="non-subscription auth; not authorized")
            r["evidence"] = f"claude auth method {st.get('authMethod')} is not subscription-included"
        else:
            r.update(state="AUTH_REQUIRED", auth_status="not_signed_in")
            r["evidence"] = "claude auth status: not logged in; run `claude auth login`"
    r["last_verified_at"] = now
    routes["claude"] = r

    from . import openai_api
    r = _base("openai", "api", "api.openai.com /v1/responses (streaming)", ["chat"], "API key (OPENAI_API_KEY)",
              "metered", "Metered per token. Every call has a pre-reserved maximum cost; enabled only by the "
              "mission permit or an owner-set monthly operating limit.")
    r.update(state="READY_METERED_DISABLED" if openai_api.key_present() else "UNAVAILABLE",
             evidence=(f"Key source: {openai_api.key_source()} (presence only; value never shown)"
                       if openai_api.key_present() else "No OPENAI_API_KEY and no DPAPI provider secret found"),
             last_verified_at=now, version=f"models: {', '.join(openai_api.PRICES)}",
             incremental_cost_status=f"metered; prices: {openai_api.PRICE_SOURCE}",
             filesystem_scope="none (no file access; only the previewed context is sent)",
             cancellation_behavior="stream closed locally; tokens already generated may still bill (kept as exposure)")
    routes["openai-api"] = r

    from . import perplexity_api
    r = _base("perplexity", "api", "api.perplexity.ai /orchestrator/v1/chat/completions", ["chat"],
              "API key (PERPLEXITY_API_KEY)", "metered",
              "Text chat, streamed. Select a catalog model in Settings. Each call reserves its maximum cost; "
              "requires the mission permit or a monthly operating limit.")
    present = perplexity_api.key_present()
    r.update(state="READY_METERED_DISABLED" if present else "AUTH_REQUIRED",
             auth_status="api_key_present" if present else "missing", last_verified_at=now,
             evidence="PERPLEXITY_API_KEY present (value never shown)" if present else "Set PERPLEXITY_API_KEY",
             incremental_cost_status=f"metered; prices: {perplexity_api.PRICE_SOURCE}",
             filesystem_scope="none (only the previewed context is sent)",
             cancellation_behavior="local stream stopped; cancelled or cut-off requests retain exposure")
    routes["perplexity-orchestrator"] = r

    # Exact local Director artifact through both supported desktop runtimes. Presence is not a capability or release
    # verdict; every actual response still runs through the ordinary Aesop task supervision and evidence path.
    profile = director_profile()
    configured_models = director_models(profile)
    for rid, endpoint, models_url, key in _director_endpoints():
        r = _base("local", "local_model", endpoint, ["chat"], "none (loopback)", "local",
                  "Exact Director GGUF plus role-v5 profile; chat only, no tools or filesystem access. "
                  "Model presence is not release acceptance or capability efficacy.")
        r.update(filesystem_scope="none (only the previewed context is sent to a loopback server)",
                 cancellation_behavior="Aesop terminates its client; backend generation cancellation is not proven",
                 incremental_cost_status="$0 provider spend; uses this PC's CPU/GPU", last_verified_at=now,
                 auth_status="local_loopback", models=[configured_models[rid]])
        if os.environ.get("AESOP_PROBE_OFFLINE") == "1":
            r.update(state="UNVERIFIED", evidence="loopback probe skipped (offline test mode)")
        else:
            present = _local_models(models_url, key)
            expected = configured_models[rid]
            if present is None:
                r.update(state="UNAVAILABLE", evidence=f"{endpoint} is not reachable")
            elif expected in present:
                bound, evidence = _director_binding(rid, expected)
                r.update(state="READY_LOCAL" if bound else "UNAVAILABLE", version=expected, evidence=evidence)
            else:
                r.update(state="UNAVAILABLE", evidence=f"{endpoint} does not list exact configured model {expected}")
        routes[rid] = r

    from . import local_brain_client
    r = _base("local", "local_model", "local_brain_client.py", ["chat", "agent"], "none (loopback)", "local",
              "The front door (lb-brain) of the seven local agents. In chat it has no file access; it can run a short program "
              "in Desk Code's offline container to check an answer. In Build it makes one small change to the project's own "
              "text files and runs nothing. The model is loaded for each answer and unloaded "
              "after it, so an answer takes longer to start.")
    r.update(filesystem_scope="chat: none (only the previewed context is sent to a loopback server); build: text files in the "
                              "project folder, never hidden, ignored or secret ones",
             cancellation_behavior="Aesop ends its client together with the model server it started",
             incremental_cost_status="$0 provider spend; uses this PC's graphics cards", last_verified_at=now,
             auth_status="local_loopback")
    if os.environ.get("AESOP_PROBE_OFFLINE") == "1":
        r.update(evidence="probe skipped (offline test mode)")
    else:
        found, evidence = local_brain_client.installed()
        r.update(state="READY_LOCAL" if found else "UNAVAILABLE", version=found, evidence=evidence)
    routes["local-brain"] = r

    # ---- CLI lanes verified by an explicit owner-triggered live call (stored), plus local status where offered
    # Owner 2026-11-19 AS-24: retired subscription CLI lanes are omitted; leftover verify:* kv rows are ignored.
    for rid, prov, cmdf, auth, billing_note in (
            ("cursor", "cursor", _cursor_cmd, "Cursor sign-in (cursor-agent login)",
             "Cursor plan usage; overage depends on account settings (not observable here)"),
            ("antigravity", "google", _agy_cmd, "Google sign-in (Antigravity)",
             "Antigravity/Gemini account quota; billing not observable here")):
        r = _base(prov, "official_cli", None, ["chat"], auth, "subscription_included", billing_note)
        r["filesystem_scope"] = ("chat only, read-only/ask/plan mode in an empty temp dir; not an isolation "
                                 "boundary — the CLI runs as your Windows user")
        ver = _live_verification(store, rid)
        r.update(installed=True, verifiable=rid in LIVE_VERIFY_ROUTES, verified_at=(ver or {}).get("at"),
                 verify_ok=(ver or {}).get("ok"),
                 verify_expires_at=(ver["at"] + VERIFY_MAX_AGE_S) if ver and ver.get("at") else None,
                 next_step=None)
        cmd = cmdf()
        if not cmd:
            r.update(state="UNAVAILABLE", evidence=f"{rid} CLI not found on this PC", last_verified_at=now,
                     installed=False, next_step="install")
            routes[rid] = r
            continue
        if os.environ.get("AESOP_PROBE_OFFLINE") == "1":  # offline test runs never launch real CLIs
            r.update(state="UNVERIFIED", evidence="probe skipped (offline test mode)", last_verified_at=now)
            routes[rid] = r
            continue
        r["executable"] = Path(cmd[-1]).name if rid == "cursor" else Path(cmd[0]).name
        code, out = _run(cmd + ["--version"], timeout=30)
        lines = [l for l in out.strip().splitlines() if re.search(r"\d+\.\d+", l) and "WARNING" not in l]
        first = (lines or out.strip().splitlines() or [""])[0][:80]
        r["version"] = first if code == 0 and first else None
        signed_in = None
        status_timed_out = False
        if rid == "cursor":
            code, out = _run(cmd + ["status"], timeout=40)
            signed_in, status_timed_out = _cursor_signed_in(code, out)  # account identity is never stored
            r["auth_status"] = ("unknown" if status_timed_out else "signed_in" if signed_in else "not_signed_in")
        fresh = ver and now - ver.get("at", 0) < VERIFY_MAX_AGE_S
        if status_timed_out:
            r.update(state="UNVERIFIED", next_step="recheck",
                     evidence="cursor-agent status timed out; sign-in unknown. Re-check (no model call).")
        elif signed_in is False:
            r.update(state="AUTH_REQUIRED", next_step="login",
                     evidence="cursor-agent status: not signed in; run `cursor-agent login`")
        elif fresh and ver.get("ok"):
            r.update(state="READY_INCLUDED", incremental_cost_status="plan quota (no $ visibility)",
                     evidence=f"live verification {_day_time(ver['at'])}: {ver.get('detail', 'ok')}")
        elif fresh:
            r.update(state="UNAVAILABLE", next_step="verify",
                     evidence=f"last live verification failed: {ver.get('detail', '')}"[:300])
        elif ver:
            r.update(state="UNVERIFIED", next_step="verify",
                     evidence=(f"live verification expired {_day_time(ver['at'] + VERIFY_MAX_AGE_S)} (last verified "
                               f"{_day_time(ver['at'])}); run Verify (one minimal live call) to enable"))
        else:
            r.update(state="UNVERIFIED", next_step="verify",
                     evidence=("installed" + (" and signed in" if signed_in else "")
                               + "; never verified in Studio; run Verify (one minimal live call) to enable"))
        r["last_verified_at"] = (ver or {}).get("at")
        routes[rid] = r

    from . import research_routes
    have = research_routes.status() if os.environ.get("AESOP_PROBE_OFFLINE") != "1" else {"firecrawl": False}
    r = _base("firecrawl", "research API", "api.firecrawl.dev", ["chat"], "api_key", "subscription_included",
              "Web search and page reading on the spot: ask a question for sourced results, or paste a URL to read "
              "the page. Uses Firecrawl plan credits (about 2 per search, 1 per page). No files or photos.")
    r.update(state="READY_INCLUDED" if have["firecrawl"] else "AUTH_REQUIRED", transport="research",
             auth_status="api_key" if have["firecrawl"] else "missing", last_verified_at=now,
             incremental_cost_status="Firecrawl plan credits (no $ per call)",
             evidence=("FIRECRAWL_API_KEY present (value never shown)" if have["firecrawl"]
                       else research_routes.key_problem("firecrawl") or "Set FIRECRAWL_API_KEY to enable"))
    routes["firecrawl"] = r

    if os.environ.get("AESOP_SIMULATED_ROUTE") == "1":
        r = _base("simulated", "offline_simulation", "simulated_provider.py", ["chat", "agent"], "none",
                  "subscription_included", "Offline adapter simulation for tests. Never counted as a live provider.")
        r.update(state="SIMULATED", evidence="test-only", last_verified_at=now, incremental_cost_status="$0")
        routes["simulated"] = r
    return routes


_REFRESH_LOCK = threading.Lock()


def refresh(store: Store) -> dict[str, dict]:
    # Serialized: a slow probe that started before a Verify must not overwrite the newer snapshot.
    with _REFRESH_LOCK:
        routes = _overlay_models(store, _named(probe(store)))
        store.x("INSERT INTO kv(k,v) VALUES('routes',?) ON CONFLICT(k) DO UPDATE SET v=excluded.v",
                (json.dumps(routes),))
        store.event("routes_probed", None, states={k: v["state"] for k, v in routes.items()})
    return routes


# Owner naming rule (2026-10-23): each family is titled by its code-based product. OpenAI / ChatGPT / Codex all
# appear as "Codex"; route ids stay stable internally.
DISPLAY = {
    "codex": ("Codex", "Codex"), "openai-api": ("Codex API", "Codex"), "claude": ("Claude Code", "Claude Code"),
    "cursor": ("Cursor", "Cursor"), "antigravity": ("Antigravity", "Antigravity"),
    "director-lmstudio": ("Director · LM Studio", "Director"),
    "director-ollama": ("Director · Ollama", "Director"),
    "perplexity": ("Perplexity", "Perplexity"), "firecrawl": ("Firecrawl", "Firecrawl"),
    "perplexity-orchestrator": ("Perplexity Orchestrator", "Perplexity"),
    "local-brain": ("Local Brain", "Local Brain"),
    "simulated": ("Simulated (test only)", "Simulated"),
}


# Owner decision 2026-12-02: the Sonar chat card "Perplexity" is removed from the program (its DISPLAY entry stays
# only to label old messages). A route snapshot stored by an older build is filtered on read: removed ids and any id
# this build does not register are dropped from the view; the stored row and every conversation, task and ledger
# record stay.
REMOVED_ROUTES = frozenset({"perplexity"})
# Retired indefinitely but kept as data: still probed and listed by the API with hidden=true, never drawn in the
# Provider routes grid.
HIDDEN_ROUTES = frozenset({"openai-api", "perplexity-orchestrator"})


def display_name(route_id: str) -> str:
    return DISPLAY.get(route_id, (route_id, route_id))[0]


def _named(routes: dict) -> dict:
    for rid in [rid for rid in routes if rid in REMOVED_ROUTES or rid not in DISPLAY]:
        del routes[rid]
    for rid, r in routes.items():
        r["id"] = rid
        r["display_name"], r["family"] = DISPLAY.get(rid, (rid, rid))
        r["hidden"] = rid in HIDDEN_ROUTES
    return routes


def cached(store: Store) -> dict[str, dict]:
    row = store.one("SELECT v FROM kv WHERE k='routes'")
    routes = _overlay_models(store, _named(json.loads(row["v"]) if row else refresh(store)))
    return overlay_spend(store, routes)


def overlay_spend(store: Store, routes: dict[str, dict]) -> dict[str, dict]:
    routes = {rid: dict(route) for rid, route in routes.items()}
    for rid in HIDDEN_ROUTES:
        api = routes.get(rid)
        if api and api["state"] == "READY_METERED_DISABLED":
            from . import ledger
            purpose = ledger.active_purpose(store)
            if purpose:  # overlay live spend controls on the probed state
                routes[rid] = dict(api, state="READY_METERED", incremental_cost_status=f"metered; billing the "
                                   f"{purpose} envelope; {api['incremental_cost_status'].split('; ', 1)[-1]}")
    return routes


# Studio runs a project's tests on this PC without a container, so code from these builders is read by a reviewer or the
# owner first, and the owner starts the tests.
TESTS_ON_REQUEST = {"local-brain"}
STUDY_ROUTES = ("claude", "codex", "simulated")   # CLIs that can load a per-run MCP server and a read-only sandbox


def usable(route: dict, mode: str) -> bool:
    if mode == "study":  # a reference study is a read-only agent run with the R.E.A. MCP server attached
        return route["state"] in READY_STATES and "agent" in route["supported_modes"] \
            and route.get("id") in STUDY_ROUTES
    return (route["state"] in READY_STATES
            and mode in route["supported_modes"])


def build_argv(route_id: str, mode: str, cwd: str, out_file: str, model: str | None = None,
               prompt: str | None = None, images: list[str] | None = None, study: dict | None = None) -> list[str]:
    """argv list (no shell). The prompt is always passed on stdin, never concatenated into a command.

    mode "study" (reference study): read-only sandbox, no shell/edit tools, and the R.E.A. MCP server attached from
    the explicit config in `study["mcp_config"]` so the run never depends on the owner's global registrations."""
    if mode == "study" and not (study and study.get("mcp_config") and study.get("ref_path")):
        raise RuntimeError("a study needs its MCP config and reference path")
    if route_id == "codex":
        cmd = _codex_cmd()
        if not cmd:
            raise RuntimeError("codex unavailable")
        sandbox = "read-only" if mode in ("chat", "study") else "workspace-write"
        argv = cmd + ["exec"]
        for img in images or []:  # each -i before the other flags, so the variadic option never eats them
            argv += ["-i", str(Path(cwd) / img)]
        argv += ["--skip-git-repo-check", "--color", "never", "-s", sandbox, "-C", cwd, "-o", out_file]
        if mode == "chat":
            argv.append("--ephemeral")
        if mode == "study":
            from .study import REA_ARGS, REA_COMMAND  # noqa: PLC0415
            args_toml = "[" + ", ".join(json.dumps(a) for a in REA_ARGS) + "]"
            argv += ["--ephemeral", "-c", f"mcp_servers.rea.command={json.dumps(REA_COMMAND)}",
                     "-c", f"mcp_servers.rea.args={args_toml}", "-c", "mcp_servers.rea.startup_timeout_sec=60",
                     "--add-dir", study["ref_path"]]
        if model:
            argv += ["-m", model]
        return argv + ["-"]
    if route_id == "claude":
        cmd = _claude_cmd()
        if not cmd:
            raise RuntimeError("claude unavailable")
        argv = cmd + ["-p", "--output-format", "text", "--no-session-persistence"]
        if mode == "chat":  # with photos, only Read (confined to this task's own folder) is enabled
            argv += ["--tools", "Read" if images else "", "--strict-mcp-config"]
        elif mode == "study":  # read-only inspection: file reads plus the rea MCP tools, nothing that writes or runs
            argv += ["--mcp-config", study["mcp_config"], "--strict-mcp-config", "--add-dir", study["ref_path"],
                     "--permission-mode", "default", "--allowedTools", "Read", "Glob", "Grep", "mcp__rea",
                     "--disallowedTools", "Bash", "Edit", "Write", "NotebookEdit", "WebFetch", "WebSearch", "Task"]
        else:
            argv += ["--permission-mode", "acceptEdits",
                     "--disallowedTools", "Bash(rm:*)", "Bash(del:*)", "Bash(Remove-Item:*)", "WebFetch"]
        if model:
            argv += ["--model", model]
        return argv
    if route_id == "cursor" and mode == "chat":
        cmd = _cursor_cmd()
        if not cmd:
            raise RuntimeError("cursor-agent unavailable")
        argv = cmd + ["-p", "--output-format", "text", "--mode", "ask", "--trust", "--workspace", cwd]
        return argv + (["--model", model] if model else [])
    if route_id == "antigravity" and mode == "chat":
        cmd = _agy_cmd()
        if not cmd:
            raise RuntimeError("agy unavailable")
        if prompt is None or len(prompt) > MAX_ARGV_PROMPT:
            raise RuntimeError(f"Antigravity takes the prompt as an argument; context over {MAX_ARGV_PROMPT:,} "
                               "characters is refused")
        return cmd + ["--mode", "plan", "--print-timeout", "280s"] + (["--model", model] if model else []) + [
            "-p=" + prompt]
    configured_models = director_models()
    if route_id in configured_models and mode == "chat":
        expected = configured_models[route_id]
        if model and model != expected:
            raise RuntimeError(f"{route_id} is pinned to {expected}")
        bound, evidence = _director_binding(route_id, expected)
        if not bound:
            raise RuntimeError(evidence)
        return [sys.executable, "-I", str(Path(__file__).with_name("local_director_client.py")),
                route_id.removeprefix("director-"), expected, out_file]
    if route_id == "local-brain" and mode == "chat":
        from . import local_brain_client
        if model:
            raise RuntimeError("Local Brain has one model of its own; clear the model in Project settings")
        if prompt is not None and len(prompt) > local_brain_client.MAX_PROMPT:
            raise RuntimeError(f"Local Brain takes up to {local_brain_client.MAX_PROMPT:,} characters per message, "
                               "earlier messages and files included")
        return local_brain_client.argv("chat", out_file)
    if route_id == "local-brain" and mode == "agent":
        if model:
            raise RuntimeError("Local Brain has one model of its own; clear the model in Project settings")
        return [sys.executable, "-I", str(Path(__file__).with_name("local_builder.py")), "build", out_file]
    if route_id == "simulated":
        return _sim_cmd() + [mode, out_file]
    raise RuntimeError(f"route {route_id} has no in-app execution path for {mode}")
