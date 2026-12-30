"""Run a project's own tests after a build, outside the AI sandboxes (owner request 2026-10-23).

The builders and reviewers often cannot start Python inside their sandboxes, so Studio runs the tests itself, on
this PC as the owner's Windows user: the project's test command only, in the project folder, with a time limit,
everything it started ended with it (also when Studio itself goes down, on Windows), and an environment with every key/token/secret variable removed.
Detection is conservative and explained in the result; nothing runs when no tests are found.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import awake, winjob
from .security import redact

TIMEOUT_S = 900  # for all of a project's tests together
SEARCH_S = 30
OUTPUT_TAIL = 8000
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", ".tox"}
_SECRETISH = re.compile(r"(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH|COOKIE|SESSION)", re.I)
NEW_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)


def _python(root: Path) -> str | None:
    root = root.resolve()
    for cand in (root / ".venv" / "Scripts" / "python.exe", root / "venv" / "Scripts" / "python.exe",
                 root / ".venv" / "bin" / "python", root / "venv" / "bin" / "python"):
        if cand.is_file():
            return str(cand)
    return shutil.which("python") or shutil.which("python3") or shutil.which("py")


def _py_tests(root: Path) -> list[tuple[Path, str]]:
    """(start folder, file pattern) for each run that together reach every Python test file. unittest looks only in
    folders that are packages, so a plain tests folder needs a run that starts there."""
    found: dict[tuple[Path, str], int] = {}
    deadline = time.monotonic() + SEARCH_S
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith("."))
        for f in filenames:
            if not f.endswith(".py") or not (f.startswith("test_") or f.endswith("_test.py")):
                continue
            start = Path(dirpath)
            while start != root and (start / "__init__.py").is_file():
                start = start.parent
            name = os.path.normcase(f)  # no two patterns may match the same file, or its tests run and count twice
            key = (start, "test*.py" if name.startswith("test") else f if name[0] in "t_" else "[!t]*_test.py")
            found[key] = found.get(key, 0) + 1
        if time.monotonic() > deadline:
            break
    return sorted(found, key=lambda k: -found[k])


def detect(root: str) -> dict | None:
    """The command Studio would run, with why; None when the project has no recognisable tests."""
    r = Path(root)
    pkg = r / "package.json"
    if pkg.is_file():
        try:
            script = (json.loads(pkg.read_text(encoding="utf-8")).get("scripts") or {}).get("test") or ""
        except (OSError, ValueError):
            script = ""
        npm = shutil.which("npm.cmd") or shutil.which("npm")
        if script and "no test specified" not in script and npm:
            return {"argv": [npm, "test", "--silent"], "label": "npm test", "why": "package.json has a test script"}
    if runs := _py_tests(r):
        py = _python(r)
        if not py:
            return {"argv": None, "label": "python tests", "why": "test files found but no Python interpreter on PATH"}
        uses_pytest = any((r / f).is_file() for f in ("pytest.ini", "conftest.py")) or \
            "pytest" in ((r / "pyproject.toml").read_text(encoding="utf-8", errors="ignore") if (r / "pyproject.toml").is_file() else "")
        if uses_pytest:
            ok = subprocess.run([py, "-c", "import pytest"], capture_output=True, timeout=30,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).returncode == 0
            if ok:
                return {"argv": [py, "-m", "pytest", "-q", "--no-header", "-p", "no:cacheprovider"], "label": "pytest",
                        "why": "pytest configuration found"}
        argvs = [[py, "-m", "unittest", "discover", "-v", *(["-s", str(start)] if start != r else []), "-p", pattern]
                 for start, pattern in runs]
        return {"argv": argvs[0], "more": argvs[1:], "label": "python -m unittest", "why": "test_*.py files found"}
    return None


def _summary(label: str, out: str, code: int | None) -> tuple[str, int | None, int | None]:
    """(one line, passed, failed) parsed from common runners; falls back to the exit code."""
    ran = re.findall(r"Ran (\d+) tests? in [\d.]+s\s*\n+\s*(OK|FAILED|NO TESTS RAN)(?: \(([^)]*)\))?", out)
    if ran:
        total = sum(int(n) for n, _, _ in ran)
        bad = sum(int(x) for _, _, says in ran for x in re.findall(r"(?:failures|errors)=(\d+)", says))
        return (f"{total - bad} of {total} passed" if bad else f"all {total} passed"), total - bad, bad
    m = re.search(r"(\d+) passed", out)
    f = re.search(r"(\d+) failed", out)
    e = re.search(r"(\d+) errors?", out)
    if m or f:
        p, bad = int(m.group(1)) if m else 0, (int(f.group(1)) if f else 0) + (int(e.group(1)) if e else 0)
        return (f"{p} passed, {bad} failed" if bad else f"all {p} passed"), p, bad
    if code == 0:
        return "passed (exit code 0)", None, 0
    return f"failed (exit code {code})", None, None


def run(root: str, stop: threading.Event | None = None) -> dict:
    """The result for the owner. Setting `stop` ends the run."""
    with awake.holding():
        return _run(root, stop or threading.Event())


def _run(root: str, stop: threading.Event) -> dict:
    cmd = detect(root)
    if not cmd:
        return {"state": "NO_TESTS", "note": "no tests found (looked for test_*.py files and an npm test script)"}
    if not cmd["argv"]:
        return {"state": "ERROR", "label": cmd["label"], "note": cmd["why"]}
    env = {k: v for k, v in os.environ.items() if not _SECRETISH.search(k)}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["CI"] = "1"  # otherwise some npm runners wait for changes for ever instead of ending
    from .tasks import kill_tree
    t0, code, timed_out, stopped, text, limit = time.time(), 0, False, False, "", awake.Limit(TIMEOUT_S)
    argvs = [cmd["argv"], *cmd.get("more", [])]
    for argv in argvs:
        try:
            p, job = winjob.start(argv, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                  env=env, creationflags=NEW_GROUP, start_new_session=os.name != "nt")
        except OSError as e:
            return {"state": "ERROR", "label": cmd["label"], "note": f"could not start: {type(e).__name__}"}
        out = b""
        try:
            while True:
                try:
                    out, _ = p.communicate(timeout=0.5)
                    break
                except subprocess.TimeoutExpired:
                    timed_out, stopped = limit.left() <= 0, stop.is_set()
                if timed_out or stopped:
                    winjob.terminate(job) or kill_tree(p.pid)
                    try:
                        out, _ = p.communicate(timeout=10)
                    except subprocess.TimeoutExpired as e:  # something that got away still holds the output open
                        out = e.output
                    break
        finally:
            winjob.close(job)  # ends what the tests left running
        text += redact((out or b"").decode("utf-8", "replace")) + "\n"
        if stopped or stop.is_set() and argv is not argvs[-1]:  # a run that was done by then keeps its result
            return {"state": "STOPPED", "label": cmd["label"], "note": "you stopped them", "duration_s": round(time.time() - t0, 1),
                    "output": text[-OUTPUT_TAIL:]}
        if timed_out:
            code = None
            break
        # 5: this run found no test. That is no failure, but without any test at all it is no pass either.
        if p.returncode and not (p.returncode == 5 and re.search(r"Ran 0 tests|no tests ran", text)):
            code = code or p.returncode
    counts = [int(n) for n in re.findall(r"Ran (\d+) tests? in", text)]
    if code == 0 and (counts and not any(counts) or "no tests ran" in text):
        return {"state": "NO_TESTS", "label": cmd["label"], "note": "test files were found, but there is no test in them "
                "that Python can run"}
    line, passed, failed = _summary(cmd["label"], text, code)
    if timed_out:
        line = f"timed out after {TIMEOUT_S}s"
    return {"state": "PASSED" if code == 0 and not timed_out else "FAILED", "label": cmd["label"], "why": cmd["why"],
            "exit_code": code, "summary": line, "passed": passed, "failed": failed,
            "duration_s": round(time.time() - t0, 1), "output": text[-OUTPUT_TAIL:]}
