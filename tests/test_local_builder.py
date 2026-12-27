"""Local Brain as a builder: the model's answers are written here, so nothing needs the real one or a graphics card."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["AESOP_SIMULATED_ROUTE"] = "1"
os.environ["AESOP_PROBE_OFFLINE"] = "1"

from aesop_studio import local_builder, providers, team  # noqa: E402
from aesop_studio.services import Services  # noqa: E402
from aesop_studio.store import Store  # noqa: E402
from aesop_studio.tasks import Supervisor  # noqa: E402
from tests.test_local_brain import FAKE  # noqa: E402

SCORE = """import { max } from "./math";
import type { Bid } from "./types";

// How a bid is ranked.
export function rank(bid: Bid): number {
  const text = `
level`;
  return bid.level * 3;
}

export const LIMIT = 7;

export function over(bid: Bid): boolean {
  return bid.level > LIMIT;
}
"""
TYPES = "export interface Bid {\n  level: number;\n}\n\nexport type Unused = string;\n"


def block(name, code, kind="FILE"):
    return f"I change it.\n\n{kind}: {name}\n```ts\n{code}\n```\n"


class Engine:
    """Answers the pick with `picked` and each edit with the next of `answers`."""
    def __init__(self, picked, *answers, finish="stop"):
        self.picked, self.answers, self.finish, self.asked = picked, list(answers), finish, []

    def chat(self, messages, *, max_tokens, json_schema=None):
        self.asked.append(messages[1]["content"])
        if json_schema:
            return {"content": json.dumps({"files": self.picked})}
        return {"content": self.answers.pop(0), "finish_reason": self.finish}


class Builder(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp / "p"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "score.ts").write_bytes(SCORE.encode())
        (self.root / "src" / "types.ts").write_bytes(TYPES.encode())
        (self.root / ".env").write_text("KEY=1")
        (self.root / "notes.md").write_text("# Notes\n")

    def score(self):
        return (self.root / "src" / "score.ts").read_bytes().decode()

    def state(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob("*") if p.is_file()}

    def refuses(self, why, *answers, picked=("src/score.ts",), **kw):
        before = self.state()
        with self.assertRaisesRegex(ValueError, why):
            local_builder.build(Engine(list(picked), *answers, **kw), self.root, "change rank")
        self.assertEqual(self.state(), before)

    def test_one_function_is_replaced_and_the_rest_stays(self):
        new = "export function rank(bid: Bid): number {\n  return bid.level * 4;\n}"
        engine = Engine(["src/score.ts"], block("src/score.ts", new))
        report = local_builder.build(engine, self.root, "rank should multiply by 4")
        old = SCORE[SCORE.index("export function rank"):SCORE.index("\nexport const LIMIT")]
        self.assertEqual(self.score(), SCORE.replace(old, new + "\n"))
        self.assertIn("I change it.", report)
        self.assertIn("Changed: src/score.ts", report)
        self.assertIn("nothing has been tested", report)
        self.assertIn("interface Bid", engine.asked[1])     # the types the code uses are shown
        self.assertNotIn("Unused", engine.asked[1])
        self.assertNotIn(".env", engine.asked[0])

    def test_new_definitions_imports_and_files(self):
        answer = block("src/score.ts", 'import { min } from "./math";\n\nexport function low(b: Bid) {\n  return min(b.level, 1);\n}') \
            + block("src/math.ts", "export const min = Math.min;")
        local_builder.build(Engine(["src/score.ts"], answer), self.root, "add low")
        self.assertTrue(self.score().startswith('import { min } from "./math";\nimport { max }'))
        self.assertTrue(self.score().endswith("}\n\nexport function low(b: Bid) {\n  return min(b.level, 1);\n}\n"))
        self.assertEqual((self.root / "src" / "math.ts").read_text(), "export const min = Math.min;\n")

    def test_windows_line_ends_stay(self):
        (self.root / "src" / "score.ts").write_bytes(SCORE.replace("\n", "\r\n").encode())
        local_builder.build(Engine(["src/score.ts"], block("src/score.ts", "export const LIMIT = 9;")), self.root, "limit 9")
        self.assertEqual(self.score(), SCORE.replace("LIMIT = 7", "LIMIT = 9").replace("\n", "\r\n"))

    def test_python_and_whole_files(self):
        code = 'import os\n\n\n@cached\ndef a():\n    """One\ndef fake(): two."""\n    return 1\n\n\ndef b():\n    return 2\n'
        (self.root / "m.py").write_text(code)
        local_builder.build(Engine(["m.py", "notes.md"], block("m.py", "def b():\n    return 3")
                                   + block("notes.md", "# Better", "WHOLE FILE")), self.root, "b is 3")
        self.assertEqual((self.root / "m.py").read_text(), code.replace("return 2", "return 3"))
        self.assertEqual((self.root / "notes.md").read_text(), "# Better\n")

    def test_pieces_join_to_the_same_text(self):
        for path in (Path(local_builder.__file__), Path(team.__file__), Path(providers.__file__)):
            text = path.read_text(encoding="utf-8")
            self.assertEqual("".join(c for _, c in local_builder.pieces(text, True)), text)
        self.assertEqual("".join(c for _, c in local_builder.pieces(SCORE, False)), SCORE)

    def test_files_outside_the_project_or_hidden_are_refused(self):
        for name in ("../out.ts", "/etc/x.ts", "C:/x.ts", "src\\x.ts", ".env", ".github/x.ts", ".git/x.ts", "node_modules/x.js",
                     "run.ps1", "run.bat", "secrets.json", "src/../../out.ts", "x.ts:y.ts"):
            with self.subTest(name=name):
                self.assertFalse(local_builder.allowed(self.root, name))
                bad = block(name, "export const a = 1;")
                self.refuses("not a file this builder may change", bad, bad)
        self.assertFalse((self.tmp / "out.ts").exists())

    @unittest.skipIf(os.name == "nt", "links need a permission on Windows")
    def test_links_are_not_followed(self):
        (self.tmp / "away").mkdir()
        (self.tmp / "away" / "x.ts").write_text("export const a = 1;\n")
        (self.root / "link").symlink_to(self.tmp / "away")
        self.assertNotIn("link/x.ts", local_builder.project_files(self.root))
        bad = block("link/x.ts", "export const a = 2;")
        self.refuses("not a file this builder may change", bad, bad)

    def test_bad_answers_change_nothing(self):
        good = "export const LIMIT = 9;"
        for why, bad in (("no FILE line", "Just do it."),
                         ("leaves code out", block("src/score.ts", good + "\n// ... rest unchanged")),
                         ("outside any function", block("src/score.ts", "rank(1);")),
                         ("has not read it", block("src/types.ts", "export type Unused = number;")),
                         ("two blocks", block("src/score.ts", good) * 2)):
            with self.subTest(why=why):
                self.refuses(why, bad, bad)
        self.refuses("not a file", block("src/new.ts", good) + block("../x.ts", good), block("src/new.ts", good) + block("../x.ts", good))
        self.refuses("length limit", block("src/score.ts", good), block("src/score.ts", good), finish="length")
        self.refuses("already read that way", block("src/score.ts", "export const LIMIT = 7;"))

    def test_a_second_try_is_told_what_was_wrong(self):
        engine = Engine(["src/score.ts"], "Done!", block("src/score.ts", "export const LIMIT = 9;"))
        local_builder.build(engine, self.root, "limit 9")
        self.assertIn("could not be used: the answer holds no FILE line", engine.asked[-1])
        self.assertIn("LIMIT = 9", self.score())

    def test_it_may_say_that_it_cannot(self):
        self.refuses("It says: saveRoom is not here", "CANNOT: saveRoom is not here")

    def test_git_ignored_files_are_not_listed(self):
        if not shutil.which("git"):
            self.skipTest("needs git")
        subprocess.run(["git", "-C", str(self.root), "init", "-q"], check=True)
        (self.root / ".gitignore").write_text("notes.md\n")
        self.assertEqual(local_builder.project_files(self.root), ["src/score.ts", "src/types.ts"])


class BuildInStudio(unittest.TestCase):
    """The whole way: a build task, the child process, the change, and tests that wait for the owner."""
    def test_build_then_tests_wait_for_the_owner(self):
        tmp = Path(tempfile.mkdtemp(prefix="aesop-builder-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        root, fake = tmp / "p", tmp / "LocalBrain"
        root.mkdir()
        fake.mkdir()
        (root / "calc.py").write_text("LIMIT = 7\n", encoding="utf-8")
        (root / "test_calc.py").write_text("import unittest\nclass T(unittest.TestCase):\n    def test_a(self):\n"
                                           "        from calc import LIMIT\n        self.assertEqual(LIMIT, 9)\n", encoding="utf-8")
        for name, text in FAKE.items():
            text = text.replace('            log("write")\n', '            if "files" in json_schema["properties"]:\n'
                                '                return {"content": json.dumps({"files": ["calc.py"]})}\n            log("write")\n')
            (fake / name).write_text(text, encoding="utf-8")
        (tmp / "model.gguf").write_bytes(b"x")
        (fake / "brain_config.json").write_text(json.dumps({"model_name": "M", "model_path": str(tmp / "model.gguf")}))
        env = {"AESOP_LOCAL_BRAIN_ROOT": str(fake), "FAKE_ANSWER": "Set it to 9.\n\nFILE: calc.py\n```python\nLIMIT = 9\n```"}
        self.enterContext(mock.patch.dict(os.environ, env))
        store = Store(tmp / "d")
        self.addCleanup(store.close)
        sup = Supervisor(store)
        svc = Services(store, sup)
        providers.refresh(store)
        cached = providers.cached(store)
        cached["local-brain"]["state"] = "READY_LOCAL"
        self.enterContext(mock.patch.object(providers, "cached", lambda _store: cached))
        project = svc.create_project("P", str(root), "simulated")
        store.x("INSERT INTO kv(k,v) VALUES(?, 'on')", (f"agent_ack:{project['id']}",))
        tid = sup.create(project, "local-brain", "make the limit 9", mode="agent", timeout=30)
        team.plan(store, tid, None)
        team.watch(store, sup, svc, tid)
        end = time.time() + 30
        while team.get(store, tid)["tests"]["state"] == "WAITING" and time.time() < end:
            time.sleep(0.1)
        task = sup.get(tid)
        self.assertEqual(task["state"], "COMPLETED", task["error"])
        self.assertEqual((root / "calc.py").read_text(encoding="utf-8"), "LIMIT = 9\n")
        self.assertEqual(json.loads(task["changed_files"])["modified"], ["calc.py"])
        self.assertEqual(team.get(store, tid)["tests"]["state"], "SKIPPED")  # its code has not run on this PC
        self.assertIn("Tests: not run (read this change", team._tests_text(team.get(store, tid)["tests"]))
        self.assertEqual(team.run_tests(store, sup, svc, tid)["state"], "PASSED")  # the owner's click
        self.assertEqual((fake / "log.txt").read_text().split(), ["lb-brain", "start", "stop"])


if __name__ == "__main__":
    unittest.main()
