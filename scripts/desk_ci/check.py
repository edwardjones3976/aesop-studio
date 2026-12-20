"""Run one check from an isolated, full-history candidate bundle. No GitHub access."""
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import zipfile

ROOT = Path.cwd()
WIN = os.name == "nt"


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def command(*args, timeout=60, **kwargs):
    p = subprocess.run(args, capture_output=True, timeout=timeout,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), **kwargs)
    if p.returncode:
        # Do not expose possible credential fragments from the diff scanner.
        if "scripts/ci_secret_scan.py" not in args:
            print((p.stdout + p.stderr)[-8000:].decode(errors="replace"), flush=True)
        raise RuntimeError(f"{args[0]} failed with exit {p.returncode}")
    return (p.stdout + p.stderr).decode("utf-8", errors="replace").strip()


def runtimes(slot):
    version = "3." + slot[-2:]
    with tarfile.open(ROOT / (slot + ".tgz")) as archive:
        archive.extractall(ROOT, filter="data")
    if WIN:
        bindir = ROOT / "python"
        node = bindir / "node.exe"
        with zipfile.ZipFile(ROOT / "node22.zip") as archive:
            member, = [i for i in archive.namelist() if i.endswith("/node.exe")]
            with archive.open(member) as src, node.open("xb") as dst:
                shutil.copyfileobj(src, dst)
    else:
        bindir = ROOT / "python/bin"
        node = bindir / "node"
        with tarfile.open(ROOT / "node22.tar.xz") as archive:
            member, = [i for i in archive if i.name.endswith("/bin/node") and i.isfile()]
            with archive.extractfile(member) as src, node.open("xb") as dst:
                shutil.copyfileobj(src, dst)
        node.chmod(0o755)
    os.environ["PATH"] = str(bindir) + os.pathsep + os.environ["PATH"]
    python = bindir / ("python.exe" if WIN else "python3")
    py = command(python, "-I", "-c", "import platform; print(platform.python_version())")
    js = command(node, "--version")
    require(py.startswith(version + ".") and js.startswith("v22."), "incorrect runtimes")
    return python, node, py, js


def check(spec):
    slot = spec["slot"]
    require(WIN == slot.startswith("win"), "wrong OS")
    if not WIN:
        require(platform.freedesktop_os_release()["ID"] == "ubuntu", "Ubuntu required")
    command("git", "clone", "-q", "--branch", "candidate", "source.bundle", "src")
    os.chdir(ROOT / "src")
    desc = command("git", "show", "-s", "--format=%H %T %P", "HEAD")
    require(desc == " ".join(spec[k] for k in ("merge", "tree", "base", "head")), "changed commit")
    require(command("git", "rev-parse", "--is-shallow-repository") == "false", "incomplete history")
    require(command("git", "merge-base", "HEAD", "origin/main") == spec["base"], "wrong scan base")
    require(not command("git", "status", "--porcelain"), "dirty checkout")
    info = {"tree": spec["tree"], "os": "Windows" if WIN else "Ubuntu"}
    if slot == "scan":
        diff = spec["base"] + "..." + spec["merge"]
        changed = command("git", "diff", "--name-only", diff)
        require(changed, "empty merge diff")
        scan = command(sys.executable, "scripts/ci_secret_scan.py")
        require(scan == "Secret scan: no matching key shapes in diff additions.", "unexpected scan output")
        return dict(info, range=diff, files=len(changed.splitlines()), matches=0)

    python, node, py, js = runtimes(slot)
    scripts = [Path("static/app.js"), *sorted(Path("extension").rglob("*.js"))]
    tests = sorted(Path("tests/js").glob("*.mjs"))
    for path in scripts:
        command(node, "--check", path)
    for path in tests:
        command(node, path)
    env = dict(os.environ, AESOP_PROBE_OFFLINE="1", AESOP_SIMULATED_ROUTE="1",
               GITHUB_ACTIONS="true", CI="true")
    output = command(python, "-W", "ignore", "-m", "unittest", "discover", "-s", "tests",
                     "-p", "test_*.py", env=env, timeout=840)
    print(output[-400:])
    count = re.search(r"(?m)^Ran (\d+) tests? in ", output)
    success = re.search(r"(?m)^OK(?: \(skipped=(\d+)\))?\s*\Z", output)
    require(count and success, "missing unittest summary")
    ran, skipped = int(count[1]), int(success[1] or 0)
    require(ran >= 300 and ran > skipped, "incomplete discovery")
    require(not command("git", "diff", "--name-only", "HEAD"), "tests changed source")
    return dict(info, python=py, node=js, scripts=len(scripts), js_tests=len(tests),
                passed=ran - skipped, skipped=skipped, ran=ran)


if __name__ == "__main__":
    result = check(json.loads((ROOT / "spec.json").read_bytes()))
    print(json.dumps(result, sort_keys=True))
