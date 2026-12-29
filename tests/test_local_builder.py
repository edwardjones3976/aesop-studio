"""Local Brain as a builder: the model's answers are written here, so nothing needs the real one or a graphics card."""
import json
import os
import shutil
import subprocess
import sys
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

    def runs(self, name):
        done = subprocess.run([sys.executable, "-I", str(self.root / name)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr + (self.root / name).read_text())
        return done.stdout.strip()

    def test_new_helpers_are_defined_before_the_code_that_runs_them(self):
        main = "def main():\n    print(1)\n"
        change = "def main():\n    print(helper())\n\n\ndef helper():\n    return 2"
        for start in ('if __name__ == "__main__":\n    main()\n', "main()\n", 'print("", end="")\nif __name__ == "__main__":\n    main()\n'):
            with self.subTest(start=start):
                (self.root / "m.py").write_text(f"import os\n\n\n{main}\n\n{start}")
                local_builder.build(Engine(["m.py"], block("m.py", change)), self.root, "use a helper")
                self.assertEqual(self.runs("m.py"), "2")
                self.assertIn(f"def helper():\n    return 2\n\n\n{start}", (self.root / "m.py").read_text())
        old = "import functools\n\n\n# The size.\nSIZE = 1\n\n\n@functools.total_ordering\nclass Box:\n    size = 1\n\n    def __lt__(self, o):\n        return False\n\n\nprint(SIZE, Box.size)\n"
        for change, out in (("SIZE = double(1)\n\n\ndef double(n):\n    return n * 2", "2 1"),
                            ("class Box:\n    size = double(1)\n\n    def __lt__(self, o):\n        return False\n\n\ndef double(n):\n    return n * 2", "1 2")):
            with self.subTest(change=change):
                (self.root / "m.py").write_text(old)
                local_builder.build(Engine(["m.py"], block("m.py", change)), self.root, "double it")
                self.assertEqual(self.runs("m.py"), out)
                text = (self.root / "m.py").read_text()
                self.assertIn("# The size.\nSIZE", text)
                self.assertIn("@functools.total_ordering\nclass Box", text)
        (self.root / "only.py").write_text('import os\n\nif __name__ == "__main__":\n    print(3)\n')
        local_builder.build(Engine(["only.py"], block("only.py", "def extra():\n    return 1")), self.root, "add extra")
        self.assertEqual((self.root / "only.py").read_text(),
                         'import os\n\n\ndef extra():\n    return 1\n\n\nif __name__ == "__main__":\n    print(3)\n')

    def test_new_helpers_stand_before_a_function_that_needs_them_as_it_is_defined(self):
        old = "class Base:\n    pass\n\n\ndef main(value=1):\n    return value\n\n\ndef last():\n    return 2\n"
        for answer in ("def helper():\n    return 7\n\n\ndef main(value=helper()):\n    return value",
                       "def helper():\n    return 7\n\n\ndef main(value=7, *, more=helper()):\n    return value",
                       "class helper(Base):\n    pass\n\n\ndef main(value: helper = 7) -> helper:\n    return value"):
            with self.subTest(answer=answer):
                space: dict = {}
                exec(local_builder.merge(old, answer, "m.py"), space)
                self.assertEqual((space["main"](), space["last"]()), (7, 2))
        # Used only when called, or in annotations that are put off: the end of the file is the right place.
        old = "from __future__ import annotations\n\n\ndef main(value=1):\n    return value\n\n\nclass Base:\n    pass\n"
        merged = local_builder.merge(old, "class New(Base):\n    pass\n\n\ndef main(value: New = 7):\n    return New and value", "m.py")
        space = {}
        exec(merged, space)
        self.assertEqual(space["main"](), 7)

    def test_an_empty_file_gets_its_first_definition(self):
        for old in ("", "\n", "\n\n"):
            for name, new in (("m.py", "import math\n\n\ndef f():\n    return math.pi\n\n\ndef g():\n    return 1"),
                              ("m.py", "def f():\n    return 1"), ("m.py", "import math"),
                              ("m.ts", "export const A = 1;\nexport function f() {\n  return A;\n}")):
                with self.subTest(old=old, new=new):
                    merged = local_builder.merge(old, new, name)
                    self.assertEqual(merged.split(), new.split())
                    self.assertFalse(merged.startswith("\n"))

    def test_decorators_belong_to_their_definition(self):
        merged = local_builder.merge("import os\n\n\ndef last():\n    return os\n", "from dataclasses import dataclass\n\n\n"
                                     "@dataclass\nclass Point:\n    x: int = 3", "m.py")
        space: dict = {"__name__": "m"}
        exec(merged, space)
        self.assertEqual(space["Point"]().x, 3)
        old = "import functools\n\n\n@functools.lru_cache(\n    maxsize=2,\n)\n# kept\n@functools.wraps(print)\ndef f():\n    return 1\n\n\nX = 1\n"
        self.assertEqual("".join(c for _, c in local_builder.pieces(old, True)), old)
        self.assertEqual([n for n, _ in local_builder.pieces(old, True)], ["", "f", "X"])
        self.assertEqual(local_builder.merge(old, "def f():\n    return 2", "m.py"), old.replace("return 1", "return 2"))
        self.assertNotIn("lru_cache", local_builder.merge(old, "@functools.wraps(print)\ndef f():\n    return 2", "m.py"))
        space = {}
        exec(local_builder.merge(old, "def mark(f):\n    return f\n\n\n@mark\ndef f():\n    return 2", "m.py"), space)
        self.assertEqual(space["f"](), 2)
        old = "@Component({\n  a: 1,\n})\nexport class A {\n}\n"
        self.assertEqual(local_builder.pieces(old, False), [("A", old)])

    def test_words_about_a_helper_do_not_move_it(self):
        old = '"""Utilities, including helper."""\nfrom __future__ import annotations\n\n# helper is below\nX = 1\n\n\ndef f():\n    """Uses helper."""\n    return 1\n'
        merged = local_builder.merge(old, "def helper():\n    return 1", "m.py")
        self.assertTrue(merged.startswith(old.rstrip("\n")), merged)
        exec(merged, {})
        merged = local_builder.merge(old.replace("X = 1", "print(helper)"), "def helper():\n    return 1", "m.py")
        compile(merged, "m.py", "exec")
        self.assertLess(merged.index("def helper"), merged.index("print(helper)"))
        old = "'use strict';\n// helper is below\nconst X = 1; /* helper */\n"
        self.assertTrue(local_builder.merge(old, "function helper() {\n}", "m.js").startswith(old))

    def test_a_second_name_of_a_shared_definition_is_not_added_again(self):
        for name, old, new in (("m.py", "PRICE = TAX = 2\n", "TAX = 3"), ("m.py", "PRICE, TAX = 1, 2\n", "TAX = 3"),
                               ("m.ts", "const PRICE = 1, TAX = 2;\n", "const TAX = 3;")):
            with self.subTest(old=old), self.assertRaisesRegex(ValueError, "defines TAX in the same place as"):
                local_builder.merge(old, new, name)

    def test_imports_over_several_lines(self):
        f = "def f():\n    return pi"
        for many in ("from math import (\n    e,  # one\n    pi,\n)", "from math import (e,\n    pi)", "from math import e, \\\n    pi"):
            for old in ("", "def f():\n    return 1\n", "import os\n\n\ndef f():\n    return 1\n", many + "\n\n\ndef f():\n    return 1\n"):
                with self.subTest(many=many, old=old):
                    space: dict = {}
                    merged = local_builder.merge(old, f"{many}\nimport sys\n\n\n{f}", "m.py")
                    exec(merged, space)
                    self.assertAlmostEqual(space["f"](), 3.14159, 4)
                    self.assertEqual((merged.count(many), merged.count("import sys")), (1, 1))
        many = 'import {\n  a,\n  b,\n} from "./x.js";'
        self.assertEqual(local_builder.merge('import c from "c";\nconst X = 1;\n', many + "\nconst X = a;", "m.ts"),
                         many + '\nimport c from "c";\nconst X = a;\n')
        with self.assertRaisesRegex(ValueError, "outside any function"):
            local_builder.merge("X = 1\n", "from math import (\n    pi,\n)\nprint(pi)\nX = 2", "m.py")
        with self.assertRaisesRegex(ValueError, "outside any function"):
            local_builder.merge("X = 1\n", "import math  # (the module\nprint(math)\nX = 2", "m.py")

    def test_an_import_that_is_not_complete_is_refused(self):
        for name, answer in (("m.py", "from math import (\n    pi\nprint(1)\nX = 2"),
                             ("m.py", "from math import (\n    pi\nprint(1))\nX = 2"),
                             ("m.py", "from math import pi, \\\nprint(1)\nX = 2"),
                             ("m.py", "import math; print(1)\nX = 2"),
                             ("m.py", "from math import (\n    pi"),
                             ("m.ts", 'import {\n  a,\nrun();\nconst X = 2;'), ("m.ts", "import {\nconst X = 2;"),
                             ("m.ts", 'import {\n  a,\nrun()} from "./x.js";\nconst X = 2;')):
            with self.subTest(answer=answer), self.assertRaisesRegex(ValueError, "import that is not complete"):
                local_builder.merge("X = 1\n" if name == "m.py" else "const X = 1;\n", answer, name)
        for name, many, x in (("m.py", "from math import (\n    e,\n\n    pi,\n)", "X = 1"),
                              ("m.ts", 'import type {\n  a as b, // one\n\n  c,\n} from "./x.js";', "const X = 1;")):
            old = f"{many}\n\n{x}\n"
            self.assertEqual(local_builder.merge(old, f"{many}\n\n{x}", name), old)  # not added twice

    def test_the_first_import_of_a_file(self):
        use = "import math\n\n\ndef root(n):\n    return math.sqrt(n)"
        old = "def root(n):\n    return n\n\n\nprint(root(4))\n"
        for top in ("", "#!/usr/bin/env python3\n", "# About this file.\n\n", '"""About\nthis file."""\n', '"""About."""\nfrom __future__ import annotations\n\n\n',
                    "from __future__ import annotations\n\n"):
            with self.subTest(top=top):
                (self.root / "m.py").write_text(top + old)
                local_builder.build(Engine(["m.py"], block("m.py", use)), self.root, "use sqrt")
                text = (self.root / "m.py").read_text()
                self.assertEqual(self.runs("m.py"), "2.0")
                self.assertTrue(text.startswith(top.rstrip("\n")), text)
                self.assertIn("import math\n\n\ndef root", text)
        for top in ("", "#!/usr/bin/env node\n", "// @ts-nocheck\n", "/* License. */\n\n", "// About.\n\n'use client';\n"):
            with self.subTest(top=top):
                (self.root / "m.ts").write_text(top + "// Its root.\nexport function root(n) {\n  return n;\n}\n")
                local_builder.build(Engine(["m.ts"], block("m.ts", 'import { sqrt } from "./s";\n\nexport function root(n) {\n  return sqrt(n);\n}')),
                                    self.root, "use sqrt")
                self.assertEqual((self.root / "m.ts").read_text(), top.rstrip("\n") + ("\n\n" if top else "")
                                 + 'import { sqrt } from "./s";\n\n// Its root.\nexport function root(n) {\n  return sqrt(n);\n}\n')
        future = "from __future__ import annotations"
        self.assertEqual(local_builder.merge("import os\nA = 1\n", future + "\nA = 2", "m.py"), future + "\nimport os\nA = 2\n")

    def test_names_defined_together_are_not_lost(self):
        for name, old, bad, good in (
                ("m.ts", "export const PRICE = 10, TAX = 2;\n", "export const PRICE = 12;", "export const PRICE = 12, TAX = 2;"),
                ("m.ts", "const PRICE = 10; const TAX = 2;\n", "const PRICE = 12;", "const PRICE = 12;\nconst TAX = 2;"),
                ("m.ts", "let PRICE: Map<string, number> = f(1, 2),\n  TAX = [1, 2];\n", "let PRICE = 1;", "let PRICE = 1, TAX = [];"),
                ("m.py", "PRICE = 10; TAX = 2\n", "PRICE = 12", "PRICE = 12\nTAX = 2"),
                ("m.py", "PRICE = TAX = 2\n", "PRICE = 12", "PRICE = TAX = 12")):
            with self.subTest(old=old):
                with self.assertRaisesRegex(ValueError, "defines TAX in the same place as PRICE"):
                    local_builder.merge(old, bad, name)
                self.assertEqual(local_builder.merge(old, good, name).split(), good.split())
        for code in ("const a = { b: 1, c: 2 }, d = (x, y) => x;", "const a = '1, b = 2', d = 3; // e, f = 1", "const a: Map<A, B, C> = f<X, Y>(1), d = `, z = 1`;"):
            self.assertEqual(local_builder.bindings(code, False), {"a", "d"}, code)
        self.assertEqual(local_builder.bindings("export function a(x = 1, y = 2) {\n  const z = 1, w = 2;\n}\n", False), {"a"})

    def test_keys_in_files_never_reach_the_model_and_stay_in_the_file(self):
        key, other = "sk-" + "a1b2c3d4" * 3, "ghp_" + "Z9y8X7w6" * 3
        text = f'def connect():\n    token = "{key}"\n    return token\n\n\ndef size():\n    return 1\n'
        (self.root / "config.py").write_text(text)
        (self.root / "other.py").write_text(f'KEY = "{other}"\n')
        engine = Engine(["config.py", "other.py"], block("config.py", 'def connect():\n    token = "[REDACTED-1]"\n    return token + "!"'))
        local_builder.build(engine, self.root, "add a mark")
        for asked in engine.asked:
            self.assertNotIn(key, asked)
            self.assertNotIn(other, asked)
        self.assertIn('token = "[REDACTED-1]"', engine.asked[1])
        self.assertEqual((self.root / "config.py").read_text(), text.replace("return token\n", 'return token + "!"\n'))
        # a mark may not carry one file's key into another, and an unknown one is not written
        for mark in ("[REDACTED-2]", "[REDACTED-9]"):
            bad = block("config.py", f'def size():\n    return "{mark}"')
            self.refuses("does not stand for anything in that file", bad, bad, picked=("config.py", "other.py"))

    def test_every_place_is_checked_before_the_first_write(self):
        good = block("src/score.ts", "export const LIMIT = 9;")
        for why, bad in (("because src/types.ts is a file", good + block("src/types.ts/new.ts", "export const a = 1;")),
                         ("because src/a.ts is a file", good + block("src/a.ts", "export const a = 1;") + block("src/a.ts/b.ts", "export const a = 1;"))):
            with self.subTest(why=why):
                self.refuses(why, bad, bad)

    def test_a_failed_write_puts_everything_back(self):
        before, real = self.state(), Path.write_bytes

        def full(path, data):
            if path.name == "last.ts":
                real(path, data[:3])
                raise OSError(28, "No space left on device")
            return real(path, data)
        with mock.patch.object(Path, "write_bytes", full), self.assertRaisesRegex(ValueError, "so nothing was changed"):
            local_builder.write(self.root, {"src/score.ts": "changed\n", "new/deep/a.ts": "a\n", "new/last.ts": "long text\n"})
        self.assertEqual(self.state(), before)
        self.assertFalse((self.root / "new").exists())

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
        (self.root / ".gitignore").write_text("generated/\n")
        bad = block("src/score.ts", "export const LIMIT = 9;") + block("generated/new.ts", "export const a = 1;")
        self.refuses("generated/new.ts is ignored by this project's git", bad, bad)
        local_builder.build(Engine(["src/score.ts"], block("made/new.ts", "export const a = 1;")), self.root, "add a file")
        self.assertTrue((self.root / "made" / "new.ts").exists())


class FixRounds(unittest.TestCase):
    def test_a_follow_up_fits_what_local_brain_takes(self):
        issue = {"file": "a.py", "line": 1, "severity": "high", "problem": "p" * 240, "fix": "f" * 240}
        build = {"id": "task_b", "project_id": "p", "provider": "local-brain", "prompt": "t" * 2970}
        sup = mock.Mock(**{"get.return_value": {**build, "state": "COMPLETED"}, "create.return_value": "task_n"})
        for issues, note, provider, fits in ((3, "", "local-brain", True), (20, "", "local-brain", False), (20, "n" * 2000, "codex", True)):
            with self.subTest(issues=issues, provider=provider):
                sup.create.reset_mock()
                sup.get.return_value["provider"] = provider
                rec = {"state": "DONE", "reviewer": "claude", "issues": [issue] * issues}
                with mock.patch.object(team, "get", return_value=rec), mock.patch.object(team, "_put"), mock.patch.object(team, "plan"):
                    if not fits:
                        with self.assertRaisesRegex(ValueError, "pick fewer"):
                            team.send_fixes(None, sup, mock.Mock(), "task_b", None, note)
                        sup.create.assert_not_called()
                        continue
                    team.send_fixes(None, sup, mock.Mock(), "task_b", None, note)
                prompt = sup.create.call_args[0][2]
                self.assertEqual(prompt.count("p" * 240), issues)
                if provider == "local-brain":
                    self.assertLessEqual(len(prompt), local_builder.MAX_TASK)
                else:
                    self.assertIn("t" * 2970, prompt)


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
