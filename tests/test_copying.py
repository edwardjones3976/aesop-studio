"""Copying answers: the exact text is copied, code is split out whole, and redraws leave selected text alone."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
const assert = require("node:assert/strict");
class El {
  constructor(text = "") { this.kids = []; this.text = text; this.attrs = {}; this.dataset = {}; this.sets = 0; }
  get children() { return this.kids; }
  get textContent() { return this.text; } set textContent(v) { this.text = v; this.sets++; }
  setAttribute(k, v) { this.attrs[k] = v; }
  querySelector() { return new El(); } replaceWith() {} focus() {} select() { selected = this.value; }
  append(k) { if (typeof k === "string") this.text += k; else this.insertBefore(k, null); }
  insertBefore(k, at) { moves++; k.remove(); this.kids.splice(at ? this.kids.indexOf(at) : this.kids.length, 0, k); k.parent = this; }
  remove() { if (this.parent) { this.parent.kids = this.parent.kids.filter((x) => x !== this); this.parent = null; } }
}
let moves = 0, selected = null, allowed = true, legacy = true, clip = null;
const h = (tag, attrs, ...kids) => { const e = new El(kids.filter((k) => typeof k === "string").join("")); e.attrs = { ...attrs }; e.kids = kids.filter((k) => k instanceof El); return e; };
const icon = () => new El();
const document = { activeElement: null, body: new El(), querySelectorAll: () => [], execCommand: () => { if (legacy) clip = selected; return legacy; } };
Object.defineProperty(globalThis, "navigator", { value: { clipboard: { writeText: async (t) => { if (!allowed) throw new Error("blocked"); clip = t; } } }, configurable: true });
globalThis.setTimeout = () => 0; globalThis.clearTimeout = () => {};
"""

CASES = r"""
(async () => {
  // Fenced code is separated from the text around it, whole and unindented; other text is untouched.
  assert.deepEqual(splitFences("a\n\n```py\nx = 1\n\n  y\n```\nb"), [{ text: "a\n" }, { code: "x = 1\n\n  y", lang: "py" }, { text: "b" }]);
  assert.deepEqual(splitFences("1. do\n   ```\n   one\n     two\n   ```"), [{ text: "1. do" }, { code: "one\n  two", lang: "" }]);
  assert.deepEqual(splitFences("````md\n```\nin\n```\n````"), [{ code: "```\nin\n```", lang: "md" }], "a longer fence holds a shorter one");
  assert.deepEqual(splitFences("~~~\ncut off"), [{ code: "cut off", lang: "" }], "an answer that stops inside code keeps it");
  assert.deepEqual(splitFences("use ```x``` here"), [{ text: "use ```x``` here" }]);

  // The button copies the source text exactly and says what happened, also when the browser blocks the clipboard.
  const click = async (b) => { let stopped = false; await b.onclick({ preventDefault: () => { stopped = true; } }); assert.ok(stopped); return b.attrs["aria-label"]; };
  const raw = "# T\n\n```\ncode\n```\n"; const b = copyBtn(() => raw, "answer");
  assert.equal(b.attrs["aria-label"], "Copy answer");
  assert.equal(await click(b), "Copied"); assert.equal(clip, raw);
  clip = null; allowed = false; assert.equal(await click(b), "Copied"); assert.equal(clip, raw); assert.equal(document.body.kids.length, 0);
  legacy = false; assert.equal(await click(b), "Copy blocked");
  assert.equal(await click(copyBtn(() => "", "output")), "Nothing to copy");

  // Streaming text grows in place.
  const s = new El(); growText(s, "one"); growText(s, "one two"); growText(s, "one two");
  assert.equal(s.text, "one two"); assert.equal(s.sets, 1); growText(s, "new"); assert.equal(s.text, "new");

  // A redraw keeps unchanged messages in the page without moving them, so a selection in them survives.
  const list = new El(); const item = (k) => [k, () => new El(k)]; const shown = () => list.kids.map((x) => x.text).join();
  syncList(list, [item("a"), item("b"), item("wait")]); const [a] = list.kids; moves = 0;
  syncList(list, [item("a"), item("b"), item("done"), item("c")]);
  assert.equal(shown(), "a,b,done,c"); assert.equal(list.kids[0], a); assert.equal(moves, 2, "only the two new items are inserted");
  syncList(list, [item("c"), item("a")]); assert.equal(shown(), "c,a");
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Copying(unittest.TestCase):
    def test_copying(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        start = src.index("// ---------- copying ----------")
        code = src[start:src.index("// ---------- dialogs ----------", start)]
        r = subprocess.run([node, "-"], input=HARNESS + code + CASES, capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
