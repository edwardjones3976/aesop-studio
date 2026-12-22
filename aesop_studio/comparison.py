"""Compare reviewed, versioned reconnect candidates through Desk Code."""
import hashlib
import json
import os
import re
import subprocess
import sys
import time
import uuid
from pathlib import Path

_NATIVE_CHAT_ID = re.compile(r"^(?!room-|th-)[A-Za-z0-9][A-Za-z0-9_.:-]{7,127}$")

ROOT = Path(__file__).with_name("reconnect")
REVISION = "d7316ba736796a3e4f33f93cf81f453b48372908"
CATALOG = {
    "snapshot": {
        "label": "Full view",
        "author": "Codex",
        "sha": "ab73d7e348c561e32e2a41bbb5aaa597de81920a826d70e28573fceaa493865a",
        "bytes": 189
    },
    "delta": {
        "label": "Changed fields",
        "author": "Codex",
        "sha": "4dfe9e4850e90d1db4918a021ef8a92a42f8a014c7781e6f5c732cceae1ad710",
        "bytes": 702
    },
    "structural": {
        "label": "Structural patch",
        "author": "Cursor Auto",
        "sha": "1d162b5c05ca2f6c29297fd7d6d5ad2755c167049adb38b5c2a548b01526aa87",
        "receipt": "772389a0-78da-47f5-a32a-1f7d926bed5f",
        "original": "9db38a60e267fd18402d17739f3de414e968222ea6783c409b99645028290f11",
        "bytes": 2247
    },
    "antigravity": {
        "label": "Adaptive minimal patch",
        "author": "Antigravity",
        "sha": "182a41c4095660f5b68937736dc1a3d7c265108ebc8baa2318ee6ceb2ed03036",
        "bytes": 2332
    }
}
HARNESS = "b56645d930c365a653e2eaf667a82f5485aaab60f2a5375af36fa79a8abfdc02"
FIXTURE = "da9d2ee7a14851311b0d7a666830af4f05e34fba24c446149e22638809405ae5"
DEFAULT = ("snapshot", "delta")
PENDING = ("started", "stopping", "unconfirmed")


def digest(content):
    return hashlib.sha256(content.encode()).hexdigest()


def verified(name, expected):
    content = (ROOT / name).read_text(encoding="utf8")
    if digest(content) != expected:
        raise ValueError("Source differs from the reviewed version")
    return content


def prepare(pair):
    if (not isinstance(pair, (tuple, list)) or len(pair) != 2
            or not all(isinstance(n, str) and n in CATALOG for n in pair)
            or CATALOG[pair[0]]["sha"] == CATALOG[pair[1]]["sha"]):
        raise ValueError("Choose two distinct reviewed implementations")
    sources = {n: verified(n + ".mjs", CATALOG[n]["sha"]) for n in pair}
    harness = verified("bench.mjs", HARNESS)
    cases = verified("cases.json", FIXTURE)
    programs = {n: src.removeprefix("export ") + "\n" + harness.removeprefix("export ") +
                "\nreturn benchmark(" + cases + ", recover);" for n, src in sources.items()}
    return programs, {"sources": sources, "harness": harness, "cases": cases}


def _desk_chat_id():
    chat_id = os.environ.get("AESOP_DESK_CHAT_ID", "")
    return chat_id if _NATIVE_CHAT_ID.fullmatch(chat_id) else None


def _desk_client():
    folder = os.environ.get("AESOP_DESK_CLIENT", "")
    return folder if os.path.isabs(folder) and Path(folder, "desk_code_app", "room_client.py").is_file() else None


def exchange(identity, chat_id, request, code):
    """Return Desk Code's first reply and final receipt. Its client runs in a helper, never in this process."""
    folder = _desk_client()
    if folder is None:
        raise ValueError("Missing or invalid AESOP_DESK_CLIENT")
    job = json.dumps(dict(identity=identity, chat_id=chat_id, request=request, code=code)).encode()
    done = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("desk_code_worker.py")), folder],
                          input=job, capture_output=True, timeout=270,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise RuntimeError("Desk Code client failed")
    answer = json.loads(done.stdout)
    return answer["response"], answer["receipt"]


def origin():
    identity = os.environ.get("AESOP_DESK_IDENTITY")
    chat = _desk_chat_id()
    return digest(identity + "/" + chat) if identity and chat else None


def request_key(job, lane):
    parts = [job["scope"], job["origin"], job["run"], lane, job["programs"][lane]]
    return "studio.v3." + digest(json.dumps(parts, separators=(",", ":")))


def submit(request, code):
    identity = os.environ["AESOP_DESK_IDENTITY"]
    chat_id = _desk_chat_id()
    if chat_id is None:
        raise ValueError("Missing or invalid AESOP_DESK_CHAT_ID")
    response, receipt = exchange(identity, chat_id, request, code)
    execution = str(uuid.UUID(response["execution_id"]))
    expected_key = digest(f"{identity}/{chat_id}\0{request}")
    for item in (response, receipt):
        if (item.get("status") != "completed" or item.get("backend") != "docker-js"
                or item.get("unresolved_effects") is not False or item.get("error")
                or item.get("ok", True) is not True or item.get("receipt_conflict")
                or item.get("chat_id", chat_id) != chat_id or item.get("caller_identity", identity) != identity
                or item.get("lang", "js") != "js" or item.get("code_sha256", digest(code)) != digest(code)
                or item.get("idempotency_key", expected_key) != expected_key):
            raise ValueError("Unconfirmed Desk Code result")
    if (receipt.get("ok") is not True or receipt.get("execution_id") != execution
            or receipt.get("idempotency_key") != expected_key
            or receipt.get("caller_identity") != identity or receipt.get("lang") != "js"
            or receipt.get("settlement") != "isolated-exit-zero-no-tools-v1"
            or response.get("settlement") != receipt["settlement"]
            or json.dumps(receipt.get("result"), sort_keys=True, allow_nan=False) !=
               json.dumps(response.get("result"), sort_keys=True, allow_nan=False)):
        raise ValueError("Desk Code receipt mismatch")
    return receipt


def measure(job, code):
    if (job["origin"] != origin() or job["request"] != request_key(job, job["lane"])
            or digest(code) != job["programs"][job["lane"]]):
        raise ValueError("Comparison input or chat changed")
    raw = submit(job["request"], code)
    result = raw.get("result")
    if (raw.get("status") != "completed" or raw.get("backend") != "docker-js"
            or raw.get("error") or not isinstance(result, dict)):
        raise RuntimeError("Unconfirmed execution")
    values = {k: result[k] for k in ("hands", "samples", "warmBytes", "coldBytes", "p95us", "heapGrowth")}
    if any(type(v) is not int or v < 0 for v in values.values()) or (
            values["hands"], values["samples"]) != (8, 64) or not values["warmBytes"] or not values["coldBytes"]:
        raise ValueError("Invalid benchmark result")
    return dict(values, execution=str(uuid.UUID(raw["execution_id"])), backend="docker-js",
                request=job["request"], program=digest(code), status=raw["status"],
                settlement=raw["settlement"], receipt=raw["idempotency_key"])


def check_origin(store, pid):
    # The authenticated desktop owner can still review saved work offline.
    current = origin()
    if current:
        row = store.one("SELECT v FROM kv WHERE k=?", ("reconnect.origin/" + pid,))
        if row and row["v"] != current:
            raise PermissionError("This project comparison belongs to another chat")


def history(store, pid):
    check_origin(store, pid)
    rows = store.q("SELECT id,data,created FROM events WHERE kind='reconnect.v1' AND project_id=? "
                   "ORDER BY id DESC LIMIT 50", (pid,))
    return {"enabled": bool(os.environ.get("AESOP_DESK_IDENTITY") and _desk_chat_id() and _desk_client()), "catalog": CATALOG,
            "entries": [dict(json.loads(r["data"]), id=r["id"], created=r["created"]) for r in rows]}

def bundle_key(pid, run):
    return f"reconnect.v2/{pid}/{run}"


def bundle(store, pid, run):
    check_origin(store, pid)
    row = store.one("SELECT v FROM kv WHERE k=?", (bundle_key(pid, run),))
    if row is None:
        raise KeyError("No such run in this project")
    return json.loads(row["v"])


def append(store, pid, version, value, archive=None):
    with store.tx() as conn:
        row = conn.execute("SELECT id,data FROM events WHERE kind='reconnect.v1' AND project_id=? "
                           "ORDER BY id DESC LIMIT 1", (pid,)).fetchone()
        if (row[0] if row else 0) != version:
            last = json.loads(row[1]) if row else {}
            if (last.get("status") != "stopping" or last.get("run") != value.get("run")
                    or value["status"] not in ("started", "complete", "unconfirmed")):
                raise ValueError("History changed. Refresh before acting.")
            if value["status"] != "unconfirmed":
                value.update(status="stopped", lane=last["lane"], request=last["request"])
        if archive is not None:
            if value.get("schema") == 3:
                key = "reconnect.origin/" + pid
                conn.execute("INSERT OR IGNORE INTO kv(k,v) VALUES(?,?)", (key, value["origin"]))
                if conn.execute("SELECT v FROM kv WHERE k=?", (key,)).fetchone()[0] != value["origin"]:
                    raise PermissionError("Different comparison owner")
            conn.execute("INSERT INTO kv(k,v) VALUES(?,?)",
                         (bundle_key(pid, value["run"]), json.dumps(archive)))
        cur = conn.execute("INSERT INTO events(kind,project_id,data,created) VALUES(?,?,?,?)",
                           ("reconnect.v1", pid, json.dumps(value), time.time()))
        return cur.lastrowid


def action(store, pid, body, authorize):
    scope = digest(store.profile + "\0" + pid)

    def record_event(value, archive=None):
        try:
            with authorize():
                return append(store, pid, version, value, archive)
        except PermissionError:
            if op == "run" and version != body["version"]:
                # Settle an already-started job without publishing late results or replaying work.
                append(store, pid, version, dict(value, status="unconfirmed", fault="PermissionError", receipts={}))
            raise

    if not isinstance(body, dict) or type(body.get("version")) is not int or not isinstance(body.get("action"), str):
        raise ValueError("Expected a version and an action")
    version, op = body["version"], body["action"]
    fields = {"version", "action"}
    if op == "run" and "pair" in body:
        fields.add("pair")
    if op == "restore":
        fields.add("event")
    if set(body) != fields:
        raise ValueError("Unknown request fields")
    hist = history(store, pid)
    prev = (hist["entries"] or [{}])[0]
    if version != prev.get("id", 0):
        raise ValueError("Refresh comparison")
    if op == "stop" and prev.get("status") == "started":
        record_event(dict(prev, status="stopping"))
    elif op == "close" and prev.get("status") in ("unconfirmed", "stopping"):
        record_event(dict(prev, status="closed", unresolved=True))
    elif op == "restore" and prev.get("status") not in PENDING and type(body["event"]) is int:
        row = store.one("SELECT data FROM events WHERE project_id=? AND id=? AND kind='reconnect.v1'",
                        (pid, body["event"]))
        value = json.loads(row["data"]) if row else {}
        if value.get("status") != "complete" or value.get("scope") != scope:
            raise ValueError("Completed project comparison required")
        record_event(dict(value, restoredFrom=body["event"]))
    elif op in prev.get("receipts", {}) or op == "clear":
        if prev.get("status") != "complete" or prev.get("scope") != scope or len(prev["receipts"]) != 2:
            raise ValueError("Both receipts required")
        record_event(dict(prev, selected=None if op == "clear" else op))
    elif op == "run" and hist["enabled"] and prev.get("status") not in PENDING:
        pair = body.get("pair", DEFAULT)
        jobs, archive = prepare(pair)
        record = dict(schema=3, scope=scope, origin=origin(), status="started", baseVersion=version, run=uuid.uuid4().hex,
                      receipts={}, selected=None, fixture=FIXTURE, harness=HARNESS, revision=REVISION,
                      candidates={name: CATALOG[name] for name in pair},
                      programs={k: digest(v) for k, v in jobs.items()})
        for name, code in jobs.items():
            record["lane"] = name
            record["request"] = request_key(record, name)
            version = record_event(record, archive)
            archive = None
            if record["status"] == "stopped":
                return history(store, pid)
            try:
                receipt = measure(record, code)
                if any(r["execution"] == receipt["execution"] for r in record["receipts"].values()):
                    raise ValueError("Reused receipt")
                with authorize():
                    if record["origin"] != origin():
                        raise PermissionError("Chat changed during comparison")
                    record["receipts"][name] = receipt
            except Exception as error:
                record.update(status="unconfirmed", fault=type(error).__name__)
                break
        else:
            record.update(status="complete")
        record_event(record)
    else:
        raise ValueError("Unknown action, disabled route or pending receipt")
    return history(store, pid)
