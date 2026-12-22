export function recover(sample, previous) {
  const { seed, seat, rev, latest, base, view } = sample;
  const fullWire = JSON.stringify({ k: 0, s: seed, e: seat, r: latest, v: view });
  const state = { seed, seat, rev: latest, view: structuredClone(view) };
  if (
    !previous ||
    previous.seed !== seed ||
    previous.seat !== seat ||
    previous.rev !== rev ||
    !same(previous.view, base)
  ) {
    return { state, wire: fullWire };
  }
  const ops = [];
  diff(base, view, [], ops);
  if (ops.length === 0) {
    const emptyWire = JSON.stringify({ k: 1, s: seed, e: seat, f: rev, r: latest, p: [] });
    return { state, wire: byteLen(emptyWire) <= byteLen(fullWire) ? emptyWire : fullWire };
  }
  const patchWire = JSON.stringify({ k: 1, s: seed, e: seat, f: rev, r: latest, p: ops });
  return { state, wire: byteLen(patchWire) < byteLen(fullWire) ? patchWire : fullWire };
}

function byteLen(text) {
  return Buffer.byteLength(text, "utf8");
}

function same(a, b) {
  if (Object.is(a, b)) return true;
  if (a === null || b === null || typeof a !== "object" || typeof b !== "object") return false;
  const aArr = Array.isArray(a);
  if (aArr !== Array.isArray(b)) return false;
  if (aArr) {
    if (a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (!same(a[i], b[i])) return false;
    return true;
  }
  const ka = Object.keys(a);
  const kb = Object.keys(b);
  if (ka.length !== kb.length) return false;
  for (const k of ka) {
    if (!Object.hasOwn(b, k) || !same(a[k], b[k])) return false;
  }
  return true;
}

function diff(a, b, path, ops) {
  if (same(a, b)) return;
  if (
    a === null ||
    b === null ||
    typeof a !== "object" ||
    typeof b !== "object" ||
    Array.isArray(a) !== Array.isArray(b)
  ) {
    ops.push(["s", path, structuredClone(b)]);
    return;
  }
  if (Array.isArray(a)) {
    if (a.length !== b.length) {
      ops.push(["s", path, structuredClone(b)]);
      return;
    }
    for (let i = 0; i < a.length; i++) diff(a[i], b[i], [...path, i], ops);
    return;
  }
  for (const k of Object.keys(a)) {
    if (!Object.hasOwn(b, k)) ops.push(["d", [...path, k]]);
    else diff(a[k], b[k], [...path, k], ops);
  }
  for (const k of Object.keys(b)) {
    if (!Object.hasOwn(a, k)) ops.push(["s", [...path, k], structuredClone(b[k])]);
  }
}
