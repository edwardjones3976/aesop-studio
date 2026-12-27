"""Dictation in the prompt boxes: speech stays on this PC, words are never lost, and nothing is sent by itself."""
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

HARNESS = r"""
const assert = require("node:assert/strict");
class El {
  constructor() { this.attrs = {}; this.on = {}; this.cls = new Set(); this.isConnected = true; this.textContent = "";
    this.classList = { toggle: (c, v) => (v ? this.cls.add(c) : this.cls.delete(c)) }; }
  setAttribute(k, v) { this.attrs[k] = v; }
}
class Box extends El {
  constructor(v = "") { super(); this.value = v; this.selectionStart = this.selectionEnd = v.length; this.inputs = 0; }
  setRangeText(t, a, b) { this.value = this.value.slice(0, a) + t + this.value.slice(b); this.selectionStart = this.selectionEnd = a + t.length; }
  dispatchEvent(e) { if (e.type === "input") this.inputs++; }
  focus() {}
}
const h = (tag, attrs) => { const e = new El(); for (const [k, v] of Object.entries(attrs || {})) k === "onclick" ? (e.click = v) : e.setAttribute(k, v); return e; };
const icon = () => null, $ = (id) => id;
const watching = new Set();
class MutationObserver { constructor(f) { this.f = f; } observe(el) { assert.equal(el, "view"); watching.add(this); } disconnect() { watching.delete(this); } }
let said = null; const banner = (msg) => { said = msg; };
let navLang = "en-US"; Object.defineProperty(globalThis, "navigator", { value: { get language() { return navLang; } }, configurable: true });
let local = "available", installs = 0, recs = [];
class Rec {
  constructor() { recs.push(this); this.calls = []; }
  static async available(o) { assert.equal(o.processLocally, true); return typeof local === "function" ? local(o.langs[0]) : local; }
  static async install(o) { assert.equal(o.processLocally, true); installs++; return true; }
  start() { this.calls.push("start"); this.onstart(); }
  stop() { this.calls.push("stop"); }
  abort() { this.calls.push("abort"); }
  hear(...rs) { this.onresult({ resultIndex: 0, results: rs.map(([transcript, isFinal]) => Object.assign([{ transcript }], { isFinal })) }); }
}
Object.defineProperty(Rec.prototype, "processLocally", { value: false, writable: true, configurable: true });
const window = { SpeechRecognition: Rec };
const tick = () => new Promise((r) => setImmediate(r));
"""

CASES = r"""
const on = async (v) => { const ta = new Box(v), d = dictation(ta); d.button.click(); await tick(); await tick(); return { ta, d, rec: recs.at(-1) }; };
(async () => {
  // Speech is recognised on this PC, and finished words are typed in with the spaces they need.
  let { ta, d, rec } = await on("Fix the");
  assert.equal(rec.processLocally, true); assert.equal(d.button.attrs["aria-pressed"], "true");
  rec.hear(["login", false]); assert.equal(ta.value, "Fix the", "unconfirmed words stay out of the box");
  rec.hear(["login page", true]); assert.equal(ta.value, "Fix the login page"); assert.equal(ta.inputs, 1);
  ta.selectionStart = 0; ta.selectionEnd = 3; rec.hear(["quickly", true]);
  assert.equal(ta.value, "Fix quickly the login page", "a selection is kept");
  // Send waits for the last words.
  let sent = false; const wait = d.finish().then(() => { sent = true; });
  await tick(); assert.equal(sent, false); assert.deepEqual(rec.calls, ["start", "stop"]);
  ta.selectionStart = ta.selectionEnd = ta.value.length; rec.hear(["today", true]); rec.onend(); await wait;
  assert.equal(ta.value, "Fix quickly the login page today"); assert.equal(d.button.attrs["aria-pressed"], "false");
  await d.finish(); // idle: returns at once

  // A recogniser that never answers cannot hold Send, and the words it showed are kept.
  ({ ta, d, rec } = await on("")); rec.hear(["hello there", false]); await d.finish();
  assert.equal(ta.value, "hello there"); assert.ok(rec.calls.includes("abort"));

  // Leaving the page or starting in another box turns the microphone off; a late result goes nowhere.
  ({ ta, d, rec } = await on("")); const other = await on("");
  assert.ok(rec.calls.includes("abort")); rec.hear(["late", true]); assert.equal(ta.value, "");
  other.ta.isConnected = false; other.rec.hear(["gone", false]); endDictation();
  assert.ok(other.rec.calls.includes("abort")); assert.equal(other.ta.value, "");

  // The box can also be removed without leaving the page, as when its conversation is deleted.
  ({ ta, d, rec } = await on("")); ta.isConnected = false; [...watching].forEach((w) => w.f());
  assert.ok(rec.calls.includes("abort")); assert.equal(watching.size, 0);

  // Errors and pauses release the button, and a blocked microphone is explained.
  ({ ta, d, rec } = await on("")); rec.onerror({ error: "not-allowed" });
  assert.match(said, /blocked/); assert.equal(d.button.attrs["aria-pressed"], "false");
  ({ ta, d, rec } = await on("")); rec.onend(); assert.equal(d.button.attrs["aria-pressed"], "false");

  // The first use downloads the speech files, then waits for a new press before it opens the microphone.
  local = "downloadable"; let n = recs.length; ({ d } = await on("")); await tick();
  assert.equal(installs, 1); assert.equal(recs.length, n); assert.equal(d.button.attrs["aria-pressed"], "false");

  // Another kind of English falls back to US English; another language does not.
  local = (l) => (l === "en-US" ? "available" : "unavailable"); navLang = "en-NZ";
  ({ d, rec } = await on("")); assert.equal(rec.lang, "en-US"); endDictation();
  navLang = "fr-FR"; n = recs.length; await on(""); assert.equal(recs.length, n); assert.match(said, /fr-FR/);

  // A browser that could only send the audio away is refused.
  delete Rec.prototype.processLocally; local = "available"; await on("");
  assert.equal(recs.length, n); assert.match(said, /on this PC/);
})().catch((e) => { console.error(e); process.exit(1); });
"""


class Dictation(unittest.TestCase):
    def test_dictation_control(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        src = (ROOT / "static" / "app.js").read_text(encoding="utf-8")
        start = src.index("// ---------- dictation: speech to text")
        code = src[start:src.index("// ---------- photos, files and folders in chat", start)]
        r = subprocess.run([node, "-"], input=HARNESS + code + CASES, capture_output=True, text=True,
                           encoding="utf-8", timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)


if __name__ == "__main__":
    unittest.main()
