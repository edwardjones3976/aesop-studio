"""Service a reviewed Aesop PR through Desk Code. Run a trusted copy with python -I."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
REPO = "edwardjones3976/aesop-studio"
OWNER = REPO.split("/")[0]
WORKFLOW = ".github/workflows/ci.yml"
IMAGE = "ghcr.io/actions/actions-runner@sha256:c42d2486c3e48af611257202bf1616cceaa916d5b56d5a1c84a5a138d206e84f"
JOBS = {f"{os_id}3{minor}": f"test ({label}-latest, py3.{minor})"
        for os_id, label in [("win", "windows"), ("linux", "ubuntu")] for minor in (11, 12, 14)}
JOBS["scan"] = "secret scan (diff)"
FLAGS = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LIMITS = ["--init", "--pull=never", "--cap-drop=ALL", "--security-opt=no-new-privileges",
          "--cpus=3", "--memory=3g", "--pids-limit=256", "--log-driver=none"]
# Keep PID 1 separate from the test user, as on a normal Ubuntu host.
USER = ["--user=0:0", "--cap-add=SETUID", "--cap-add=SETGID"]
DROP = [IMAGE, "setpriv", "--reuid=1001", "--regid=1001", "--clear-groups", "--no-new-privs"]
GH = shutil.which("gh")
DOCKER = shutil.which("docker")
GIT = shutil.which("git")


def require(ok, reason):
    if not ok:
        raise RuntimeError(reason)


def call(*argv, timeout=45, **kw):
    # No raw API arguments, auth, JIT configuration or runner logs in exceptions.
    out = subprocess.run(argv, capture_output=True, timeout=timeout, creationflags=FLAGS, **kw)
    if out.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} {argv[1]} exited {out.returncode}")
    return out.stdout


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def cache():
    folder = ROOT / "cache"
    folder.mkdir(exist_ok=True)
    for name, url, pin in json.loads((HERE / "runtimes.json").read_bytes()):
        path = folder / name
        if not path.exists():
            with tempfile.TemporaryDirectory(dir=folder) as td:
                partial = Path(td) / name
                with urllib.request.urlopen(url, timeout=90) as src, partial.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                require(digest(partial) == pin, f"download mismatch: {name}")
                partial.rename(path)
        require(digest(path) == pin, f"runtime changed: {name}")
    call(DOCKER, "image", "inspect", IMAGE)


def windows_env(work):
    # Environment isolation only. Never run arbitrary public submissions on the host.
    system = Path(os.environ["SystemRoot"])
    env = {k: os.environ[k] for k in ("SystemRoot", "SystemDrive", "WINDIR", "COMSPEC",
                                     "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS") if k in os.environ}
    for key in ("HOME", "USERPROFILE", "TEMP", "TMP", "APPDATA", "LOCALAPPDATA"):
        env[key] = str(work / "home")
    env.update(PATH=os.pathsep.join(map(str, [system / "System32", system, Path(GIT).parent])),
               GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
               PYTHONUTF8="1")
    return env


def execute(bundle, spec, folder):
    slot = spec["slot"]
    args = ["-I", "-X", "utf8", "check.py"]
    with tempfile.TemporaryDirectory(prefix="aesop-ci-") as temp:
        work = Path(temp)
        (work / "home").mkdir()
        (work / "spec.json").write_text(json.dumps(spec))
        shutil.copyfile(HERE / "check.py", work / "check.py")
        shutil.copyfile(bundle, work / "source.bundle")
        if slot != "scan":
            node = "node22.zip" if slot.startswith("win") else "node22.tar.xz"
            for name in (slot + ".tgz", node):
                shutil.copyfile(ROOT / "cache" / name, work / name)
        kw = dict(timeout=930, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, creationflags=FLAGS)
        if slot.startswith("win"):
            proc = subprocess.run([sys.executable, *args], env=windows_env(work), **kw)
        else:
            name = "aesop-test-" + work.name
            with tempfile.TemporaryFile() as stream:
                with tarfile.open(fileobj=stream, mode="w") as tar:
                    for file in work.iterdir():
                        tar.add(file, arcname=file.name)
                stream.seek(0)
                cmd = [DOCKER, "run", "--rm", *LIMITS, "--name", name, "-i", "--network=none",
                       *USER, "--env=HOME=/tmp/source/home", *DROP, "sh", "-ec",
                       'mkdir /tmp/source; cd /tmp/source; tar --no-same-owner -xf -; exec python3 "$@"',
                       "check", *args]
                try:
                    proc = subprocess.run(cmd, stdin=stream, **kw)
                except subprocess.TimeoutExpired:
                    call(DOCKER, "rm", "-f", name)
                    raise
        log = folder / (slot + ".log")
        log.write_bytes(proc.stdout)
        require(proc.returncode == 0, f"{slot} exit {proc.returncode}, see {log}")
        info = json.loads(proc.stdout.splitlines()[-1])
        require(info["tree"] == spec["tree"], "checkout mismatch")
        return {"exit": proc.returncode, "evidence": info, "log_sha256": digest(log)}


def api(path, *, data=None, method=None):
    args = [GH, "api", f"repos/{REPO}/{path}"]
    if method:
        args.extend(["--method", method])
    if data is not None:
        raw = call(*args, "--input", "-", input=json.dumps(data).encode())
    else:
        raw = call(*args)
    return json.loads(raw) if raw else None


def identity(pr, head):
    require(pr["state"] == "open" and not pr["draft"] and pr["user"]["login"] == OWNER,
            "only an open, owner-submitted PR is eligible")
    require(pr["head"]["repo"]["full_name"] == pr["base"]["repo"]["full_name"] == REPO
            and pr["base"]["ref"] == "main" and pr["head"]["sha"] == head,
            "fork, different base or unreviewed revision")
    require(pr["mergeable"] is True and pr["merge_commit_sha"], "merge candidate unavailable")
    return dict(repository=REPO, ref=f"refs/pull/{pr['number']}/merge", head=head,
                base=pr["base"]["sha"], merge=pr["merge_commit_sha"])


def snapshot(number, head):
    pr = api(f"pulls/{number}")
    result = identity(pr, head)
    require(api("git/ref/heads/main")["object"]["sha"] == result["base"], "base moved")
    return result


def prepare(path, candidate):
    """Only service a reviewed local head containing the complete, current base."""
    require(call(GIT, "rev-parse", "HEAD").decode().strip() == candidate["head"], "wrong local HEAD")
    verify = [WORKFLOW, "scripts/ci_secret_scan.py", "scripts/desk_ci/check.py",
              "scripts/desk_ci/run.py", "scripts/desk_ci/runtimes.json"]
    for f in verify:
        require(call(GIT, "show", candidate["head"] + ":" + f) == (ROOT / f).read_bytes(),
                f"review and install the changed policy before using {f}")
    def git(*args):
        return call(GIT, "-C", str(path), *args, timeout=120).decode().strip()
    git("init", "-q", "--bare")
    git("fetch", "--no-tags", "-q", f"https://github.com/{REPO}.git",
        "refs/heads/main:refs/heads/main", candidate["ref"] + ":refs/heads/candidate")
    base, merge = candidate["base"], candidate["merge"]
    require(git("rev-parse", "main") == base and git("rev-parse", "candidate") == merge,
            "merge or base moved during fetch")
    require(git("show", "-s", "--format=%P", merge) == base + " " + candidate["head"], "wrong parents")
    git("merge-base", "--is-ancestor", base, candidate["head"])
    tree = git("rev-parse", merge + "^{tree}")
    require(tree == git("rev-parse", candidate["head"] + "^{tree}"), "merge differs from reviewed tree")
    bundle = path / "pr.bundle"
    git("bundle", "create", str(bundle), "refs/heads/main", "refs/heads/candidate")
    return bundle, tree


def check_run(run, candidate):
    require(run["event"] == "pull_request" and run["path"] == WORKFLOW
            and run["head_repository"]["full_name"] == REPO and run["head_sha"] == candidate["head"]
            and run["actor"]["login"] == run["triggering_actor"]["login"] == OWNER
            and run["status"] in ("queued", "in_progress"), "unexpected workflow or actor")
    return dict(candidate, run=str(run["id"]), attempt=str(run["run_attempt"]))


def queued(job, request):
    return (str(job["run_id"]) == request["run"] and job["status"] == "queued"
            and job["head_sha"] == request["head"] and job["name"] == JOBS[request["slot"]]
            and job["labels"] == ["self-hosted", "aesop-desk-{run}-{attempt}-{slot}".format(**request)])


def find_jobs(request):
    jobs = api(f"actions/runs/{request['run']}/jobs?per_page=100")["jobs"]
    found = {}
    for job in jobs:
        matches = [s for s in JOBS if queued(job, dict(request, slot=s))]
        require(len(matches) == 1, "expected a fresh queue; rerun all jobs together")
        slot = matches[0]
        require(slot not in found, "duplicate job")
        found[slot] = job
    require(found.keys() == JOBS.keys(), "incomplete job matrix")
    return found


def no_other_queue(run_id):
    runs = api("actions/runs?status=queued&per_page=100")
    require(runs["total_count"] == len(runs["workflow_runs"])
            and all(str(r["id"]) == run_id for r in runs["workflow_runs"]), "competing queue")


@contextmanager
def runner(job, request):
    """The Actions process has no checkout, host mount, Docker socket or publishing token."""
    name = "aesop-desk-" + str(job["id"])
    no_other_queue(request["run"])
    require(queued(api(f"actions/jobs/{job['id']}"), request), "job superseded")
    config = api("actions/runners/generate-jitconfig",
                 data=dict(name=name, runner_group_id=1, labels=job["labels"], work_folder="_work"))
    runner_id = config["runner"]["id"]
    cmd = [DOCKER, "run", "--rm", "-i", *LIMITS, "--name", name, *USER,
           "--env=HOME=/home/runner", *DROP,
           "bash", "-c", 'read -r cfg && exec timeout -k 15 1250 ./run.sh --jitconfig "$cfg"']
    proc = None
    try:
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=FLAGS)
        proc.stdin.write((config["encoded_jit_config"] + "\n").encode())
        proc.stdin.close()
        deadline = time.monotonic() + 125
        while time.monotonic() < deadline and proc.poll() is None:
            state = api(f"actions/jobs/{job['id']}")
            if state["status"] == "in_progress" and state["runner_name"] == name:
                break
            time.sleep(3)
        else:
            raise RuntimeError("JIT assignment not confirmed")
        pipe = [DOCKER, "exec", "-i", "--user=1001:1001", name, "sh", "-ec"]
        actual = call(*pipe, "until test -f /tmp/desk-request; do sleep 1; done; cat /tmp/desk-request")
        require(json.loads(actual) == request, "workflow requested a different candidate")
        yield pipe
        require(proc.wait(100) == 0, "runner exit")
    finally:
        if proc and proc.poll() is None:
            subprocess.run([DOCKER, "rm", "-f", name], capture_output=True, timeout=35, creationflags=FLAGS)
            proc.wait(30)
        # GitHub usually unregisters each JIT runner itself. Only clean our exact idle registration.
        registered = api("actions/runners?per_page=100")["runners"]
        for item in registered:
            if item["id"] == runner_id and item["name"] == name and not item["busy"]:
                api(f"actions/runners/{runner_id}", method="DELETE")


def completed_job(job_id):
    # A stopped one-shot runner can precede GitHub's terminal job update.
    for i in range(15):
        result = api(f"actions/jobs/{job_id}")
        if result["status"] == "completed":
            return result
        time.sleep(2)
    raise RuntimeError(f"job {job_id} never reached a final state")


def operate(number, head):
    candidate = snapshot(number, head)
    runs = api(f"actions/workflows/ci.yml/runs?event=pull_request&head_sha={head}")["workflow_runs"]
    current, = [r for r in runs if r["status"] in ("queued", "in_progress")]
    batch = check_run(current, candidate)
    jobs = find_jobs(batch)
    base = ROOT / "results" / (batch["run"] + "-" + batch["attempt"])
    base.mkdir(parents=True, exist_ok=True)
    cache()
    with tempfile.TemporaryDirectory(prefix="aesop-pr-") as tmp:
        bundle, tree = prepare(Path(tmp), candidate)
        print(f"Test merge {candidate['merge']} tree {tree} under {base.name}", flush=True)

        def fresh():
            require(snapshot(number, head) == candidate, "PR moved")
            require(check_run(api("actions/runs/" + batch["run"]), candidate) == batch, "run changed")

        def service(slot):
            job = jobs[slot]
            request = dict(batch, slot=slot)
            fresh()
            print(f"Starting {slot} job {job['id']}", flush=True)
            with runner(job, request) as pipe:
                try:
                    receipt = execute(bundle, dict(request, tree=tree), base)
                    fresh()
                except Exception as error:
                    print(f"{slot}: {type(error).__name__} {error}", flush=True)
                    receipt = {"exit": 1}
                receipt["request"] = request
                data = json.dumps(receipt, sort_keys=True).encode()
                (base / (slot + ".json")).write_bytes(data)
                call(*pipe, "cat >/tmp/desk-tmp; mv /tmp/desk-tmp /tmp/desk-result", input=data)
            final = completed_job(job["id"])
            print(slot, receipt.get("evidence"), final["conclusion"], flush=True)
            require(final["runner_name"] == "aesop-desk-" + str(job["id"])
                    and final["status"] == "completed" and final["conclusion"] == "success"
                    and receipt["exit"] == 0, f"{slot} failed")

        def group(windows):
            passed = True
            for slot in jobs:
                if slot.startswith("win") == windows:
                    try:
                        service(slot)
                    except Exception as error:
                        print(slot, type(error).__name__, str(error), flush=True)
                        passed = False
            return passed

        with ThreadPoolExecutor(max_workers=2) as workers:
            outcomes = list(workers.map(group, [True, False]))
        require(all(outcomes), "incomplete checks; inspect failed jobs and retained logs")
    require(snapshot(number, head) == candidate, "PR moved")
    final = api(f"actions/runs/{batch['run']}/jobs?per_page=100")["jobs"]
    require(len(final) == 7 and {j["name"] for j in final} == set(JOBS.values())
            and all(j["head_sha"] == head and j["conclusion"] == "success"
                    and j["runner_name"] == "aesop-desk-" + str(j["id"]) for j in final),
            "missing successful Desk Code jobs")
    print("Verified all seven jobs", current["html_url"], flush=True)


if __name__ == "__main__":
    import msvcrt
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pr", type=int)
    parser.add_argument("reviewed_head", help="Full SHA of the reviewed local PR head")
    args = parser.parse_args()
    require(sys.flags.isolated and args.pr > 0 and re.fullmatch("[a-f0-9]{40}", args.reviewed_head),
            "use python -I and pass a PR number and reviewed 40-character SHA")
    with (ROOT / "run.lock").open("a+b") as lock:
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        operate(args.pr, args.reviewed_head)
