"use strict";
// The DOM prints a skipped child (null/undefined/false) as text ("null"); drop them everywhere, as h() already does.
for (const P of [Element.prototype, DocumentFragment.prototype]) for (const m of ["replaceChildren", "append", "prepend"]) {
  const orig = P[m]; P[m] = function (...kids) { return orig.apply(this, kids.filter((k) => k !== null && k !== undefined && k !== false)); };
}
// All untrusted text is rendered with textContent via h(); never assign raw HTML.
const S = { csrf: "", profile: "", routes: {}, projects: [], project: null, tab: "chat", conv: null, convTitle: "", global: null, poll: null,
  streams: {}, streamUpd: {}, streamConv: null, chatGen: 0, msgSig: "", taskSel: null, preview: null,
  itab: "preview", inspPref: true, ov: null, lay: { tab: "chat", w: {} }, activity: "" };

function h(tag, attrs = {}, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  for (const k of kids.flat()) if (k !== null && k !== undefined && k !== false) el.append(k instanceof Node ? k : String(k));
  return el;
}
const $ = (id) => document.getElementById(id);
const fmtTime = (t) => (t ? new Date(t * 1000).toLocaleString() : "—");
const fmtClock = (t) => {
  if (!t) return "";
  const d = new Date(t * 1000); const now = new Date();
  return d.toDateString() === now.toDateString() ? d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })
    : d.toLocaleDateString([], { month: "short", day: "numeric" }) + " " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
};
// Real sub-cent spend must never read as $0.00: show 6 decimals below one cent, "<$0.000001" below that.
const fineUsd = (v) => (v === 0 ? "$0.00" : v < 0.000001 ? "<$0.000001" : v < 0.01 ? `$${v.toFixed(6)}` : `$${v.toFixed(2)}`);
const usd = (v) => (typeof v === "number" && isFinite(v) ? fineUsd(Math.abs(v)) .replace("$", v < 0 ? "-$" : "$") : "—");
const fmtCost = (v) => fineUsd(v);
const tone = (s) => {
  s = String(s);
  if (/^proposed$/i.test(s)) return "info";
  if (/DISABLED|unread|UNVERIFIED/i.test(s)) return "warn";
  return /COMPLETED|READY_INCLUDED|READY_LOCAL|READY_METERED|generated|cited|read|saved|current|ok/i.test(s) ? "ok"
    : /FAILED|BLOCKED|UNAVAILABLE|failed|unavailable|unsupported|malformed|too_large|encrypted|conflict|bad/i.test(s) ? "bad"
    : /RUNNING|STARTING|RESERVED|submitted|AUTH|HANDOFF|DISABLED|UNKNOWN|INTERRUPTED|stale|unread|SIMULATED/i.test(s) ? "warn" : "";
};
const statePill = (s) => h("span", { class: "pill " + tone(s) }, s);
const DONE = ["COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED", "BLOCKED_OWNER", "EFFECT_UNKNOWN"];
const USABLE = ["READY_INCLUDED", "READY_LOCAL", "SIMULATED", "READY_METERED"];
const routeOffered = (id, r) => !r.hidden || (S.project && id === S.project.provider_default);
const usableRoutes = () => Object.entries(S.routes).filter(([id, r]) => USABLE.includes(r.state) && routeOffered(id, r));
// New projects never inherit another project's hidden default (openai-api / perplexity-orchestrator).
const newProjectChoices = (routes) => ({
  usable: Object.entries(routes).filter(([, r]) => USABLE.includes(r.state) && !r.hidden),
  disabled: Object.entries(routes).filter(([, r]) => r.state === "READY_METERED_DISABLED" && !r.hidden).map(([id]) => id),
});
const isMetered = (r) => !!r && /METERED/.test(r.state || "");
// The access route is always shown next to the provider so billing is never ambiguous.
const access = (state) => state === "READY_INCLUDED" ? "official CLI · plan quota"
  : state === "READY_LOCAL" ? "local model · $0 provider spend"
  : /^READY_METERED/.test(state || "") ? "separately billed API"
  : state === "HANDOFF_ONLY" ? "native-site handoff"
  : state === "SIMULATED" ? "simulated test route"
  : state === "AUTH_REQUIRED" ? "sign-in needed" : "unavailable";
const hashIdx = (s, n) => { let x = 0; for (const c of String(s)) x = (x * 31 + c.charCodeAt(0)) >>> 0; return x % n; };
const initials = (s) => { const w = String(s || "?").trim().split(/[\s_\-.]+/).filter(Boolean); return ((w[0] || "?")[0] + (w.length > 1 ? w[1][0] : (w[0] || "").slice(1, 2))).toUpperCase(); };
const WS = { chat: "Chat", agent: "Build", arena: "Arena", memory: "Memory", artifacts: "Saved" }; // research lives inside Chat
const GL = { "local-brain": "Local Brain", providers: "Providers", evidence: "Evidence" };

// ---------- icons (inline SVG via createElementNS; no markup strings) ----------
const SVGNS = "http://www.w3.org/2000/svg";
const ICONS = {
  plus: "M12 5v14M5 12h14", image: "M4 5h16v14H4zM4 16l5-5 4 4 3-3 4 4M15.5 8.5h.01", chat: "M21 12a8 8 0 0 1-11.6 7.1L4 20l1-4.4A8 8 0 1 1 21 12z",
  file: "M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8zM14 3v5h5", terminal: "M4 17l6-5-6-5M12 19h8",
  chevL: "M15 6l-6 6 6 6", chevR: "M9 6l6 6-6 6", search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4", globe: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM3 12h18M12 3c2.5 2.5 3.5 6 3.5 9s-1 6.5-3.5 9c-2.5-2.5-3.5-6-3.5-9s1-6.5 3.5-9z", layers: "M12 3l9 5-9 5-9-5 9-5zM3 13l9 5 9-5",
  bookmark: "M6 3h12v18l-6-4-6 4z", providers: "M9 2v6M15 2v6M6 8h12v3a6 6 0 0 1-12 0zM12 17v5",
  evidence: "M3 21h18M6 17v-5M11 17V6M16 17v-8M21 17v-3",
  localbrain: "M12 3a4 4 0 0 0-4 4v1a3 3 0 0 0-2 5.2A3 3 0 0 0 8 18h1v3h6v-3h1a3 3 0 0 0 2-4.8A3 3 0 0 0 16 8V7a4 4 0 0 0-4-4z",
  mic: "M12 3a3 3 0 0 0-3 3v5a3 3 0 0 0 6 0V6a3 3 0 0 0-3-3zM5 11a7 7 0 0 0 14 0M12 18v3M9 21h6",
  settings: "M4 7h9M17 7h3M4 17h3M11 17h9M17 7a2 2 0 1 1-4 0 2 2 0 0 1 4 0zM11 17a2 2 0 1 1-4 0 2 2 0 0 1 4 0z",
  send: "M12 19V5M5 12l7-7 7 7", eye: "M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12zM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0z",
  clip: "M21 11l-8.5 8.5a5 5 0 0 1-7-7L14 4a3.5 3.5 0 0 1 5 5l-8.5 8.5a2 2 0 0 1-3-3L15 7",
  folder: "M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z", check: "M5 12l5 5L20 7", x: "M6 6l12 12M18 6L6 18",
  alert: "M12 9v4M12 17h.01M10.3 3.9L1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z",
  info: "M12 16v-4M12 8h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0z", refresh: "M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5",
  download: "M12 4v12M7 11l5 5 5-5M4 20h16", menu: "M4 6h16M4 12h16M4 18h16",
  archive: "M3 4h18v4H3zM5 8v12h14V8M10 12h4", stop: "M7 7h10v10H7z", sparkle: "M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8z",
  clock: "M12 7v5l3 2M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z", link: "M10 14a4 4 0 0 0 5.7 0l3-3a4 4 0 0 0-5.7-5.7l-1 1M14 10a4 4 0 0 0-5.7 0l-3 3a4 4 0 0 0 5.7 5.7l1-1",
  shield: "M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z", db: "M4 6c0-1.7 3.6-3 8-3s8 1.3 8 3-3.6 3-8 3-8-1.3-8-3zM4 6v12c0 1.7 3.6 3 8 3s8-1.3 8-3V6M4 12c0 1.7 3.6 3 8 3s8-1.3 8-3",
  dollar: "M12 2v20M17 6H9.5a3.5 3.5 0 0 0 0 7h5a3.5 3.5 0 0 1 0 7H6", note: "M4 4h16v16H4zM8 9h8M8 13h8M8 17h5",
  help: "M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3M12 17h.01M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0z",
  panel: "M3 4h18v16H3zM15 4v16", signout: "M10 4H5v16h5M15 8l4 4-4 4M19 12H9", more: "M12 5h.01M12 12h.01M12 19h.01", users: "M16 19v-1a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v1M9 10a3 3 0 1 0 0-6 3 3 0 0 0 0 6zM22 19v-1a4 4 0 0 0-3-3.9M16 4.1a3 3 0 0 1 0 5.8", diff: "M12 3v12M6 9h12M6 21h12", trash: "M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3",
  columns: "M4 4h6v16H4zM14 4h6v16h-6z", copy: "M9 9h11v11H9zM5 15V4h11", wand: "M4 20L16 8M14 4l1 2 2 1-2 1-1 2-1-2-2-1 2-1zM19 12l.7 1.3L21 14l-1.3.7L19 16l-.7-1.3L17 14l1.3-.7z",
};
function icon(name, cls = "") {
  const s = document.createElementNS(SVGNS, "svg");
  s.setAttribute("viewBox", "0 0 24 24"); s.setAttribute("class", ("ico " + cls).trim());
  s.setAttribute("aria-hidden", "true"); s.setAttribute("focusable", "false");
  const p = document.createElementNS(SVGNS, "path"); p.setAttribute("d", ICONS[name] || ICONS.info); s.append(p);
  return s;
}
function decorateIcons(root = document) {
  root.querySelectorAll("[data-icon]").forEach((el) => { if (!el.querySelector(":scope > svg")) el.prepend(icon(el.dataset.icon)); });
}

// ---------- building blocks ----------
function empty(ico, title, text, ...actions) {
  const one = text ? String(text).split(/(?<=[.!?])\s+/)[0] : "";
  return h("div", { class: "empty" }, h("div", { class: "eico" }, icon(ico)),
    h("div", { class: "et" }, title ? h("strong", {}, title) : null, one ? h("p", {}, one) : null, actions.length ? h("div", { class: "row" }, actions[0]) : null));
}
function section(title, desc, ...kids) {
  return h("section", { class: "section" }, h("div", { class: "section-head" }, h("h2", {}, title), desc ? h("p", {}, desc) : null), ...kids);
}
function table(headers, rows, caption) {
  return h("div", { class: "tablewrap" }, h("table", {}, caption ? h("caption", {}, caption) : null,
    h("thead", {}, h("tr", {}, ...headers.map((x) => h("th", {}, x)))), h("tbody", {}, ...rows)));
}
function btn(label, onclick, cls = "", ico) { return h("button", { class: "btn " + cls, type: "button", onclick }, ico ? icon(ico) : null, label); }
function routeDot(id) { const r = S.routes[id]; return h("span", { class: "dot " + (r ? tone(r.state) : ""), "aria-hidden": "true" }); }
// Owner naming rule: routes are always titled by display_name (e.g. "Codex API"), never by raw route ids.
function routeName(id) { const r = id && S.routes[id]; return r && r.display_name ? r.display_name : id || ""; }
function routeLabel(route) { const [rid, ...rest] = String(route || "").split("/"); return routeName(rid) + (rest.length ? " · " + rest.join("/") : ""); }
function routeTag(r) { return r ? h("span", { class: "tag " + (isMetered(r) ? "billed" : "route") }, access(r.state)) : null; }

// A previously open tab must never adopt a new sign-in behind the user's back.
let pageKey = "";
function takeKey() {
  try { pageKey = localStorage.getItem("aesop.key") || ""; } catch { /* optional */ }
  const m = /(?:^#|&)k=([^&]+)/.exec(location.hash || "");
  if (m) {
    pageKey = decodeURIComponent(m[1]);
    try { localStorage.setItem("aesop.key", pageKey); } catch { /* current tab only */ }
    try { history.replaceState(null, "", location.pathname + location.search); } catch { /* ignore */ }
  }
}
function apiKey() { return pageKey; }
// Reloading drops everything private this page still holds in memory. Unsent drafts stay in this tab.
async function signOut() {
  await api("POST", "/api/signout");
  try { localStorage.removeItem("aesop.key"); } catch { /* the server already refuses the old key */ }
  location.replace(location.pathname);
}
function signInCard() {
  navBump(); $("signOutBtn").hidden = true;
  $("view").replaceChildren(h("div", { class: "empty welcome" }, h("div", { class: "eico" }, icon("shield")), h("div", { class: "et" }, h("strong", {}, "Sign-in needed"),
    h("p", {}, "Reopen Studio from its launch link (start.ps1 opens one for you). This keeps other websites and local programs from using your Studio."))));
}
function authFail() { signInCard(); banner("Studio session not recognised. Reopen Studio from its launch link.", "bad"); }
const BODY_MAX = 1000000; // what the server takes; beyond it the browser would only say that the connection broke
async function api(method, path, body, raw, retried) {
  if (method !== "GET" && !retried) {
    try { return await api(method, path, body, raw, true); }
    catch (e) {
      // Retry only for the same authenticated profile.
      if (e.status !== 403 || !/CSRF/i.test(e.message)) throw e;
      const s = await api("GET", "/api/session");
      if (S.profile !== s.profile) throw new Error("Profile changed. Reopen Studio before saving.");
      S.csrf = s.csrf;
      return api(method, path, body, raw, true);
    }
  }
  const opts = { method, headers: { "X-Aesop-Key": apiKey() }, credentials: "same-origin" };
  if (method !== "GET") opts.headers["X-CSRF-Token"] = S.csrf;
  if (raw) {
    if (raw.data.size > PHOTO_FILE_MAX) throw new Error(`${raw.name} is over the 5 MB file limit.`);
    opts.body = raw.data; opts.headers["X-Filename"] = encodeURIComponent(raw.name);
  } else if (body !== undefined) {
    opts.body = JSON.stringify(body); opts.headers["Content-Type"] = "application/json";
    if (new Blob([opts.body]).size > BODY_MAX) throw new Error("This text is too long to send at once (1 MB limit). Shorten it, or attach it as a file.");
  }
  let r;
  try { r = await fetch(path, opts); }
  catch { throw new Error("Studio doesn't answer. If it was closed, start it again." + (method === "GET" ? "" : " Then check whether your last step went through before you repeat it.")); }
  const ct = r.headers.get("Content-Type") || "";
  const data = ct.includes("json") ? await r.json() : await r.text();
  if (!r.ok) {
    if (r.status === 401 && S.csrf) authFail();
    const e = new Error((data && data.error) || data.extract_note || r.statusText); e.status = r.status; e.data = data; throw e;
  }
  return data;
}
// Downloads must carry the key header, so they go through fetch + blob instead of a plain link.
async function download(path, fallbackName) {
  const r = await fetch(path, { headers: { "X-Aesop-Key": apiKey() }, credentials: "same-origin" });
  if (!r.ok) { if (r.status === 401) authFail(); let msg = r.statusText; try { const d = await r.json(); msg = d.error || msg; } catch { /* not json */ } throw new Error(msg); }
  const cd = r.headers.get("Content-Disposition") || ""; const m = /filename\*?=(?:UTF-8'')?"?([^";]+)"?/i.exec(cd);
  let name = fallbackName; if (m) { try { name = decodeURIComponent(m[1]); } catch { name = m[1]; } }
  const url = URL.createObjectURL(await r.blob());
  const a = h("a", { href: url, download: name, class: "sr-only" }, "download");
  (document.querySelector("dialog[open]") || document.body).append(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
  banner(`Downloaded ${name}.`, "ok");
}
const dlBtn = (label, path, name, cls = "ghost") => abtn(label, () => guard(() => download(path, name)), cls, "download");
let bannerTimer = null;
function banner(msg, kind = "") {
  const b = $("banner");
  clearTimeout(bannerTimer);
  if (!msg) { b.hidden = true; return; }
  b.className = "banner " + kind;
  b.replaceChildren(icon(kind === "ok" ? "check" : kind === "bad" ? "alert" : "info", "bico"), h("div", { class: "btxt" }, msg),
    h("button", { class: "iconbtn bclose", type: "button", "aria-label": "Dismiss message", onclick: () => { b.hidden = true; } }, icon("x", "sm")));
  b.hidden = false;
  if (kind === "ok") bannerTimer = setTimeout(() => { b.hidden = true; }, 6500);
}
async function guard(fn) { try { banner(""); return await fn(); } catch (e) { banner(e.message, "bad"); } }
function localStorageGet(k) { try { return localStorage.getItem(k); } catch { return null; } }
function localStorageSet(k, v) { try { localStorage.setItem(k, v); } catch { /* optional */ } }
function loadJSON(k, d) { try { const v = JSON.parse(localStorageGet(k) || "null"); return v && typeof v === "object" ? v : d; } catch { return d; } }

// ---------- copying ----------
async function copyText(text) {
  try { await navigator.clipboard.writeText(text); return true; } catch { /* fall back to the older command */ }
  const opener = document.activeElement;
  const ta = h("textarea", { class: "sr-only", readonly: true, "aria-hidden": "true" }); ta.value = text;
  ([...document.querySelectorAll("dialog[open]")].pop() || document.body).append(ta); ta.select();
  let ok = false; try { ok = document.execCommand("copy"); } catch { /* reported by the caller */ }
  ta.remove(); if (opener && opener.focus) opener.focus({ preventScroll: true });
  return ok;
}
// Copies exactly what `get` returns. The result shows on the button itself, so it is also seen inside dialogs.
function copyBtn(get, what, { label = "Copy", cls = "linkish msave" } = {}) {
  const name = label === "Copy" ? `Copy ${what}` : label; let timer = null;
  const t = h("span", {}, label);
  const b = h("button", { type: "button", class: cls + " copybtn", "aria-label": name, title: name }, icon("copy", "sm"), t);
  const say = (text, state) => {
    t.textContent = text; b.setAttribute("aria-label", state ? text : name); b.dataset.copy = state;
    b.querySelector("svg").replaceWith(icon(state === "ok" ? "check" : state ? "alert" : "copy", "sm"));
  };
  b.onclick = async (e) => {
    e.preventDefault(); // inside a <summary> a click would also open or close it
    const text = String(get() || "");
    const ok = !!text && await copyText(text);
    say(ok ? "Copied" : text ? "Copy blocked" : "Nothing to copy", ok ? "ok" : "bad");
    clearTimeout(timer); timer = setTimeout(() => say(label, ""), 1800);
  };
  return b;
}
// Splits an answer into plain text and fenced code: [{ text }] or [{ code, lang }], in order.
function splitFences(src) {
  const out = []; let text = [], code = null;
  const flush = () => { if (text.length) out.push({ text: text.join("\n") }); text = []; };
  for (const line of String(src || "").replace(/\r\n?/g, "\n").split("\n")) {
    if (code) {
      const end = line.trim();
      if (end.length >= code.fence.length && end === code.fence[0].repeat(end.length)) { out.push({ code: code.lines.join("\n"), lang: code.lang }); code = null; }
      else code.lines.push(line.startsWith(code.indent) ? line.slice(code.indent.length) : line);
      continue;
    }
    const m = /^(\s*)(`{3,}|~{3,})\s*([^\s`]*)[^`]*$/.exec(line);
    if (m) { flush(); code = { indent: m[1], fence: m[2], lang: m[3], lines: [] }; } else text.push(line);
  }
  if (code) out.push({ code: code.lines.join("\n"), lang: code.lang });
  flush();
  return out;
}
function answerBody(text) {
  return splitFences(text).map((p) => (p.code === undefined ? h("div", {}, p.text)
    : h("div", { class: "codebox" }, h("div", { class: "codebar" }, h("span", {}, p.lang || "code"), copyBtn(() => p.code, "code", { label: "Copy code" })), h("pre", { tabindex: "0" }, p.code))));
}
// Text that grows is added to, not replaced, so a selection made while it streams stays selected.
function growText(el, text) {
  const cur = el.textContent;
  if (text === cur) return;
  if (cur && text.startsWith(cur)) el.append(text.slice(cur.length)); else el.textContent = text;
}
// Redraws a list from [key, make] pairs. An item whose key is unchanged keeps its element, and with it any selected text.
function syncList(parent, items) {
  const have = new Map([...parent.children].map((el) => [el._key, el]));
  const next = items.map(([key, make]) => { let el = have.get(key); if (!el) { el = make(); el._key = key; } return el; });
  for (const el of [...parent.children]) if (!next.includes(el)) el.remove();
  next.forEach((el, i) => { if (parent.children[i] !== el) parent.insertBefore(el, parent.children[i] || null); });
}

// ---------- dialogs ----------
function dialog(title, fields, submitLabel = "Save") {
  const d = $("dlg");
  if (d.open) { banner("Finish or cancel the open dialog first."); return Promise.resolve(null); }
  return new Promise((resolve) => {
    const f = $("dlgForm"); const opener = document.activeElement;
    f.replaceChildren(h("h2", { id: "dlgTitle" }, title), ...fields.map((fd) => h("div", { class: "field" }, h("label", {}, fd.label,
      fd.type === "select" ? h("select", { name: fd.name }, ...fd.options.map((o) => h("option", { value: o.value, selected: o.value === fd.value }, o.label)))
      : fd.type === "textarea" ? h("textarea", { name: fd.name, class: fd.tall ? "tall" : null, readonly: fd.readonly }, fd.value || "")
      : h("input", { name: fd.name, value: fd.value || "", type: fd.type || "text", required: fd.required, placeholder: fd.placeholder || "" })),
      fd.help ? h("p", { class: "muted" }, fd.help) : null)),
      h("div", { class: "actions" }, h("button", { class: "btn primary", value: "ok" }, submitLabel),
        submitLabel === "Close" ? null : h("button", { class: "btn ghost", value: "cancel", formnovalidate: true }, "Cancel")));
    d.onclose = () => {
      if (opener && opener.isConnected && opener.focus) opener.focus();
      if (d.returnValue !== "ok") return resolve(null);
      resolve(Object.fromEntries(new FormData(f).entries()));
    };
    d.returnValue = ""; d.showModal();
  });
}
function showShortcuts() {
  const rows = [[["Ctrl", "K"], "Open the command palette"], [["Ctrl", "Enter"], "Send message / start task"], [["Ctrl", "1"], "Chat"], [["Ctrl", "2"], "Build"],
    [["Ctrl", "3"], "Research notebook (in Chat)"], [["Ctrl", "4"], "Arena compare"], [["Esc"], "Close a dialog, drawer or sheet"], [["?"], "Show this list"], [["←", "→"], "Resize a focused panel divider"]];
  if ($("dlg").open || $("rtDlg").open) return Promise.resolve(null);
  const done = dialog("Keyboard shortcuts", [], "Close");
  $("dlgForm").insertBefore(h("dl", { class: "keylist" }, ...rows.flatMap(([k, d]) => [h("dt", {}, ...k.map((x) => h("kbd", {}, x))), h("dd", {}, d)])), $("dlgForm").querySelector(".actions"));
  return done;
}

// ---------- layout: breakpoints, docking, overlays, resizable panes ----------
// Inspector max raised so the browser panel is usable (owner request): ~1.9x the default, well past "2/3 more".
const BOUNDS = { wide: { e: [200, 320, 248], i: [380, 760, 400], cmin: 560 }, std: { e: [180, 300, 220], i: [300, 600, 320], cmin: 440 }, lap: { e: [180, 280, 208] } };
function mode() {
  const w = window.innerWidth;
  return w >= 1600 ? "wide" : w >= 1280 ? "std" : w >= 1024 ? "lap" : w >= 768 ? "tab" : "mob";
}
const layKey = () => "aesop.ws." + (S.project ? S.project.id : "_");
function saveLay() { localStorageSet(layKey(), JSON.stringify(S.lay)); }
function paneW(kind) {
  const m = mode(); const b = BOUNDS[m] && BOUNDS[m][kind]; if (!b) return null;
  const v = S.lay.w && S.lay.w[m] && S.lay.w[m][kind];
  return Math.min(b[1], Math.max(b[0], typeof v === "number" ? v : b[2]));
}
function canDock() {
  const m = mode(); if (m !== "wide" && m !== "std") return false;
  const app = $("app"); const cs = getComputedStyle(app);
  const rail = parseFloat(cs.getPropertyValue("--rail")) || 64; const gap = parseFloat(cs.getPropertyValue("--gap")) || 10;
  return window.innerWidth - rail - paneW("e") - paneW("i") - gap * 4 >= BOUNDS[m].cmin;
}
function layout() {
  const app = $("app"); const m = mode();
  const expDock = m === "wide" || m === "std" || m === "lap";
  const inspDock = S.inspPref && canDock();
  const wasDocked = app.classList.contains("insp-docked");
  app.classList.toggle("exp-docked", expDock); app.classList.toggle("exp-overlay", !expDock);
  app.classList.toggle("insp-docked", inspDock);
  if (S.ov && ((S.ov.name === "explorer" && expDock) || (S.ov.name === "inspector" && inspDock))) closeOverlay(false);
  const e = paneW("e"), i = paneW("i");
  if (e) app.style.setProperty("--explorer-w", e + "px"); else app.style.removeProperty("--explorer-w");
  if (i) app.style.setProperty("--inspector-w", i + "px"); else app.style.removeProperty("--inspector-w");
  for (const [id, kind] of [["explorerSep", "e"], ["inspectorSep", "i"]]) {
    const b = BOUNDS[m] && BOUNDS[m][kind]; const sep = $(id);
    if (b) { sep.setAttribute("aria-valuemin", b[0]); sep.setAttribute("aria-valuemax", b[1]); sep.setAttribute("aria-valuenow", paneW(kind)); }
  }
  syncToggles();
  if (inspDock && !wasDocked && S.csrf) renderInspector();
}
function setPaneW(kind, v, persist) {
  const m = mode(); const b = BOUNDS[m] && BOUNDS[m][kind]; if (!b) return;
  S.lay.w = S.lay.w || {}; S.lay.w[m] = S.lay.w[m] || {};
  S.lay.w[m][kind] = Math.round(Math.min(b[1], Math.max(b[0], v)));
  layout(); if (persist) saveLay();
}
function setupSeparator(id, kind) {
  const sep = $(id); const pane = kind === "e" ? $("explorer") : $("inspector");
  sep.addEventListener("pointerdown", (ev) => {
    ev.preventDefault(); sep.setPointerCapture(ev.pointerId); sep.classList.add("drag");
    const move = (e2) => { const r = pane.getBoundingClientRect(); setPaneW(kind, kind === "e" ? e2.clientX - r.left : r.right - e2.clientX, false); };
    const up = () => { sep.classList.remove("drag"); sep.removeEventListener("pointermove", move); sep.removeEventListener("pointerup", up); sep.removeEventListener("pointercancel", up); saveLay(); };
    sep.addEventListener("pointermove", move); sep.addEventListener("pointerup", up); sep.addEventListener("pointercancel", up);
  });
  sep.addEventListener("keydown", (ev) => {
    const b = BOUNDS[mode()] && BOUNDS[mode()][kind]; if (!b) return;
    const cur = paneW(kind); const step = ev.shiftKey ? 32 : 8; const grow = kind === "e" ? 1 : -1;
    let v = null;
    if (ev.key === "ArrowRight") v = cur + step * grow; else if (ev.key === "ArrowLeft") v = cur - step * grow;
    else if (ev.key === "Home") v = b[0]; else if (ev.key === "End") v = b[1];
    if (v === null) return; ev.preventDefault(); setPaneW(kind, v, true);
  });
}
const FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex='-1'])";
const focusables = (el) => [...el.querySelectorAll(FOCUSABLE)].filter((x) => x.offsetParent !== null || x === document.activeElement);
function openOverlay(name, opener) {
  closeOverlay(false);
  const el = $(name); S.ov = { name, opener: opener || document.activeElement };
  $("app").classList.add(name === "explorer" ? "exp-open" : "insp-open");
  $("scrim").hidden = false; el.setAttribute("role", "dialog"); el.setAttribute("aria-modal", "true");
  syncToggles();
  setTimeout(() => { const f = focusables(el)[0]; (f || el).focus(); }, 30);
}
function closeOverlay(restore = true) {
  if (!S.ov) return;
  const { name, opener } = S.ov; S.ov = null; const el = $(name);
  $("app").classList.remove(name === "explorer" ? "exp-open" : "insp-open");
  $("scrim").hidden = true; el.removeAttribute("role"); el.removeAttribute("aria-modal");
  syncToggles();
  if (restore && opener && opener.isConnected && opener.focus) opener.focus();
}
function inspectorVisible() { return $("app").classList.contains("insp-docked") || (S.ov && S.ov.name === "inspector"); }
function syncToggles() {
  $("inspectorBtn").setAttribute("aria-expanded", inspectorVisible() ? "true" : "false");
  $("explorerBtn").setAttribute("aria-expanded", S.ov && S.ov.name === "explorer" ? "true" : "false");
}
function setInspPref(v) { S.inspPref = v; localStorageSet("aesop.inspector", v ? "1" : "0"); layout(); }
function toggleInspector(opener) {
  if (S.ov && S.ov.name === "inspector") { closeOverlay(); return; }
  const m = mode();
  if ((m === "wide" || m === "std") && $("app").classList.contains("insp-docked")) { setInspPref(false); return; }
  if (m === "wide" || m === "std") setInspPref(true);
  if (!inspectorVisible()) openOverlay("inspector", opener);
  renderInspector();
}
function openInspector(tab, opener) {
  setItab(tab);
  if (!inspectorVisible()) {
    if (canDock()) setInspPref(true); else openOverlay("inspector", opener);
  }
  renderInspector();
}
function setupShell() {
  decorateIcons();
  S.inspPref = localStorageGet("aesop.inspector") !== "0";
  const it = localStorageGet("aesop.itab") === "logs" ? "plan" : localStorageGet("aesop.itab");
  if (["preview", "files", "changes", "terminal", "plan", "browser"].includes(it)) S.itab = it;
  setupSeparator("explorerSep", "e"); setupSeparator("inspectorSep", "i");
  $("explorerBtn").onclick = (e) => (S.ov && S.ov.name === "explorer" ? closeOverlay() : openOverlay("explorer", e.currentTarget));
  $("explorerClose").onclick = () => closeOverlay();
  $("inspectorBtn").onclick = (e) => toggleInspector(e.currentTarget);
  $("inspectorClose").onclick = () => { if (S.ov && S.ov.name === "inspector") closeOverlay(); else { setInspPref(false); $("inspectorBtn").focus(); } };
  document.querySelectorAll("#itabs [data-itab]").forEach((b) => { b.id = "itab-" + b.dataset.itab; });
  $("scrim").onclick = () => closeOverlay();
  $("paletteBtn").onclick = openPalette;
  $("helpBtn").onclick = showShortcuts;
  document.querySelectorAll("#itabs [data-itab]").forEach((b) => (b.onclick = () => { setItab(b.dataset.itab); renderInspector(); }));
  $("itabs").addEventListener("keydown", (e) => {
    if (!["ArrowRight", "ArrowLeft"].includes(e.key)) return;
    const tabs = [...document.querySelectorAll("#itabs [data-itab]")]; const i = tabs.findIndex((t) => t.dataset.itab === S.itab);
    const n = tabs[(i + (e.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length]; setItab(n.dataset.itab); renderInspector(); n.focus();
  });
  setItab(S.itab);
  let rt = null; window.addEventListener("resize", () => { clearTimeout(rt); rt = setTimeout(layout, 60); });
  document.addEventListener("keydown", globalKeys);
  layout();
}
function isTyping(t) { return !!(t && t.closest && t.closest("input:not([type=checkbox]):not([type=radio]):not([type=file]), textarea, [contenteditable='true']")); }
function globalKeys(e) {
  const dlgOpen = !!document.querySelector("dialog[open]");
  if ((e.ctrlKey || e.metaKey) && !e.altKey && (e.key === "k" || e.key === "K")) { e.preventDefault(); if (!dlgOpen) openPalette(); return; }
  if (dlgOpen) return;
  if (e.key === "Escape" && S.ov) { e.preventDefault(); closeOverlay(); return; }
  if (e.key === "Tab" && S.ov) {
    const el = $(S.ov.name); const f = focusables(el); if (!f.length) return;
    const first = f[0], last = f[f.length - 1];
    if (!el.contains(document.activeElement)) { e.preventDefault(); first.focus(); }
    else if (e.shiftKey && document.activeElement === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && document.activeElement === last) { e.preventDefault(); first.focus(); }
    return;
  }
  if (isTyping(e.target)) return;
  if (e.ctrlKey && !e.altKey && !e.shiftKey && ["1", "2", "3", "4"].includes(e.key) && (S.project || e.key === "4")) {
    e.preventDefault();
    if (e.key === "3") { openResearch(); return; }
    if (e.key === "4") { openArena(); return; }
    setTab(["chat", "agent"][Number(e.key) - 1]); return;
  }
  if (e.key === "?" && !e.ctrlKey && !e.altKey) { e.preventDefault(); showShortcuts(); }
}

// ---------- breadcrumb + route indicator ----------
function crumbs() {
  const parts = S.global ? ["Studio", GL[S.global]] : S.project ? [S.project.name, WS[S.tab] || "", S.activity] : S.tab === "arena" ? ["Studio", "Arena", S.activity] : ["Studio", "Welcome"];
  $("crumbs").replaceChildren(...parts.filter(Boolean).map((p, i, a) => h("li", i === a.length - 1 ? { "aria-current": "page" } : {}, h("span", {}, p))));
}
function setActivity(a) { S.activity = a || ""; crumbs(); }
function routeIndicator() {
  const el = $("routeInd"); const p = S.project;
  if (!p) { el.hidden = true; return; }
  const r = S.routes[p.provider_default];
  el.hidden = false;
  el.setAttribute("title", p.provider_default ? `${routeName(p.provider_default)}: ${r ? r.state : "unknown"}` : "No default provider chosen");
  el.replaceChildren(p.provider_default ? routeDot(p.provider_default) : h("span", { class: "dot" }), h("b", {}, routeName(p.provider_default) || "No provider"),
    h("span", { class: "rt" }, r ? access(r.state) : p.provider_default ? "unavailable" : "choose one in the workspace header"));
}

// ---------- command palette ----------
let PAL = { items: [], sel: 0, opener: null };
function paletteItems() {
  const it = [];
  if (S.project) for (const [k, v] of Object.entries(WS)) it.push({ g: "Workspace", ico: { chat: "chat", agent: "terminal", arena: "columns", memory: "layers", artifacts: "bookmark" }[k], label: `Go to ${v}`, key: { chat: "Ctrl 1", agent: "Ctrl 2", arena: "Ctrl 4" }[k], run: () => setTab(k) });
  if (!S.project) it.push({ g: "Workspace", ico: "columns", label: "Go to Arena", key: "Ctrl 4", run: () => openArena() });
  if (S.project) it.push({ g: "Workspace", ico: "search", label: "Open the research notebook (in Chat)", key: "Ctrl 3", run: () => openResearch() });
  for (const p of S.projects) it.push({ g: "Project", ico: "folder", label: `Switch to ${p.name}`, hint: p.root, run: () => openProject(p.id) });
  it.push({ g: "Action", ico: "sparkle", label: "Shape a prompt", hint: "Offline prompt builder", run: () => openPromptShaper() });
  if (S.project && S.tab === "chat" && !S.global && S.chatComposer && S.chatComposer.ta.isConnected) { const c = S.chatComposer; it.push({ g: "Action", ico: "wand", label: "Enhance the composer prompt", hint: "Included, local or simulated route only", run: () => enhancePrompt(c.ta, c.grow, c.draftKey) }); }
  it.push({ g: "Action", ico: "plus", label: "New project", run: newProject });
  if (S.project) it.push({ g: "Action", ico: "users", label: "Start a roundtable", run: () => openRoundtable(PAL.opener, { mode: "general", roster: rtStoredSel(S.project.id) }) });
  if (S.project) it.push({ g: "Action", ico: "shield", label: "Start a War Room", run: () => openRoundtable(PAL.opener, { mode: "war_room" }) });
  if (S.project) it.push({ g: "Action", ico: "chat", label: "New conversation", run: () => { const pid = S.project.id; guard(async () => { const c = await api("POST", `/api/projects/${pid}/conversations`, {}); if (S.project && S.project.id === pid) { S.conv = c.id; setTab("chat"); } }); } });
  it.push({ g: "Studio", ico: "localbrain", label: "Open Local Brain", run: () => openGlobal("local-brain") });
  it.push({ g: "Studio", ico: "providers", label: "Open Providers", run: () => openGlobal("providers") });
  it.push({ g: "Studio", ico: "evidence", label: "Open Evidence", run: () => openGlobal("evidence") });
  if (S.csrf) it.push({ g: "Studio", ico: "signout", label: "Sign out of Studio", run: () => guard(signOut) });
  it.push({ g: "View", ico: "panel", label: "Toggle inspector", run: () => toggleInspector($("inspectorBtn")) });
  for (const t of ["preview", "files", "changes", "terminal", "plan", "browser"]) it.push({ g: "View", ico: "panel", label: `Inspector: ${t[0].toUpperCase() + t.slice(1)}`, run: () => openInspector(t, $("inspectorBtn")) });
  if (S.project) it.push({ g: "Action", ico: "users", label: "Roundtable history", run: async () => { await setTab("artifacts"); const el = $("rtHistory"); if (el) el.scrollIntoView({ block: "start" }); } });
  it.push({ g: "Help", ico: "help", label: "Keyboard shortcuts", key: "?", run: showShortcuts });
  return it;
}
function openPalette() {
  if (document.querySelector("dialog[open]")) return;
  closeOverlay(false);
  const d = $("palette"); const input = $("palInput");
  PAL = { items: paletteItems(), sel: 0, opener: document.activeElement };
  input.value = ""; drawPalette(); d.showModal(); input.focus();
}
function filteredPal() {
  const q = $("palInput").value.trim().toLowerCase();
  return q ? PAL.items.filter((x) => (x.label + " " + x.g + " " + (x.hint || "")).toLowerCase().includes(q)) : PAL.items;
}
function drawPalette() {
  const list = $("palList"); const items = filteredPal(); PAL.sel = Math.min(PAL.sel, Math.max(0, items.length - 1));
  list.replaceChildren(...(items.length ? items.map((x, i) => h("li", { role: "option", id: "pal-" + i, "aria-selected": i === PAL.sel ? "true" : "false",
    onclick: () => runPal(x), onmousemove: () => { if (PAL.sel !== i) { PAL.sel = i; drawPalette(); } } },
  icon(x.ico), h("span", { class: "pl" }, x.label), h("span", { class: "pk" }, x.key || x.g))) : [h("li", { class: "pal-empty", role: "option", "aria-disabled": "true" }, "No matching command")]));
  $("palInput").setAttribute("aria-activedescendant", items.length ? "pal-" + PAL.sel : "");
  const cur = $("pal-" + PAL.sel); if (cur) cur.scrollIntoView({ block: "nearest" });
}
function runPal(x) { $("palette").close(); setTimeout(() => x.run(), 0); }
function setupPalette() {
  const d = $("palette"); const input = $("palInput");
  input.addEventListener("input", () => { PAL.sel = 0; drawPalette(); });
  input.addEventListener("keydown", (e) => {
    const items = filteredPal();
    if (e.key === "ArrowDown") { e.preventDefault(); PAL.sel = (PAL.sel + 1) % Math.max(1, items.length); drawPalette(); }
    else if (e.key === "ArrowUp") { e.preventDefault(); PAL.sel = (PAL.sel - 1 + items.length) % Math.max(1, items.length); drawPalette(); }
    else if (e.key === "Enter") { e.preventDefault(); if (items[PAL.sel]) runPal(items[PAL.sel]); }
  });
  d.addEventListener("click", (e) => { if (e.target === d) d.close(); });
  d.addEventListener("close", () => { const o = PAL.opener; if (o && o.isConnected && o.focus && document.activeElement === document.body) o.focus(); });
}

// ---------- roundtable (Start is implemented; it stays gated on the Live switch, roster, ack, and preflight) ----------
const RT_OUTCOMES = ["architecture review", "adversarial challenge", "code design", "research synthesis", "creative ideation", "incident diagnosis"];
const RT_TIME = { general: [[5, 10, 15, 20, 30], 15], war_room: [[4, 6, 8, 10], 8] };
const RT_WINDOWS = [15, 30, 45];
const RT_CLASS = { admin: "admin", speaker: "speaker", research: "research-only" };
const RT_MODES = { general: "General Roundtable", war_room: "Admin War Room" };
const RT_FILTERS = [["all", "All"], ["speakers", "Speakers"], ["research", "Research"], ["ready", "Ready only"]];
const RT_NOT_LIVE = "Live sessions are off. Use the Live switch at the top of this window.";
const LIVE_END = ["COMPLETED", "STOPPED", "FAILED", "INTERRUPTED"];
let RT = null;

function rtBlank() {
  return { mode: "general", objective: "", deliverable: "", outcome_type: RT_OUTCOMES[0], time_limit_min: 15, response_window_s: 30,
    max_turns: "", max_msgs: "", cost_cap: "", research: true, max_research: "", ack: false, roster: new Set() };
}
function rtFromRecord(r) {
  const mode = RT_TIME[r.mode] ? r.mode : "general"; const c = r.caps || {};
  const s = (v) => (v === null || v === undefined ? "" : String(v));
  return { mode, objective: r.objective || "", deliverable: r.deliverable || "", outcome_type: r.outcome_type || RT_OUTCOMES[0],
    time_limit_min: r.time_limit_min || RT_TIME[mode][1], response_window_s: r.response_window_s || 30,
    max_turns: s(c.max_turns), max_msgs: s(c.max_messages_per_speaker), cost_cap: s(c.cost_cap_usd), ack: !!r.sharing_ack,
    research: c.research !== false, max_research: s(c.max_research),
    roster: new Set((r.roster || []).map((x) => (typeof x === "string" ? x : x.lane))) };
}
const rtLane = (id) => RT.lanes.find((l) => l.id === id);
const rtSelected = () => [...RT.f.roster].map(rtLane).filter(Boolean);
const rtQualified = () => rtSelected().filter((l) => l.counts_as_speaker && l.lane_class !== "research");
function rtBlockedReason(l) {
  if (RT.f.mode === "war_room" && l.lane_class !== "admin") return "Admin War Room accepts admin lanes only.";
  if (l.readiness === "NOT_DETECTED") return "Not detected on this machine.";
  if (l.readiness === "BLOCKED_POLICY") return "Blocked by policy.";
  return "";
}
// Announce inside the modal (outside content is inert while it is open) and through the app's aria-live banner.
function rtSay(msg, kind = "") {
  const el = $("rtStatus"); if (el) { el.className = "rt-status " + kind; el.textContent = msg; }
  banner(msg, kind);
}
function setupRoundtable() {
  $("rtDlg").addEventListener("close", () => {
    if (!RT) return;
    clearTimeout(RT.timer); clearTimeout(RT.compareTimer); clearInterval(RT.liveTimer); const o = RT.opener; RT = null;
    if (o && o.isConnected && o.focus) o.focus();
  });
}
const rtCompareData = () => {
  const c = RT && RT.compare;
  return c && typeof c === "object" && !Array.isArray(c) ? c : null;
};
function rtCanCompare() {
  if (!RT || !RT.live || !RT.f.ack || rtQualified().length < 2) return false;
  const live = (RT.rec && RT.rec.live_status) || "DRAFT";
  if (live !== "DRAFT") return false;
  const cmp = rtCompareData();
  return !(cmp && cmp.status === "RUNNING");
}
function rtCompareRender() {
  if (!RT || !RT.el.compare) return;
  const cmp = rtCompareData();
  const kids = [h("h3", { id: "rtCmpH" }, "Side-by-side compare"),
    h("p", { class: "muted" }, "Sends the objective once to up to four qualified speakers (read-only chat). Live roundtables must be on; nothing here is executed.")];
  const run = abtn("Run compare", () => rtCompareRun(), "sm", "layers");
  run.disabled = !rtCanCompare();
  kids.push(h("div", { class: "row" }, run));
  if (cmp && cmp.status === "BLOCKED" && (cmp.block_reasons || []).length) {
    kids.push(h("div", { class: "note bad" }, icon("alert"), h("ul", {}, ...cmp.block_reasons.map((r) => h("li", {}, r)))));
  } else if (cmp) {
    const counts = cmp.required != null ? ` · ${cmp.received || 0} of ${cmp.required} replies · ${cmp.pending || 0} pending` : "";
    kids.push(h("p", { class: "faint" }, `Status: ${cmp.status}${counts}${cmp.ended_at ? " · " + fmtTime(cmp.ended_at) : ""}`));
    if (cmp.error) kids.push(h("p", { class: "muted" }, cmp.error));
    for (const r of cmp.results || []) {
      kids.push(h("div", { class: "rt-answer" },
        h("div", { class: "card-head" }, h("strong", {}, r.name || r.lane), statePill(r.state || "—"),
          h("span", { class: "faint" }, r.latency_s != null ? `${r.latency_s}s` : ""), r.text ? copyBtn(() => r.text, "answer") : null),
        r.error ? h("p", { class: "muted" }, r.error) : null,
        h("pre", { class: "out" }, r.text || "(no text returned)")));
    }
  }
  RT.el.compare.replaceChildren(...kids);
}
async function rtCompareRun() {
  const s = RT; if (!s || !rtCanCompare()) { rtSay("Compare is not available yet. Turn live roundtables on, acknowledge sharing, pick at least two speakers, and save."); return; }
  const rec = await rtSave(true); if (!rec || RT !== s || s.rec.id !== rec.id) return;
  const gen = ++s.compareGen;
  try {
    const out = await api("POST", `/api/roundtables/${rec.id}/compare`, { confirm: true });
    if (RT !== s || s.compareGen !== gen || !s.rec || s.rec.id !== rec.id) return;
    s.compare = out;
    rtCompareRender();
    if (out.status === "RUNNING") rtComparePoll();
    else rtSay(out.status === "COMPLETED" ? "Side-by-side compare finished." : `Compare ${String(out.status).toLowerCase()}.`, out.status === "COMPLETED" ? "ok" : "");
  } catch (e) {
    if (RT !== s) return;
    if (e.data && e.data.status === "BLOCKED") { s.compare = e.data; rtCompareRender(); }
    rtSay(e.message, "bad");
  }
}
async function rtComparePoll() {
  const s = RT; if (!s || !s.rec) return;
  const gen = s.compareGen; const rid = s.rec.id;
  clearTimeout(s.compareTimer);
  try {
    const rec = await api("GET", `/api/roundtables/${rid}`);
    if (RT !== s || s.compareGen !== gen || !s.rec || s.rec.id !== rid) return;
    s.rec = rec;
    s.compare = rec.compare;
    rtCompareRender();
    const st = rtCompareData()?.status;
    if (st === "RUNNING") s.compareTimer = setTimeout(() => rtComparePoll(), 1500);
    else if (st === "COMPLETED") rtSay("Side-by-side compare finished.", "ok");
    else if (st === "PARTIAL") rtSay("Compare finished with partial results; timed-out or failed replies are labeled below.");
    else if (st) rtSay(`Compare ${String(st).toLowerCase()}.`, "bad");
  } catch {
    if (RT === s) s.compareTimer = setTimeout(() => rtComparePoll(), 3000);
  }
}
const RT_ADMINS = [["openai", "Codex"], ["claude", "Claude Code"], ["cursor", "Cursor"]];
function rtApplyMode(f, mode, roster) {
  f.mode = mode;
  if (mode === "war_room") { f.time_limit_min = 8; f.response_window_s = 30; f.roster = new Set(RT_ADMINS.map(([id]) => id)); }
  else { f.time_limit_min = RT_TIME.general[1]; if (roster) f.roster = new Set(roster); }
}
async function openRoundtable(opener, opts = {}) {
  if (!S.project) { banner("Open a project first to configure a roundtable."); return; }
  if ($("dlg").open || $("rtDlg").open) return;
  closeOverlay(false);
  const s = RT = { opener: opener || document.activeElement, pid: S.project.id, lanes: [], gates: [], example: [], discovered: null, drafts: [], rec: null, pre: null, preStale: false,
    compare: null, compareGen: 0, compareTimer: null,
    f: rtBlank(), filter: "all", q: "", timer: null, loading: true, err: "", el: {}, gen: 0 };
  rtApplyMode(s.f, opts.mode === "war_room" ? "war_room" : "general", opts.roster);
  rtBuild(); $("rtDlg").showModal(); $("rtObjective").focus();
  try {
    const [lanes, drafts, rsr] = await Promise.all([api("GET", "/api/roundtable/lanes"), api("GET", `/api/projects/${s.pid}/roundtables`),
      api("GET", "/api/roundtable/researcher").catch(() => null)]);
    if (RT !== s) return;
    s.researcher = rsr;
    rtApplyLanes(s, lanes); s.drafts = Array.isArray(drafts) ? drafts : [];
  } catch (e) { if (RT === s) s.err = e.message; }
  if (RT !== s) return;
  s.loading = false; rtResearchRender(); rtLanesRender(); rtRefresh(); rtGatesRender(); rtSideRender(); rtDraftsRender(); rtStartRender(); rtLiveRender();
  if (!s.err && !s.live) await rtSetLive(true, true); // opening Roundtable / War Room is the go-ahead; it switches off 30 s after a session
  clearInterval(s.liveTimer);
  s.liveTimer = setInterval(async () => {
    if (RT !== s) { clearInterval(s.liveTimer); return; }
    try { const r = await api("GET", "/api/roundtable/live-authorization"); if (RT === s && !!r.live_authorized !== !!s.live) rtLiveApply(!!r.live_authorized); } catch { /* next tick */ }
  }, 4000);
}
function rtApplyLanes(s, lanes) {
  s.lanes = lanes.lanes || []; s.gates = lanes.mission_gates || []; s.example = lanes.documented_example || [];
  s.discovered = lanes.discovered_at || null; s.live = !!lanes.live_authorized;
}
// Re-run lane discovery in place (after a Verify or Re-check) and redraw everything that depends on it.
async function rtReloadLanes(s) {
  const lanes = await api("GET", "/api/roundtable/lanes");
  if (RT !== s) return false;
  rtApplyLanes(s, lanes);
  rtLanesRender(); rtRefresh(); rtGatesRender(); rtSideRender(); rtStartRender(); rtLiveRender();
  return true;
}
// Verify (one tiny plan-quota call) or Re-check (probe only, no model call) from inside the War Room, then
// re-discover lanes and re-run preflight so the result shows up without leaving the dialog.
async function rtRouteAction(kind, routeId, laneId) {
  const s = RT; if (!s || s.routeBusy) return;
  s.routeBusy = { kind, routeId, started: Date.now() }; s.routeConfirm = null; rtLanesRender();
  try {
    if (kind === "verify") await verifyRoute(routeId, rtSay);
    else { S.routes = await api("POST", "/api/routes/refresh"); rtSay("Re-checked provider routes (no model call).", "ok"); }
  } catch (e) { if (RT === s) rtSay(e.message, "bad"); }
  if (RT !== s) return;
  s.routeBusy = null;
  try { if (!(await rtReloadLanes(s))) return; } catch (e) { if (RT === s) { rtSay(`Lanes could not be reloaded: ${e.message}`, "bad"); rtLanesRender(); } return; }
  if (s.pre) await rtPreflight(); else rtStale();
  const b = $("rtla-" + routeId) || $("rtlane-" + laneId); if (b) b.focus(); // the button is gone once the lane is ready
}
// Route detail under an admin lane: state, verification dates, last failure output and the next action.
function rtRouteDetail(l) {
  const kids = [];
  for (const st of l.route_status || []) {
    if (!st.installed) continue;
    const dates = [st.verified_at ? `verified ${fmtTime(st.verified_at)}` : "never verified in Studio",
      st.expires_at ? `${st.expires_at * 1000 < Date.now() ? "expired" : "expires"} ${fmtTime(st.expires_at)}` : ""].filter(Boolean).join(" · ");
    kids.push(h("div", { class: "lmeta" }, h("span", {}, `${st.name} route`), statePill(st.state), h("span", {}, dates)));
    if (st.state === "UNAVAILABLE" && st.evidence) kids.push(h("details", { class: "faint" }, h("summary", {}, "Last verification output"), h("pre", { class: "out" }, st.evidence)));
  }
  const a = l.next_action; const s = RT;
  if (!a) return kids;
  const name = (l.route_status || []).find((x) => x.route_id === a.route_id)?.name || l.name;
  if (s.routeBusy && s.routeBusy.routeId === a.route_id) {
    kids.push(h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", disabled: true, "aria-busy": "true" }, icon("refresh"),
      s.routeBusy.kind === "verify" ? `Verifying ${name}…` : "Re-checking…")));
    return kids;
  }
  if (a.kind === "verify" && s.routeConfirm === a.route_id) {
    kids.push(h("div", { class: "verify-confirm", role: "group", "aria-label": `Confirm verifying ${name}` },
      h("p", { class: "muted", id: "rtlm-" + a.route_id }, `Sends one tiny test message using ${name}'s own plan quota (~10–40s). Usage-based overage, if enabled on that account, is not visible here.`),
      h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", id: "rtlgo-" + a.route_id, "aria-describedby": "rtlm-" + a.route_id, onclick: () => rtRouteAction("verify", a.route_id, l.id) }, icon("send"), "Send test message"),
        h("button", { type: "button", class: "btn ghost sm", onclick: () => { s.routeConfirm = null; rtLanesRender(); const b = $("rtla-" + a.route_id); if (b) b.focus(); } }, "Cancel"))));
    return kids;
  }
  const busy = !!s.routeBusy;
  if (a.kind === "verify") {
    kids.push(h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", id: "rtla-" + a.route_id, disabled: busy,
      onclick: () => { s.routeConfirm = a.route_id; rtLanesRender(); const b = $("rtlgo-" + a.route_id); if (b) b.focus(); } }, icon("shield"), `Verify ${name}`)));
  } else {
    if (a.kind === "login") kids.push(h("p", { class: "faint" }, `Sign in with ${name}'s own CLI in a terminal (for Cursor: cursor-agent login), then Re-check.`));
    kids.push(h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", id: "rtla-" + a.route_id, disabled: busy,
      onclick: () => rtRouteAction("recheck", a.route_id, l.id) }, icon("refresh"), "Re-check")));
  }
  return kids;
}
const RT_LIVE_GATE = "LIVE_ROUNDTABLES_OFF";
function rtLiveApply(on) {
  const s = RT; if (!s) return;
  s.live = on;
  s.gates = on ? (s.gates || []).filter((g) => g.code !== RT_LIVE_GATE)
    : (s.gates || []).some((g) => g.code === RT_LIVE_GATE) ? s.gates : [...(s.gates || []), { code: RT_LIVE_GATE, reason: RT_NOT_LIVE }];
  if (s.pre && !on) s.preStale = true;
  rtLiveRender(); rtGatesRender(); rtStartRender(); rtSideRender();
}
function rtLiveRender() {
  const s = RT; if (!s || !s.el || !s.el.liveSw) return;
  s.el.liveSw.setAttribute("aria-checked", s.live ? "true" : "false");
  s.el.liveState.textContent = s.loading ? "…" : s.live ? "On" : "Off";
}
async function rtSetLive(on, auto) {
  const s = RT; if (!s) return false;
  try {
    const r = await api("POST", "/api/roundtable/live-authorization", { enabled: !!on });
    if (RT !== s) return false;
    rtLiveApply(!!r.live_authorized);
    if (!auto) rtSay(`Live sessions turned ${r.live_authorized ? "on" : "off"}.`, "ok");
    else if (r.live_authorized) rtSay("Live sessions are on (they switch off by themselves 30 s after a session ends).");
    return !!r.live_authorized;
  } catch (e) { if (RT === s) rtSay(e.message, "bad"); return false; }
}
// Any edit after a preflight makes its pass/fail list out of date until the next check.
function rtStale() {
  if (!RT) return;
  if (RT.pre && !RT.preStale) { RT.preStale = true; rtSideRender(); rtStartRender(); }
  if (rtCompareData() && ["COMPLETED", "PARTIAL", "FAILED"].includes(rtCompareData().status)) { RT.compare = null; rtCompareRender(); }
}
// Buttons that start a request are disabled until it settles, so double clicks never send twice.
function abtn(label, fn, cls = "", ico) {
  const b = btn(label, async (e) => {
    if (b.disabled) return;
    b.disabled = true; b.setAttribute("aria-busy", "true");
    try { await fn(e); } finally { b.disabled = false; b.removeAttribute("aria-busy"); }
  }, cls, ico);
  return b;
}
// ---------- deletion ----------
const DEL_SENTENCE = { conv: "Delete this conversation and its messages? This can't be undone.",
  rt: "Delete this roundtable session and its events? This can't be undone." };
const confirmDelete = async (kind) => !!(await dialog(DEL_SENTENCE[kind], [], "Delete"));
async function deleteConversation(pid, cid) {
  if (!(await confirmDelete("conv"))) return;
  await guard(async () => {
    let order = [];
    try { order = (await api("GET", `/api/projects/${pid}/conversations`)).map((c) => c.id); } catch { /* best effort */ }
    const r = await api("POST", `/api/projects/${pid}/conversations/${cid}/delete`);
    if (!S.project || S.project.id !== pid) return;
    if (S.conv === cid) { const i = order.indexOf(cid); const rest = order.filter((x) => x !== cid); S.conv = rest.length ? rest[Math.min(Math.max(i, 0), rest.length - 1)] : null; }
    delete chatChips[cid];
    banner((r && r.note) || "Conversation deleted.", "ok");
    await refresh("chat");
    const focusEl = document.querySelector('.convstrip [aria-current="true"]') || document.querySelector("#view .empty .btn");
    if (focusEl && focusEl.focus) focusEl.focus();
  });
}
// Deletes one roundtable record. A 409 (running/paused) is reported as busy instead of thrown.
async function rtDeleteOne(id) {
  try { const r = await api("POST", `/api/roundtables/${id}/delete`); rtForget(id); return { ok: true, r }; }
  catch (e) { if (e.status === 409) return { ok: false, busy: true, msg: `${e.message} Stop the session first, then delete it.` }; throw e; }
}
// If the deleted record is open in the modal (draft or room), drop it and return to a blank form.
function rtForget(id) {
  const s = RT; if (!s) return;
  s.drafts = s.drafts.filter((d) => d.id !== id);
  if ((s.rec && s.rec.id === id) || s.roomId === id) {
    clearTimeout(s.timer); s.gen++; s.rec = null; s.roomId = null; s.pre = null; s.preStale = false;
    const mode = s.f.mode; s.f = rtBlank(); rtApplyMode(s.f, mode);
    rtBuild("rtObjective"); rtLanesRender(); rtRefresh(); rtGatesRender(); rtSideRender(); rtStartRender();
  }
  if (s.el.drafts && s.el.drafts.isConnected) rtDraftsRender();
}
function delBtn(label, aria, fn) { const b = abtn(label, fn, "ghost danger sm del", "trash"); b.setAttribute("aria-label", aria); return b; }
function rtBuild(focusId) {
  const f = RT.f; const el = RT.el = {};
  $("rtDlg").classList.remove("rooming");
  const fld = (id, label, control, help) => h("div", { class: "field" }, h("label", { for: id }, label), control, help ? h("p", { class: "faint", id: id + "-help" }, help) : null);
  // participants
  const search = h("input", { id: "rtSearch", type: "search", placeholder: "Search lanes…", value: RT.q, oninput: (e) => { RT.q = e.target.value; rtLanesRender(); } });
  const setFilter = (k, focus) => {
    RT.filter = k;
    filters.querySelectorAll("button").forEach((b) => { const on = b.dataset.f === k; b.setAttribute("aria-checked", on ? "true" : "false"); b.tabIndex = on ? 0 : -1; if (on && focus) b.focus(); });
    rtLanesRender();
  };
  const filters = h("div", { class: "seg", role: "radiogroup", "aria-label": "Filter lanes" }, ...RT_FILTERS.map(([k, label]) => h("button", { type: "button", role: "radio", "data-f": k,
    "aria-checked": RT.filter === k ? "true" : "false", tabindex: RT.filter === k ? "0" : "-1", onclick: () => setFilter(k, false),
    onkeydown: (e) => {
      const keys = RT_FILTERS.map(([x]) => x); const i = keys.indexOf(RT.filter); let n = null;
      if (e.key === "ArrowRight" || e.key === "ArrowDown") n = keys[(i + 1) % keys.length];
      else if (e.key === "ArrowLeft" || e.key === "ArrowUp") n = keys[(i - 1 + keys.length) % keys.length];
      else if (e.key === "Home") n = keys[0]; else if (e.key === "End") n = keys[keys.length - 1];
      if (n === null) return; e.preventDefault(); setFilter(n, true);
    } }, label)));
  el.lanes = h("div", { class: "rt-lanes", role: "group", "aria-label": "Provider lanes" });
  el.counter = h("p", { class: "rt-counter", "aria-live": "polite" });
  el.example = h("p", { class: "faint" });
  const part = f.mode === "war_room"
    ? h("section", { class: "rt-col rt-part", "aria-labelledby": "rtPartH" }, h("h3", { id: "rtPartH" }, "Administrators"),
      h("p", { class: "faint" }, "The War Room roster is fixed to the three administrator lanes."), el.counter, el.lanes)
    : h("section", { class: "rt-col rt-part", "aria-labelledby": "rtPartH" }, h("h3", { id: "rtPartH" }, "Participants"),
      h("div", { class: "field" }, h("label", { for: "rtSearch", class: "sr-only" }, "Search lanes"), search), filters, el.counter, el.lanes, el.example);
  // centre
  el.gates = h("div");
  const objective = h("textarea", { id: "rtObjective", required: true, "aria-required": "true", placeholder: "What should the roundtable decide or produce?",
    oninput: (e) => { f.objective = e.target.value; rtResetAck(); rtRefresh(); rtStale(); } }, f.objective);
  const outcome = h("select", { id: "rtOutcome", onchange: (e) => { f.outcome_type = e.target.value; rtStale(); } }, ...RT_OUTCOMES.map((o) => h("option", { value: o, selected: o === f.outcome_type }, o)));
  const deliverable = h("input", { id: "rtDeliverable", value: f.deliverable, placeholder: "e.g. a ranked list of risks with mitigations", oninput: (e) => { f.deliverable = e.target.value; rtStale(); } });
  const [times] = RT_TIME[f.mode];
  const time = h("select", { id: "rtTime", onchange: (e) => { f.time_limit_min = Number(e.target.value); rtStale(); } }, ...times.map((t) => h("option", { value: String(t), selected: t === Number(f.time_limit_min) }, `${t} min`)));
  const win = f.mode === "war_room" ? h("select", { id: "rtWindow", onchange: (e) => { f.response_window_s = Number(e.target.value); rtStale(); } }, ...RT_WINDOWS.map((t) => h("option", { value: String(t), selected: t === Number(f.response_window_s) }, `${t} s`))) : null;
  const num = (id, key, ph, step) => h("input", { id, type: "number", min: "0", step: step || "1", value: f[key], placeholder: ph, oninput: (e) => { f[key] = e.target.value; rtStale(); } });
  el.sharePrev = h("div", { class: "rt-share-prev" });
  el.ack = h("input", { id: "rtAck", type: "checkbox", required: true, "aria-required": "true", onchange: (e) => { f.ack = e.target.checked; rtRefresh(); rtStale(); } });
  el.ack.checked = f.ack;
  el.drafts = h("div", { class: "section" });
  const main = h("section", { class: "rt-col rt-main", "aria-label": "Roundtable setup" }, el.gates,
    fld("rtObjective", "Objective (required)", objective),
    h("div", { class: "rt-row2" }, fld("rtOutcome", "Outcome type", outcome), fld("rtDeliverable", "Desired deliverable", deliverable)),
    h("div", { class: "rt-row3" }, fld("rtTime", f.mode === "war_room" ? "Time limit (War Room)" : "Time limit", time), win ? fld("rtWindow", "Response window", win) : null),
    h("fieldset", { class: "rt-caps" }, h("legend", {}, "Caps"), h("div", { class: "rt-row3" }, fld("rtTurns", "Max turns", num("rtTurns", "max_turns", "e.g. 12")),
      fld("rtMsgs", "Max messages per speaker", num("rtMsgs", "max_msgs", "e.g. 3")), fld("rtCost", "Cost cap (USD)", num("rtCost", "cost_cap", "0.00", "0.01")))),
    (el.research = h("fieldset", { class: "rt-caps rt-research" })),
    h("section", { class: "card rt-share", "aria-labelledby": "rtShareH" }, h("h3", { id: "rtShareH" }, "External-sharing preview"),
      h("p", { class: "muted" }, "This is exactly what would leave this machine, and who would receive it. Changing the objective or the roster clears your confirmation."),
      el.sharePrev, h("label", { class: "rt-ack", for: "rtAck" }, el.ack, h("span", {}, "I've reviewed what would be shared"))),
    (el.compare = h("section", { class: "section rt-compare", "aria-labelledby": "rtCmpH" })),
    h("section", { class: "section", "aria-labelledby": "rtTransH" }, h("h3", { id: "rtTransH" }, "Transcript preview"),
      empty("chat", "No transcript yet", "The transcript appears in the live room once a session starts. Start needs a current, passing preflight.")),
    el.drafts);
  // right column
  el.side = h("section", { class: "rt-col rt-side", "aria-labelledby": "rtPreH" });
  // footer
  el.startWhy = h("p", { class: "rt-why", id: "rtStartWhy" });
  el.exportBtn = abtn("Export planning packet", rtExport, "", "download");
  const start = el.start = h("button", { type: "button", class: "btn rt-start", "aria-disabled": "true", "aria-describedby": "rtStartWhy",
    onclick: () => rtStart() }, icon("send"), "Start");
  const foot = h("div", { class: "rt-foot" },
    h("div", { class: "row" }, (el.saveBtn = abtn("Save draft", () => rtSave(false), "primary", "check")), abtn("Check preflight", rtPreflight, "", "shield"), el.exportBtn),
    h("div", { class: "rt-startgrp" }, start, el.startWhy));
  $("rtIn").replaceChildren(
    h("header", { class: "rt-head" }, h("div", { class: "ttl" }, icon("users"), h("div", {}, h("h2", { id: "rtTitle" }, f.mode === "war_room" ? "War Room" : "Roundtable"),
      (el.liveNote = h("p", { class: "faint" })))),
      h("div", { class: "row rt-livectl" },
        h("span", { id: "rtLiveLbl", class: "rt-livelbl" }, "Live"),
        (el.liveState = h("span", { class: "faint rt-livestate" })),
        (el.liveSw = h("button", { type: "button", class: "switch", role: "switch", "aria-checked": "false", "aria-labelledby": "rtLiveLbl",
          title: "Live sessions let the chosen providers talk to each other. On when you open this window; off 30 s after a session ends.",
          onclick: () => rtSetLive(el.liveSw.getAttribute("aria-checked") !== "true") }, h("span", { class: "knob" }))),
        h("button", { type: "button", class: "iconbtn", "aria-label": "Close roundtable", onclick: () => $("rtDlg").close() }, icon("x")))),
    h("div", { id: "rtStatus", class: "rt-status", role: "status", "aria-live": "polite" }),
    (el.body = h("div", { class: "rt-body" }, (el.part = part), main, el.side)), (el.foot = foot));
  rtResearchRender(); rtLanesRender(); rtRefresh(); rtGatesRender(); rtSideRender(); rtStartRender(); rtDraftsRender(); rtCompareRender(); rtLiveRender();
  if (focusId && $(focusId)) $(focusId).focus();
}
// Researcher: an on-call public web search lane any speaker (or the owner) can call during a session.
function rtResearchRender() {
  const el = RT.el; if (!el.research) return; const f = RT.f; const st = RT.researcher;
  const avail = !!(st && st.available);
  const box = h("input", { id: "rtResearch", type: "checkbox", disabled: !avail, "aria-describedby": "rtResearchHelp",
    onchange: (e) => { f.research = e.target.checked; rtResetAck(); rtRefresh(); rtStale(); } });
  box.checked = avail && f.research;
  const cap = h("input", { id: "rtResearchCap", type: "number", min: "0", max: "20", step: "1", value: f.max_research, placeholder: "8",
    disabled: !avail, oninput: (e) => { f.max_research = e.target.value; rtStale(); } });
  el.research.replaceChildren(h("legend", {}, "Researcher"),
    h("label", { class: "rt-ack", for: "rtResearch" }, box, h("span", {}, icon("search"), avail ? ` Researcher on call (${st.names.join(" + ")} web search)` : " Researcher unavailable")),
    h("div", { class: "rt-row3" }, h("div", { class: "field" }, h("label", { for: "rtResearchCap" }, "Max lookups per session"), cap)),
    h("p", { class: "faint", id: "rtResearchHelp" }, avail
      ? `Speakers call it with a line "RESEARCH: <question>"; you can also ask it from the live room. Sources land in the timeline for everyone to cite. Only the question text is sent, never the transcript. ${st.used_today || 0}/${st.daily_cap} lookups used today.`
      : (st && st.note) || (RT.loading ? "Checking the Researcher…" : "Researcher status could not be loaded.")));
}
function rtResetAck() { if (RT.f.ack) { RT.f.ack = false; if (RT.el.ack) RT.el.ack.checked = false; } }
function rtLanesRender() {
  const el = RT.el;
  el.example.textContent = RT.example.length ? `Documented example roster: ${RT.example.join(", ")}` : "";
  if (RT.loading) { el.lanes.replaceChildren(h("p", { class: "muted" }, "Checking lanes…")); return; }
  if (RT.err) { el.lanes.replaceChildren(h("div", { class: "note bad" }, icon("alert"), h("span", {}, `Lanes could not be loaded: ${RT.err}`))); return; }
  if (RT.f.mode === "war_room") {
    el.lanes.replaceChildren(h("ul", { class: "rt-admins" }, ...RT_ADMINS.map(([id, name]) => {
      const l = rtLane(id);
      return h("li", { class: "lane", id: "rtlane-" + id, tabindex: "-1" }, h("div", { class: "lbody" }, h("div", { class: "lname" }, h("strong", {}, name), h("span", { class: "tag lc-admin" }, "admin")),
        h("div", { class: "lmeta" }, statePill(l ? l.readiness : "NOT_DETECTED"), h("span", {}, (l && l.route_type) || "no route")),
        ...(l ? (l.reasons || []).map((r) => h("p", { class: "faint" }, r)) : []),
        ...(l && !l.counts_as_speaker ? rtRouteDetail(l) : [])));
    })));
    return;
  }
  if (!RT.lanes.length) { el.lanes.replaceChildren(empty("users", "No lanes reported", "The lane discovery endpoint returned no lanes on this machine.")); return; }
  const q = RT.q.trim().toLowerCase();
  const shown = RT.lanes.filter((l) => {
    if (RT.filter === "speakers" && !(l.lane_class === "speaker" || l.lane_class === "admin")) return false;
    if (RT.filter === "research" && l.lane_class !== "research") return false;
    if (RT.filter === "ready" && l.readiness !== "VERIFIED_READY") return false;
    return !q || [l.name, l.id, l.route_type, l.lane_class, l.readiness].join(" ").toLowerCase().includes(q);
  });
  el.lanes.replaceChildren(...(shown.length ? shown.map((l) => {
    const block = rtBlockedReason(l); const cid = "rtl-" + l.id; const rid = cid + "-why";
    const cb = h("input", { type: "checkbox", id: cid, disabled: !!block, "aria-describedby": rid,
      onchange: (e) => { if (e.target.checked) RT.f.roster.add(l.id); else RT.f.roster.delete(l.id); rtResetAck(); rtRefresh(); rtStale(); } });
    cb.checked = RT.f.roster.has(l.id);
    const reasons = [block, ...(l.reasons || [])].filter(Boolean);
    return h("div", { class: "lane" + (block ? " off" : "") },
      h("label", { class: "lck", for: cid }, cb, h("span", { class: "sr-only" }, `Select ${l.name}`)),
      h("div", { class: "lbody" },
        h("div", { class: "lname" }, h("label", { for: cid }, l.name), h("span", { class: "tag lc-" + l.lane_class }, RT_CLASS[l.lane_class] || l.lane_class)),
        h("div", { class: "lmeta" }, statePill(l.readiness), h("span", {}, l.route_type || "no route"),
          h("span", {}, l.conversation_support === "in_app_verified" ? "in-app conversation verified" : l.conversation_support === "adapter_missing" ? "conversation adapter missing" : l.conversation_support === "route_not_ready" ? "conversation adapter present; route not ready" : "no conversation support"),
          h("span", {}, `cost: ${l.cost_visibility || "unknown"}`)),
        h("ul", { class: "lwhy", id: rid }, ...(reasons.length ? reasons.map((r) => h("li", {}, r)) : [h("li", {}, l.detection || "No ineligibility reasons reported.")]))));
  }) : [h("p", { class: "muted" }, "No lanes match this search or filter.")]));
}
function rtRefresh() {
  const el = RT.el; const f = RT.f; const sel = rtSelected();
  el.counter.textContent = `${sel.length} selected · ${rtQualified().length} qualified speakers ${f.mode === "general" ? "(General needs ≥4)" : "(War Room: admin lanes only)"}`;
  el.sharePrev.replaceChildren(
    h("div", { class: "faint" }, "Exact text that would be shared"),
    h("pre", { class: "out" }, f.objective.trim() ? f.objective : "(objective is empty)"),
    h("div", { class: "faint" }, "Selected lanes that would receive it"),
    sel.length ? h("ul", { class: "rt-recips" }, ...sel.map((l) => h("li", {}, h("strong", {}, l.name), ` · ${l.route_type || "no route"} · ${RT_CLASS[l.lane_class] || l.lane_class}`)),
      RT.researcher && RT.researcher.available && f.research ? h("li", {}, h("strong", {}, "Researcher"), ` · ${RT.researcher.names.join(" + ")} · receives only the research questions, not the objective or transcript`) : null) : h("p", { class: "muted" }, "No lanes selected; nothing would be shared."));
  rtCompareRender();
}
function rtGatesRender() {
  const g = RT.gates;
  RT.el.gates.replaceChildren(...(g.length ? [h("div", { class: "note bad rt-gates", role: "note" }, icon("alert"), h("div", {}, h("strong", {}, "Mission gates: a live roundtable cannot start"),
    h("ul", {}, ...g.map((x) => h("li", {}, h("code", {}, x.code), " ", x.reason)))))] : []));
}
function rtSideRender() {
  const p = RT.pre;
  const kids = [h("h3", { id: "rtPreH" }, "Preflight")];
  if (!p) kids.push(h("p", { class: "muted" }, "Not checked yet. Check preflight saves the draft and lists every check with pass or fail."));
  else {
    const checks = p.checks || [];
    if (RT.preStale) kids.push(h("div", { class: "note" }, icon("alert"), h("span", {}, "Out of date: the draft was edited since this check. Run Check preflight again.")));
    const box = h("div", { class: "section" + (RT.preStale ? " stale" : "") },
      h("p", { class: "muted" }, `${RT.preStale ? "Last check: " : ""}${checks.filter((c) => c.pass).length} of ${checks.length} checks pass · ${p.selected ?? "—"} selected · ${p.qualified_speakers ?? "—"} qualified speakers · start allowed: ${p.start_allowed ? "yes" : "no"}`),
      h("ul", { class: "rt-checks" }, ...checks.map((c) => h("li", { class: c.pass ? "ok" : "bad" }, icon(c.pass ? "check" : "x"),
        h("div", {}, h("strong", {}, c.label), h("span", { class: "sr-only" }, c.pass ? " passed" : " failed"), c.detail ? h("p", { class: "faint" }, c.detail) : null)))));
    if ((p.block_reasons || []).length) box.append(h("div", { class: "note bad" }, icon("alert"), h("div", {}, h("strong", {}, "Block reasons"), h("ul", {}, ...p.block_reasons.map((r) => h("li", {}, r))))));
    kids.push(box);
  }
  if (RT.discovered) kids.push(h("p", { class: "faint" }, `Lanes discovered ${fmtTime(RT.discovered)}.`));
  RT.el.side.replaceChildren(...kids);
}
function rtStartRender() {
  RT.el.liveNote.textContent = RT.live ? "Live sessions are on. Compare and Start contact providers only after preflight passes." : "Live sessions are off: flip the Live switch to run compare or start a session. Planning and drafts work while off.";
  rtLiveRender();
  const ok = rtCanStart();
  RT.el.start.setAttribute("aria-disabled", ok ? "false" : "true");
  RT.el.start.classList.toggle("primary", ok); RT.el.saveBtn.classList.toggle("primary", !ok);
  if (ok) { RT.el.startWhy.textContent = "Ready: the current preflight passed. Start opens the live room."; return; }
  const fresh = RT.pre && !RT.preStale && (RT.pre.block_reasons || []).length;
  const reasons = fresh ? RT.pre.block_reasons : !RT.live ? [RT_NOT_LIVE] : RT.gates.length ? RT.gates.map((g) => g.reason)
    : [RT.pre && RT.preStale ? "The draft changed since the last preflight; run Check preflight again." : "Run Check preflight; Start needs a current, passing preflight."];
  RT.el.startWhy.textContent = `Start disabled: ${reasons[0]}${reasons.length > 1 ? ` (+${reasons.length - 1} more${fresh ? " in preflight" : ""})` : ""}`;
}
function rtDraftsRender() {
  const d = RT.drafts;
  RT.el.drafts.replaceChildren(h("h3", {}, "Saved drafts", h("span", { class: "count" }, String(d.length))),
    d.length ? h("ul", { class: "rt-drafts" }, ...d.map((r) => h("li", { "aria-current": RT.rec && RT.rec.id === r.id ? "true" : "false" },
      h("div", { class: "dtxt" }, h("strong", {}, `${RT_MODES[r.mode] || r.mode} · ${(r.objective || "(no objective)").slice(0, 90)}`),
        h("span", { class: "faint" }, `${r.id} · updated ${fmtTime(r.updated || r.created)}`)),
      statePill(r.live_status || r.status || "DRAFT"), abtn("Open", () => rtOpenDraft(r.id), "sm"),
      r.live_status && r.live_status !== "DRAFT" ? abtn(LIVE_END.includes(r.live_status) ? "View record" : "Open room", () => rtRoom(r.id, LIVE_END.includes(r.live_status)), "ghost sm", "chat") : null,
      delBtn("Delete", `Delete roundtable ${r.id}`, async () => {
        const s = RT; if (!s || !(await confirmDelete("rt")) || RT !== s) return;
        const i = s.drafts.findIndex((x) => x.id === r.id);
        try {
          const res = await rtDeleteOne(r.id); if (RT !== s) return;
          if (!res.ok) { rtSay(res.msg, "bad"); return; }
          rtSay((res.r && res.r.note) || `Deleted ${r.id}.`, "ok");
          const lis = s.el.drafts.querySelectorAll(".rt-drafts li");
          const li = lis[Math.min(Math.max(i, 0), lis.length - 1)];
          const f = (li && li.querySelector(".btn")) || $("rtObjective"); if (f) f.focus();
        } catch (err) { if (RT === s) rtSay(err.message, "bad"); }
      }))))
      : h("p", { class: "muted" }, "No drafts saved for this project yet."));
  RT.el.drafts.querySelectorAll(".rt-drafts li").forEach((li, i) => {
    const [open, room] = li.querySelectorAll(".btn");
    if (open) open.setAttribute("aria-label", `Open draft ${d[i].id}`);
    if (room) room.setAttribute("aria-label", `${room.textContent.trim()} for ${d[i].id}`);
  });
}
function rtBody() {
  const f = RT.f; const num = (v) => (v === "" || v === null || v === undefined || !isFinite(Number(v)) ? null : Number(v));
  return { ...(RT.rec ? { id: RT.rec.id } : {}), mode: f.mode, objective: f.objective, deliverable: f.deliverable, outcome_type: f.outcome_type,
    time_limit_min: Number(f.time_limit_min), response_window_s: f.mode === "war_room" ? Number(f.response_window_s) : null, roster: [...f.roster],
    sharing_ack: !!f.ack, caps: { max_turns: num(f.max_turns), max_messages_per_speaker: num(f.max_msgs), cost_cap_usd: num(f.cost_cap),
      research: !!f.research, max_research: num(f.max_research) } };
}
// Every response is applied only to the modal session and draft generation that sent it.
async function rtSave(quiet) {
  const s = RT; if (!s) return null;
  if (!s.f.objective.trim()) { rtSay("Add an objective first; it is required.", "bad"); $("rtObjective").focus(); return null; }
  const gen = s.gen; const body = rtBody();
  try {
    const rec = await api("POST", `/api/projects/${s.pid}/roundtables`, body);
    if (RT !== s || s.gen !== gen) return null;
    s.rec = rec; if (rec.preflight) { s.pre = rec.preflight; s.preStale = false; }
    try { const d = await api("GET", `/api/projects/${s.pid}/roundtables`); if (RT === s && s.gen === gen) s.drafts = d; } catch { /* list refresh is best-effort */ }
    if (RT !== s || s.gen !== gen) return null;
    rtSideRender(); rtStartRender(); rtDraftsRender();
    if (!quiet) rtSay(`Draft ${rec.id} saved locally. Nothing was sent anywhere.`, "ok");
    return rec;
  } catch (e) { if (RT === s) rtSay(e.message, "bad"); return null; }
}
async function rtPreflight() {
  const s = RT; const rec = await rtSave(true); if (!rec || RT !== s) return;
  const gen = s.gen;
  try {
    const p = await api("POST", `/api/roundtables/${rec.id}/preflight`);
    if (RT !== s || s.gen !== gen || !s.rec || s.rec.id !== rec.id) return;
    s.pre = p; s.preStale = false; rtSideRender(); rtStartRender();
    const checks = p.checks || [];
    rtSay(`Preflight: ${checks.filter((c) => c.pass).length} of ${checks.length} checks pass. ${p.start_allowed ? "Start is available." : "Start stays disabled until the block reasons are resolved."}`, "");
  } catch (e) { if (RT === s) rtSay(e.message, "bad"); }
}
async function rtExport() {
  // Always save first so the packet matches the form on screen, not an older saved version.
  const s = RT; const rec = await rtSave(true); if (!rec || RT !== s) return;
  try { await download(`/api/roundtables/${rec.id}/export`, `roundtable-${rec.id}.json`); if (RT === s) rtSay("Saved the current form and downloaded the planning packet (JSON).", "ok"); }
  catch (e) { if (RT === s) rtSay(e.message, "bad"); }
}
// ---------- live roundtable ----------
const rtCanStart = () => !!(RT && RT.live && RT.rec && RT.pre && !RT.preStale && RT.pre.start_allowed === true);
async function rtStart() {
  const s = RT; if (!s) return;
  if (!s.live && s.rec) { // the switch went off after the last session: turn it back on and re-check
    if (!(await rtSetLive(true, true)) || RT !== s) return;
    await rtPreflight(); if (RT !== s) return;
  }
  if (!rtCanStart()) { rtSay(`Start is disabled. ${s.el.startWhy.textContent}`); return; }
  if (s.starting) return; s.starting = true;
  try {
    const r = await api("POST", `/api/roundtables/${s.rec.id}/start`);
    if (RT !== s) return;
    rtSay(`Roundtable started (${(r.status && r.status.live_status) || r.status || "running"}).`, "ok");
    rtRoom(s.rec.id, false);
  } catch (e) {
    if (RT !== s) return;
    if (e.data && e.data.block_reasons) { s.pre = { ...(s.pre || {}), start_allowed: false, block_reasons: e.data.block_reasons }; rtSideRender(); rtStartRender(); }
    rtSay(e.message, "bad");
  } finally { s.starting = false; }
}
const fmtS = (v) => { if (typeof v !== "number" || !isFinite(v)) return "—"; const t = Math.max(0, Math.round(v)); return `${Math.floor(t / 60)}:${String(t % 60).padStart(2, "0")}`; };
const SP_LABEL = { idle: "idle", working: "working…", stalled: "stalled", disconnected: "disconnected", budget_exhausted: "budget exhausted" };
const SP_TONE = { idle: "", working: "info", stalled: "warn", disconnected: "bad", budget_exhausted: "bad" };
// Inline formatting: **bold**, `code`, @mentions and [E#] references (clickable). Everything stays textContent.
function rtText(t, room) {
  const out = []; const re = /(https?:\/\/[^\s<>()"']+[^\s<>()"'.,;:!?]|\*\*[^*\n]+\*\*|`[^`\n]+`|@[\w.-]+|\[E\d+(?:\s*[–-]\s*E?\d+)?(?:,\s*E\d+(?:\s*[–-]\s*E?\d+)?)*\]|(?<![\w*])\*(?!\s)[^*\n]+?\*(?![\w*])|(?<![\w_])_(?!\s)[^_\n]+?_(?![\w_]))/g; let last = 0; let m;
  while ((m = re.exec(t))) {
    if (m.index > last) out.push(t.slice(last, m.index));
    const tok = m[1];
    if (/^https?:/.test(tok)) out.push(h("a", { href: tok, target: "_blank", rel: "noopener noreferrer nofollow", class: "evlink" }, tok.replace(/^https?:\/\/(www\.)?/, "").slice(0, 70)));
    else if (tok.startsWith("**")) out.push(h("strong", {}, tok.slice(2, -2)));
    else if (tok[0] === "`") out.push(h("code", {}, tok.slice(1, -1)));
    else if (tok[0] === "@") out.push(h("span", { class: "mention" }, tok));
    else if (tok[0] === "*" || tok[0] === "_") out.push(h("em", {}, tok.slice(1, -1)));
    else if (room) { // [E4] / [E2–E7] / [E4, E5]: every label becomes its own jump link
      out.push("[");
      tok.slice(1, -1).split(/(E\d+)/).forEach((part) => {
        if (/^E\d+$/.test(part)) out.push(h("button", { type: "button", class: "eref linkish", title: `Jump to ${part}`, onclick: () => rtJump(room, part) }, part));
        else if (part) out.push(h("span", { class: "eref" }, part));
      });
      out.push("]");
    }
    else out.push(h("span", { class: "eref" }, tok));
    last = m.index + tok.length;
  }
  if (last < t.length) out.push(t.slice(last));
  return out;
}
// Light, safe block formatting for provider text: headings, bullet/numbered lists, quotes, code fences, paragraphs.
function rtMd(src, room) {
  const lines = String(src || "").replace(/\r\n?/g, "\n").split("\n"); const out = []; let para = [], list = null, code = null;
  const flushP = () => { if (para.length) { out.push(h("p", {}, ...rtText(para.join(" "), room))); para = []; } };
  const flushL = () => { if (list) { out.push(list); list = null; } };
  for (const raw of lines) {
    if (code) { if (/^\s*```/.test(raw)) { out.push(h("pre", { class: "evcode" }, code.join("\n"))); code = null; } else code.push(raw); continue; }
    if (/^\s*```/.test(raw)) { flushP(); flushL(); code = []; continue; }
    const line = raw.trimEnd();
    if (!line.trim()) { flushP(); flushL(); continue; }
    let m;
    if ((m = /^\s*(#{1,6})\s+(.*)$/.exec(line))) { flushP(); flushL(); out.push(h(m[1].length <= 2 ? "h4" : "h5", {}, ...rtText(m[2].replace(/\s*#+$/, ""), room))); continue; }
    if ((m = /^\s*([-*+]|\d+[.)])\s+(.*)$/.exec(line))) {
      flushP(); const tag = /\d/.test(m[1]) ? "ol" : "ul";
      if (!list || list.tagName.toLowerCase() !== tag) { flushL(); list = h(tag, {}); }
      list.append(h("li", {}, ...rtText(m[2], room))); continue;
    }
    if ((m = /^\s*>\s?(.*)$/.exec(line))) { flushP(); flushL(); out.push(h("blockquote", {}, ...rtText(m[1], room))); continue; }
    if (/^\s*([-*_])(\s*\1){2,}\s*$/.test(line)) { flushP(); flushL(); out.push(h("hr", {})); continue; }
    if (list && /^\s{2,}\S/.test(raw)) { list.lastChild.append(" ", ...rtText(line.trim(), room)); continue; }
    flushL(); para.push(line.trim());
  }
  if (code) out.push(h("pre", { class: "evcode" }, code.join("\n")));
  flushP(); flushL();
  return out;
}
function rtJump(room, label) {
  const t = room.byLabel[label]; if (!t) return;
  if (t.li.classList.contains("filtered")) rtFilter(room, null);
  t.li.scrollIntoView({ block: "center", behavior: "smooth" }); t.li.focus({ preventScroll: true });
  t.li.classList.add("flash"); setTimeout(() => t.li.classList.remove("flash"), 1600);
}
const RT_KIND = { opening: "Opening", closing: "Closing", system: "Studio", memo: "Memo", gap: "Gap", research: "Sources", owner: "Owner answers" };
const RT_CLAMP_CHARS = 1100, RT_CLAMP_LINES = 16;
const rtTint = (room, k) => { if (!k) return null; if (k === "researcher") return "r"; if (k === "owner") return "o"; if (!(k in room.tints)) room.tints[k] = Object.keys(room.tints).length % 6; return room.tints[k]; };
// Feed items are threaded: replies link to the event they answer; passes are compact and can be hidden.
function rtEvent(ev, sps, room) {
  const sp = sps[ev.speaker]; const name = ev.speaker === "owner" ? "You" : sp ? sp.name : ev.speaker || (ev.kind === "system" ? "Studio" : ev.kind);
  const label = ev.label || `E${ev.seq}`;
  const tint = rtTint(room, ev.speaker);
  const li = h("li", { class: "ev ev-" + ev.kind + (tint !== null ? " sp" + tint : ""), id: `rtev-${room.id}-${label}`, tabindex: "-1", "data-sp": ev.speaker || "" });
  room.byLabel[label] = { li, name };
  if (ev.kind === "pass") {
    li.append(h("span", { class: "evp" }, h("code", {}, label), ` ${name} passed`, ev.content ? ` · ${ev.content}` : ""));
    return rtApplyFilter(room, li);
  }
  const refs = Array.isArray(ev.reply_to) ? ev.reply_to : ev.reply_to ? [ev.reply_to] : [];
  const replies = refs.map((r) => { const tgt = room.byLabel[r];
    return h("button", { type: "button", class: "linkish evr", onclick: () => rtJump(room, r) }, `↳ replying to ${r}${tgt ? " · " + tgt.name : ""}`); });
  if (ev.kind === "owner") replies.length = 0; // the note cites its questions inline
  else if (refs.length) li.classList.add("reply");
  const mentions = (ev.mentions || []).map((m) => { const ms = sps[m]; return h("span", { class: "tag mention" }, `@${ms ? ms.name : m}`); });
  const text = String(ev.content || "");
  const body = h("div", { class: "evb" }, ...rtMd(text, room));
  const long = ev.kind !== "owner" && text.length > RT_CLAMP_CHARS || text.split("\n").length > RT_CLAMP_LINES;
  let more = null;
  if (long) {
    more = h("button", { type: "button", class: "linkish evmore", "aria-expanded": "false" }, "Show full message");
    const set = (open) => { body.classList.toggle("clamped", !open); more.setAttribute("aria-expanded", open ? "true" : "false"); more.textContent = open ? "Show less" : "Show full message"; };
    more.addEventListener("click", () => { const open = body.classList.contains("clamped"); set(open); if (!open) li.scrollIntoView({ block: "nearest" }); });
    li._clamp = set; set(!room.collapse);
  }
  const kind = RT_KIND[ev.kind];
  li.append(...replies,
    h("div", { class: "evh" },
      ev.speaker === "researcher" ? h("span", { class: "evav", "aria-hidden": "true" }, icon("search")) : h("span", { class: "evav", "aria-hidden": "true" }, ev.kind === "system" ? "AS" : ev.speaker === "owner" ? "You" : initials(name)),
      h("strong", { class: "evname" }, name), kind ? h("span", { class: "evkind" + (ev.kind === "gap" ? " warn" : "") }, kind) : null, ...mentions,
      h("span", { class: "evmeta" }, h("code", {}, label), ev.latency_s != null ? ` · ${ev.latency_s}s` : "", ev.seen_label ? ` · saw up to ${ev.seen_label}` : ""), text ? copyBtn(() => text, `message ${label}`) : null),
    body);
  if (more) li.append(more);
  return rtApplyFilter(room, li);
}
function rtApplyFilter(room, li) { li.classList.toggle("filtered", !!room.only && li.dataset.sp !== room.only); return li; }
function rtFilter(room, key) {
  room.only = key && room.only !== key ? key : null;
  room.feed.querySelectorAll("li.ev").forEach((li) => rtApplyFilter(room, li));
  room.feed.classList.toggle("filtering", !!room.only);
  room.chips.querySelectorAll("button[data-sp]").forEach((b) => b.setAttribute("aria-pressed", b.dataset.sp === room.only ? "true" : "false"));
  room.showAll.hidden = !room.only;
}
function rtDivider(text) { return h("li", { class: "evdiv", role: "presentation" }, h("span", {}, text)); }
function rtCoverage(c) {
  if (!c) return h("p", { class: "muted" }, "No coverage summary was returned.");
  if (typeof c === "string") return h("div", { class: "note" }, icon("info"), h("span", {}, c));
  const valid = c.valid; const text = c.summary || "";
  const head = valid === true ? "Coverage: valid roundtable" : valid === false ? "Coverage: NOT a valid four-provider roundtable" : "Coverage summary";
  return h("div", { class: "note rt-cov " + (valid === true ? "ok" : "bad"), role: "status" }, icon(valid === true ? "check" : "alert"),
    text ? h("details", {}, h("summary", {}, h("strong", {}, head)), h("p", {}, text)) : h("strong", {}, head));
}
const rtPref = (k, d) => { try { const v = localStorage.getItem("aesop.rt." + k); return v === null ? d : v === "1"; } catch { return d; } };
const rtSetPref = (k, v) => { try { localStorage.setItem("aesop.rt." + k, v ? "1" : "0"); } catch { /* storage unavailable */ } };
// The room takes over the whole window: a wide reading column for the conversation and a memo column beside it.
function rtRoom(id, readOnly) {
  const s = RT; if (!s) return;
  clearTimeout(s.timer); const gen = ++s.gen; s.roomId = id;
  const room = { after: 0, id, byLabel: {}, phase: null, opened: false, closed: false, passes: 0, tints: {}, only: null, collapse: rtPref("collapse", true) };
  const clock = h("span", { class: "rt-clock" }, "—"); const stPill = h("span"); const roundLinks = h("span", { class: "rt-roundlinks" });
  const chips = room.chips = h("div", { class: "rt-chips", role: "group", "aria-label": "Speakers (select one to show only their messages)" });
  const feed = room.feed = h("ol", { class: "rt-feed" + (rtPref("big", false) ? " big" : ""), "aria-label": "Roundtable feed", tabindex: "0" });
  const announce = h("div", { class: "sr-only", "aria-live": "polite" });
  const memo = h("div", { class: "rt-memo" }); const cov = h("div");
  const ctl = (label, op, ico) => abtn(label, async () => {
    try { const r = await api("POST", `/api/roundtables/${id}/${op}`); if (RT === s) rtSay(`${label}: ${(r.status && r.status.live_status) || r.live_status || r.status || "requested"}.`); }
    catch (e) { if (RT === s) rtSay(e.message, "bad"); }
  }, "sm", ico);
  const pauseBtn = ctl("Pause", "pause", "clock"), resumeBtn = ctl("Resume", "resume", "send"), stopBtn = ctl("Stop", "stop", "stop");
  stopBtn.classList.add("danger");
  const exportBtn = abtn("Export record", async () => { try { await download(`/api/roundtables/${id}/record`, `roundtable-record-${id}.json`); } catch (e) { rtSay(e.message, "bad"); } }, "ghost sm", "download");
  const toggle = (label, on, fn) => { const b = h("button", { type: "button", class: "btn ghost sm", "aria-pressed": on ? "true" : "false" }, label);
    b.addEventListener("click", () => { const v = b.getAttribute("aria-pressed") !== "true"; b.setAttribute("aria-pressed", v ? "true" : "false"); fn(v); }); return b; };
  const passBtn = toggle("Show passes (0)", false, (v) => { feed.classList.toggle("show-pass", v); });
  passBtn.hidden = true;
  const clampBtn = toggle("Expand all", !room.collapse, (v) => {
    room.collapse = !v; rtSetPref("collapse", room.collapse);
    feed.querySelectorAll("li.ev").forEach((li) => li._clamp && li._clamp(v)); });
  const bigBtn = toggle("Larger text", feed.classList.contains("big"), (v) => { feed.classList.toggle("big", v); rtSetPref("big", v); });
  const memoBtn = toggle("Memo panel", rtPref("memo", true), (v) => { s.el.body.classList.toggle("memo-off", !v); rtSetPref("memo", v); });
  room.showAll = h("button", { type: "button", class: "btn ghost sm", hidden: true, onclick: () => rtFilter(room, null) }, "Show everyone");
  const back = btn("Back to setup", () => { clearTimeout(s.timer); s.gen++; rtBuild(); }, "ghost sm");
  const fu = h("section", { class: "rt-fu", hidden: true, "aria-label": "Follow-up: questions for you" });
  const followBtn = h("button", { type: "button", class: "btn sm rt-followbtn", hidden: true, "aria-expanded": "false" }, icon("chat"), "Follow-up");
  followBtn.addEventListener("click", () => {
    const open = fu.hidden; fu.hidden = !open; feedwrap.hidden = open; viewctl.hidden = open;
    followBtn.setAttribute("aria-expanded", open ? "true" : "false");
    followBtn.replaceChildren(icon(open ? "chat" : "chat"), open ? "Back to conversation" : "Follow-up");
    if (open && !fu.dataset.loaded) rtFollowLoad(s, gen, id, fu, room, () => tick(), false);
  });
  const latest = h("button", { type: "button", class: "btn sm rt-latest", hidden: true, onclick: () => { feed.scrollTo({ top: feed.scrollHeight, behavior: "smooth" }); } }, "Jump to latest ↓");
  feed.addEventListener("scroll", () => { latest.hidden = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80; });
  pauseBtn.hidden = resumeBtn.hidden = stopBtn.hidden = true;
  let feedwrap, viewctl;
  const askIn = h("input", { id: "rtAskQ", type: "search", maxlength: "300", placeholder: "Ask the Researcher, e.g. current Bid Whist tournament scoring rules", "aria-label": "Research question" });
  const askBtn = abtn("Research", async () => {
    const q = askIn.value.trim(); if (q.length < 4) { rtSay("Type a research question first.", "bad"); askIn.focus(); return; }
    try { const r = await api("POST", `/api/roundtables/${id}/research`, { query: q });
      if (RT === s) { rtSay(r.queued ? `Researcher is looking up: ${q}` : `Not sent: ${r.reason}`, r.queued ? "ok" : "bad"); if (r.queued) askIn.value = ""; } }
    catch (e) { if (RT === s) rtSay(e.message, "bad"); }
  }, "sm", "search");
  const ask = h("form", { class: "rt-ask", hidden: true, onsubmit: (e) => { e.preventDefault(); askBtn.click(); } }, askIn, askBtn);
  const main = h("section", { class: "rt-col rt-main rt-room", "aria-label": "Live room" },
    h("div", { class: "rt-roomhead" },
      h("div", { class: "ttl" }, h("h3", {}, readOnly ? "Roundtable record" : "Live room"), stPill, clock, roundLinks),
      h("div", { class: "row rt-roomctl" }, pauseBtn, resumeBtn, stopBtn, exportBtn, followBtn, back)),
    h("div", { class: "rt-bar" }, chips,
      (viewctl = h("div", { class: "row rt-viewctl", role: "toolbar", "aria-label": "Reading options" }, room.showAll, clampBtn, bigBtn, passBtn, memoBtn))),
    cov, (feedwrap = h("div", { class: "rt-feedwrap" }, feed, latest)), fu, ask, announce);
  const side = h("section", { class: "rt-col rt-side", "aria-label": "Memo" }, memo);
  $("rtDlg").classList.add("rooming");
  s.el.body.classList.toggle("memo-off", !rtPref("memo", true));
  s.el.body.replaceChildren(main, side); s.el.foot.hidden = true;
  memo.replaceChildren(h("h3", {}, "Memo"), h("p", { class: "muted" }, "The memo appears here when the session writes one."));
  let pending = 0, lastSay = 0, memoSig = "", chipSig = "";
  const tick = async () => {
    if (RT !== s || s.gen !== gen) return;
    let d;
    try { d = await api("GET", `/api/roundtables/${id}/live?after=${room.after}`); }
    catch (e) { if (RT === s && s.gen === gen) { rtSay(e.message, "bad"); s.timer = setTimeout(tick, 3000); } return; }
    if (RT !== s || s.gen !== gen) return;
    const st = d.status || {}; const sps = st.speakers || {}; room.sps = sps;
    Object.keys(sps).forEach((k) => rtTint(room, k));
    const lsig = JSON.stringify([st.follow_up_of, st.next_round]);
    if (lsig !== room.linkSig) {
      room.linkSig = lsig;
      roundLinks.replaceChildren(
        st.follow_up_of ? h("button", { type: "button", class: "linkish rt-roundlink", onclick: () => rtRoom(st.follow_up_of, true) }, "← Follow-up of the previous round") : null,
        st.next_round ? h("button", { type: "button", class: "linkish rt-roundlink", onclick: () => rtRoom(st.next_round.id, LIVE_END.includes(st.next_round.live_status)) },
          `Follow-up round (${String(st.next_round.live_status || "draft").toLowerCase()}) →`) : null);
    }
    const stick = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80;
    for (const ev of d.events || []) {
      if (ev.seq <= room.after) continue; room.after = ev.seq;
      if (ev.kind === "opening" && !room.opened) { room.opened = true; feed.append(rtDivider("Openings (independent)")); }
      else if (ev.kind === "closing" && !room.closed) { room.closed = true; feed.append(rtDivider("Closing statements")); }
      else if (ev.phase && ev.phase !== room.phase && room.phase !== null && !["opening", "closing", "pass"].includes(ev.kind)) feed.append(rtDivider(ev.phase === "followup" ? "Your follow-up" : ev.phase === "research" ? "Research" : `Phase: ${ev.phase}`));
      if (ev.phase && ev.kind !== "pass") room.phase = ev.phase;
      feed.append(rtEvent(ev, sps, room));
      if (ev.kind === "pass") { room.passes++; passBtn.hidden = false; passBtn.textContent = `Show passes (${room.passes})`; } else pending++;
    }
    if (stick && !readOnly) feed.scrollTop = feed.scrollHeight;
    latest.hidden = feed.scrollHeight - feed.scrollTop - feed.clientHeight < 80;
    if (pending && Date.now() - lastSay > 4000) { announce.textContent = `${pending} new item${pending > 1 ? "s" : ""} in the roundtable feed.`; pending = 0; lastSay = Date.now(); }
    clock.textContent = `${fmtS(st.elapsed_s)} elapsed · ${fmtS(st.remaining_s)} left of ${fmtS(st.limit_s)}`;
    stPill.replaceChildren(statePill(st.live_status || "—"));
    const sig = JSON.stringify(sps);
    if (sig !== chipSig) {
      chipSig = sig;
      chips.replaceChildren(...Object.entries(sps).map(([k, v]) => h("button", { type: "button", class: "rt-chip sp" + rtTint(room, k), "data-sp": k, "aria-pressed": room.only === k ? "true" : "false",
        title: `Show only ${v.name || k}`, onclick: () => rtFilter(room, k) },
        h("span", { class: "evav", "aria-hidden": "true" }, k === "researcher" ? icon("search") : initials(v.name || k)),
        h("span", { class: "rt-chipt" }, h("strong", {}, v.name || k),
          h("span", { class: "faint" }, v.role === "researcher" ? `${SP_LABEL[v.state] || v.state} · ${v.lookups || 0}/${v.cap} lookups` : `${SP_LABEL[v.state] || v.state || "unknown"} · ${v.turns || 0} turns${v.last_latency_s != null ? ` · ${v.last_latency_s}s` : ""}${typeof v.cost_usd === "number" ? ` · ${fmtCost(v.cost_usd)}` : ""}`)),
        h("span", { class: "dot " + (SP_TONE[v.state] || ""), "aria-hidden": "true" }))));
    }
    const ms = st.memo ? (typeof st.memo === "string" ? st.memo : JSON.stringify(st.memo, null, 1)) : "";
    if (ms && ms !== memoSig) { memoSig = ms; memo.replaceChildren(h("div", { class: "row between" }, h("h3", {}, "Memo"), copyBtn(() => ms, "memo")), typeof st.memo === "string" ? h("div", { class: "evb rt-memob" }, ...rtMd(ms, room)) : h("pre", { class: "out" }, ms)); }
    const ended = LIVE_END.includes(st.live_status);
    const focused = document.activeElement;
    pauseBtn.hidden = readOnly || ended || st.live_status === "PAUSED";
    resumeBtn.hidden = readOnly || ended || st.live_status !== "PAUSED";
    stopBtn.hidden = readOnly || ended;
    ask.hidden = readOnly || ended || !sps.researcher;
    if (focused && focused.hidden) [resumeBtn, pauseBtn, exportBtn].find((b) => !b.hidden).focus();
    if (ended) { cov.replaceChildren(rtCoverage(st.coverage)); followBtn.hidden = false; if (!room.endSaid) { room.endSaid = true; rtSay(`Session ${st.live_status.toLowerCase()}.`); } return; }
    s.timer = setTimeout(tick, 1000);
  };
  tick();
}
// Follow-up (after a session ends): the speakers' questions for the owner, condensed and pre-filled; answers are
// appended to the same record as an "Owner answers" note. Nothing is sent to the speakers.
function rtAskers(list) {
  const who = (list || []).filter(Boolean); const people = who.filter((x) => x !== "Memo");
  if (!who.length) return null;
  return h("span", {}, people.length ? `asked by ${people.join(", ")}${who.length > people.length ? " · in the memo" : ""}` : "from the memo");
}
async function rtFollowLoad(s, gen, id, fu, room, refreshFeed, refresh) {
  const alive = () => RT === s && s.gen === gen;
  fu.dataset.loaded = "1";
  fu.replaceChildren(h("div", { class: "rt-fu-head" }, h("h4", {}, "Follow-up"), h("span", { class: "faint" }, "Gathering the speakers' questions for you and pre-filling answers… (about 10–40 s)")),
    h("div", { class: "rt-fu-skel", "aria-hidden": "true" }, h("span"), h("span"), h("span")));
  let d;
  try { d = await api("GET", `/api/roundtables/${id}/followup${refresh ? "?refresh=1" : ""}`); }
  catch (e) { if (alive()) { delete fu.dataset.loaded; fu.replaceChildren(h("div", { class: "note bad" }, icon("alert"), h("span", {}, e.message)), btn("Try again", () => rtFollowLoad(s, gen, id, fu, room, refreshFeed, true), "sm")); } return; }
  if (!alive()) return;
  const prev = d.previous || null; const prevBy = {};
  if (prev) for (const a of prev.answers || []) prevBy[a.question.toLowerCase()] = a.answer;
  const qs = d.questions || [];
  const rows = qs.map((q, i) => {
    const had = prevBy[q.question.toLowerCase()];
    const ta = h("textarea", { id: `rtFuA${i}`, rows: "2", maxlength: "1000", placeholder: "Your answer (leave empty to skip)", "aria-describedby": `rtFuH${i}` });
    ta.value = had != null ? had : (q.suggested || "");
    const skip = h("input", { type: "checkbox", id: `rtFuS${i}` });
    skip.addEventListener("change", () => { ta.disabled = skip.checked; card.classList.toggle("skipped", skip.checked); });
    const refs = (q.refs || []).map((r) => h("button", { type: "button", class: "eref linkish", title: `Show ${r} in the conversation`, onclick: () => {
      fu.hidden = true; fu.parentNode.querySelector(".rt-feedwrap").hidden = false; fu.parentNode.querySelector(".rt-viewctl").hidden = false;
      const fb = fu.parentNode.querySelector(".rt-followbtn"); fb.setAttribute("aria-expanded", "false"); fb.replaceChildren(icon("chat"), "Follow-up");
      rtJump(room, r); } }, r));
    const hint = had != null ? "your saved answer" : q.suggested ? `suggested${q.basis ? " · " + q.basis : ""} — edit if it's wrong` : "no suggestion: the speakers didn't settle this";
    const card = h("li", { class: "rt-fu-q" },
      h("label", { for: `rtFuA${i}`, class: "rt-fu-qt" }, h("span", { class: "rt-fu-n" }, String(i + 1)), q.question),
      h("div", { class: "rt-fu-meta" }, rtAskers(q.asked_by), ...refs),
      ta, h("div", { class: "rt-fu-foot" }, h("span", { class: "faint", id: `rtFuH${i}` }, hint),
        h("label", { class: "rt-fu-skip", for: `rtFuS${i}` }, skip, h("span", {}, "Skip"))));
    card._get = () => ({ question: q.question, answer: skip.checked ? "" : ta.value.trim(), refs: q.refs || [] });
    return card;
  });
  const note = h("textarea", { id: "rtFuNote", rows: "2", maxlength: "2000", placeholder: "Anything else the speakers should know next time (optional)" });
  if (prev && prev.note) note.value = prev.note;
  const people = Object.values(room.sps || {}).filter((v) => v.role !== "researcher").map((v) => v.name);
  const save = abtn("Complete", async () => {
    const answers = rows.map((r) => r._get()).filter((a) => a.answer);
    if (!answers.length && !note.value.trim()) { rtSay("Answer at least one question or add a note.", "bad"); return; }
    rtSay(`Saving your answers and starting the follow-up round with ${people.length || "the same"} speakers…`);
    try {
      const r = await api("POST", `/api/roundtables/${id}/followup`, { answers, note: note.value.trim() });
      if (!alive()) return;
      if (r.unchanged && r.retried) {
        if (r.round.started) { rtSay("Your answers were already saved; the follow-up round has now started.", "ok"); rtRoom(r.round.id, false); }
        else rtSay(`Your answers were already saved. The follow-up round still could not start: ${r.round.block_reasons.join(" ")}`, "bad");
        return;
      }
      if (r.unchanged) {
        rtSay("Nothing changed since you completed this, so nothing was saved again. Opening the follow-up round.");
        if (r.round) rtRoom(r.round.id, LIVE_END.includes(r.round.live_status));
        return;
      }
      const what = `${r.replaced ? "Replaced your earlier answers" : "Saved your answers"} (${r.saved}) on this record${r.withdrawn ? " and removed the round built on the old ones" : ""}.`;
      if (r.round && r.round.started) { rtSay(`${what} Follow-up round started with the same speakers.`, "ok"); rtRoom(r.round.id, false); return; }
      rtSay(`${what} The follow-up round could not start: ${(r.round && r.round.block_reasons || []).join(" ") || "preflight did not pass"} Fix that, then press Complete again to start it (your answers stay saved once).`, "bad");
      refreshFeed(); rtFollowLoad(s, gen, id, fu, room, refreshFeed, false);
    } catch (e) { if (alive()) rtSay(e.message, "bad"); }
  }, "primary", "send");
  const source = d.condensed_by ? `Condensed by ${d.condensed_by} from ${d.candidates} question${d.candidates === 1 ? "" : "s"} in the transcript and memo.`
    : d.candidates ? `${d.candidates} question${d.candidates === 1 ? "" : "s"} found in the transcript and memo${d.note ? ` (${d.note})` : ""}.` : "";
  fu.replaceChildren(
    h("div", { class: "rt-fu-head" }, h("h4", {}, qs.length ? `Follow-up · ${qs.length} question${qs.length === 1 ? "" : "s"} for you` : "Follow-up"),
      btn("Refresh", () => rtFollowLoad(s, gen, id, fu, room, refreshFeed, true), "ghost sm")),
    h("p", { class: "faint" }, `${source} Pre-filled answers come from what the speakers assumed or agreed.`),
    qs.length ? h("ol", { class: "rt-fu-list" }, ...rows) : h("p", { class: "muted" }, "The speakers didn't leave any questions for you. You can still add a note to the record."),
    h("div", { class: "field" }, h("label", { for: "rtFuNote" }, "Note (optional)"), note),
    h("div", { class: "row rt-fu-actions" }, save,
      h("span", { class: "faint" }, prev
        ? `Completed ${fmtTime(prev.saved_at)}. Complete again only saves if your answers changed; the earlier answers and their round are then replaced.`
        : `Saves your answers to this record once, then runs one more full round with the same speakers${people.length ? ` (${people.join(", ")})` : ""}, who receive your answers.`)));
}
async function rtOpenDraft(id) {
  const s = RT; if (!s) return;
  const gen = ++s.gen; // invalidates any save or preflight still in flight for the previous draft
  try {
    const rec = await api("GET", `/api/roundtables/${id}`);
    if (RT !== s || s.gen !== gen) return;
    clearTimeout(s.timer);
    s.rec = rec; s.f = rtFromRecord(rec); if (s.f.mode === "war_room") s.f.roster = new Set(RT_ADMINS.map(([x]) => x)); s.pre = rec.preflight || null; s.preStale = false;
    s.compare = Array.isArray(rec.compare) ? null : rec.compare;
    s.compareGen++;
    rtBuild("rtObjective");
    rtSay(`Opened draft ${rec.id}.`);
  } catch (e) { if (RT === s) rtSay(e.message, "bad"); }
}

// ---------- Roundtable dropdown (chat toolbar) ----------
const rtSelKey = (pid) => "aesop.rt.sel." + pid;
function rtStoredSel(pid) { try { const v = JSON.parse(localStorage.getItem(rtSelKey(pid)) || "[]"); return Array.isArray(v) ? v.filter((x) => typeof x === "string") : []; } catch { return []; } }
function rtStoreSel(pid, ids) { try { localStorage.setItem(rtSelKey(pid), JSON.stringify(ids)); } catch { /* storage unavailable */ } }
function rtMenu() {
  const pid = S.project.id; let sel = new Set(rtStoredSel(pid)); let open = false;
  const trig = h("button", { type: "button", class: "btn rt-entry", id: "rtMenuBtn", "aria-haspopup": "true", "aria-expanded": "false", "aria-controls": "rtMenuPop" },
    icon("users"), "Roundtable");
  const pop = h("div", { class: "menu rt-pop", id: "rtMenuPop", role: "group", "aria-label": "Roundtable speakers", hidden: true });
  const count = h("p", { class: "rt-pop-count", "aria-live": "polite" });
  const list = h("div", { class: "rt-pop-list" });
  const setup = h("button", { type: "button", class: "menuitem rt-pop-setup", onclick: () => { close(false); openRoundtable(trig, { mode: "general", roster: [...sel] }); } }, icon("users"), "Set up roundtable…");
  pop.append(count, list, setup);
  const upd = () => { count.textContent = `${sel.size} selected · needs ≥4`; };
  const items = () => [...pop.querySelectorAll("input:not([disabled]), .rt-pop-setup")];
  const row = (l, enabled, why) => {
    const cid = "rtm-" + l.id;
    const cb = h("input", { type: "checkbox", id: cid, disabled: !enabled, "aria-describedby": cid + "-d",
      onchange: (e) => { if (e.target.checked) sel.add(l.id); else sel.delete(l.id); rtStoreSel(pid, [...sel]); upd(); } });
    cb.checked = enabled && sel.has(l.id);
    return h("label", { class: "rt-pop-row" + (enabled ? "" : " off"), for: cid }, cb,
      h("span", { class: "rt-pop-txt" }, h("span", { class: "rt-pop-name" }, l.name),
        h("span", { class: "faint", id: cid + "-d" }, why || `${l.readiness || "unknown"} · ${l.route_type || "no route"}`)));
  };
  const load = async () => {
    list.replaceChildren(h("p", { class: "muted" }, "Checking lanes…"));
    let lanes = [];
    try { lanes = (await api("GET", "/api/roundtable/lanes")).lanes || []; } catch (e) { list.replaceChildren(h("p", { class: "muted" }, e.message)); return; }
    const isConv = (l) => l.lane_class === "admin" || l.lane_class === "speaker";
    const conv = lanes.filter(isConv); const other = lanes.filter((l) => !isConv(l));
    const ok = new Set(conv.filter((l) => l.counts_as_speaker).map((l) => l.id));
    sel = new Set([...sel].filter((id) => ok.has(id)));
    list.replaceChildren(
      ...conv.map((l) => row(l, ok.has(l.id), ok.has(l.id) ? "" : ((l.reasons || [])[0] || "Not ready"))),
      other.length ? h("div", { class: "rt-pop-group", role: "group", "aria-label": "Not speakers" }, h("p", { class: "rt-pop-gh" }, "Not speakers"),
        ...other.map((l) => row(l, false, `${RT_CLASS[l.lane_class] || l.lane_class} · ${l.route_type || "no route"}`))) : null);
    upd();
  };
  const outside = (e) => { if (!wrap.contains(e.target)) close(false); };
  function close(focus) {
    if (!open) return; open = false; pop.hidden = true; trig.setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", outside, true);
    if (focus) trig.focus();
  }
  const show = async () => {
    open = true; pop.hidden = false; trig.setAttribute("aria-expanded", "true"); upd();
    document.addEventListener("pointerdown", outside, true);
    await load(); if (open) { const f = items()[0]; if (f) f.focus(); }
  };
  trig.addEventListener("click", () => (open ? close(true) : show()));
  trig.addEventListener("keydown", (e) => { if (e.key === "ArrowDown" && !open) { e.preventDefault(); show(); } });
  pop.addEventListener("keydown", (e) => {
    if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(true); return; }
    const it = items(); const i = it.indexOf(document.activeElement); let n = null;
    if (e.key === "ArrowDown") n = (i + 1) % it.length; else if (e.key === "ArrowUp") n = (i - 1 + it.length) % it.length;
    else if (e.key === "Home") n = 0; else if (e.key === "End") n = it.length - 1;
    if (n === null || !it.length) return; e.preventDefault(); it[n].focus();
  });
  const wrap = h("div", { class: "menuwrap rt-menuwrap" }, trig, pop);
  return wrap;
}

// ---------- boot ----------
// Navigation token: every project/view switch bumps navGen and viewGen. Async work checks its token before touching state or the DOM.
S.navGen = 0; S.viewGen = 0;
function navBump() { endDictation(); S.navGen++; S.viewGen++; clearInterval(S.poll); if (typeof arenaDestroyMounts === "function") arenaDestroyMounts(); }
const RENDER = { chat: () => renderChat(), agent: (sel) => renderAgent(sel), arena: () => renderArena(), memory: () => renderMemory(), artifacts: () => renderArtifacts() };
function errorView(msg, retry) {
  return h("div", { class: "note bad", role: "alert" }, icon("alert"), h("div", { class: "section" }, h("span", {}, msg), retry ? h("div", {}, btn("Retry", retry, "sm", "refresh")) : null));
}
// Run a workspace render; a failure replaces the stale view with an error for the active tab only.
function runRender(tab, fn) {
  const p = fn(); const g = S.viewGen;
  return Promise.resolve(p).catch((e) => {
    if (g === S.viewGen && S.tab === tab && !S.global) $("view").replaceChildren(errorView(`Could not load ${WS[tab]}: ${e.message}`, () => setTab(tab)));
    banner(e.message, "bad");
  });
}
// Re-render the given workspace only if it is still the one on screen (used after mutations).
function refresh(tab, ...args) {
  if (!S.project || S.global || S.tab !== tab) return Promise.resolve();
  return runRender(tab, () => RENDER[tab](...args));
}
let navWired = false;
function wireNav() {
  if (navWired) return; navWired = true;
  $("newProjectBtn").onclick = newProject;
  const menu = $("moreMenu"), more = $("moreBtn");
  const closeMenu = (focus) => { menu.hidden = true; more.setAttribute("aria-expanded", "false"); if (focus) more.focus(); };
  more.onclick = () => { const open = menu.hidden; menu.hidden = !open; more.setAttribute("aria-expanded", open ? "true" : "false"); if (open) $("settingsBtn").focus(); };
  menu.addEventListener("keydown", (e) => { if (e.key === "Escape" || e.key === "Tab") { e.preventDefault(); e.stopPropagation(); closeMenu(true); } else if (["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) { e.preventDefault(); $("settingsBtn").focus(); } });
  document.addEventListener("click", (e) => { if (!menu.hidden && !e.target.closest(".menuwrap")) closeMenu(false); });
  $("settingsBtn").onclick = () => { closeMenu(true); projectSettings(); };
  $("providerSel").onchange = (e) => { if (S.project) guard(() => setProvider(S.project.id, e.target.value)); };
  document.querySelectorAll("[data-global]").forEach((b) => (b.onclick = () => { closeOverlay(false); openGlobal(b.dataset.global); }));
  document.querySelectorAll("#tabs [data-tab]").forEach((b) => (b.onclick = () => setTab(b.dataset.tab)));
  $("arenaBtn").onclick = () => openArena();
  $("promptBtn").onclick = () => openPromptShaper();
  $("signOutBtn").onclick = () => guard(signOut);
  $("tabs").addEventListener("keydown", (e) => {
    if (!["ArrowDown", "ArrowUp", "ArrowRight", "ArrowLeft"].includes(e.key)) return;
    e.preventDefault();
    const tabs = [...document.querySelectorAll("#tabs [data-tab]")]; const i = tabs.findIndex((t) => t.dataset.tab === S.tab);
    const fwd = e.key === "ArrowDown" || e.key === "ArrowRight";
    const n = tabs[(i + (fwd ? 1 : tabs.length - 1)) % tabs.length]; setTab(n.dataset.tab); n.focus();
  });
}
async function boot() {
  setupShell(); setupPalette(); setupRoundtable(); wireNav(); crumbs();
  await bootData();
}
async function bootData() {
  takeKey();
  if (!apiKey()) { signInCard(); renderInspector(); return; }
  let recovered = "";
  try {
    const s = await api("GET", "/api/session");
    S.csrf = s.csrf;
    S.profile = s.profile;
    $("signOutBtn").hidden = false;
    if (s.reconciled && s.reconciled.length) {
      const cut = s.reconciled.filter((r) => r.task_id && r.to === "INTERRUPTED").length, n = s.reconciled.length;
      recovered = cut === n ? `Studio or the PC went down while ${n === 1 ? "a task was" : `${n} tasks were`} running. Press Continue on a build, or Retry on a chat message, to go on. Nothing was started again by itself.`
        : `Recovered after restart: ${n} unfinished item(s) marked ${[...new Set(s.reconciled.map((r) => r.to))].join(", ")}. Nothing was started again by itself.`;
    }
  } catch (e) {
    $("view").replaceChildren(h("div", { class: "empty welcome" }, h("div", { class: "eico" }, icon("shield")), h("div", { class: "et" }, h("strong", {}, "Sign-in needed"),
      h("p", {}, "Open the one-time launch link from launch-link.txt (start.ps1 opens it for you). This keeps other websites and local programs from using your Studio."))));
    renderInspector();
    return;
  }
  try {
    S.routes = await api("GET", "/api/routes");
    await loadProjects();
  } catch (e) {
    $("view").replaceChildren(errorView(`Studio could not load its routes or projects: ${e.message}`, () => bootData()));
    banner(e.message, "bad");
    return;
  }
  if (!S.global && S.tab === "arena") await openArena(); // opened while startup requests were pending: keep it, now with routes and projects
  else {
    const last = localStorageGet("aesop.project");
    if (last && S.projects.some((p) => p.id === last)) await openProject(last);
    else if (!S.projects.length) renderWelcome(); else await openProject(S.projects[0].id);
  }
  if (recovered) banner(recovered);
}

// Show the end of a path: the folders that tell projects apart, not their shared prefix.
function tailPath(p) {
  const s = String(p || ""); const sep = s.includes("\\") ? "\\" : "/";
  const parts = s.split(/[\\/]+/).filter(Boolean);
  return parts.length > 2 ? `…${sep}${parts.slice(-2).join(sep)}` : s;
}
let loadGen = 0;
async function loadProjects() {
  const g = ++loadGen;
  const list = await api("GET", "/api/projects");
  if (g !== loadGen) return;
  S.projects = list;
  $("projectList").replaceChildren(...S.projects.map((p) => h("button", { "aria-current": S.project && S.project.id === p.id && !S.global ? "true" : "false", "data-pid": p.id, title: p.root, "aria-label": `${p.name}, ${p.root}`, onclick: () => { closeOverlay(false); openProject(p.id); } },
    h("span", { class: "avatar av" + hashIdx(p.id, 8), "aria-hidden": "true" }, initials(p.name)), h("span", { class: "pt" }, h("span", { class: "pname" }, p.name), h("small", {}, tailPath(p.root))))));
  if (!S.projects.length) $("projectList").append(h("p", { class: "muted" }, "No projects yet."));
}
function renderWelcome() {
  navBump(); S.tab = "chat"; markNav();
  S.lay = loadJSON(layKey(), { tab: "chat", w: {} }); layout(); crumbs(); renderInspector();
  $("view").replaceChildren(h("div", { class: "empty welcome" }, h("div", { class: "eico" }, icon("folder")), h("div", { class: "et" }, h("strong", {}, "Start with a project"),
    h("p", {}, "A project is one folder you choose. Chats, files, agent tasks, research and memory stay inside it. Studio never reads outside the folder you select."),
    h("div", { class: "row" }, btn("Create project", newProject, "primary", "plus"), btn("Check provider routes", () => openGlobal("providers"), "ghost", "providers")))));
}
async function newProject(tab) {
  closeOverlay(false);
  const { usable, disabled } = newProjectChoices(S.routes);
  const v = await newProjectDialog(usable, disabled);
  if (!v) return;
  await guard(async () => { const p = await api("POST", "/api/projects", v); try { localStorage.setItem("aesop.proj.base" + "." + S.profile, v.base); } catch { /* */ } await loadProjects(); openProject(p.id, typeof tab === "string" ? tab : undefined); });
}
// Folder picking without typing blind: the location box auto-completes existing folders as you type, and the
// preview says exactly which folder will be used or created ("create a folder named after the project" by default).
const folderSlug = (name) => (name || "").replace(/[<>:"/\\|?*\x00-\x1f]/g, "-").replace(/\s+/g, " ").trim().replace(/[. ]+$/, "").slice(0, 80);
function newProjectDialog(usable, disabled) {
  const d = $("dlg");
  if (d.open) { banner("Finish or cancel the open dialog first."); return Promise.resolve(null); }
  return new Promise((resolve) => {
    const f = $("dlgForm"); const opener = document.activeElement;
    let lastBase = ""; try { lastBase = localStorage.getItem("aesop.proj.base" + "." + S.profile) || ""; } catch { /* */ }
    const name = h("input", { name: "name", required: true, autocomplete: "off", placeholder: "e.g. Bid Whist VR" });
    const list = h("datalist", { id: "dirlist" });
    const loc = h("input", { name: "base", list: "dirlist", autocomplete: "off", spellcheck: "false", value: lastBase, placeholder: "Start typing a folder… suggestions appear" });
    const modeNew = h("input", { type: "radio", name: "mode", value: "new", checked: true });
    const modeUse = h("input", { type: "radio", name: "mode", value: "use" });
    const preview = h("div", { class: "np-preview", "aria-live": "polite" });
    const prov = h("select", { name: "provider_default" }, ...usable.map(([id, r]) => h("option", { value: id }, `${routeName(id)} · ${access(r.state)}`)));
    const okBtn = h("button", { class: "btn primary", value: "ok" }, "Create");
    let info = { dirs: [], exists: false, parent_exists: false }, timer = null, seq = 0;
    const finalPath = () => {
      const base = loc.value.trim().replace(/[\\/]+$/, "");
      if (!base) return "";
      return modeUse.checked ? base : base + "\\" + (folderSlug(name.value) || "<project name>");
    };
    const paint = () => {
      const base = loc.value.trim(); const fp = finalPath();
      let text = "", cls = "";
      if (!base) { text = "Pick or type a folder."; }
      else if (modeUse.checked) { text = info.exists ? `Uses this existing folder: ${fp}` : `That folder does not exist yet: ${fp}`; cls = info.exists ? "ok" : "bad"; }
      else {
        const slug = folderSlug(name.value);
        if (!slug) { text = `Will create a folder named after the project inside ${base}`; }
        else if (info.exists) { text = `Will create: ${fp}`; cls = "ok"; }
        else text = `Location must exist first: ${base}`; cls = info.exists ? "ok" : "bad";
      }
      preview.textContent = text; preview.className = "np-preview " + cls;
      okBtn.textContent = modeUse.checked ? "Use folder" : "Create folder & project";
      okBtn.disabled = !base || (modeUse.checked ? !info.exists : !info.exists);
    };
    const lookup = () => {
      const q = loc.value; const my = ++seq;
      api("GET", `/api/fs/dirs?q=${encodeURIComponent(q)}`).then((r) => {
        if (my !== seq) return;
        info = r; list.replaceChildren(...(r.dirs || []).map((p) => h("option", { value: p })));
        paint();
      }).catch(() => { info = { dirs: [], exists: false, parent_exists: false }; paint(); });
    };
    loc.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(lookup, 120); paint(); });
    loc.addEventListener("focus", () => { if (!loc.value) lookup(); });
    name.addEventListener("input", paint);
    modeNew.addEventListener("change", paint); modeUse.addEventListener("change", paint);
    f.replaceChildren(h("h2", { id: "dlgTitle" }, "New project"),
      h("div", { class: "field" }, h("label", {}, "Name", name)),
      h("div", { class: "field" }, h("label", {}, "Location", loc, list),
        h("p", { class: "muted" }, "Type a few letters of a path and pick from the suggestions; existing project locations and your usual folders are offered first.")),
      h("div", { class: "np-modes", role: "radiogroup", "aria-label": "Folder" },
        h("label", { class: "np-mode" }, modeNew, h("span", {}, "Create a new folder named after the project inside the location")),
        h("label", { class: "np-mode" }, modeUse, h("span", {}, "Use the location itself as the project folder (existing code)"))),
      preview,
      h("div", { class: "field" }, h("label", {}, "Default provider", prov),
        disabled.length ? h("p", { class: "muted" }, `${disabled.map(routeName).join(", ")} (separately billed API) stays unavailable for a new project. A monthly operating limit or mission permit does not make it choosable.`) : null),
      h("div", { class: "actions" }, okBtn, h("button", { class: "btn ghost", value: "cancel", formnovalidate: true }, "Cancel")));
    d.onclose = () => {
      if (opener && opener.isConnected && opener.focus) opener.focus();
      if (d.returnValue !== "ok") return resolve(null);
      const base = loc.value.trim().replace(/[\\/]+$/, "");
      resolve({ name: name.value.trim(), root: finalPath(), base, provider_default: prov.value, create_missing: !modeUse.checked });
    };
    d.returnValue = ""; d.showModal(); name.focus(); lookup(); paint();
  });
}
async function projectSettings() {
  const p = S.project; if (!p) return;
  if ($("dlg").open) { banner("Finish or cancel the open dialog first."); return; }
  const pol = p.transfer_policy || {};
  const pending = dialog("Project settings", [
    { name: "name", label: "Name", value: p.name },
    { name: "model", label: "Model", value: p.model || "", help: p.provider_default === "perplexity-orchestrator" ? "Perplexity Orchestrator requires a model from its catalog. For CLI routes, leave blank to use their default." : "Leave blank to use the provider's default model." },
    { name: "retention_days", label: "Conversation retention (days)", type: "number", value: String(p.retention_days) },
    ...Object.keys(S.routes).filter((k) => USABLE.includes(S.routes[k].state) && routeOffered(k, S.routes[k])).map((k) => ({ name: "tp_" + k, label: `Allow sending attached project files to ${routeName(k)}?`, type: "select", value: pol[k] ? "yes" : "no", options: [{ value: "no", label: "No" }, { value: "yes", label: "Yes" }] })),
  ]);
  const form = $("dlgForm");
  const model = form.elements.namedItem("model");
  if (p.provider_default === "perplexity-orchestrator") {
    const catalog = h("datalist", { id: "orchestratorModels" });
    model.setAttribute("list", catalog.id);
    const status = h("p", { class: "muted", role: "status" });
    const refresh = h("button", { type: "button", class: "btn ghost" }, "Refresh Perplexity models");
    model.closest(".field").append(catalog, refresh, status);
    const loadModels = async (force = false) => {
      refresh.disabled = true; status.textContent = "Loading Perplexity models…";
      try {
        const data = await api("GET", `/api/perplexity-orchestrator/models${force ? "?refresh=1" : ""}`);
        catalog.replaceChildren(...data.models.map((m) => h("option", { value: m.id }, m.id)));
        status.textContent = `${data.models.length} priced models available. Choose a catalog entry for Orchestrator.`;
      } catch (e) { status.textContent = e.message; }
      finally { refresh.disabled = false; }
    };
    refresh.onclick = () => loadModels(true);
    if (S.routes["perplexity-orchestrator"]?.auth_status === "api_key_present") loadModels();
  }
  const v = await pending;
  if (!v) return;
  const tp = {}; for (const [k, val] of Object.entries(v)) if (k.startsWith("tp_")) tp[k.slice(3)] = val === "yes";
  await guard(async () => {
    const updated = await api("PATCH", `/api/projects/${p.id}`, { name: v.name, model: v.model, retention_days: v.retention_days, transfer_policy: tp });
    if (S.project && S.project.id === p.id && !S.global) { S.project = updated; renderHeader(); }
    loadProjects(); banner("Settings saved.", "ok");
  });
}

async function openProject(id, tab) {
  navBump(); const nav = S.navGen;
  S.global = null; S.conv = null; S.taskSel = null; S.preview = null; stopWatch(); markNav();
  await guard(async () => {
    const p = await api("GET", `/api/projects/${id}`);
    if (nav !== S.navGen) return; // a newer selection won
    S.project = p;
    localStorageSet("aesop.project", id);
    S.lay = loadJSON(layKey(), { tab: "chat", w: {} });
    layout(); renderHeader(); await loadProjects();
    if (nav !== S.navGen) return;
    await setTab(WS[tab] ? tab : WS[S.lay.tab] ? S.lay.tab : "chat");
  });
}
// Route labels outside the header (composer chip, Build line, research draft line) follow the live project default.
function refreshRouteLabels() {
  const p = S.project; if (!p) return;
  const pv = ($("chatProv") && $("chatProv").value) || p.provider_default;
  const rr = S.routes[pv];
  const c = $("composerRoute");
  if (c) c.replaceChildren(pv ? routeDot(pv) : h("span", { class: "dot" }), h("span", { class: "t" },
    `${routeName(pv) || "No provider chosen"}${rr ? " · " + access(rr.state) : ""}${pv !== p.provider_default ? " · not the project default" : ""}`));
  const bt = $("buildRouteTag"); if (bt) bt.replaceChildren(...(rr ? [routeTag(rr)] : []));
  const bd = $("buildRouteDesc"); if (bd) bd.textContent = `Runs the official ${routeName(pv) || "(choose a provider)"} CLI inside ${p.root}. Output is redacted and size-limited. Cancel stops the local process tree only.`;
  const dr = $("draftRoute"); if (dr) dr.textContent = pv ? `Uses ${routeName(pv)}; one request` : "Choose a project provider first";
  const sb = $("sumBtn"); if (sb) sb.title = `Uses ${routeName(pv) || "the project provider"}; one request. Results are proposals for review in Memory.`;
}
function renderHeader() {
  const p = S.project;
  if (S.global) {
    $("projTitle").textContent = GL[S.global]; $("headWs").textContent = "Studio"; $("projMeta").replaceChildren(); $("projControls").hidden = true; $("tabs").hidden = !p;
    routeIndicator(); crumbs(); return;
  }
  $("projTitle").textContent = p ? p.name : "No project open";
  $("headWs").textContent = p && WS[S.tab] ? WS[S.tab] : "";
  const meta = $("projMeta");
  if (p) {
    const r = S.routes[p.provider_default];
    const root = h("span", { class: "rootline", id: "rootLine", title: p.root }, p.root);
    const tog = h("button", { type: "button", class: "linkish pathtog", "aria-controls": "rootLine", "aria-expanded": "false", onclick: () => {
      const full = root.classList.toggle("full"); tog.setAttribute("aria-expanded", full ? "true" : "false"); tog.textContent = full ? "hide full path" : "show full path"; } }, "show full path");
    meta.replaceChildren(root, tog, h("span", { class: "mdot" }, `${routeName(p.provider_default) || "no default provider"}${r ? " · " + access(r.state) : ""}`), h("span", { class: "mdot" }, "saved locally"));
  } else meta.replaceChildren();
  $("projControls").hidden = !p; $("tabs").hidden = !p;
  routeIndicator(); crumbs();
  if (!p) return;
  const sel = $("providerSel");
  sel.replaceChildren(h("option", { value: "" }, "— choose —"), ...Object.entries(S.routes).map(([id, r]) => {
    // Only routes that can actually take a request right now are listed (owner request); others live on Providers.
    if (!USABLE.includes(r.state) || !(r.supported_modes || []).includes("chat") || !routeOffered(id, r)) return null;
    return h("option", { value: id, selected: id === p.provider_default }, `${routeName(id)} · ${access(r.state)}`);
  }).filter(Boolean));
  refreshRouteLabels();
}
async function setProvider(pid, val) {
  const updated = await api("PATCH", `/api/projects/${pid}`, { provider_default: val });
  if (S.project && S.project.id === pid) { S.project = updated; renderHeader(); }
  loadProjects(); banner(`Project default provider set to ${routeName(val)}.`, "ok");
}
function markNav() {
  document.querySelectorAll("[data-global]").forEach((b) => b.setAttribute("aria-current", S.global === b.dataset.global ? "true" : "false"));
  const ab = $("arenaBtn"); if (ab) ab.setAttribute("aria-current", S.tab === "arena" && !S.global ? "page" : "false");
}
// Top-bar Arena control: with a project it switches to the Arena tab; without one it shows Arena in demo-only mode.
function openArena() {
  closeOverlay(false);
  if (S.project) return setTab("arena");
  navBump();
  S.tab = "arena"; S.global = null; S.activity = ""; markNav();
  document.querySelectorAll("#projectList button").forEach((b) => b.setAttribute("aria-current", "false"));
  renderHeader(); renderInspector(); banner("");
  return runRender("arena", RENDER.arena);
}
function setTab(tab) {
  if (!WS[tab]) tab = "chat";
  navBump();
  S.tab = tab; S.global = null; markNav(); S.activity = "";
  S.lay.tab = tab; saveLay();
  document.querySelectorAll("#tabs [data-tab]").forEach((b) => { b.setAttribute("aria-selected", b.dataset.tab === tab ? "true" : "false"); b.tabIndex = b.dataset.tab === tab ? 0 : -1; });
  document.querySelectorAll("#projectList button").forEach((b) => b.setAttribute("aria-current", S.project && b.dataset.pid === S.project.id ? "true" : "false"));
  renderHeader();
  const done = S.project ? runRender(tab, RENDER[tab]) : Promise.resolve();
  renderInspector();
  return done;
}

// ---------- task watcher (one poll shared by Build, Terminal and Changes) ----------
// W.gen invalidates in-flight polls when the watched task changes, so A -> B -> A never runs two loops.
const W = { tid: null, offset: 0, text: "", task: null, timer: null, hooks: {}, gen: 0, err: null, fails: 0 };
const PERMANENT = [401, 403, 404];
function stopWatch() { W.gen++; clearTimeout(W.timer); W.timer = null; W.tid = null; W.text = ""; W.offset = 0; W.task = null; W.err = null; W.fails = 0; }
function watchTask(tid) {
  if (W.tid === tid) { if (W.err && !W.timer) wRetry(); else notifyTask(""); return; }
  stopWatch(); W.tid = tid; wtick();
}
async function wtick() {
  const tid = W.tid; const g = W.gen; if (!tid) return;
  W.timer = null;
  try {
    const r = await api("GET", `/api/tasks/${tid}?offset=${W.offset}`);
    if (g !== W.gen || tid !== W.tid) return;
    W.err = null; W.fails = 0;
    W.offset = r.offset; if (r.output) W.text += r.output; W.task = r.task;
    notifyTask(r.output || "");
    if (!DONE.includes(r.task.state)) W.timer = setTimeout(wtick, 1500);
  } catch (e) {
    if (g !== W.gen || tid !== W.tid) return;
    W.err = e; W.fails++;
    if (!PERMANENT.includes(e.status)) W.timer = setTimeout(wtick, Math.min(30000, 1500 * 2 ** Math.min(W.fails, 5)));
    notifyTask("");
  }
}
function wRetry() { W.gen++; clearTimeout(W.timer); W.timer = null; W.err = null; W.fails = 0; wtick(); notifyTask(""); }
function wErrNote() {
  const e = W.err; if (!e) return null;
  const msg = e.status === 401 ? "Your Studio session has expired. Open the launch link again (start.ps1 opens it) to sign back in."
    : e.status === 404 ? "This task record is no longer available."
    : e.status === 403 ? `Studio refused this request: ${e.message}`
    : `Could not refresh this task: ${e.message}. Retrying automatically.`;
  return h("div", { class: "note bad", role: "status" }, icon("alert"), h("div", { class: "section" }, h("span", {}, msg), h("div", {}, btn("Retry now", wRetry, "sm", "refresh"))));
}
const wErrKey = () => (W.err ? `${W.err.status || ""}:${W.err.message}` : "");
function notifyTask(chunk) { for (const f of Object.values(W.hooks)) { try { f(chunk); } catch { /* detached view */ } } }

// ---------- inspector ----------
function setItab(t) {
  S.itab = t; localStorageSet("aesop.itab", t);
  document.querySelectorAll("#itabs [data-itab]").forEach((b) => { const on = b.dataset.itab === t; b.setAttribute("aria-selected", on ? "true" : "false"); b.tabIndex = on ? 0 : -1; if (on && b.id) $("inspBody").setAttribute("aria-labelledby", b.id); if (on && b.scrollIntoView) b.scrollIntoView({ block: "nearest", inline: "nearest" }); });
}
let inspGen = 0;
async function renderInspector() {
  const body = $("inspBody"); const gen = ++inspGen; delete W.hooks.insp;
  if (!inspectorVisible()) return;
  if (!S.project) { body.replaceChildren(empty("panel", "No project open", "Open a project to see its saved items, files, task changes, terminal output, plan and browser here.")); return; }
  const pid = S.project.id;
  try {
    if (S.itab === "browser") return inspBrowser(body, pid, gen);
    if (S.itab === "plan") return inspPlan(body, pid, gen);
    if (S.itab === "files") return await inspFiles(body, pid, gen);
    if (S.itab === "preview") return await inspPreview(body, pid, gen);
    const tasks = await api("GET", `/api/projects/${pid}/tasks`);
    if (gen !== inspGen) return;
    const tid = S.taskSel && tasks.some((t) => t.id === S.taskSel) ? S.taskSel : tasks[0] && tasks[0].id;
    if (!tid) {
      body.replaceChildren(S.itab === "terminal"
        ? empty("terminal", "No task output yet", "Start a task in Build. Its live, redacted output from the provider CLI appears here.")
        : empty("diff", "No changes recorded", "Changed files are recorded when a Build task runs in the project folder. Start one in Build to see added, modified and removed files here."));
      return;
    }
    watchTask(tid);
    if (S.itab === "terminal") inspTerminal(body, tid, tid !== S.taskSel); else inspChanges(body, tid, tid !== S.taskSel);
  } catch (e) { if (gen === inspGen) body.replaceChildren(h("div", { class: "note bad" }, icon("alert"), h("span", {}, e.message))); }
}
// The Browser tab mirrors and drives a tab in the OWNER'S own Chrome (their profile, logins, extensions). There is
// no separate Studio browser: when Chrome isn't connected yet, the panel shows one connect action and nothing else.
function inspBrowser(body, pid, gen) {
  const live = () => gen === inspGen && body.isConnected;
  let vw = 1366, vh = 854, busy = false, curUrl = "", driveBtn, autoTimer = null;

  // ---- not-connected view: a single action ----
  const connectCard = (st) => {
    clearInterval(autoTimer);
    const go = abtn("Open the connected Chrome", async () => {
      try {
        const r = await api("POST", "/api/browser/connect", {});
        if (r.connected) { banner(r.note || "Connected.", "ok"); inspBrowser(body, pid, gen); }
        else if (r.error) banner(r.error, "bad");
      } catch (e) { banner(e.message, "bad"); }
    }, "primary", "globe");
    body.replaceChildren(h("div", { class: "brconnect" }, icon("globe"),
      h("h3", {}, "Your connected Chrome window"),
      h("p", { class: "muted" }, st && !st.chrome_found ? "Google Chrome was not found on this PC." :
        "One click opens a real Chrome window that Studio is linked to. Use it like any browser and sign into sites once (GitHub, anything) — it stays signed in. This panel mirrors it live, and the providers can read the page and, when you ask, browse it. (Chrome no longer allows linking your main profile, so this window keeps its own.)"),
      st && st.chrome_found !== false ? go : null));
  };

  // ---- connected view: your Chrome, mirrored ----
  const mirror = () => {
    const urlIn = h("input", { type: "text", class: "grow brurl", spellcheck: "false", autocapitalize: "off", autocomplete: "off",
      placeholder: "Search or enter a web address", "aria-label": "Web address" });
    const lock = h("span", { class: "brlock", "aria-hidden": "true" });
    const shot = h("img", { class: "brshot", alt: "Your Chrome tab", draggable: "false" });
    const loadbar = h("div", { class: "brload", "aria-hidden": "true" });
    const stat = h("div", { class: "brstat", role: "status", "aria-live": "polite" }, "Connected to your Chrome.");
    const view = h("div", { class: "brview", tabindex: "0", "aria-label": "Your Chrome tab — click, scroll and type to interact" }, loadbar, shot);
    const frame = h("div", { class: "brframe" }, view);
    const setBusy = (v) => { busy = v; frame.classList.toggle("loading", v); };
    const lost = (e) => {
      if (/isn't connected|not connected/i.test(e.message)) { connectCard({ chrome_found: true }); banner("Chrome was closed — reconnect when you're ready.", ""); return true; }
      return false;
    };
    const call = async (method, path, b) => { setBusy(true); try { return await api(method, path, b); } finally { setBusy(false); } };
    const refresh = async () => {
      try {
        const r = await fetch("/api/browser/shot", { headers: { "X-Aesop-Key": apiKey() }, credentials: "same-origin" });
        if (!live()) return;
        if (r.ok) {
          vw = Number(r.headers.get("X-Browser-W")) || vw; vh = Number(r.headers.get("X-Browser-H")) || vh;
          const u = URL.createObjectURL(await r.blob()); const old = shot.src; shot.src = u;
          if (old && old.startsWith("blob:")) URL.revokeObjectURL(old);
          frame.classList.add("has-page");
        }
      } catch { /* keep the last frame */ }
    };
    const setStat = (st) => {
      if (!st || st.url === undefined) return;
      curUrl = st.url || ""; if (document.activeElement !== urlIn) urlIn.value = st.url || urlIn.value;
      const https = /^https:/i.test(st.url || ""); lock.textContent = st.url ? (https ? "🔒" : "⚠") : "";
      stat.textContent = st.error ? `⚠ ${st.error}` : (st.title || (st.url ? "" : "Connected to your Chrome."));
      stat.classList.toggle("err", !!st.error);
    };
    const after = (st) => { setStat(st); refresh(); };
    const go = async () => { if (!urlIn.value.trim()) return; urlIn.blur(); try { after(await call("POST", "/api/browser/navigate", { url: urlIn.value.trim() })); } catch (e) { if (!lost(e)) setStat({ url: curUrl, error: e.message }); } };
    const act = async (op, extra) => { try { after(await call("POST", "/api/browser/act", { op, ...extra })); } catch (e) { if (!lost(e)) setStat({ url: curUrl, error: e.message }); } };
    urlIn.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); go(); } });
    urlIn.addEventListener("focus", () => urlIn.select());
    shot.addEventListener("click", (e) => {
      if (busy || !shot.clientWidth) return;
      const r = shot.getBoundingClientRect();
      const d = h("span", { class: "brclick" }); d.style.left = (e.clientX - r.left) + "px"; d.style.top = (e.clientY - r.top) + "px";
      view.append(d); setTimeout(() => d.remove(), 450);
      act("click", { x: Math.round((e.clientX - r.left) / r.width * vw), y: Math.round((e.clientY - r.top) / r.height * vh) });
    });
    view.addEventListener("wheel", (e) => { if (busy) return; e.preventDefault(); act("scroll", { dy: Math.max(-1000, Math.min(1000, e.deltaY)) }); }, { passive: false });
    const SPECIAL = { Enter: "Enter", Backspace: "Backspace", Tab: "Tab", Delete: "Delete", ArrowUp: "ArrowUp", ArrowDown: "ArrowDown", ArrowLeft: "ArrowLeft", ArrowRight: "ArrowRight", Escape: "Escape", Home: "Home", End: "End" };
    view.addEventListener("keydown", (e) => {
      if (busy || e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key.length === 1) { e.preventDefault(); act("type", { text: e.key }); }
      else if (SPECIAL[e.key]) { e.preventDefault(); act("key", { key: SPECIAL[e.key] }); }
    });
    const iconBtn = (ico, label, fn) => h("button", { type: "button", class: "iconbtn brnav", "aria-label": label, title: label, onclick: fn }, icon(ico));
    const bar = h("div", { class: "brbar" },
      iconBtn("chevL", "Back", () => act("back")), iconBtn("chevR", "Forward", () => act("forward")), iconBtn("refresh", "Reload", () => act("reload")),
      h("div", { class: "braddr" }, lock, urlIn, btn("Go", go, "primary sm brgo", "send")));
    const sendChat = abtn("Send page to chat", async () => {
      try {
        const r = await call("POST", `/api/projects/${pid}/browser/attach`);
        const cid = S.conv; if (cid) { const set = chatChips[cid] || (chatChips[cid] = new Set()); set.add(r.image_id); set.add(r.text_id); }
        banner("Page added to the chat (screenshot + text). Providers that see images can read it.", "ok");
        if (S.tab === "chat" && !S.global) refresh2Chat(); else setTab("chat");
      } catch (e) { if (!lost(e)) banner(e.message, "bad"); }
    }, "sm", "chat");
    const actions = h("div", { class: "brbar2" }, sendChat,
      abtn("Read text", async () => { try { const r = await call("GET", "/api/browser/text"); await dialog("Page text", [{ name: "t", label: r.title || r.url || "Page", type: "textarea", value: r.text || "(empty)", tall: true, readonly: true }], "Close"); } catch (e) { if (!lost(e)) banner(e.message, "bad"); } }, "ghost sm", "note"));
    // provider-driven browsing (bounded, owner-started, stoppable)
    const driveLog = h("ol", { class: "brdrive-log" });
    const driveSel = h("select", { class: "chat-prov", "aria-label": "Provider to browse" });
    const goalIn = h("input", { type: "text", class: "grow", placeholder: "What should it do? e.g. open the repo and summarize the README", "aria-label": "Browsing goal" });
    const stepsIn = h("input", { type: "number", min: "1", max: "15", value: "6", class: "brsteps", "aria-label": "Max steps", title: "Maximum steps" });
    let drivePoll = null;
    const renderDrive = (d) => {
      driveSel.replaceChildren(...(d.vision_routes || []).map((r) => h("option", { value: r, selected: r === driveSel.value }, routeName(r))));
      const active = d.active;
      driveBtn.textContent = active ? "Browsing…" : "Let a provider browse"; driveBtn.disabled = active || !(d.vision_routes || []).length;
      driveStop.hidden = !active; goalIn.disabled = active; driveSel.disabled = active; stepsIn.disabled = active;
      driveLog.replaceChildren(...(d.steps || []).map((st, i) => h("li", { class: "brstep" + (st.action === "error" ? " err" : "") },
        h("span", { class: "brn" }, String(i + 1)), h("span", { class: "bract" }, st.action),
        h("span", {}, st.thought || "", st.detail ? h("span", { class: "faint" }, ` ${st.detail}`) : null))));
      if (d.answer) driveLog.append(h("li", { class: "brstep ans" }, h("span", { class: "bract" }, "answer"), h("span", {}, d.answer)));
      if (!active && (d.steps || []).length) refresh();
    };
    driveBtn = abtn("Let a provider browse", async () => {
      if (!goalIn.value.trim()) { goalIn.focus(); return; }
      try {
        await api("POST", `/api/projects/${pid}/browser/drive`, { provider: driveSel.value, goal: goalIn.value, max_steps: Number(stepsIn.value) || 6 });
        startDrivePoll();
      } catch (e) { banner(e.message, "bad"); }
    }, "sm", "sparkle");
    const driveStop = h("button", { type: "button", class: "btn ghost sm danger", hidden: true, onclick: async () => { try { await api("POST", "/api/browser/drive/stop"); } catch { /* */ } } }, icon("stop"), "Stop");
    const startDrivePoll = () => {
      clearInterval(drivePoll);
      drivePoll = setInterval(async () => {
        if (!live()) { clearInterval(drivePoll); return; }
        try { const d = await api("GET", "/api/browser/drive"); renderDrive(d); if (!d.active) { clearInterval(drivePoll); refresh(); } } catch { /* */ }
      }, 2000);
    };
    const driveSection = h("details", { class: "brdrive" }, h("summary", {}, icon("sparkle", "sm"), "Let a provider browse"),
      h("div", { class: "brdrive-body" },
        h("p", { class: "faint" }, "A provider reads the page and takes one action at a time toward your goal — in your Chrome, so it sees what you see. It never enters passwords or payment details. Stop anytime."),
        h("div", { class: "brbar" }, driveSel, stepsIn, h("span", { class: "faint" }, "steps")),
        goalIn, h("div", { class: "row" }, driveBtn, driveStop), driveLog));
    body.replaceChildren(h("div", { class: "brpanel" }, bar, frame, stat, actions, driveSection));
    // the mirror follows your Chrome: gentle auto-refresh while this tab is open and idle
    clearInterval(autoTimer);
    autoTimer = setInterval(() => { if (!live()) { clearInterval(autoTimer); return; } if (!busy && !document.hidden) refresh(); }, 2500);
    (async () => {
      try {
        const st = await call("POST", "/api/browser/act", { op: "reload" }).catch(() => call("GET", "/api/browser"));
        if (!live()) return;
        if (st && st.url) { setStat(st); }
        await refresh();
        if (!curUrl || curUrl === "about:blank") { urlIn.value = ""; stat.textContent = "Connected to your Chrome. Type a web address above."; urlIn.focus(); }
        const d = await api("GET", "/api/browser/drive"); if (live()) { renderDrive(d); if (d.active) { driveSection.open = true; startDrivePoll(); } }
      } catch (e) { if (!lost(e)) stat.textContent = e.message; }
    })();
  };

  (async () => {
    let st = null;
    try { st = await api("GET", "/api/browser"); } catch (e) { body.replaceChildren(h("div", { class: "note bad" }, icon("alert"), h("span", {}, e.message))); return; }
    if (!live()) return;
    if (!st.available) { body.replaceChildren(h("div", { class: "note" }, icon("alert"), h("div", { class: "section" }, h("strong", {}, "Browser link not set up"), h("p", {}, st.note)))); return; }
    if (!st.connected) { connectCard(st); return; }
    mirror();
  })();
}
function refresh2Chat() { if (S.tab === "chat" && !S.global) runRender("chat", () => renderChat()); }
async function inspFiles(body, pid, gen) {
  const atts = await api("GET", `/api/projects/${pid}/attachments`);
  if (gen !== inspGen) return;
  const input = h("input", { type: "file", multiple: true, "aria-label": "Choose files to add", class: "grow" });
  const upload = (files) => guard(async () => {
    for (const f of files) {
      try { const a = await api("POST", `/api/projects/${pid}/attachments`, undefined, { name: f.name, data: f });
        banner(`${a.name}: ${a.extract_status} — ${a.extract_note}`, a.extract_status === "extracted" ? "ok" : ""); }
      catch (e) { banner(`${f.name}: ${e.message}`, "bad"); }
    }
    renderInspector(); refresh("chat");
  });
  input.onchange = () => upload(input.files);
  const drop = h("div", { class: "drop" }, h("div", { class: "dt" }, h("strong", {}, "Add project files"), "Drop files here or choose them. Only the files you pick are copied in (5 MB limit). Text formats are read; others are kept with a hash and an honest status."), input);
  drop.addEventListener("dragover", (e) => { e.preventDefault(); drop.classList.add("over"); });
  drop.addEventListener("dragleave", () => drop.classList.remove("over"));
  drop.addEventListener("drop", (e) => { e.preventDefault(); drop.classList.remove("over"); if (e.dataTransfer && e.dataTransfer.files.length) upload(e.dataTransfer.files); });
  body.replaceChildren(drop, h("div", { class: "section-head" }, h("h2", {}, "Project files", h("span", { class: "count" }, String(atts.length)))),
    atts.length ? h("div", { class: "flist" }, ...atts.map((a) => h("div", { class: "fitem" }, h("div", { class: "fn" }, icon("file", "sm"), h("span", { title: a.name }, a.name), statePill(a.extract_status)),
      a.extract_note ? h("div", { class: "fm" }, a.extract_note) : null,
      h("div", { class: "fm" }, `${(a.size / 1024).toFixed(1)} KB · `, h("code", { title: a.sha256 }, a.sha256.slice(0, 12)), ` · ${fmtTime(a.created)}`))))
      : empty("file", "No files yet", "Uploaded text files can be attached to chat messages and used as local research sources."));
}
async function inspPreview(body, pid, gen) {
  const arts = await api("GET", `/api/projects/${pid}/artifacts`);
  if (gen !== inspGen) return;
  const a = arts.find((x) => x.id === S.preview) || arts[0];
  if (!a) { body.replaceChildren(empty("eye", "Nothing to preview", "Save a chat answer or a task result. Saved items are previewed here as plain text.")); return; }
  body.replaceChildren(h("div", { class: "card-head" }, h("div", { class: "ttl" }, statePill(a.kind), copyBtn(() => a.content, "saved item")), h("span", { class: "faint" }, a.id === S.preview ? fmtTime(a.created) : "Most recent saved item · " + fmtTime(a.created))),
    h("h2", {}, a.title), h("p", { class: "faint" }, "Shown as plain text. HTML in saved items is never rendered or executed."), h("pre", { class: "out" }, a.content));
}
// The Plan tab: a live checklist. Build tasks file their own items and follow them (doing -> done/failed); the
// owner adds, checks, edits; a provider can draft next steps from the conversation. Below it, recent activity.
function inspPlan(body, pid, gen) {
  let sig = "", timer = null;
  const live = () => gen === inspGen && body.isConnected;
  const stamp = (t) => fmtClock(t);
  const draw = (d) => {
    const items = d.items || [];
    const done = items.filter((i) => i.status === "done").length;
    const addIn = h("input", { type: "text", class: "grow", maxlength: "400", placeholder: "Add a step and press Enter…", "aria-label": "New plan step" });
    const post = async (m, path, b) => { try { const r = await api(m, path, b); sig = ""; load(); return r; } catch (e) { banner(e.message, "bad"); } };
    addIn.addEventListener("keydown", (e) => { if (e.key === "Enter" && addIn.value.trim()) { e.preventDefault(); const v = addIn.value; addIn.value = ""; post("POST", `/api/projects/${pid}/plan`, { content: v }); } });
    const draftBtn = abtn("Draft from chat", async () => {
      try { const r = await api("POST", `/api/projects/${pid}/plan/draft`); banner(r.note || `${r.provider} added ${r.added.length} step${r.added.length === 1 ? "" : "s"} to the plan.`, r.added.length ? "ok" : ""); sig = ""; load(); }
      catch (e) { banner(e.message, "bad"); }
    }, "ghost sm", "sparkle");
    draftBtn.title = "The project's provider reads the recent conversation and proposes next steps (added unchecked).";
    const studyBtn = abtn("Study a reference", async () => { const r = await studyDialog(pid); if (r) { sig = ""; load(); } }, "ghost sm", "search");
    studyBtn.title = "A provider inspects a registered reference app (Cursor, VS Code, Perplexity…) with R.E.A. and files evidence-backed steps here.";
    const nextId = (items.find((i) => i.status === "doing") || items.find((i) => i.status === "todo") || {}).id;
    const row = (it) => {
      const cb = h("input", { type: "checkbox", "aria-label": `Done: ${it.content}` });
      cb.checked = it.status === "done";
      cb.addEventListener("change", () => post("PATCH", `/api/projects/${pid}/plan/${it.id}`, { status: cb.checked ? "done" : "todo" }));
      const startBtn = it.status === "todo" ? h("button", { type: "button", class: "linkish pstart", title: "Mark in progress", onclick: () => post("PATCH", `/api/projects/${pid}/plan/${it.id}`, { status: "doing" }) }, "▸") : null;
      return h("li", { class: `pitem s-${it.status}` + (it.id === nextId ? " next" : "") },
        cb, startBtn,
        it.status === "doing" ? h("span", { class: "pdot", "aria-label": "in progress", title: "in progress" }) : null,
        it.status === "failed" ? h("span", { class: "pill bad" }, "failed") : null,
        h("span", { class: "ptext", ondblclick: async () => {
          const v = await dialog("Edit step", [{ name: "content", label: "Step", type: "textarea", value: it.content }]);
          if (v && v.content) post("PATCH", `/api/projects/${pid}/plan/${it.id}`, { content: v.content });
        } }, it.content),
        it.source && it.source !== "owner" ? h("span", { class: "tag psrc" }, it.source === "build" ? "build" : it.source) : null,
        h("button", { type: "button", class: "fdel", "aria-label": `Remove ${it.content}`, onclick: () => post("POST", `/api/projects/${pid}/plan/${it.id}/delete`) }, icon("x", "sm")));
    };
    body.replaceChildren(h("div", { class: "planv" },
      h("div", { class: "plan-head" },
        h("div", { class: "ttl" }, icon("check"), h("h3", {}, "Plan"), items.length ? h("span", { class: "faint" }, `${done} of ${items.length} done`) : null),
        h("div", { class: "row" }, studyBtn, draftBtn, done ? abtn("Clear done", () => post("POST", `/api/projects/${pid}/plan/clear-done`), "ghost sm", "trash") : null)),
      addIn,
      items.length ? h("ol", { class: "planlist" }, ...items.map(row))
        : h("p", { class: "muted" }, "No steps yet. Add one above, let the provider draft some from the chat, or start a Build task — builds file their own steps and tick them off."),
      (d.studies || []).length ? h("div", { class: "studies" }, h("h4", {}, "Reference studies"),
        ...(d.studies || []).map((st) => h("details", { class: `study st-${st.state.toLowerCase()}` },
          h("summary", {}, h("span", { class: `pill ${st.state === "DONE" ? "ok" : st.state === "FAILED" ? "bad" : ""}` }, st.state === "RUNNING" ? "studying…" : st.state.toLowerCase()),
            h("strong", {}, st.ref_name), h("span", { class: "muted" }, ` — ${st.topic}`), h("span", { class: "faint" }, ` · ${routeName(st.provider)}`)),
          st.error ? h("p", { class: "note bad" }, st.error) : null,
          st.findings.length ? h("ol", { class: "sfind" }, ...st.findings.map((f) => h("li", {}, h("span", {}, f.claim),
            f.evidence ? h("small", { class: "mono" }, ` ${f.evidence}`) : null, f.limitation ? h("small", { class: "faint" }, ` (${f.limitation})`) : null))) : null,
          st.steps.length ? h("p", { class: "muted" }, `${st.steps.length} step${st.steps.length === 1 ? "" : "s"} added to the plan.`) : null,
          st.report ? h("details", { class: "sreport" }, h("summary", {}, "Full report"), h("pre", {}, st.report)) : null))) : null,
      h("div", { class: "plan-act" }, h("h4", {}, "Recent activity"),
        (d.activity || []).length ? h("div", { class: "ilist" }, ...(d.activity || []).map((a) => h("div", { class: "ilog" },
          h("span", { class: "lt" }, stamp(a.at)), h("span", { class: "lm" }, a.text))))
          : h("p", { class: "faint" }, "Project activity (builds, reviews, tests, roundtables, research) appears here."))));
  };
  const load = async () => {
    let d;
    try { d = await api("GET", `/api/projects/${pid}/plan`); d.studies = (await api("GET", `/api/projects/${pid}/studies`)).studies; } catch (e) { if (live() && !sig) body.replaceChildren(h("div", { class: "note bad" }, icon("alert"), h("span", {}, e.message))); return; }
    if (!live()) return;
    const s2 = JSON.stringify(d);
    if (s2 === sig) return;
    const typing = body.contains(document.activeElement) && document.activeElement.tagName === "INPUT" && document.activeElement.value;
    if (typing) return; // never yank the keyboard out of the owner's hands mid-word
    sig = s2; draw(d);
  };
  clearInterval(timer);
  timer = setInterval(() => { if (!live()) { clearInterval(timer); return; } if (!document.hidden) load(); }, 3000);
  load();
}
// Reference study: pick a registered app (or register a folder), say what to study, pick who studies it.
async function studyDialog(pid, topicPrefill = "") {
  const d = $("dlg");
  if (d.open) { banner("Finish or cancel the open dialog first."); return null; }
  let st;
  try { st = await api("GET", "/api/study/refs"); } catch (e) { banner(e.message, "bad"); return null; }
  if (!st.providers.length) { banner("No study-capable provider is ready (Claude Code or Codex).", "bad"); return null; }
  return new Promise((resolve) => {
    const f = $("dlgForm"); const opener = document.activeElement;
    const refSel = h("select", { name: "ref" }, ...st.refs.map((r) => h("option", { value: r.id }, `${r.name} (${r.kind})`)),
      ...st.candidates.map((c) => h("option", { value: "cand:" + c.path }, `Register ${c.name} — ${c.path}`)),
      h("option", { value: "__add" }, "Register another folder…"));
    const list = h("datalist", { id: "dirlist" });
    const pathIn = h("input", { name: "path", list: "dirlist", autocomplete: "off", spellcheck: "false", placeholder: "C:\\…\\Programs\\SomeApp" });
    const nameIn = h("input", { name: "name", placeholder: "Short name, e.g. Cursor" });
    const addBox = h("div", { class: "field np-add", hidden: true }, h("label", {}, "Folder to register", pathIn, list), h("label", {}, "Name", nameIn));
    let timer = null, seq = 0;
    pathIn.addEventListener("input", () => { clearTimeout(timer); timer = setTimeout(() => { const my = ++seq; api("GET", `/api/fs/dirs?q=${encodeURIComponent(pathIn.value)}`).then((r) => { if (my === seq) list.replaceChildren(...(r.dirs || []).map((p) => h("option", { value: p }))); }).catch(() => {}); }, 120); });
    refSel.addEventListener("change", () => { addBox.hidden = refSel.value !== "__add"; });
    if (!st.refs.length && !st.candidates.length) { refSel.value = "__add"; addBox.hidden = false; }
    const topic = h("input", { name: "topic", required: true, maxlength: "200", value: topicPrefill, placeholder: "e.g. chat composer: drafts, attachments, retry and edit" });
    const prov = h("select", { name: "provider" }, ...st.providers.map((r) => h("option", { value: r }, routeName(r))));
    if (S.project && st.providers.includes(S.project.provider_default)) prov.value = S.project.provider_default;
    const ackBox = h("input", { type: "checkbox", name: "ack", required: !st.ack });
    const ack = st.ack ? null : h("label", { class: "rt-ack" }, ackBox, h("span", {}, st.ack_statement));
    const okBtn = h("button", { class: "btn primary", value: "ok" }, "Start study");
    f.replaceChildren(h("h2", { id: "dlgTitle" }, "Study a reference app"),
      h("p", { class: "muted" }, "A provider inspects the app statically with R.E.A. (never runs it, copies nothing) and files evidence-backed findings and plan steps for Studio."
        + (st.rea_installed ? "" : " R.E.A. is not registered for Claude Code yet; the study attaches its own copy (first run downloads it).")),
      h("div", { class: "field" }, h("label", {}, "Reference app", refSel)), addBox,
      h("div", { class: "field" }, h("label", {}, "What to study", topic)),
      h("div", { class: "field" }, h("label", {}, "Who studies it", prov)),
      ack,
      h("div", { class: "actions" }, okBtn, h("button", { class: "btn ghost", value: "cancel", formnovalidate: true }, "Cancel")));
    d.onclose = async () => {
      if (opener && opener.isConnected && opener.focus) opener.focus();
      if (d.returnValue !== "ok") return resolve(null);
      try {
        let refId = refSel.value;
        if (refId === "__add" || refId.startsWith("cand:")) {
          const path = refId === "__add" ? pathIn.value.trim() : refId.slice(5);
          const name = refId === "__add" ? nameIn.value.trim() : (st.candidates.find((c) => c.path === path) || {}).name;
          if (!path) { banner("Type the folder to register.", "bad"); return resolve(null); }
          refId = (await api("POST", "/api/study/refs", { path, name })).id;
        }
        if (!st.ack) await api("POST", "/api/study/ack", { ack: true });
        const r = await api("POST", `/api/projects/${pid}/study`, { ref_id: refId, topic: topic.value.trim(), provider: prov.value });
        banner(`${routeName(r.provider)} is studying ${r.ref_name}: ${r.topic}. Findings land in the Plan tab.`, "ok");
        resolve(r);
      } catch (e) { banner(e.message, "bad"); resolve(null); }
    };
    d.returnValue = ""; d.showModal(); topic.focus();
  });
}
function inspTerminal(body, tid, auto) {
  const pre = h("pre", { "aria-live": "off", tabindex: "0", "aria-label": "Task output" });
  const bar = h("span", { class: "grow" }, `task ${tid}`); const st = h("span"); const errBox = h("div");
  pre.textContent = W.tid === tid ? W.text : "";
  body.replaceChildren(auto ? h("p", { class: "faint" }, "Most recent task. Select another in Build.") : null, errBox,
    h("div", { class: "term" }, h("div", { class: "term-bar" }, icon("terminal", "sm"), bar, copyBtn(() => pre.textContent, "output"), st), pre));
  let errShown = null;
  const upd = (chunk) => {
    if (W.tid !== tid) return;
    const k = wErrKey(); if (k !== errShown) { errShown = k; errBox.replaceChildren(...(W.err ? [wErrNote()] : [])); }
    const t = W.task; if (!t) return;
    bar.textContent = `${t.id} · ${routeName(t.provider)}`; st.replaceChildren(statePill(t.state));
    if (chunk) { const stick = pre.scrollHeight - pre.scrollTop - pre.clientHeight < 60; pre.append(chunk); if (stick) pre.scrollTop = pre.scrollHeight; }
  };
  W.hooks.insp = upd; upd("");
}
function inspChanges(body, tid, auto) {
  const wrap = h("div", { class: "changes" }); const errBox = h("div");
  body.replaceChildren(auto ? h("p", { class: "faint" }, "Most recent task. Select another in Build.") : null, errBox, wrap);
  let errShown = null; let lastSig = null;
  const upd = () => {
    if (W.tid !== tid) return;
    const k = wErrKey(); if (k !== errShown) { errShown = k; errBox.replaceChildren(...(W.err ? [wErrNote()] : [])); }
    const t = W.task;
    if (!t) { if (lastSig !== "loading") { lastSig = "loading"; wrap.replaceChildren(W.err ? h("span") : h("p", { class: "faint" }, "Loading task record…")); } return; }
    const sig = `${t.state}|${t.changed_files || ""}`; if (sig === lastSig) return; lastSig = sig;
    let ch = null; try { ch = t.changed_files ? JSON.parse(t.changed_files) : null; } catch { ch = null; }
    const head = h("div", { class: "card-head" }, h("div", { class: "ttl" }, h("h3", {}, `Task ${t.id}`)), statePill(t.state));
    if (!ch) { wrap.replaceChildren(head, h("p", { class: "muted" }, DONE.includes(t.state) ? "This task did not record changed files." : "Changed files are recorded when the task finishes.")); return; }
    const grp = (cls, title, list) => h("div", { class: "grp " + cls }, h("h3", {}, title, h("span", { class: "count" }, String(list.length))),
      list.length ? h("ul", {}, ...list.map((f) => h("li", {}, f))) : h("p", { class: "faint" }, "none"));
    wrap.replaceChildren(head, grp("add", "Added", ch.added || []), grp("mod", "Modified", ch.modified || []), grp("rem", "Removed", ch.removed || []));
  };
  W.hooks.insp = upd; upd();
}

// ---------- chat ----------
const SUGGESTIONS = [
  ["note", "Summarize the attached file and list its key points."],
  ["sparkle", "Draft a short plan for the next step of this project."],
  ["layers", "What decisions should I record in project memory?"],
  ["check", "Turn my notes into a checklist I can work through."],
];
function autosize(ta) {
  const grow = () => { ta.style.height = "auto"; const max = parseFloat(getComputedStyle(ta).maxHeight) || 240; ta.style.height = Math.min(ta.scrollHeight + 2, max) + "px"; };
  ta.addEventListener("input", grow); requestAnimationFrame(grow); return grow;
}
// A chat message sent to Build joins an unsent build draft; it never replaces one.
function buildDraft(draft, text) { return !(draft || "").trim() ? text : draft.includes(text) ? draft : draft.trimEnd() + "\n\n" + text; }
// Unsent drafts survive re-renders, conversation switches and page reloads (sessionStorage, best-effort).
function ssGet(k) { try { return S.profile ? sessionStorage.getItem(S.profile + "." + k) : null; } catch { return null; } }
function ssSet(k, v) {
  if (!S.profile) return;
  const key = S.profile + "." + k;
  try { if (v) sessionStorage.setItem(key, v); else sessionStorage.removeItem(key); } catch { /* optional */ }
}
const chatChips = {}; // cid -> Set of attachment ids chosen in the composer
// ---------- conservative predictive text (owner request): completes only from your own past messages ----------
const predictOn = () => { try { return localStorage.getItem("aesop.predict") !== "0"; } catch { return true; } };
function predictFrom(corpus, text) {
  if (!text || text.length < 5) return "";
  const t = text.toLowerCase();
  for (const c of corpus) {  // whole-message continuation: strongest, most conservative match
    if (c.length > text.length + 2 && c.toLowerCase().startsWith(t)) return c.slice(text.length);
  }
  const tail = text.slice(-30).toLowerCase();
  if (tail.trim().length < 8 || !/\S\s+\S/.test(tail)) return "";
  for (const c of corpus) {  // mid-sentence continuation of a phrase you have written before
    const i = c.toLowerCase().indexOf(tail);
    if (i < 0 || i + tail.length >= c.length) continue;
    let sug = c.slice(i + tail.length, i + tail.length + 80);
    const stop = sug.search(/[.!?\n]/);
    if (stop >= 0) sug = sug.slice(0, stop + 1);
    if (sug.length > 60) { const cut = sug.slice(0, 60).lastIndexOf(" "); sug = cut > 10 ? sug.slice(0, cut) : sug.slice(0, 60); }
    if (sug.trim().length >= 3) return sug;
  }
  return "";
}
function attachPredict(ta, pid) {
  const wrap = h("div", { class: "predwrap" });
  ta.replaceWith(wrap); wrap.append(ta);
  const typed = h("span", { class: "pt-typed" }); const ghost = h("span", { class: "pt-ghost" });
  const mirror = h("div", { class: "pred-mirror", "aria-hidden": "true" }, typed, ghost);
  wrap.prepend(mirror);
  const hint = h("span", { class: "pred-hint", "aria-hidden": "true", hidden: true }, h("kbd", {}, "Tab"));
  wrap.append(hint);
  let corpus = [], sug = "", dismissed = "";
  api("GET", `/api/projects/${pid}/typing-corpus`).then((r) => { corpus = r.texts || []; }).catch(() => {});
  const sync = () => {
    const cs = getComputedStyle(ta);
    for (const k of ["font", "lineHeight", "letterSpacing", "padding"]) mirror.style[k] = cs[k];
    mirror.scrollTop = ta.scrollTop;
  };
  const clear = () => { sug = ""; ghost.textContent = ""; typed.textContent = ""; hint.hidden = true; };
  const compute = () => {
    if (!predictOn() || document.activeElement !== ta) return clear();
    const v = ta.value;
    if (!v || v === dismissed || ta.selectionStart !== v.length || ta.selectionEnd !== v.length) return clear();
    sug = predictFrom(corpus, v);
    if (!sug) return clear();
    typed.textContent = v; ghost.textContent = sug; hint.hidden = false; sync();
  };
  ta.addEventListener("input", () => { if (ta.value !== dismissed) dismissed = ""; compute(); });
  ta.addEventListener("scroll", () => { mirror.scrollTop = ta.scrollTop; });
  ta.addEventListener("click", compute);
  ta.addEventListener("keyup", (e) => { if (["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) compute(); });
  ta.addEventListener("blur", clear);
  ta.addEventListener("focus", compute);
  ta.addEventListener("keydown", (e) => {
    if (e.key === "Tab" && sug && !e.shiftKey && !e.ctrlKey && !e.altKey) {
      e.preventDefault();
      ta.value += sug; clear();
      ta.dispatchEvent(new Event("input", { bubbles: true }));
      ta.selectionStart = ta.selectionEnd = ta.value.length;
    } else if (e.key === "Escape" && sug) {
      e.preventDefault(); e.stopPropagation();
      dismissed = ta.value; clear();
    }
  });
  return { el: wrap, refreshCorpus: (texts) => { corpus = texts || corpus; } };
}
// ---------- dictation: speech to text in the prompt boxes ----------
// Speech is turned into text on this PC only. Without processLocally a browser may send the audio to its maker's
// servers, so a browser that lacks it is refused; there is no online fallback. Words are typed into the box for
// the owner to check: dictation never sends a message.
const DICT_FINISH_MS = 2500; // how long Stop and Send wait for the last words to be recognised
const DICT_ERRORS = {
  "not-allowed": "The microphone is blocked for Studio. Allow it with the icon beside the address bar, then try again.",
  "service-not-allowed": "This browser refused on-device speech recognition. Nothing was sent anywhere.",
  "audio-capture": "No microphone was found. Connect one, or choose it in the browser's microphone settings.",
  "language-not-supported": "Speech recognition on this PC does not support this language yet.",
};
let dictating = null; // the one control that is preparing or listening
function endDictation() { if (dictating) dictating.end(); }
function localSpeech() {
  const R = window.SpeechRecognition || window.webkitSpeechRecognition;
  return R && typeof R.available === "function" && typeof R.install === "function" && "processLocally" in R.prototype ? R : null;
}
// Puts spoken words at the cursor with the spaces they need. A selection is kept, not replaced.
function insertSpoken(ta, words) {
  const text = String(words || "").trim(); if (!text) return;
  const at = ta.selectionEnd; const before = ta.value.slice(0, at), after = ta.value.slice(at);
  const lead = before && !/[\s([{"'\u201c\u2018]$/.test(before) && !/^[.,!?;:)\]}]/.test(text) ? " " : "";
  const tail = after && !/^[\s.,!?;:)\]}]/.test(after) ? " " : "";
  ta.setRangeText(lead + text + tail, at, at, "end");
  ta.dispatchEvent(new Event("input", { bubbles: true })); // saves the draft and grows the box, as typing does
}
function dictation(ta) {
  let run = null; // { state: "preparing" | "listening" | "stopping", rec, interim, waiters, timer, watch }
  const says = h("span", { role: "status" }); const heard = h("span", { class: "dict-heard", "aria-hidden": "true" });
  const line = h("div", { class: "dict-line" }, says, heard);
  const button = h("button", { type: "button", class: "iconbtn dict", "aria-pressed": "false", onclick: () => toggle() }, icon("mic"));
  const paint = (text = "") => {
    const on = !!run; const label = !on ? "Dictate" : run.state === "preparing" ? "Cancel dictation" : "Stop dictating";
    button.setAttribute("aria-pressed", String(on)); button.setAttribute("aria-label", label);
    button.title = on ? label : "Dictate: speech becomes text on this PC. Nothing is sent until you send the message.";
    button.classList.toggle("live", on && run.state !== "preparing");
    says.textContent = text; heard.textContent = on ? run.interim : ""; line.classList.toggle("on", !!(text || heard.textContent));
  };
  // Ends this run once. Words heard but not yet confirmed are kept, so nothing that was shown gets lost.
  const end = (text = "") => {
    const r = run; if (!r) return;
    run = null; if (dictating === self) dictating = null;
    clearTimeout(r.timer); r.watch.disconnect();
    if (r.rec) { try { r.rec.abort(); } catch { /* already ended */ } }
    if (ta.isConnected) insertSpoken(ta, r.interim);
    paint(text);
    r.waiters.forEach((f) => f());
  };
  const fail = (msg) => { end(); banner(msg, "bad"); };
  const stop = () => {
    if (!run) return;
    if (run.state === "preparing") return end();
    if (run.state === "stopping") return;
    const r = run; r.state = "stopping"; paint("Finishing…");
    r.timer = setTimeout(() => { if (run === r) end(); }, DICT_FINISH_MS);
    try { r.rec.stop(); } catch { end(); }
  };
  // Resolves when the last words are in the box; used before the box is read for sending.
  const finish = () => (run ? new Promise((res) => { run.waiters.push(res); stop(); }) : Promise.resolve());
  const listen = (R, r, lang) => {
    const rec = r.rec = new R();
    rec.lang = lang; rec.continuous = true; rec.interimResults = true; rec.processLocally = true;
    rec.onstart = () => { if (run === r && r.state === "preparing") { r.state = "listening"; paint("Listening on this PC…"); } };
    rec.onresult = (e) => {
      if (run !== r) return;
      let interim = "";
      for (let i = e.resultIndex; i < e.results.length; i++) {
        const words = e.results[i][0].transcript;
        if (e.results[i].isFinal) insertSpoken(ta, words); else interim += words;
      }
      r.interim = interim; paint(r.state === "stopping" ? "Finishing…" : "Listening on this PC…");
    };
    rec.onerror = (e) => {
      if (run !== r || e.error === "aborted") return;
      if (e.error === "no-speech") end("No speech was heard. Press the microphone to try again.");
      else fail(DICT_ERRORS[e.error] || `Dictation stopped: ${e.message || e.error}.`);
    };
    rec.onend = () => { if (run === r) end(r.state === "stopping" ? "" : "Dictation stopped after a pause. Press the microphone to go on."); };
    rec.start();
  };
  const start = async () => {
    const R = localSpeech();
    if (!R) { banner("This browser can't turn speech into text on this PC. Use an up-to-date Chrome on Windows, macOS or Linux.", "bad"); return; }
    endDictation();
    const r = run = { state: "preparing", rec: null, interim: "", waiters: [], timer: null }; dictating = self;
    // Whatever removes the box (a deleted chat, an error view) also turns the microphone off.
    r.watch = new MutationObserver(() => { if (run === r && !ta.isConnected) end(); });
    r.watch.observe($("view"), { childList: true });
    paint("Getting ready…"); ta.focus();
    try {
      const own = navigator.language || "en-US";
      let lang = null, state = "unavailable";
      for (const l of /^en\b/i.test(own) && own !== "en-US" ? [own, "en-US"] : [own]) {
        lang = l; state = await R.available({ langs: [l], processLocally: true });
        if (run !== r) return;
        if (state !== "unavailable") break;
      }
      if (state === "unavailable") return fail(`Chrome has no on-device speech recognition for ${own} on this PC.`);
      if (state !== "available") {
        paint("Downloading Chrome's speech files to this PC. This happens once…");
        const ok = await R.install({ langs: [lang], processLocally: true });
        if (run !== r) return;
        if (!ok) return fail("Chrome could not download its speech files. Check the internet connection and try again.");
        // The download can outlast the owner's attention, so the microphone waits for a new press.
        return end("Dictation is ready. Press the microphone and speak.");
      }
      listen(R, r, lang);
    } catch (e) { if (run === r) fail(`Dictation could not start: ${e.message}`); }
  };
  const toggle = () => (run ? stop() : start());
  const self = { button, line, end, finish };
  paint();
  return self;
}
// ---------- photos, files and folders in chat ----------
// Photos are sized for the provider that will read them: the most pixels it can actually use, no more (beyond
// that it shrinks the image itself, so extra pixels only cost upload time). Claude (Claude Code): long edge
// 1568 px and about 1.15 MP. OpenAI (Codex, Codex API, detail "high"): fits 2048 x 2048 with the short side at
// 768 px. Very tall or wide images (long screenshots, receipts) are split into overlapping parts, each sized the
// same way, so their text stays readable instead of shrinking to a sliver.
const PHOTO_ROUTES = ["codex", "claude", "openai-api", "simulated"]; // verified live to see an image
const PHOTO_TARGETS = { claude: { edge: 1568, mp: 1.15e6 }, codex: { edge: 2048, short: 768 }, "openai-api": { edge: 2048, short: 768 } };
const PHOTO_DEFAULT = { edge: 2048 };
const photoTarget = (route) => PHOTO_TARGETS[route] || PHOTO_DEFAULT;
const PHOTO_MAX = 6, PHOTO_PARTS_MAX = 12, PHOTO_FILE_MAX = 5 * 1024 * 1024;
const chatPhotos = {}; // cid -> [{ key, orig, name, size, url, parts: [ids], target, dims, state, err }]
const chatFiles = {};  // cid -> [{ key, name, size, group, id, state: "uploading"|"ready"|"unreadable"|"error", err }]
const photoCache = {}; // attachment id -> blob URL (thumbnails in sent messages)
const isPhotoFile = (f) => f && (/^image\/(png|jpeg|gif|webp|heic|heif)$/.test(f.type) || /\.(png|jpe?g|gif|webp|heic|heif)$/i.test(f.name || ""));
const fmtKB = (n) => (n >= 1024 * 1024 ? `${(n / 1024 / 1024).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
function fitScale(w, h, t) {
  let s = Math.min(1, t.edge / Math.max(w, h));
  if (t.short) s = Math.min(s, t.short / Math.min(w, h));
  if (t.mp) s = Math.min(s, Math.sqrt(t.mp / (w * h)));
  return s;
}
function splitRects(w, h) {
  const long = Math.max(w, h), short = Math.min(w, h);
  if (long / short <= 2.2) return [[0, 0, w, h]];
  const k = Math.min(4, Math.ceil(long / short / 1.6)); const seg = long / k; const ov = Math.round(seg * 0.06);
  return Array.from({ length: k }, (_, i) => {
    const a = Math.max(0, Math.round(i * seg - ov)), b = Math.min(long, Math.round((i + 1) * seg + ov));
    return w >= h ? [a, 0, b - a, h] : [0, a, w, b - a];
  });
}
async function encodeRect(bmp, [sx, sy, sw, sh], t, type, base) {
  const s = fitScale(sw, sh, t);
  const w = Math.max(1, Math.round(sw * s)), hh = Math.max(1, Math.round(sh * s));
  const cv = document.createElement("canvas"); cv.width = w; cv.height = hh;
  const cx = cv.getContext("2d"); cx.imageSmoothingEnabled = true; cx.imageSmoothingQuality = "high";
  cx.drawImage(bmp, sx, sy, sw, sh, 0, 0, w, hh);
  const blobOf = (ty, q) => new Promise((res) => cv.toBlob(res, ty, q));
  if (type === "image/png") { // screenshots stay lossless when they fit: text edges stay sharp
    const png = await blobOf("image/png");
    if (png && png.size <= PHOTO_FILE_MAX) return new File([png], base + ".png", { type: "image/png" });
  }
  cx.globalCompositeOperation = "destination-over"; cx.fillStyle = "#ffffff"; cx.fillRect(0, 0, w, hh); // no black where it was transparent
  for (const q of [0.92, 0.85, 0.75, 0.6]) {
    const jpg = await blobOf("image/jpeg", q);
    if (jpg && jpg.size <= PHOTO_FILE_MAX) return new File([jpg], base + ".jpg", { type: "image/jpeg" });
  }
  throw new Error(`${base} is still over 5 MB after resizing.`);
}
async function preparePhoto(file, route) {
  const type = file.type || "";
  if (/heic|heif/i.test(type) || /\.hei[cf]$/i.test(file.name || "")) throw new Error(`${file.name}: HEIC photos can't be read here. Save it as JPG or PNG first.`);
  if (!/^image\/(png|jpeg|gif|webp)$/.test(type)) throw new Error(`${file.name || "That file"} isn't a PNG, JPG, GIF or WebP photo.`);
  const t = photoTarget(route); const key = JSON.stringify(t);
  if (type === "image/gif" && file.size <= PHOTO_FILE_MAX) return { parts: [file], target: key, dims: "", split: 1 }; // keep animation
  let bmp;
  try { bmp = await createImageBitmap(file); } catch { throw new Error(`${file.name || "That photo"} couldn't be opened.`); }
  try {
    const rects = splitRects(bmp.width, bmp.height);
    const base = (file.name || "photo").replace(/\.[^.]+$/, "") || "photo";
    if (rects.length === 1 && fitScale(bmp.width, bmp.height, t) === 1 && file.size <= PHOTO_FILE_MAX)
      return { parts: [file], target: key, dims: `${bmp.width}×${bmp.height}`, split: 1 }; // already the right size
    const parts = [];
    for (let i = 0; i < rects.length; i++) parts.push(await encodeRect(bmp, rects[i], t, type, rects.length > 1 ? `${base}-part${i + 1}` : base));
    const s = fitScale(rects[0][2], rects[0][3], t);
    return { parts, target: key, dims: `${Math.round(rects[0][2] * s)}×${Math.round(rects[0][3] * s)}`, split: rects.length };
  } finally { bmp.close && bmp.close(); }
}
// Folders: walk dropped directories (or a picked folder), skipping build output and dependency folders.
const SKIP_DIRS = /^(node_modules|\.git|\.hg|\.svn|\.venv|venv|env|__pycache__|\.mypy_cache|\.pytest_cache|dist|build|out|\.next|\.nuxt|target|bin|obj|coverage|\.cache|\.idea|\.gradle)$/i;
const FILE_MAX = 60, FOLDER_SCAN_MAX = 600;
async function walkEntries(entries) {
  const out = []; let scanned = 0, skipped = 0;
  const readAll = (dir) => new Promise((res) => { const r = dir.createReader(); const acc = [];
    const step = () => r.readEntries((b) => { if (!b.length) res(acc); else { acc.push(...b); step(); } }, () => res(acc)); step(); });
  const fileOf = (fe) => new Promise((res) => fe.file(res, () => res(null)));
  async function walk(entry, prefix) {
    if (scanned >= FOLDER_SCAN_MAX) { skipped++; return; }
    if (entry.isFile) { scanned++; const f = await fileOf(entry); if (f) out.push({ file: f, path: prefix + entry.name }); return; }
    if (entry.isDirectory) {
      if (SKIP_DIRS.test(entry.name)) { skipped++; return; }
      for (const c of await readAll(entry)) await walk(c, prefix + entry.name + "/");
    }
  }
  for (const e of entries) await walk(e, "");
  return { files: out, skipped };
}
async function photoURL(id) {
  if (photoCache[id] !== undefined) return photoCache[id];
  try {
    const r = await fetch(`/api/attachments/${id}/image`, { headers: { "X-Aesop-Key": apiKey() }, credentials: "same-origin" });
    photoCache[id] = r.status === 200 ? URL.createObjectURL(await r.blob()) : null;
  } catch { photoCache[id] = null; }
  return photoCache[id];
}
function photoViewer(url, name) {
  const img = h("img", { src: url, alt: name || "Photo", class: "pv-img" });
  const d = h("dialog", { class: "pv", "aria-label": name || "Photo" },
    h("button", { type: "button", class: "iconbtn pv-x", "aria-label": "Close photo" }, icon("x")), img,
    h("div", { class: "pv-cap" }, name || ""));
  d.addEventListener("click", (e) => { if (e.target === d || e.target.closest(".pv-x")) d.close(); });
  d.addEventListener("close", () => d.remove());
  document.body.append(d); d.showModal();
}
window.addEventListener("paste", (e) => { if (S.chatPaste && !e.defaultPrevented) S.chatPaste(e); });
function promptShaperFields(schema, idea) {
  const opts = (xs) => (xs || []).map((m) => ({ value: m.id, label: m.label }));
  return [
    { name: "idea", label: "What should the prompt accomplish?", type: "textarea", value: (idea || "").trim(), required: true,
      help: "Aesop builds a structured scaffold locally. Nothing is sent to a provider until you Send." },
    { name: "mode", label: "Mode", type: "select", value: "auto", options: opts(schema.modes) },
    { name: "output_kind", label: "Output", type: "select", value: "ready", options: opts(schema.output_kinds) },
    { name: "target", label: "Target", type: "select", value: "universal", options: opts(schema.targets) },
    { name: "language", label: "Output language", type: "select", value: "en", options: opts(schema.languages) },
    { name: "audience", label: "Audience (optional)", value: "" },
    { name: "format", label: "Expected format (optional)", value: "" },
    { name: "constraints", label: "Constraints (optional)", type: "textarea", value: "" },
    { name: "context", label: "Extra context (optional)", type: "textarea", value: "" },
  ];
}
function buildShapedPrompt(v) {
  const body = { idea: v.idea, mode: v.mode, output_kind: v.output_kind, target: v.target, language: v.language,
    audience: v.audience, format: v.format, constraints: v.constraints, context: v.context };
  return api("POST", S.project ? `/api/projects/${S.project.id}/prompt-generator` : "/api/prompt-generator", body);
}
function shapedTips(r) {
  const tips = [];
  if (r.recommended_routes && r.recommended_routes.length) tips.push("Routes: " + r.recommended_routes.map((x) => x.display_name || x.id).join(", "));
  if (r.variables && r.variables.length) tips.push("Variables: " + r.variables.map((x) => "{" + x.name + "}").join(", "));
  return tips;
}
async function shapePrompt(ta, grow, draftKey) {
  if (!S.project) return;
  await guard(async () => {
    const schema = await api("GET", "/api/prompt-generator/schema");
    const v = await dialog("Shape a prompt (offline)", promptShaperFields(schema, ta.value), "Build prompt");
    if (!v) return;
    const before = ta.value;
    const r = await buildShapedPrompt(v);
    // Don't clobber edits typed while the offline build was in flight (same idea as send clearing drafts).
    if (ta.value !== before) {
      banner("Prompt shaped, but the composer changed while building — left your edit in place.", "bad");
      ta.focus();
      return;
    }
    ta.value = r.prompt || "";
    if (typeof grow === "function") grow();
    if (draftKey) ssSet(draftKey, ta.value);
    const tips = shapedTips(r);
    banner("Prompt shaped offline" + (tips.length ? " — " + tips.join(" · ") : "") + ".", "ok");
    ta.focus();
  });
}
// Optional model polish: server only uses included, local or simulated chat routes (never metered).
async function enhancePrompt(ta, grow, draftKey) {
  if (!S.project) return;
  const pid = S.project.id;
  const before = ta.value;
  if (before.trim().length < 20) { banner("Write or shape a prompt of at least 20 characters first, then Enhance.", "bad"); ta.focus(); return; }
  banner("Enhancing on an included, local or simulated route…");
  await guard(async () => {
    const r = await api("POST", `/api/projects/${pid}/prompt-generator/enhance`, { prompt: before });
    // The composer may have been re-rendered (leave and return) while this was pending: never write to, or save a draft for, a detached one.
    if (!ta.isConnected) { banner("Prompt enhanced, but you left that composer — nothing was changed.", "bad"); return; }
    if (ta.value !== before) { banner("Prompt enhanced, but the composer changed meanwhile — left your edit in place.", "bad"); ta.focus(); return; }
    ta.value = r.prompt || before;
    if (typeof grow === "function") grow();
    if (draftKey) ssSet(draftKey, ta.value);
    banner(`Prompt enhanced via ${r.provider || r.route} (no metered spend).`, "ok");
    ta.focus();
  });
}
// Result dialog for when no chat composer is on screen (top bar / palette). Returns { action, text }.
function promptResultDialog(text, tips) {
  const d = $("dlg");
  if (d.open) { banner("Finish or cancel the open dialog first."); return Promise.resolve(null); }
  return new Promise((resolve) => {
    const f = $("dlgForm"); const opener = document.activeElement;
    const ta = h("textarea", { name: "prompt", class: "tall", "aria-label": "Shaped prompt" }, text || "");
    const status = h("p", { class: "muted", role: "status", "aria-live": "polite" }, tips.length ? tips.join(" · ") : "Built offline; nothing was sent to a provider.");
    const copy = copyBtn(() => ta.value, "prompt", { cls: "btn ghost" });
    const enh = h("button", { type: "button", class: "btn ghost", disabled: !S.project,
      title: S.project ? "Polish with an included, local or simulated route (never metered)" : "Open a project to enhance (needs a route to run on)",
      onclick: async () => {
        enh.disabled = true; status.textContent = "Enhancing on an included, local or simulated route…";
        const sent = ta.value;
        try {
          const r = await api("POST", `/api/projects/${S.project.id}/prompt-generator/enhance`, { prompt: sent });
          if (ta.value !== sent) status.textContent = "Enhanced, but you edited the text meanwhile — your edit was kept.";
          else { ta.value = r.prompt || sent; status.textContent = `Enhanced via ${r.provider || r.route} (no metered spend).`; }
        } catch (e) { status.textContent = e.message; } finally { enh.disabled = !S.project; }
      } }, icon("sparkle"), "Enhance");
    f.replaceChildren(h("h2", { id: "dlgTitle" }, "Shaped prompt"), h("div", { class: "field" }, h("label", {}, "Edit, copy or enhance", ta), status),
      h("div", { class: "actions" },
        S.project ? h("button", { class: "btn primary", value: "chat" }, "Use in Chat") : null, copy, enh,
        h("button", { class: "btn ghost", value: "cancel", formnovalidate: true }, "Close")));
    d.onclose = () => {
      if (opener && opener.isConnected && opener.focus) opener.focus();
      resolve(d.returnValue === "chat" ? { action: "chat", text: ta.value } : null);
    };
    d.returnValue = ""; d.showModal();
  });
}
async function shapePromptStandalone() {
  await guard(async () => {
    const schema = await api("GET", "/api/prompt-generator/schema");
    const v = await dialog("Shape a prompt (offline)", promptShaperFields(schema, ""), "Build prompt");
    if (!v) return;
    const r = await buildShapedPrompt(v);
    const out = await promptResultDialog(r.prompt || "", shapedTips(r));
    if (!out || !S.project) return;
    // Chat has no composer until a conversation exists: pick or create one and stage the text as its draft first.
    const pid = S.project.id;
    const convs = await api("GET", `/api/projects/${pid}/conversations`);
    let cid = S.conv && convs.some((c) => c.id === S.conv) ? S.conv : (convs[0] && convs[0].id);
    if (!cid) cid = (await api("POST", `/api/projects/${pid}/conversations`, {})).id;
    if (!S.project || S.project.id !== pid) return;
    S.conv = cid; ssSet("aesop.draft.chat." + cid, out.text);
    await setTab("chat");
    if (S.chatComposer && S.chatComposer.ta.isConnected) S.chatComposer.ta.focus();
    banner("Prompt placed in the Chat composer.", "ok");
  });
}
// Top bar / palette entry: shape into the open Chat composer when there is one, otherwise show a result dialog.
function openPromptShaper() {
  closeOverlay(false);
  const c = S.chatComposer;
  if (S.project && S.tab === "chat" && !S.global && c && c.ta.isConnected) return shapePrompt(c.ta, c.grow, c.draftKey);
  return shapePromptStandalone();
}

async function renderChat() {
  if (!S.project || S.global || S.tab !== "chat") return;
  const pid = S.project.id;
  const gen = ++S.viewGen;
  const convs = await api("GET", `/api/projects/${pid}/conversations`);
  if (gen !== S.viewGen) return;
  let atts = (await api("GET", `/api/projects/${pid}/attachments`)).filter((a) => a.extract_status === "extracted");
  if (gen !== S.viewGen) return;
  // Only a current render may change shared chat state.
  if (!S.conv || !convs.some((c) => c.id === S.conv)) S.conv = convs.length ? convs[0].id : null;
  const cid = S.conv;
  if (S.streamConv !== cid) { S.streams = {}; S.streamConv = cid; }
  S.streamUpd = {}; S.msgSig = "";
  const cur = convs.find((c) => c.id === cid); setActivity(cur ? cur.title : "");
  const newConv = async () => guard(async () => { const c = await api("POST", `/api/projects/${pid}/conversations`, {}); if (S.project && S.project.id === pid) { S.conv = c.id; refresh("chat"); } });
  const sumBtn = cid ? abtn("Summarize to memory", async () => {
    await startDerivation("summary", `/api/projects/${pid}/conversations/${cid}/summarize`, {}, () => refresh("memory"));
  }, "ghost", "layers") : null;
  if (sumBtn) { sumBtn.id = "sumBtn"; if (dRunning(DERIV[dkey("summary")]) || !S.project.provider_default) sumBtn.disabled = true; }
  const bar = h("div", { class: "convbar" },
    convs.length ? h("div", { class: "convstrip", role: "list", "aria-label": "Conversations" }, ...convs.map((c) => h("span", { role: "listitem", class: "convchip" + (c.id === cid ? " cur" : "") },
      h("button", { type: "button", class: "convpick", "aria-current": c.id === cid ? "true" : "false", title: c.title, onclick: () => { S.conv = c.id; refresh("chat"); } }, icon("chat", "sm"), h("span", {}, c.title)),
      h("button", { type: "button", class: "convdel", "aria-label": `Delete conversation ${c.title}`, title: "Delete conversation", onclick: () => deleteConversation(pid, c.id) }, icon("trash", "sm"))))) : h("span", { class: "grow" }),
    sumBtn, cid ? abtn("Delete conversation", () => deleteConversation(pid, cid), "ghost danger del", "trash") : null, rtMenu(), btn("War Room", (e) => openRoundtable(e.currentTarget, { mode: "war_room" }), "rt-entry", "shield"), btn("New conversation", newConv, "ghost", "plus"));
  const rpanel = h("section", { id: "researchPanel", class: "card rpanel", "aria-label": "Research notebook", hidden: !researchOpen(pid) });
  const researchBtn = h("button", { type: "button", id: "researchBtn", class: "btn ghost", "aria-expanded": researchOpen(pid) ? "true" : "false", "aria-controls": "researchPanel",
    title: "Sources, findings, project search and notebook export (Ctrl+3)", onclick: async () => {
      const on = rpanel.hidden; setResearchOpen(pid, on); rpanel.hidden = !on; researchBtn.setAttribute("aria-expanded", on ? "true" : "false");
      if (on) await researchPanel(rpanel, pid);
    } }, icon("search"), "Research");
  bar.insertBefore(researchBtn, bar.firstChild && bar.firstChild.nextSibling ? bar.firstChild.nextSibling : null);
  const root = h("div", { class: "chatv" }, bar, rpanel, h("div", { "data-deriv": "summary", class: "section" }, ...dView("summary")));
  if (!rpanel.hidden) researchPanel(rpanel, pid);
  if (!cid) {
    root.append(empty("chat", "No conversations yet", "Start a conversation to talk with this project's provider. Messages are saved locally before anything is sent.", btn("Start a conversation", newConv, "primary", "plus")));
    $("view").replaceChildren(root); refreshRouteLabels(); return;
  }
  const draftKey = "aesop.draft.chat." + cid;
  const provKey = "aesop.chat.prov." + cid;
  const chips = chatChips[cid] || (chatChips[cid] = new Set());
  const usable = usableRoutes();
  let provPick = ssGet(provKey) || S.project.provider_default || "";
  if (!usable.some(([id]) => id === provPick)) provPick = S.project.provider_default || (usable[0] && usable[0][0]) || "";
  const msgsEl = h("div", { class: "msgs", "aria-live": "polite", "aria-relevant": "additions" });
  const ta = h("textarea", { "aria-label": "Message", placeholder: "Ask something about this project…" });
  endDictation(); // a box being replaced saves its last words before the draft is read
  ta.value = ssGet(draftKey) || "";
  ta.addEventListener("input", () => ssSet(draftKey, ta.value));
  const predict = attachPredict(ta, pid);
  const dict = dictation(ta);
  const chosen = () => [...chips].filter((id) => atts.some((a) => a.id === id));
  const photos = chatPhotos[cid] || (chatPhotos[cid] = []);
  const files = chatFiles[cid] || (chatFiles[cid] = []);
  const tray = h("div", { class: "ptray", role: "group", "aria-label": "Photos and files for this message" });
  const trayNote = h("div", { class: "pnote", role: "status", "aria-live": "polite" });
  const readyPhotos = () => photos.filter((x) => x.state === "ready").flatMap((x) => x.parts);
  const readyFiles = () => files.filter((x) => x.state === "ready").map((x) => x.id);
  const busy = () => photos.some((x) => x.state === "uploading") || files.some((x) => x.state === "uploading");
  const discard = (ids) => { for (const id of ids || []) if (id) api("POST", `/api/attachments/${id}/discard`).catch(() => {}); };
  const removeFiles = (pred) => { for (let i = files.length - 1; i >= 0; i--) if (pred(files[i])) { discard([files[i].id]); files.splice(i, 1); } drawTray(); ta.focus(); };
  const drawTray = () => {
    const prov = messageProvider(); const t = photoTarget(prov);
    const groups = {}; const singles = [];
    for (const f of files) { if (f.group) (groups[f.group] = groups[f.group] || []).push(f); else singles.push(f); }
    const fileChip = (label, title, state, onRemove, ico) => h("span", { class: "fchip " + state, title },
      icon(ico, "sm"), h("span", { class: "t" }, label), state === "uploading" ? h("span", { class: "pbusy sm", "aria-label": "Uploading" }) : null,
      h("button", { type: "button", class: "fdel", "aria-label": `Remove ${label}`, onclick: onRemove }, icon("x", "sm")));
    tray.hidden = !photos.length && !files.length;
    tray.replaceChildren(
      ...photos.map((x) => h("figure", { class: "pthumb " + x.state, title: x.err || `${x.name} · ${x.dims || ""} · ${fmtKB(x.size)}${x.parts.length > 1 ? ` · split into ${x.parts.length} parts so the text stays readable` : ""}` },
        x.url ? h("img", { src: x.url, alt: x.name }) : null,
        x.state === "uploading" ? h("span", { class: "pbusy", "aria-label": "Preparing" }) : null,
        x.state === "error" ? h("span", { class: "perr" }, icon("alert", "sm")) : null,
        x.parts.length > 1 ? h("span", { class: "pparts" }, `×${x.parts.length}`) : null,
        h("button", { type: "button", class: "pdel", "aria-label": `Remove ${x.name}`, onclick: () => {
          const i = photos.indexOf(x); if (i >= 0) photos.splice(i, 1); discard(x.parts); if (x.url) URL.revokeObjectURL(x.url); drawTray(); ta.focus(); } }, icon("x", "sm")))),
      ...Object.entries(groups).map(([g, list]) => {
        const ok = list.filter((f) => f.state === "ready").length, bad = list.filter((f) => f.state === "unreadable" || f.state === "error").length;
        const up = list.some((f) => f.state === "uploading");
        return fileChip(`${g}/ · ${ok} file${ok === 1 ? "" : "s"}${bad ? ` (${bad} not readable)` : ""}`, list.map((f) => `${f.name}${f.err ? " — " + f.err : ""}`).join("\n"),
          up ? "uploading" : ok ? "ready" : "error", () => removeFiles((f) => f.group === g), "layers");
      }),
      ...singles.map((f) => fileChip(f.name, f.err || `${f.name} · ${fmtKB(f.size)}`, f.state, () => removeFiles((y) => y === f), "file")),
      photos.length || files.length ? h("span", { class: "pcount faint" }, [
        photos.length ? `${photos.length}/${PHOTO_MAX} photos · sized for ${routeName(prov) || "the provider"} (up to ${t.edge}px)` : "",
        files.length ? `${readyFiles().length}/${FILE_MAX} files` : ""].filter(Boolean).join(" · ")) : null);
    checkAttach();
  };
  const checkAttach = () => {
    const prov = messageProvider(); const nP = readyPhotos().length; const nF = readyFiles().length + chosen().length;
    const errs = [...photos, ...files].filter((x) => x.state === "error" && x.err);
    const bits = [];
    if (errs.length) bits.push(h("span", { class: "bad" }, errs[errs.length - 1].err));
    const research = prov === "firecrawl";
    if ((nP || nF) && research) {
      bits.push(h("span", {}, `${routeName(prov)} takes questions and links, not files or photos.`), ...usable.filter(([id]) => PHOTO_ROUTES.includes(id)).map(([id]) => h("button", { type: "button", class: "linkish", onclick: () => {
        provSel.value = id; ssSet(provKey, id); refreshRouteLabels(); refit(); } }, `Use ${routeName(id)}`)));
    } else if (nP && prov && !PHOTO_ROUTES.includes(prov)) {
      const alts = usable.filter(([id]) => PHOTO_ROUTES.includes(id));
      bits.push(h("span", {}, `${routeName(prov)} can't see photos.`), ...alts.map(([id]) => h("button", { type: "button", class: "linkish", onclick: () => {
        provSel.value = id; ssSet(provKey, id); refreshRouteLabels(); refit(); } }, `Use ${routeName(id)}`)));
    } else if ((nP || nF) && prov && !(S.project.transfer_policy || {})[prov]) {
      bits.push(h("span", {}, `Sending files to ${routeName(prov)} is off for this project.`), abtn(`Allow for ${routeName(prov)}`, async () => {
        const pol = { ...(S.project.transfer_policy || {}), [prov]: true };
        const up = await api("PATCH", `/api/projects/${pid}`, { transfer_policy: pol });
        S.project = { ...S.project, ...up, transfer_policy: up.transfer_policy || pol }; banner(`Photos and files can now be sent to ${routeName(prov)} in this project.`, "ok"); checkAttach();
      }, "sm"));
    }
    trayNote.replaceChildren(...bits); trayNote.hidden = !bits.length;
  };
  const uploadPhoto = async (x, route) => {
    x.state = "uploading"; drawTray();
    try {
      const prep = await preparePhoto(x.orig, route);
      if (x.url) URL.revokeObjectURL(x.url);
      x.url = URL.createObjectURL(prep.parts[0]); x.dims = prep.dims; x.size = prep.parts.reduce((n, p) => n + p.size, 0);
      drawTray();
      const ids = [];
      for (const part of prep.parts) {
        const nm = x.pasted ? `pasted-${x.key.slice(0, 5)}${part.name.slice(part.name.lastIndexOf("."))}` : part.name;
        const a = await api("POST", `/api/projects/${pid}/attachments`, undefined, { name: nm, data: part });
        if (a.extract_status !== "image") throw new Error(`${x.name}: ${a.extract_note || "not recognised as a photo"}`);
        ids.push(a.id);
        if (ids.length === 1) photoCache[a.id] = x.url;
      }
      discard(x.parts.filter((id) => !ids.includes(id))); // the previous size is no longer needed
      x.parts = ids; x.target = prep.target; x.state = "ready"; x.err = "";
    } catch (e) {
      x.state = "error"; x.err = e.message; x.parts = [];
      if (!x.url) { const i = photos.indexOf(x); if (i >= 0) photos.splice(i, 1); banner(e.message, "bad"); }
    }
    drawTray();
  };
  // switching provider re-sizes photos for the new one (from the original, never from a smaller copy)
  const refit = () => {
    const prov = messageProvider(); const want = JSON.stringify(photoTarget(prov));
    for (const x of photos) if (x.state === "ready" && x.target !== want && x.orig.type !== "image/gif") uploadPhoto(x, prov);
    drawTray();
  };
  const addPhotos = async (list) => {
    list = [...list].filter(isPhotoFile);
    if (!list.length) return 0;
    const room = PHOTO_MAX - photos.length;
    if (room <= 0) { banner(`Up to ${PHOTO_MAX} photos per message. Remove one to add another.`, "bad"); return list.length; }
    if (list.length > room) banner(`Added ${room} of ${list.length}: up to ${PHOTO_MAX} photos per message.`);
    const items = list.slice(0, room).map((f) => ({ key: Math.random().toString(36).slice(2), orig: f, pasted: !f.name || /^image\.(png|jpe?g)$/i.test(f.name),
      name: f.name || "pasted photo", size: f.size, url: "", parts: [], target: "", dims: "", state: "uploading" }));
    photos.push(...items);
    await Promise.all(items.map((x) => uploadPhoto(x, messageProvider())));
    return list.length;
  };
  // Files and folders: entries are { file, path } (path keeps the folder, e.g. "app/src/main.py").
  const addFiles = async (entries, group, skippedDirs) => {
    entries = [...entries];
    const pics = entries.filter((e) => isPhotoFile(e.file)).map((e) => e.file);
    let rest = entries.filter((e) => !isPhotoFile(e.file));
    if (pics.length) await addPhotos(pics);
    if (!rest.length) return pics.length;
    const room = FILE_MAX - files.length;
    let extra = 0;
    if (rest.length > room) { extra = rest.length - Math.max(0, room); rest = rest.slice(0, Math.max(0, room)); }
    const items = rest.map((e) => ({ key: Math.random().toString(36).slice(2), name: e.path || e.file.name || "file", size: e.file.size, group: group || null, file: e.file, state: "uploading" }));
    files.push(...items); drawTray();
    let i = 0;
    const worker = async () => {
      while (i < items.length) {
        const x = items[i++];
        if (x.size > PHOTO_FILE_MAX) { x.state = "error"; x.err = `${x.name} is over the 5 MB file limit.`; continue; }
        try {
          const a = await api("POST", `/api/projects/${pid}/attachments`, undefined, { name: x.name, data: x.file });
          x.id = a.id;
          if (a.extract_status === "extracted") x.state = "ready";
          else { x.state = "unreadable"; x.err = a.extract_note || `${a.extract_status}`; }
        } catch (e) { x.state = "error"; x.err = e.message; }
        delete x.file; drawTray();
      }
    };
    await Promise.all([worker(), worker(), worker()]); // three uploads at a time
    const unread = items.filter((x) => x.state === "unreadable").length;
    const notes = [];
    if (extra) notes.push(`${extra} more file${extra === 1 ? "" : "s"} left out (up to ${FILE_MAX} per message)`);
    if (skippedDirs) notes.push(`skipped ${skippedDirs} build/dependency folder${skippedDirs === 1 ? "" : "s"} (node_modules, .git, dist…)`);
    if (unread) notes.push(`${unread} file${unread === 1 ? "" : "s"} couldn't be read as text and won't be sent`);
    if (notes.length) banner(notes.join("; ") + ".");
    drawTray();
    return entries.length;
  };
  const photoPick = h("input", { type: "file", accept: "image/png,image/jpeg,image/gif,image/webp", multiple: true, class: "sr-only", tabindex: "-1", "aria-hidden": "true",
    onchange: (e) => { addPhotos(e.target.files); e.target.value = ""; } });
  const filePick = h("input", { type: "file", multiple: true, class: "sr-only", tabindex: "-1", "aria-hidden": "true",
    onchange: (e) => { addFiles([...e.target.files].map((f) => ({ file: f, path: f.name }))); e.target.value = ""; } });
  const folderPick = h("input", { type: "file", multiple: true, webkitdirectory: true, class: "sr-only", tabindex: "-1", "aria-hidden": "true",
    onchange: (e) => {
      const all = [...e.target.files]; e.target.value = ""; if (!all.length) return;
      const group = (all[0].webkitRelativePath || "folder").split("/")[0];
      let skipped = 0; const keep = [];
      for (const f of all) { const segs = (f.webkitRelativePath || f.name).split("/"); if (segs.slice(1, -1).some((s) => SKIP_DIRS.test(s))) skipped++; else keep.push({ file: f, path: segs.join("/") }); }
      addFiles(keep, group, skipped ? 1 : 0);
    } });
  const photoBtn = h("button", { type: "button", class: "btn ghost sm", title: "Add photos (or paste with Ctrl+V, or drop them here)", onclick: () => photoPick.click() }, icon("image", "sm"), "Photo");
  const fileBtn = h("button", { type: "button", class: "btn ghost sm", title: "Add files from this PC (or drop them here)", onclick: () => filePick.click() }, icon("file", "sm"), "File");
  const folderBtn = h("button", { type: "button", class: "btn ghost sm", title: "Add a folder from this PC: its readable files are attached (build and dependency folders are skipped)", onclick: () => folderPick.click() }, icon("layers", "sm"), "Folder");
  S.chatPaste = (e) => {
    if (S.tab !== "chat" || !document.body.contains(ta) || document.querySelector("dialog[open]")) return;
    const got = [...(e.clipboardData ? e.clipboardData.items : [])].filter((i) => i.kind === "file").map((i) => i.getAsFile()).filter(Boolean);
    if (!got.length) return; // plain text pastes normally
    // Word and Excel put a picture of the copied text on the clipboard beside the text: the text is what was copied.
    if (e.clipboardData.getData("text/plain").trim() && got.every((f) => f.name === "image.png")) return;
    e.preventDefault(); addFiles(got.map((f) => ({ file: f, path: f.name })));
  };
  let sending = false, working = false, stopping = false;
  const messageProvider = () => ($("chatProv") && $("chatProv").value) || provPick || S.project.provider_default;
  const send = async () => {
    if (sending) return;
    await dict.finish();
    if (sending || !ta.isConnected) return;
    const raw = ta.value; const provider = messageProvider();
    if (!provider) { banner("Choose a provider for this message.", "bad"); return; }
    if (busy()) { banner("Photos or files are still uploading — one moment.", "bad"); return; }
    let pics = readyPhotos(); const fids = readyFiles();
    if (pics.length && !PHOTO_ROUTES.includes(provider)) { checkAttach(); banner(`${routeName(provider)} can't see photos. Pick Codex or Claude Code, or remove the photos.`, "bad"); return; }
    const want = JSON.stringify(photoTarget(provider));
    const stale = photos.filter((x) => x.state === "ready" && x.target !== want && x.orig.type !== "image/gif");
    if (stale.length) { sendBtn.disabled = true; await Promise.all(stale.map((x) => uploadPhoto(x, provider))); sendBtn.disabled = false; pics = readyPhotos(); }
    if (pics.length > PHOTO_PARTS_MAX) { banner(`Too many photo parts (${pics.length}); remove a long screenshot or two.`, "bad"); return; }
    if (/^\/study\b/i.test(raw.trim())) { const t = raw.trim().replace(/^\/study\s*/i, ""); ta.value = ""; grow(); ssSet(draftKey, ""); setItab("plan"); renderInspector(); studyDialog(pid, t); return; }
    const text = raw.trim() || (pics.length ? `Please look at the attached photo${pics.length > 1 ? "s" : ""}.` : fids.length ? "Please look at the attached files." : "");
    if (!text) { ta.focus(); return; }
    sending = true; paintSend();
    try {
      await api("POST", `/api/projects/${pid}/conversations/${cid}/messages`,
        { text, attachment_ids: [...chosen(), ...fids, ...pics], provider });
      if (ta.value === raw) { ta.value = ""; grow(); ssSet(draftKey, ""); } // keep anything typed while the request was pending
      for (const x of photos.filter((y) => y.parts.some((id) => pics.includes(id)))) photos.splice(photos.indexOf(x), 1);
      for (const x of files.filter((y) => fids.includes(y.id) || y.state === "unreadable" || y.state === "error")) files.splice(files.indexOf(x), 1);
      try { atts = (await api("GET", `/api/projects/${pid}/attachments`)).filter((x) => x.extract_status === "extracted"); } catch { /* list refreshes on next view */ }
      chips.clear(); drawTray(); drawProjectPick();
      api("GET", `/api/projects/${pid}/typing-corpus`).then((r) => predict.refreshCorpus(r.texts)).catch(() => {});
      banner("Saved locally and submitted to provider.", "ok");
      if (gen === S.viewGen) { S.msgSig = ""; drawMsgs(); }
    } catch (e) {
      banner(e.message, "bad");
    } finally { sending = false; paintSend(); }
  };
  const sendBtn = btn("Send", () => (sending ? null : working ? stopWork() : send()), "primary", "send");
  // While a provider is working the primary button becomes Stop; it cancels the local process tree / metered stream.
  function paintSend() {
    const stop = (working || stopping) && !sending;
    sendBtn.className = "btn " + (stop ? "danger" : "primary");
    sendBtn.disabled = stopping || sending;
    sendBtn.toggleAttribute("aria-busy", stopping || sending);
    sendBtn.title = stop ? "Stop the provider: ends the local process tree; remote work cannot be proven stopped" : "";
    sendBtn.replaceChildren(icon(stop ? "stop" : "send"), stopping ? "Stopping…" : stop ? "Stop" : "Send");
  }
  async function stopWork() {
    if (stopping) return;
    stopping = true; paintSend();
    const giveUp = setTimeout(() => { if (stopping) { stopping = false; paintSend(); } }, 15000); // never leave the button stuck
    try {
      const r = await api("POST", `/api/projects/${pid}/conversations/${cid}/stop`);
      const hit = (r.stopped || []).filter((x) => x.cancel_signalled).length;
      if (!hit) stopping = false;
      banner(hit ? "Stop sent. The provider process was ended; remote work cannot be proven stopped." : "Nothing was left running to stop.", hit ? "ok" : "");
    } catch (e) { stopping = false; clearTimeout(giveUp); banner(e.message, "bad"); }
    S.msgSig = ""; if (gen === S.viewGen) drawMsgs(); else paintSend();
  }
  const preview = async () => guard(async () => {
    const provider = messageProvider();
    const r = await api("POST", `/api/projects/${pid}/conversations/${cid}/preview`,
      { text: ta.value, attachment_ids: [...chosen(), ...readyFiles(), ...readyPhotos()], provider });
    await dialog(`Context that will be sent to ${routeName(r.provider)} (${r.chars} chars)`, [{ name: "ctx", label: "Exact payload", type: "textarea", value: r.context, tall: true, readonly: true }], "Close");
  });
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); send(); } });
  const grow = autosize(ta);
  // Files already in the project: a compact searchable picker instead of one chip per file.
  const projPick = h("details", { class: "projpick" });
  const drawProjectPick = () => {
    const n = chosen().length;
    const q = h("input", { type: "search", placeholder: "Filter project files…", "aria-label": "Filter project files" });
    const list = h("div", { class: "projlist", role: "group", "aria-label": "Project files" });
    const fill = () => list.replaceChildren(...atts.filter((a) => !q.value || a.name.toLowerCase().includes(q.value.toLowerCase())).slice(0, 200).map((a) => {
      const cb = h("input", { type: "checkbox", id: `pf-${a.id}`, onchange: (e) => { if (e.target.checked) chips.add(a.id); else chips.delete(a.id); sum.textContent = label(); checkAttach(); } });
      cb.checked = chips.has(a.id);
      return h("label", { for: `pf-${a.id}`, class: "projrow", title: `${a.name} (${a.chars} chars)` }, cb, h("span", { class: "t" }, a.name));
    }));
    const label = () => `Project files${chosen().length ? ` · ${chosen().length} attached` : ` (${atts.length})`}`;
    const sum = h("summary", { class: "btn ghost sm" }, icon("clip", "sm"), label());
    q.addEventListener("input", fill); fill();
    projPick.replaceChildren(sum, h("div", { class: "projpop" }, q, list, atts.length ? null : h("p", { class: "faint" }, "No readable files in this project yet. Drop files or a folder here to add some.")));
  };
  projPick.addEventListener("toggle", async () => {
    if (!projPick.open) return;
    try { atts = (await api("GET", `/api/projects/${pid}/attachments`)).filter((a) => a.extract_status === "extracted"); } catch { /* keep the list we have */ }
    const keepOpen = projPick.open; drawProjectPick(); projPick.open = keepOpen;
    const f = projPick.querySelector("input[type=search]"); if (f) f.focus();
  });
  drawProjectPick();
  const attachRow = h("div", { class: "attach", role: "group", "aria-label": "Attach" }, projPick, photoBtn, fileBtn, folderBtn, photoPick, filePick, folderPick);
  const provSel = h("select", { id: "chatProv", class: "chat-prov", "aria-label": "Provider for this message",
    onchange: (e) => { ssSet(provKey, e.target.value); refreshRouteLabels(); refit(); } },
    ...usable.map(([id, r]) => h("option", { value: id, selected: id === provPick },
      `${routeName(id)} · ${access(r.state)}`)));
  let lastProv = null;
  const handoff = h("span", { class: "handoff faint", role: "status", "aria-live": "polite" });
  const showHandoff = () => {
    const prov = messageProvider();
    handoff.textContent = lastProv && prov && lastProv !== prov ? `${routeName(prov)} picks up from ${routeName(lastProv)}: it reads this conversation.` : "";
    handoff.hidden = !handoff.textContent;
  };
  function handoffHint(msgs) {
    const last = [...(msgs || [])].reverse().find((m) => m.role === "assistant" && m.provider && m.status === "generated");
    lastProv = last ? last.provider : null; showHandoff();
  }
  provSel.addEventListener("change", showHandoff);
  const composer = h("div", { class: "composer" }, predict.el, dict.line, tray, trayNote, attachRow,
    h("div", { class: "cfoot" },
      h("div", { class: "row chat-prow" }, provSel, h("span", { class: "chip", id: "composerRoute" }), handoff, h("span", { class: "hint" }, h("kbd", {}, "Ctrl"), h("kbd", {}, "Enter"), " send"),
        (() => { const b = h("button", { type: "button", class: "linkish predtog", title: "Ghost-text suggestions from your own past messages (Tab accepts, Esc dismisses). Nothing is sent anywhere." });
          const paint = () => { b.textContent = predictOn() ? "✦ predict on" : "predict off"; b.classList.toggle("off", !predictOn()); };
          b.onclick = () => { try { localStorage.setItem("aesop.predict", predictOn() ? "0" : "1"); } catch { /* */ } paint(); ta.focus(); };
          paint(); return b; })()),
      h("div", { class: "row" },
        btn("Shape prompt", () => shapePrompt(ta, grow, draftKey), "ghost", "sparkle"),
        h("button", { type: "button", class: "btn ghost", title: "Polish this prompt on an included, local or simulated route (never metered)", onclick: () => enhancePrompt(ta, grow, draftKey) }, icon("wand"), "Enhance"),
        btn("Preview context", preview, "ghost", "eye"),
        dict.button, sendBtn)));
  S.chatComposer = { ta, grow, draftKey };
  root.append(msgsEl, h("div", { class: "composer-dock" }, composer));
  // drop photos, files or whole folders anywhere on the chat
  let dragDepth = 0;
  const hasFiles = (e) => e.dataTransfer && [...e.dataTransfer.types].includes("Files");
  root.addEventListener("dragenter", (e) => { if (!hasFiles(e)) return; e.preventDefault(); dragDepth++; composer.classList.add("dropping"); });
  root.addEventListener("dragover", (e) => { if (hasFiles(e)) { e.preventDefault(); e.dataTransfer.dropEffect = "copy"; } });
  root.addEventListener("dragleave", () => { if (--dragDepth <= 0) { dragDepth = 0; composer.classList.remove("dropping"); } });
  root.addEventListener("drop", async (e) => {
    if (!hasFiles(e)) return; e.preventDefault(); dragDepth = 0; composer.classList.remove("dropping");
    const entries = [...e.dataTransfer.items].map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null)).filter(Boolean);
    const dirs = entries.filter((x) => x.isDirectory);
    if (!dirs.length) { addFiles([...e.dataTransfer.files].map((f) => ({ file: f, path: f.name }))); return; }
    const loose = entries.filter((x) => x.isFile);
    if (loose.length) { const w = await walkEntries(loose); addFiles(w.files); }
    for (const d of dirs) { const w = await walkEntries([d]); addFiles(w.files, d.name, w.skipped); }
  });
  ta.placeholder = "Ask something about this project… (paste or drop photos, files or folders here)";
  $("view").replaceChildren(root);
  drawTray();
  refreshRouteLabels();

  const scroller = $("main");
  const nearBottom = () => scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 120;
  const toBottom = () => { scroller.scrollTop = scroller.scrollHeight; };
  let lastIds = {}; const redoUpd = {};
  const redo = async (m, body, label) => {
    try {
      await api("POST", `/api/projects/${pid}/conversations/${cid}/messages/${m.id}/redo`, body);
      banner(label, "ok"); if (gen === S.viewGen) { S.msgSig = ""; drawMsgs(); }
    } catch (e) { banner(e.message, "bad"); }
  };
  const pickProvider = async (title, current) => {
    const v = await dialog(title, [{ name: "provider", label: "Provider", type: "select", value: current || messageProvider(),
      options: usable.map(([id]) => ({ value: id, label: routeName(id) })) }], "Send");
    return v && v.provider;
  };
  const redoActions = (m) => {
    if (m.status === "submitted") return null;
    const bits = [];
    if (m.role === "assistant" && m.status !== "generated") {
      bits.push(h("button", { type: "button", class: "linkish msave", onclick: () => redo(m, { provider: m.provider }, `Retrying with ${routeName(m.provider)}…`) }, icon("send", "sm"), "Retry"));
      bits.push(h("button", { type: "button", class: "linkish msave", onclick: async () => { const pv = await pickProvider("Retry this answer with…", m.provider); if (pv) redo(m, { provider: pv }, `Retrying with ${routeName(pv)}…`); } }, "Retry with…"));
    } else if (m.role === "assistant" && m.id === lastIds.asst) {
      bits.push(h("button", { type: "button", class: "linkish msave", title: "Ask again for a new answer (replaces this one)", onclick: async () => { const pv = await pickProvider("Regenerate this answer with…", m.provider); if (pv) redo(m, { provider: pv }, `Regenerating with ${routeName(pv)}…`); } }, icon("send", "sm"), "Regenerate"));
    } else if (m.role === "user" && m.id === lastIds.user) {
      bits.push(h("button", { type: "button", class: "linkish msave", title: "Change your message and send it again (replaces the answer)", onclick: async () => {
        const v = await dialog("Edit and resend", [{ name: "text", label: "Your message", type: "textarea", value: m.content, tall: true },
          { name: "provider", label: "Provider", type: "select", value: messageProvider(), options: usable.map(([id]) => ({ value: id, label: routeName(id) })) }], "Resend");
        if (v && v.text && v.text.trim()) redo(m, { text: v.text, provider: v.provider }, `Resent to ${routeName(v.provider)}…`);
      } }, icon("note", "sm"), "Edit"));
      bits.push(h("button", { type: "button", class: "linkish msave", title: "Put this message in Build, where work runs in the project folder. Nothing starts until you press Start task.",
        onclick: () => { ssSet("aesop.draft.build." + pid, buildDraft(ssGet("aesop.draft.build." + pid), m.content)); setTab("agent");
          const n = (m.meta?.attachments || []).length;  // Builds read the project folder; uploads live in Studio's own data folder.
          if (n) banner(`Your message is in Build, but its ${n === 1 ? "attachment is" : n + " attachments are"} not. Put what the build needs in the project folder before you press Start task.`, "bad"); } }, icon("terminal", "sm"), "Build this"));
    }
    return bits.length ? bits : null;
  };
  function msgView(m) {
    const meta = m.meta || {}; const user = m.role === "user"; const r = S.routes[m.provider];
    const costBits = [];
    if (typeof meta.cost_usd === "number") costBits.push(fmtCost(meta.cost_usd));
    if (costBits.length && m.provider) costBits.push(routeName(m.provider));
    if (meta.model) costBits.push(meta.model);
    if (meta.usage && (meta.usage.input_tokens != null || meta.usage.output_tokens != null))
      costBits.push(`${Number(meta.usage.input_tokens || 0).toLocaleString()}→${Number(meta.usage.output_tokens || 0).toLocaleString()} tok`);
    let body;
    if (m.status === "submitted") {
      const st = S.streams[m.id] || (S.streams[m.id] = { offset: 0, text: "" });
      const stream = h("div", { class: "stream" });
      const lbl = h("div", { class: "stream-label" }, "Partial output received so far (not the final answer)");
      const waited = h("span", { class: "faint" });
      const wait = h("p", { class: "muted" }, meta.task_id
        ? "Waiting for the provider. API routes show partial text here as it arrives; CLI routes show the answer only when they finish."
        : "Waiting for the provider. The answer appears here when it finishes.");
      const upd = () => {
        const has = !!st.text; growText(stream, st.text); lbl.hidden = !has; wait.hidden = has;
        if (m.created) waited.textContent = `Submitted ${Math.max(0, Math.round(Date.now() / 1000 - m.created))}s ago`;
      };
      upd(); S.streamUpd[m.id] = upd;
      body = h("div", { class: "pending" }, waited, lbl, stream, wait);
    } else body = h("div", { class: "mbody" + (tone(m.status) === "bad" ? " err" : "") }, ...(user ? [m.content] : answerBody(m.content)));
    if (user && Array.isArray(meta.attachments) && meta.attachments.length) {
      const strip = h("div", { class: "mphotos" });
      body = h("div", {}, strip, body);
      const named = meta.attachments.map((aid) => atts.find((x) => x.id === aid)).filter(Boolean);
      if (named.length) strip.append(...named.slice(0, 12).map((x) => h("span", { class: "fchip ready", title: x.name }, icon("file", "sm"), h("span", { class: "t" }, x.name))),
        named.length > 12 ? h("span", { class: "faint" }, `+${named.length - 12} more files`) : null);
      for (const aid of meta.attachments) if (!atts.some((x) => x.id === aid)) photoURL(aid).then((u) => {
        if (!u) return;
        const stick = nearBottom();  // Photos arrive after the list is drawn and push the newest message down.
        strip.append(h("button", { type: "button", class: "mphoto", "aria-label": "Open photo", onclick: () => photoViewer(u, "Photo") }, h("img", { src: u, alt: "Attached photo" })));
        if (stick) toBottom();
      });
    }
    if (!user && Array.isArray(meta.files_cut) && meta.files_cut.length) {
      const few = meta.files_cut.slice(0, 5).join(", "), more = meta.files_cut.length - 5;
      body = h("div", {}, body, h("p", { class: "faint" }, `${routeName(m.provider)} did not get everything you attached: ${few}${more > 0 ? ` and ${more} more` : ""}.${["codex", "claude"].includes(m.provider) ? "" : " Codex and Claude Code have the most room."}`));
    }
    // Regenerate and Edit belong to the newest messages only, so they are redrawn without touching the text.
    const redoEl = h("span", { class: "mredo" }); let newest = null;
    redoUpd[m.id] = () => { const now = m.id === lastIds.user || m.id === lastIds.asst; if (now !== newest) { newest = now; redoEl.replaceChildren(...(redoActions(m) || [])); } };
    const copy = () => (m.status !== "submitted" && m.content ? copyBtn(() => m.content, user ? "message" : "answer") : null);
    const long = !user && (m.content || "").length > 1200 || (m.content || "").split("\n").length > 18;
    let save = null;
    if (m.role === "assistant" && m.status === "generated") {
      save = h("button", { type: "button", class: "linkish msave", "aria-label": "Save this answer to the project" }, icon("bookmark", "sm"), "Save");
      const key = ["aesop.save", S.profile, pid, m.id].join(".");
      const path = "/api/projects/" + pid + "/artifacts";
      const answer = { kind: "chat_answer", title: Array.from(m.content.slice(0, 120)).slice(0, 60).join(""), content: m.content, source_ref: m.id };
      const matches = a => a && a.id && a.project_id === pid && Object.keys(answer).every(k => a[k] === answer[k]);
      let pending = false;
      function setPending(on) {
        pending = on;
        save.lastChild.textContent = on ? "Check save" : "Save";
        save.setAttribute("aria-label", on ? "Check saved answer" : "Save this answer to the project");
        try { if (on) sessionStorage.setItem(key, "1"); else sessionStorage.removeItem(key); } catch { /* Current view still remembers. */ }
      }
      try { if (sessionStorage.getItem(key)) setPending(true); } catch { /* Tab storage unavailable. */ }
      save.onclick = async () => {
        if (save.disabled) return;
        save.disabled = true;
        let confirmed = false;
        try {
          const checking = pending;
          setPending(true);
          try {
            const a = checking ? (await api("GET", path)).find(matches) : await api("POST", path, answer);
            if (checking && !a) {  // The save never landed. Saving again is safe: the server keeps one copy.
              setPending(false);
              throw new Error("This answer was not saved. You can save it again.");
            }
            if (!matches(a)) throw new Error("Unconfirmed");
            confirmed = true;
            setPending(false);
            save.lastChild.textContent = "Saved";
            save.setAttribute("aria-label", "Answer saved");
            if (S.project?.id === pid && save.isConnected) {
              S.preview = a.id;
              banner("Saved to project.", "ok");
              if (S.itab === "preview") renderInspector();
            }
          } catch (e) {
            if (!checking && [400, 401, 403, 404, 422].includes(e.status)) setPending(false);
            if (S.project?.id === pid && save.isConnected)
              banner(pending ? "Save unconfirmed. Keep editing separately and use Check save before saving again." : e.message, "bad");
          }
        } finally { save.disabled = confirmed; }
      };
    }
    return h("article", { class: "msg " + m.role },
      h("div", { class: "mav", "aria-hidden": "true" }, user ? "You" : initials(routeName(m.provider) || "AI")),
      h("div", { class: "bubble" },
        h("div", { class: "mhead" },
          h("div", { class: "who" }, h("strong", {}, user ? "You" : routeName(m.provider) || "Assistant"), !user ? routeTag(r) : null,
            user && m.status === "saved" ? null : statePill(m.status), user ? h("span", { class: "mdot" }, "saved locally") : null),
          h("span", { class: "macts" }, copy(), save, redoEl,
            m.role === "assistant" && m.status === "generated" && URLS_IN(m.content).length ? h("button", { type: "button", class: "linkish msave", title: "Fetch the pages this answer cites into the research notebook", onclick: () => guard(() => addLinksAsSources(pid, m.content)) }, icon("link", "sm"), "Add links as sources") : null,
            m.role === "assistant" && m.status === "generated" ? h("button", { type: "button", class: "linkish msave", title: "Prefill a finding in the research notebook", onclick: () => saveAsFinding(pid, m.content) }, icon("note", "sm"), "Save as finding") : null)),
        body,
        h("div", { class: "mtime" }, fmtClock(m.created), meta.duration_s ? ` · ${meta.duration_s}s provider wait` : "", long ? copy() : null),
        costBits.length ? h("div", { class: "costline" }, icon("dollar", "sm"), costBits.join(" · ")) : null));
  }
  let fails = 0;
  async function drawMsgs() {
    let msgs;
    try { msgs = await api("GET", `/api/projects/${pid}/conversations/${cid}/messages`); handoffHint(msgs); }
    catch (e) {
      // A refresh failure never ends polling silently: report once, then retry with backoff while this chat is on screen.
      if (gen !== S.viewGen) return;
      fails++; clearInterval(S.poll);
      if (fails === 1) banner(`Could not refresh this conversation (${e.message}). Retrying…`, "bad");
      const t = setTimeout(() => { if (gen === S.viewGen && S.poll === t) drawMsgs(); }, Math.min(30000, 2000 * 2 ** Math.min(fails, 4)));
      S.poll = t;
      return;
    }
    if (gen !== S.viewGen) return;
    if (fails) { fails = 0; banner("Conversation refreshed.", "ok"); }
    const sig = msgs.map((m) => m.id + ":" + m.status).join("|");
    if (sig !== S.msgSig) {
      const stick = !S.msgSig || nearBottom();
      S.msgSig = sig;
      lastIds = { user: (msgs.filter((x) => x.role === "user").pop() || {}).id, asst: (msgs.filter((x) => x.role === "assistant").pop() || {}).id };
      if (msgs.length) { syncList(msgsEl, msgs.map((m) => [JSON.stringify(m), () => msgView(m)])); msgs.forEach((m) => redoUpd[m.id]()); }
      else msgsEl.replaceChildren(h("div", { class: "empty" }, h("div", { class: "eico" }, icon("sparkle")), h("div", { class: "et" }, h("strong", {}, "Ask your first question"),
        h("p", {}, "Your message is saved locally first, then sent with this project's context. Try one of these:"),
        h("div", { class: "suggest" }, ...SUGGESTIONS.map(([ic, s]) => h("button", { type: "button", onclick: () => { ta.value = s; ssSet(draftKey, s); grow(); ta.focus(); } }, icon(ic), h("span", {}, s)))))));
      if (stick) toBottom();
    }
    clearInterval(S.poll);
    const pending = msgs.filter((m) => m.status === "submitted");
    working = pending.length > 0; if (!working) stopping = false; paintSend();
    if (!pending.length) return;
    let ticks = 0, busy = false;
    const timer = setInterval(async () => {
      if (S.tab !== "chat" || S.global || gen !== S.viewGen || S.poll !== timer) { clearInterval(timer); return; }
      if (busy) return; busy = true;
      try {
        let refreshNow = ++ticks % 3 === 0;
        for (const m of pending) {
          const st = S.streams[m.id] || (S.streams[m.id] = { offset: 0, text: "" });
          const tid = m.meta && m.meta.task_id;
          if (tid) {
            try {
              const r = await api("GET", `/api/tasks/${tid}?offset=${st.offset}`);
              if (gen !== S.viewGen) return;
              st.offset = r.offset;
              // Only API routes stream the answer itself; CLI logs (prompt echo, banners) belong in the Terminal tab.
              if (r.output && r.stream_is_answer) { const stick = nearBottom(); st.text += r.output; if (stick) requestAnimationFrame(toBottom); }
              if (r.task && DONE.includes(r.task.state)) refreshNow = true;
            } catch { /* best-effort; message polling still resolves it */ }
          }
          if (S.streamUpd[m.id]) S.streamUpd[m.id]();
        }
        if (refreshNow && S.poll === timer) { clearInterval(timer); await drawMsgs(); }
      } finally { busy = false; }
    }, 1000);
    S.poll = timer;
  }
  drawMsgs();
}

// ---------- build (agent tasks) ----------
async function renderAgent(selected) {
  if (!S.project || S.global || S.tab !== "agent") return;
  const pid = S.project.id;
  const gen = ++S.viewGen;
  const tasks = await api("GET", `/api/projects/${pid}/tasks`);
  if (gen !== S.viewGen) return;
  let ack = { agent_ack: false, statement: "" };
  try { ack = await api("GET", `/api/projects/${pid}/agent-ack`); } catch (e) { ack = { agent_ack: false, statement: `Could not load the agent acknowledgement: ${e.message}` }; }
  if (gen !== S.viewGen) return;
  let ackOk = !!ack.agent_ack;
  let rv = { reviewers: [], builder: S.project.provider_default, max_rounds: 3 };
  try { rv = await api("GET", `/api/projects/${pid}/reviewers`); } catch { /* reviewing stays optional */ }
  if (gen !== S.viewGen) return;
  const rvKey = "aesop.build.reviewer." + pid;
  let rvPick = null; try { rvPick = localStorage.getItem(rvKey); } catch { /* optional */ }
  if (rvPick === null) rvPick = rv.reviewers.find((r) => r === "claude" || r === "codex") || rv.reviewers[0] || "";
  if (rvPick && !rv.reviewers.includes(rvPick)) rvPick = "";
  const rvSel = h("select", { id: "buildReviewer", class: "chat-prov", "aria-describedby": "buildReviewerHelp",
    onchange: (e) => { try { localStorage.setItem(rvKey, e.target.value); } catch { /* optional */ } } },
    h("option", { value: "" }, "No review"),
    ...rv.reviewers.map((r) => h("option", { value: r, selected: r === rvPick }, `${routeName(r)} reviews it`)));
  const rvRow = h("div", { class: "row rv-row" }, h("label", { for: "buildReviewer", class: "faint" }, "Second opinion"), rvSel,
    h("span", { class: "faint", id: "buildReviewerHelp" }, `When the build finishes, Studio runs the project's tests on this PC (15-minute limit, no keys in the environment), then another AI reviews the change and the results (read-only). Fixes go back only when you say so; at most ${rv.max_rounds} rounds.`));
  const blockNote = h("div");
  const draftKey = "aesop.draft.build." + pid;
  const ta = h("textarea", { "aria-label": "Agent task", placeholder: "Describe a bounded coding task to run inside the project folder…" });
  endDictation(); // a box being replaced saves its last words before the draft is read
  ta.value = ssGet(draftKey) || "";
  ta.addEventListener("input", () => ssSet(draftKey, ta.value));
  const dict = dictation(ta);
  let starting = false;
  const start = async () => {
    if (starting) return;
    await dict.finish();
    if (starting || !ta.isConnected) return;
    const raw = ta.value; if (!raw.trim()) { ta.focus(); return; }
    starting = true; startBtn.disabled = true; startBtn.setAttribute("aria-busy", "true");
    try {
      const t = await api("POST", `/api/projects/${pid}/tasks`, { prompt: raw, reviewer: rvSel.value || null });
      if (ta.value === raw) ssSet(draftKey, "");
      banner(`Task ${t.id} ${t.state}.`, t.state === "BLOCKED_OWNER" ? "bad" : "ok");
      if (t.state === "BLOCKED_OWNER" && /awaiting repair review/i.test(t.error || "")) {
        blockNote.replaceChildren(h("div", { class: "note bad", role: "alert" }, icon("alert"), h("div", { class: "section" }, h("span", {}, t.error),
          h("div", {}, h("button", { type: "button", class: "linkish", onclick: () => openGlobal("evidence") }, icon("evidence", "sm"), "Review the open repair in Evidence")))));
        return;
      }
      if (S.project && S.project.id === pid) { S.taskSel = t.id; refresh("agent", t.id); }
    } catch (e) { banner(e.message, "bad"); }
    finally { starting = false; startBtn.disabled = !ackOk; startBtn.removeAttribute("aria-busy"); }
  };
  const startBtn = btn("Start task", start, "primary", "terminal");
  startBtn.disabled = !ackOk;
  let ackBox = null;
  if (!ackOk) {
    const cb = h("input", { type: "checkbox", id: "agentAck", "aria-describedby": "agentAckText" });
    cb.onchange = () => guard(async () => {
      const want = cb.checked; cb.disabled = true;
      try {
        const r = await api("POST", `/api/projects/${pid}/agent-ack`, { ack: want });
        ackOk = r && typeof r.agent_ack === "boolean" ? r.agent_ack : want; cb.checked = ackOk; startBtn.disabled = !ackOk;
        banner(ackOk ? "Acknowledged. Agent tasks can run in this project." : "Acknowledgement withdrawn.", ackOk ? "ok" : "");
      } catch (e) { cb.checked = ackOk; throw e; } finally { cb.disabled = false; }
    });
    ackBox = h("div", { class: "note" }, icon("shield"), h("div", { class: "section" }, h("p", { id: "agentAckText" }, ack.statement || "Agent tasks run a provider CLI that can change files in this project folder."),
      h("label", { class: "rt-ack", for: "agentAck" }, cb, h("span", {}, "I understand")), h("p", { class: "faint" }, "Start task stays disabled until this is ticked.")));
  }
  ta.addEventListener("keydown", (e) => { if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) { e.preventDefault(); start(); } });
  const detail = h("div", { class: "section" });
  const listEl = h("div", { class: "tasklist" });
  const pickTask = (id) => {
    S.taskSel = id; setActivity(`Task ${id}`);
    listEl.querySelectorAll(".task").forEach((b) => b.setAttribute("aria-current", b.dataset.id === id ? "true" : "false"));
    showTask(id, detail, (other) => { if (S.project && S.project.id === pid) { S.taskSel = other; refresh("agent", other); } }, rv);
    if (inspectorVisible() && !["terminal", "changes", "plan"].includes(S.itab)) setItab("terminal");
    if (inspectorVisible()) renderInspector();
  };
  listEl.append(...tasks.map((t) => h("button", { class: "task", type: "button", "data-id": t.id, "aria-current": "false", onclick: () => pickTask(t.id) },
    h("span", { class: "dot " + tone(t.state) }),
    h("span", {}, h("span", { class: "tp" }, t.prompt.slice(0, 160)),
      h("span", { class: "tm" }, statePill(t.state), h("span", {}, routeName(t.provider)), h("span", {}, fmtClock(t.started || t.created)))))));
  $("view").replaceChildren(
    h("div", { class: "composer" }, h("div", { class: "card-head" }, h("div", { class: "ttl" }, icon("terminal"), h("h2", {}, "Run an agent task")), h("span", { id: "buildRouteTag" })),
      h("p", { class: "muted", id: "buildRouteDesc" }), ackBox, ta, dict.line, rv.reviewers.length ? rvRow : null, blockNote,
      h("div", { class: "cfoot" }, h("span", { class: "hint" }, h("kbd", {}, "Ctrl"), h("kbd", {}, "Enter"), " start"), h("div", { class: "row" }, dict.button, startBtn))),
    tasks.length ? h("div", { class: "grid2" }, section("Recent tasks", `${tasks.length} shown`, listEl), detail)
      : empty("terminal", "No agent tasks yet", "Describe a bounded task above. Each run records its state, output, exit code and changed files."));
  refreshRouteLabels();
  autosize(ta);
  if (tasks.length) {
    detail.append(empty("terminal", "Select a task", "Its state, facts and actions appear here; live output and changed files open in the inspector."));
    const sel = selected || (S.taskSel && tasks.some((t) => t.id === S.taskSel) ? S.taskSel : null);
    if (sel) pickTask(sel);
  }
}
// Built once and updated in place, so polling never destroys the control that has keyboard focus.
function showTask(tid, el, openTask, rv) {
  const title = h("h3", {}, `Task ${tid}`); const pill = h("span");
  const cancelBtn = abtn("Cancel", () => guard(async () => { const c = await api("POST", `/api/tasks/${tid}/cancel`); banner(c.note, ""); }), "danger sm", "stop");
  const saveBtn = abtn("Save result", () => guard(async () => { const a = await api("POST", `/api/tasks/${tid}/save`); S.preview = a && a.id; banner("Task result saved to project.", "ok"); }), "sm", "bookmark");
  const copyResult = copyBtn(() => arenaParseCheckpoint(W.tid === tid && W.task).result || (W.tid === tid ? W.text : ""), "result", { label: "Copy result", cls: "btn sm" });
  const contBtn = abtn("Continue", async () => {
    try { const t = await api("POST", `/api/tasks/${tid}/continue`); banner(`Continued as task ${t.id}.`, "ok"); openTask(t.id); }
    catch (e) { banner(e.message, "bad"); }
  }, "primary sm", "send");
  contBtn.title = "Finish this build from the files as they are now"; contBtn.hidden = true;
  const contLine = h("p", { hidden: true });
  cancelBtn.hidden = true; saveBtn.hidden = true; copyResult.hidden = true;
  const fProv = h("b"), fCwd = h("b"), fStart = h("b"), fEnd = h("b"), fExit = h("b");
  const exitSpan = h("span", {}, "exit ", fExit);
  const facts = h("div", { class: "facts" }, h("span", {}, "Provider ", fProv), h("span", {}, "cwd ", fCwd), h("span", {}, "started ", fStart), h("span", {}, "ended ", fEnd), exitSpan);
  const loading = h("p", { class: "faint" }, "Loading task record…");
  const errBox = h("div"); const chLine = h("p", { class: "muted" });
  const views = h("div", { class: "row" }, h("button", { type: "button", class: "linkish", onclick: (e) => openInspector("terminal", e.currentTarget) }, icon("terminal", "sm"), "View output"),
    h("button", { type: "button", class: "linkish", onclick: (e) => openInspector("changes", e.currentTarget) }, icon("diff", "sm"), "View changes"));
  facts.hidden = true; chLine.hidden = true;
  const review = h("section", { class: "rvbox", "aria-label": "Review", "aria-live": "polite" });
  el.replaceChildren(h("div", { class: "card" }, h("div", { class: "card-head" }, h("div", { class: "ttl" }, title, pill), h("div", { class: "row" }, contBtn, cancelBtn, copyResult, saveBtn)),
    h("div", { class: "section" }, loading, facts, errBox, contLine, chLine, views)), review);
  reviewPanel(tid, review, openTask, rv);
  let wasDone = null; let errSig = null; let pillState = null;
  const upd = () => {
    const mine = W.tid === tid; const t = mine ? W.task : null;
    const sig = `${mine ? wErrKey() : ""}|${t && t.error ? t.error : ""}`;
    if (sig !== errSig) { errSig = sig; errBox.replaceChildren(...(mine && W.err ? [wErrNote()] : []), ...(t && t.error ? [h("div", { class: "note bad" }, icon("alert"), h("span", {}, t.error))] : [])); }
    if (!t) { loading.hidden = !!(mine && W.err); return; }
    loading.hidden = true; facts.hidden = false;
    const done = DONE.includes(t.state);
    title.textContent = `Task ${t.id}`;
    const went = arenaParseCheckpoint(t).continued_as;
    contBtn.hidden = !!went || !(t.state === "INTERRUPTED" || (t.state === "FAILED" && t.started));
    if (went && contLine.hidden) { contLine.hidden = false; contLine.replaceChildren(h("button", { type: "button", class: "linkish", onclick: () => openTask(went) }, `Continued as task ${went} →`)); }
    if (pillState !== t.state) { pillState = t.state; pill.replaceChildren(statePill(t.state)); }
    fProv.textContent = routeName(t.provider); fCwd.textContent = t.cwd || "—"; fStart.textContent = fmtTime(t.started); fEnd.textContent = fmtTime(t.ended);
    const hasExit = t.exit_code !== null && t.exit_code !== undefined; exitSpan.hidden = !hasExit; if (hasExit) fExit.textContent = String(t.exit_code);
    let ch = null; try { ch = t.changed_files ? JSON.parse(t.changed_files) : null; } catch { ch = null; }
    chLine.hidden = !ch; if (ch) chLine.textContent = `Changed files — added: ${(ch.added || []).length}, modified: ${(ch.modified || []).length}, removed: ${(ch.removed || []).length}.`;
    if (wasDone !== done) {
      const hadFocus = document.activeElement === cancelBtn;
      cancelBtn.hidden = done; saveBtn.hidden = copyResult.hidden = !done; wasDone = done;
      if (hadFocus && done) saveBtn.focus();
    }
  };
  W.hooks.build = (c) => { if (S.tab === "agent" && !S.global && el.isConnected) upd(c); };
  watchTask(tid); upd();
}

// ---------- build + review (two AIs working together; the owner decides every next step) ----------
const RV_LABEL = { approve: ["Approved", "ok"], changes: ["Changes requested", "warn"], unclear: ["Review not structured", "info"] };
const UNSURE_LABEL = { approve: ["Nothing found, not confirmed", "info"], changes: ["Possible problems, not confirmed", "info"] };  // a small model's opinion is no verdict
const reviewLabel = (r) => (r.often_wrong && UNSURE_LABEL[r.verdict]) || RV_LABEL[r.verdict] || RV_LABEL.unclear;
function reviewPanel(tid, box, openTask, rv) {
  let timer = null; let sig = "";
  const stop = () => { clearTimeout(timer); timer = null; };
  const tick = async () => {
    if (!box.isConnected) return stop();
    let r; try { r = await api("GET", `/api/tasks/${tid}/review`); } catch { timer = setTimeout(tick, 5000); return; }
    let t = null; try { t = (await api("GET", `/api/tasks/${tid}`)).task; } catch { /* shown without task state */ }
    const s2 = JSON.stringify([r, t && t.state]);
    if (s2 !== sig) { sig = s2; draw(r, t); }
    if (["WAITING_FOR_BUILD", "REVIEWING"].includes(r.state) || ["WAITING", "RUNNING"].includes((r.tests || {}).state)) timer = setTimeout(tick, 3000);
  };
  const reviewerPick = (cur) => {
    const sel = h("select", { class: "chat-prov", "aria-label": "Reviewer" }, ...((rv && rv.reviewers) || []).map((x) => h("option", { value: x, selected: x === cur }, routeName(x))));
    return sel;
  };
  const again = (sel, label) => abtn(label || "Review", async () => {
    try { await api("POST", `/api/tasks/${tid}/review`, { reviewer: sel.value }); banner(`${routeName(sel.value)} will review this change.`, "ok"); sig = ""; tick(); }
    catch (e) { banner(e.message, "bad"); }
  }, "sm", "eye");
  const put = (...kids) => box.replaceChildren(...kids.filter(Boolean)); // DOM would print a skipped piece as "null"
  const testsView = (r, t) => {
    const x = r.tests; if (!x) return null;
    const ok = x.state === "PASSED", bad = x.state === "FAILED" || x.state === "ERROR";
    const line = x.state === "WAITING" ? (t && t.state === "COMPLETED" ? "Tests: starting…" : "Tests run here when the build finishes.")
      : x.state === "RUNNING" ? "Tests: running on this PC…"
      : x.state === "NO_TESTS" ? "Tests: none found in this project." : x.state === "SKIPPED" ? `Tests: skipped (${x.note}).`
      : x.state === "STOPPED" ? "Tests: stopped by you."
      : x.state === "ERROR" ? `Tests: could not run — ${x.note}` : `Tests ${ok ? "passed" : "failed"}: ${x.summary} (${x.label}, ${x.duration_s}s)`;
    const again = t && t.state === "COMPLETED" && !["WAITING", "RUNNING"].includes(x.state)
      ? abtn("Run tests again", async () => { await api("POST", `/api/tasks/${tid}/tests`); sig = ""; setTimeout(tick, 800); }, "ghost sm", "terminal")
      : x.state === "RUNNING" ? abtn("Stop tests", async () => {
        try { await api("POST", `/api/tasks/${tid}/tests/stop`); sig = ""; setTimeout(tick, 800); } catch (e) { banner(e.message, "bad"); }
      }, "ghost sm", "x") : null;
    return h("div", { class: "rvtests " + (ok ? "ok" : bad ? "bad" : "") },
      h("div", { class: "row" }, icon(ok ? "check" : bad ? "alert" : "terminal", "sm"), h("span", {}, line), again),
      x.output ? h("details", {}, h("summary", {}, "Test output"), h("pre", { class: "out" }, x.output)) : null);
  };
  const earlier = (r) => (r.earlier || []).length ? h("details", {}, h("summary", {}, `Earlier reviews (${r.earlier.length})`),
    h("ul", {}, ...r.earlier.slice().reverse().map((x) => h("li", { class: "faint" },
      `${routeName(x.reviewer)}${x.ended ? ", " + new Date(x.ended * 1000).toLocaleString() : ""}: `
      + [x.state === "DONE" ? (x.note ? "Review incomplete" : reviewLabel(x)[0]) : x.state === "BLOCKED" ? "Not sent" : x.state === "SKIPPED" ? "Skipped" : "Failed", x.note || x.summary].filter(Boolean).join(". "))))) : null;
  const draw = (r, t) => {
    const who = r.reviewer ? routeName(r.reviewer) : "The reviewer";
    const head = h("div", { class: "rvhead" }, icon("users"), h("h4", {}, "Second opinion"), r.round > 1 ? h("span", { class: "faint" }, `round ${r.round} of ${(rv && rv.max_rounds) || 3}`) : null);
    const done = t && ["COMPLETED", "FAILED", "CANCELLED", "INTERRUPTED", "BLOCKED_OWNER", "EFFECT_UNKNOWN"].includes(t.state);
    const tv = testsView(r, t);
    if (r.state === "NONE" || r.state === "NO_REVIEW") {
      const canAsk = t && t.state === "COMPLETED" && rv && rv.reviewers.length;
      if (!canAsk && !tv) { box.replaceChildren(); box.hidden = true; return; }
      const sel = canAsk ? reviewerPick(rv.reviewers[0]) : null;
      box.hidden = false;
      put(h("div", { class: "rvhead" }, icon("users"), h("h4", {}, "Checks")), tv,
        canAsk ? h("p", { class: "muted" }, "No review yet. Ask another AI to check this change (read-only):") : null, canAsk ? h("div", { class: "row" }, sel, again(sel)) : null);
      return;
    }
    box.hidden = false;
    if (r.state === "WAITING_FOR_BUILD") { put(head, tv, h("p", { class: "muted" }, done ? `${who} is about to review…` : `${who} reviews the change as soon as the build finishes.`)); return; }
    if (r.state === "REVIEWING") {
      const where = r.parts > 1 ? (r.parts_done < r.parts ? ` Part ${r.parts_done + 1} of ${r.parts}.` : " Last look at the whole change.") : "";
      put(head, tv, h("p", { class: "muted" }, `${who} is reviewing the change (${r.change_kind || "changes"}, ${Number(r.change_chars || 0).toLocaleString()} chars)…${where}`),
        h("div", { class: "row" }, abtn("Stop review", async () => {
          try { await api("POST", `/api/tasks/${tid}/review/stop`); sig = ""; setTimeout(tick, 800); } catch (e) { banner(e.message, "bad"); }
        }, "ghost sm", "x")));
      return;
    }
    const goOn = () => abtn("Continue review", async () => {
      try { await api("POST", `/api/tasks/${tid}/review`, { continue: true }); sig = ""; tick(); } catch (e) { banner(e.message, "bad"); }
    }, "sm", "eye");
    if (r.state !== "DONE") {
      const sel = reviewerPick(r.reviewer);
      const fix = r.state === "BLOCKED" ? abtn(`Allow files to ${who}`, async () => {
        const pol = { ...(S.project.transfer_policy || {}), [r.reviewer]: true };
        const up = await api("PATCH", `/api/projects/${S.project.id}`, { transfer_policy: pol });
        S.project = { ...S.project, ...up, transfer_policy: up.transfer_policy || pol };
        await api("POST", `/api/tasks/${tid}/review`, { reviewer: r.reviewer }); sig = ""; tick();
      }, "sm") : null;
      put(head, tv, h("div", { class: "note " + (r.state === "SKIPPED" ? "" : "bad") }, icon(r.state === "SKIPPED" ? "info" : "alert"), h("span", {}, r.note || r.state.toLowerCase())),
        h("div", { class: "row" }, fix, r.can_continue ? goOn() : null, r.state !== "SKIPPED" ? sel : null, r.state !== "SKIPPED" ? again(sel, "Review again") : null), earlier(r));
      return;
    }
    const partial = r.verdict === "unclear" && (r.note || (r.left_out || []).length);
    const [lbl, tone_] = partial ? ["Review incomplete", "warn"] : reviewLabel(r);
    const checks = (r.issues || []).map((it, n) => {
      const cb = h("input", { type: "checkbox", id: `rvi-${tid}-${n}` }); cb.checked = it.picked ?? it.severity !== "low";
      return { cb, li: h("li", { class: "rvissue sev-" + it.severity }, h("label", { for: `rvi-${tid}-${n}` }, cb,
        h("span", { class: "rvsev" }, it.severity),
        h("span", {}, h("strong", {}, `${it.file || "general"}${it.line ? ":" + it.line : ""} `), it.problem, it.fix ? h("span", { class: "faint" }, ` — fix: ${it.fix}`) : null,
          it.shown === false ? h("span", { class: "faint" }, it.removed ? " (about a line that this change removed, so not ticked)" : " (not tied to a line of the change, so not ticked)") : null))) };
    });
    const note = h("textarea", { rows: "2", placeholder: "Anything to add for the builder (optional)", "aria-label": "Note for the builder" });
    const builder = t ? routeName(t.provider) : "the builder";
    const last = r.round >= ((rv && rv.max_rounds) || 3);
    const sendBtn = abtn(`Send fixes to ${builder}`, async () => {
      const picked = checks.map((c, n) => (c.cb.checked ? n : -1)).filter((n) => n >= 0);
      try { const out = await api("POST", `/api/tasks/${tid}/fixes`, { issues: picked, note: note.value });
        banner(`Sent ${picked.length} issue${picked.length === 1 ? "" : "s"} to ${builder} as task ${out.task.id}.`, "ok"); openTask(out.task.id); }
      catch (e) { banner(e.message, "bad"); }
    }, "primary sm", "send");
    const acceptBtn = abtn(r.accepted_at ? "Accepted" : "Accept", async () => {
      try { await api("POST", `/api/tasks/${tid}/accept`); sig = ""; tick(); } catch (e) { banner(e.message, "bad"); }
    }, "sm", "check");
    acceptBtn.disabled = !!r.accepted_at;
    const resel = r.accepted_at ? null : reviewerPick(r.reviewer);
    const some = (l) => l.slice(0, 8).join(", ") + (l.length > 8 ? ` and ${l.length - 8} more` : "");
    const gaps = [
      r.often_wrong ? `${who} is a small model on this PC and is often wrong about code. Treat its findings as questions, not facts: none is ticked, so tick only what you have checked, or ask another reviewer too.` : "",
      r.note ? `This review is not finished: ${who} did ${r.parts_done} of ${r.parts} parts${r.parts > 1 && r.parts_done === r.parts ? ", but not the last look at the whole change" : ""}. Reason: ${r.note}. Finished parts are kept.` : "",
      (r.left_out || []).length ? `Studio could not give these files to ${who}, so check them yourself: ${some(r.left_out)}.` : "",
      r.task_cut ? `Your task is ${r.task_cut[1].toLocaleString()} characters long, and ${who} could only be shown the first ${r.task_cut[0].toLocaleString()}.` : "",
      (r.named_only || []).length ? `Named to the reviewer without their contents: ${some(r.named_only)}.` : ""].filter(Boolean);
    const said = `What ${who} wrote, not confirmed`;
    const reviewText = () => [`${lbl} by ${who}`, r.often_wrong && r.summary ? `${said}: ${r.summary}` : r.summary, ...gaps, ...(r.issues || []).map((it) => `- [${it.severity}] ${it.file || "general"}${it.line ? ":" + it.line : ""}: ${it.problem}${it.fix ? ` Fix: ${it.fix}` : ""}`)].filter(Boolean).join("\n");
    const summary = h("div", {}, ...String(r.summary || "").split("\n").filter(Boolean).map((l) => h("p", {}, l)));
    put(head, tv,
      h("div", { class: "rvverdict" }, h("span", { class: "pill " + tone_ }, lbl), h("span", { class: "faint" }, `by ${who}`), copyBtn(reviewText, "review")),
      r.often_wrong ? null : summary,
      ...gaps.map((g) => h("p", { class: "faint" }, g)),
      r.often_wrong && r.summary ? h("details", {}, h("summary", {}, said), summary) : null,
      checks.length ? h("ul", { class: "rvissues" }, ...checks.map((c) => c.li)) : h("p", { class: "muted" }, "No issues listed."),
      r.fix_task ? h("p", {}, h("button", { type: "button", class: "linkish", onclick: () => openTask(r.fix_task) }, `Fixes sent as task ${r.fix_task} →`)) : null,
      !r.fix_task && !last && r.verdict !== "approve" ? note : null,
      h("div", { class: "row" }, !r.fix_task && !last && (checks.length || r.verdict !== "approve") ? sendBtn : null, r.can_continue && !r.accepted_at ? goOn() : null, acceptBtn, resel, resel ? again(resel, "Review again") : null,
        r.saved ? h("span", { class: "faint" }, r.saved.state === "SAVED"
          ? `Saved ${r.saved.files} file${r.saved.files === 1 ? "" : "s"} on this PC, branch ${r.saved.branch} (${r.saved.commit.slice(0, 7)}). Nothing was uploaded.` : `Accepted: ${r.saved.note}.`) : null,
        last && !r.fix_task && !r.accepted_at ? h("span", { class: "faint" }, "Last automatic round reached: review it yourself before going on.") : null), earlier(r));
  };
  tick();
}

// ---------- model-assisted proposals (derivations) ----------
// One derivation per kind per project. State lives outside the view so a running request keeps honest progress across re-renders.
const DERIV = {}; // `${pid}:${kind}` -> { id, pid, route, started, status, data, err, timer, onDone }
let dTick = null;
const dkey = (kind) => `${S.project ? S.project.id : "_"}:${kind}`;
const dRunning = (st) => st && (st.status === "RUNNING" || st.status === "STARTING");
function dTicker() {
  if (dTick) return;
  dTick = setInterval(() => {
    document.querySelectorAll("[data-started]").forEach((e) => { e.textContent = `${Math.max(0, Math.round((Date.now() - Number(e.dataset.started)) / 1000))}s`; });
    if (!Object.values(DERIV).some(dRunning)) { clearInterval(dTick); dTick = null; }
  }, 1000);
}
function dSummary(st) {
  const d = st.data || {}; const r = d.result || {};
  if (st.status === "DONE") {
    const c = (r.created || []).length; const rj = r.rejected || [];
    return `${c} proposed, ${rj.length} rejected${rj.length ? ` (${rj.map((x) => x.why).filter(Boolean).join("; ")})` : ""}.`;
  }
  return `Failed: ${r.note || st.err || (d.task_state ? `task ended ${d.task_state}` : "no detail returned")}`;
}
function dItemText(item) {
  if (item == null) return "";
  if (typeof item === "string") return item;
  return item.claim || item.content || item.text || JSON.stringify(item);
}
function dView(kind) {
  const key = dkey(kind); const st = DERIV[key]; if (!st) return [];
  const name = routeName(st.route) || "the provider";
  const dismiss = h("button", { type: "button", class: "linkish", onclick: () => { delete DERIV[key]; dRefresh(kind); } }, "Dismiss");
  if (dRunning(st)) {
    dTicker();
    return [h("div", { class: "note info" }, icon("clock"), h("span", {}, `Waiting for ${name}… `, h("span", { "data-started": String(st.started) }, `${Math.round((Date.now() - st.started) / 1000)}s`),
      kind === "findings" ? " · proposals appear below for your review" : " · proposals appear in Memory for your review"))];
  }
  if (st.status === "ERROR") return [h("div", { class: "note bad" }, icon("alert"), h("div", {}, h("span", {}, st.err), h("div", {}, dismiss)))];
  const r = (st.data && st.data.result) || {};
  const done = st.status === "DONE";
  return [h("div", { class: "note " + (done ? "info" : "bad") }, icon(done ? "info" : "alert"), h("div", { class: "section" },
    h("strong", {}, done ? `${(r.created || []).length} proposed, ${(r.rejected || []).length} rejected` : dSummary(st)),
    done && (r.rejected || []).length ? h("ul", {}, ...(r.rejected || []).map((x) => h("li", {}, `${dItemText(x.item).slice(0, 140)}${x.item ? " — " : ""}${x.why || "no reason given"}`))) : null,
    done && r.note ? h("p", {}, r.note) : null,
    h("div", { class: "row" }, done && kind === "summary" ? h("button", { type: "button", class: "linkish", onclick: () => setTab("memory") }, icon("layers", "sm"), "Review in Memory") : null, dismiss)))];
}
function dRefresh(kind) { document.querySelectorAll(`[data-deriv="${kind}"]`).forEach((el) => el.replaceChildren(...dView(kind))); }
function dPoll(key, kind) {
  const st = DERIV[key]; if (!st || st.status !== "RUNNING" || !st.id) return;
  clearTimeout(st.timer);
  st.timer = setTimeout(async () => {
    try { const d = await api("GET", `/api/derivations/${st.id}`); st.data = d; st.status = d.status; st.route = d.route || st.route; } catch { /* transient; retry */ }
    if (st.status === "RUNNING") dPoll(key, kind);
    else {
      banner(`${routeName(st.route)}: ${dSummary(st)}`, st.status === "DONE" ? "" : "bad");
      if (S.project && S.project.id === st.pid && st.onDone) st.onDone();
    }
    dRefresh(kind);
  }, 1500);
}
async function startDerivation(kind, path, body, onDone) {
  const key = dkey(kind);
  if (dRunning(DERIV[key])) return;
  const st = DERIV[key] = { id: null, pid: S.project.id, route: S.project.provider_default, started: Date.now(), status: "STARTING", data: null, err: "", timer: null, onDone };
  dRefresh(kind);
  try {
    const d = await api("POST", path, body);
    st.id = d.id; st.data = d; st.route = d.route || st.route; st.status = d.status || "RUNNING";
    banner(`Sent one request to ${routeName(st.route)}. Results arrive as proposals for your review.`);
    if (st.status === "RUNNING") dPoll(key, kind); else if (onDone) onDone();
  } catch (e) { st.status = "ERROR"; st.err = e.message; banner(e.message, "bad"); }
  dRefresh(kind);
  if (onDone && st.status === "ERROR") onDone();
}
async function decide(path, label, after) {
  await guard(async () => { const r = await api("POST", path); banner(`${label}${r && r.status ? ` (status: ${r.status})` : ""}.`, "ok"); after(); });
}

// ---------- research ----------
// A labelled form control: the label stays visible while the user types (placeholders are only hints).
function field(id, label, ctrl, help) {
  ctrl.id = id;
  return h("div", { class: "field" }, h("label", { for: id }, label), ctrl, help ? h("p", { class: "faint" }, help) : null);
}
// Bind a control to a sessionStorage draft so refreshes after other actions never wipe what the user typed.
function keepDraft(ctrl, key) {
  const v = ssGet(key); if (v !== null && v !== undefined) ctrl.value = v;
  ctrl.addEventListener(ctrl.tagName === "SELECT" ? "change" : "input", () => ssSet(key, ctrl.value));
  return ctrl;
}
// ---------- research notebook (a panel inside Chat; the separate Research tab was retired) ----------
const researchKey = (pid) => "aesop.chat.research." + pid;
const researchOpen = (pid) => { try { return localStorage.getItem(researchKey(pid)) === "1"; } catch { return false; } };
function setResearchOpen(pid, on) { try { localStorage.setItem(researchKey(pid), on ? "1" : "0"); } catch { /* optional */ } }
async function openResearch(focus) {
  if (!S.project) return;
  setResearchOpen(S.project.id, true);
  if (S.tab !== "chat" || S.global) await setTab("chat"); else { const el = $("researchPanel"); if (el) { el.hidden = false; await researchPanel(el, S.project.id); } }
  const el = $("researchPanel"); if (el) { el.scrollIntoView({ block: "start" }); const f = focus && el.querySelector(focus); if (f) f.focus(); }
}
async function researchPanel(el, pid) {
  const gen = (el._gen = (el._gen || 0) + 1);
  const live = () => el._gen === gen && el.isConnected && S.project && S.project.id === pid;
  const nb = await api("GET", `/api/projects/${pid}/notebook`);
  if (!live()) return;
  const atts = await api("GET", `/api/projects/${pid}/attachments`);
  if (!live()) return;
  const again = () => researchPanel(el, pid);
  const dk = (k) => `aesop.draft.nb.${pid}.${k}`;
  const url = keepDraft(h("input", { type: "url", placeholder: "https://…", class: "grow" }), dk("url"));
  const attSel = h("select", { class: "grow" }, h("option", { value: "" }, "— choose a project file —"), ...atts.map((a) => h("option", { value: a.id }, a.name)));
  keepDraft(attSel, dk("att"));
  const srcSel = h("select", { class: "grow" }, h("option", { value: "" }, "— no source (unsupported) —"), ...nb.sources.map((s, i) => h("option", { value: s.id }, `[${i + 1}] ${s.title.slice(0, 60)}`)));
  keepDraft(srcSel, dk("src"));
  const claim = keepDraft(h("textarea", { placeholder: "What does the source support?" }), dk("claim"));
  const loc = keepDraft(h("input", { placeholder: "section, page, line or quote" }), dk("loc"));
  const lim = keepDraft(h("input", { placeholder: "e.g. small sample, single vendor" }), dk("lim"));
  const q = h("input", { type: "search", placeholder: "Search this project… (Enter)", "aria-label": "Search project", class: "grow" });
  const results = h("div", { class: "section" });
  q.addEventListener("keydown", (e) => { if (e.key === "Enter") guard(async () => { const r = await api("GET", `/api/projects/${pid}/search?q=${encodeURIComponent(q.value)}`); if (!live()) return; results.replaceChildren(...(r.length ? r.map((x) => h("div", { class: "card" }, h("div", { class: "row" }, statePill(x.type), h("strong", {}, x.title)), h("pre", { class: "out" }, x.snippet))) : [empty("search", "No matches", "Nothing in this project matched that search.")])); }); });
  const srcNo = (id) => { const i = nb.sources.findIndex((s) => s.id === id); return i >= 0 ? `[${i + 1}]` : "—"; };
  const srcTitle = (id) => { const s = nb.sources.find((x) => x.id === id); return s ? s.title : ""; };

  // draft findings (model-assisted; results are proposals only)
  const picks = h("div", { class: "picks", role: "group", "aria-label": "Sources to draft findings from (up to 8)" }, ...nb.sources.map((s, i) => {
    const ok = s.status === "read"; const id = "dsrc-" + s.id;
    const cb = h("input", { type: "checkbox", id, value: s.id, disabled: !ok, onchange: (e) => { if (e.target.checked && picks.querySelectorAll("input:checked").length > 8) { e.target.checked = false; banner("Up to 8 sources per request."); } } });
    return h("label", { class: "pickrow" + (ok ? "" : " off"), for: id }, cb, h("span", { class: "pt" }, `[${i + 1}] ${s.title}`), ok ? null : statePill(s.status));
  }));
  const running = dRunning(DERIV[dkey("findings")]);
  const draftBtn = abtn("Draft findings", async () => {
    const ids = [...picks.querySelectorAll("input:checked")].map((x) => x.value);
    if (!ids.length) { banner("Choose at least one read source to draft from.", "bad"); return; }
    await startDerivation("findings", `/api/projects/${pid}/notebook/draft-findings`, { source_ids: ids }, () => { if (S.project && S.project.id === pid) again(); });
  }, "", "sparkle");
  if (running || !S.project.provider_default) draftBtn.disabled = true;
  const draftCard = h("div", { class: "card" }, h("div", { class: "card-head" }, h("div", { class: "ttl" }, icon("sparkle"), h("h2", {}, "Draft findings from sources")),
    h("span", { class: "muted", id: "draftRoute" })),
    h("p", { class: "muted" }, "A model proposes findings with locators from the sources you tick. Nothing is added to Findings until you accept it. Only sources with status “read” can be used."),
    nb.sources.length ? picks : h("p", { class: "muted" }, "Add a source first."),
    h("div", { class: "row end" }, draftBtn),
    h("div", { "data-deriv": "findings", class: "section" }, ...dView("findings")));

  const proposed = nb.findings.filter((f) => f.status === "proposed");
  const rejected = nb.findings.filter((f) => f.status === "rejected");
  const kept = nb.findings.filter((f) => f.status !== "proposed" && f.status !== "rejected");
  const after = () => again();
  const propCard = (f) => h("div", { class: "card prop" }, h("div", { class: "row" }, statePill(f.status), h("span", { class: "tag" }, `source ${srcNo(f.source_id)}`), srcTitle(f.source_id) ? h("span", { class: "faint" }, srcTitle(f.source_id)) : null),
    h("p", { class: "content" }, f.claim),
    h("div", { class: "facts" }, h("span", {}, "Locator ", h("b", {}, f.locator || "—")), h("span", {}, "Limitation ", h("b", {}, f.limitation || "—"))),
    f.status === "proposed" ? h("div", { class: "acts" },
      abtn("Accept", () => decide(`/api/projects/${pid}/notebook/findings/${f.id}/accept`, "Finding accepted", after), "sm", "check"),
      abtn("Reject", () => decide(`/api/projects/${pid}/notebook/findings/${f.id}/reject`, "Proposal rejected", after), "ghost sm", "x")) : null);

  const fetchBtn = abtn("Fetch public page", () => guard(async () => {
    banner("Fetching (public addresses only)…");
    const s = await api("POST", `/api/projects/${pid}/notebook/sources`, { url: url.value });
    ssSet(dk("url"), "");
    banner(`Source ${s.status}: ${s.title}`, s.status === "read" ? "ok" : "bad"); again();
  }), "", "download");
  const addBtn = abtn("Add local document", () => guard(async () => {
    if (!attSel.value) { banner("Choose a project file first.", "bad"); return; }
    await api("POST", `/api/projects/${pid}/notebook/sources`, { attachment_id: attSel.value });
    ssSet(dk("att"), ""); again();
  }), "", "file");
  const saveBtn = abtn("Save finding", () => guard(async () => {
    await api("POST", `/api/projects/${pid}/notebook/findings`, { claim: claim.value, source_id: srcSel.value || null, locator: loc.value, limitation: lim.value });
    for (const k of ["claim", "src", "loc", "lim"]) ssSet(dk(k), "");
    banner("Finding saved.", "ok"); again();
  }), "primary", "check");

  const head = h("div", { class: "rp-head" },
    h("div", { class: "ttl" }, icon("search"), h("h2", {}, "Research notebook"), h("span", { class: "faint" }, `${nb.sources.length} source${nb.sources.length === 1 ? "" : "s"} · ${kept.length} finding${kept.length === 1 ? "" : "s"}${proposed.length ? ` · ${proposed.length} to review` : ""}`)),
    h("div", { class: "row" }, dlBtn("Export (public sources only)", `/api/projects/${pid}/notebook/export?private=0`, `notebook-${pid}.md`), dlBtn("Export incl. private", `/api/projects/${pid}/notebook/export?private=1`, `notebook-${pid}-private.md`),
      h("button", { type: "button", class: "iconbtn", "aria-label": "Close research notebook", onclick: () => { setResearchOpen(pid, false); el.hidden = true; const b = $("researchBtn"); if (b) { b.setAttribute("aria-expanded", "false"); b.focus(); } } }, icon("x"))));
  el.replaceChildren(head,
    h("p", { class: "faint rp-tip" }, "Tip: ask Perplexity or Firecrawl in the chat below, then use “Add links as sources” on the answer; “Save as finding” fills the form here."),
    h("div", { class: "row" }, q),
    results,
    h("div", { class: "grid2" },
      h("div", { class: "card" }, h("div", { class: "ttl" }, icon("link"), h("h2", {}, "Add a source")),
        h("p", { class: "muted" }, "Public pages are fetched from public addresses only. Local documents stay private unless you export them."),
        field("nbUrl", "Public source URL", url), h("div", { class: "row end" }, fetchBtn),
        field("nbAtt", "Local document", attSel), h("div", { class: "row end" }, addBtn)),
      h("div", { class: "card" }, h("div", { class: "ttl" }, icon("note"), h("h2", {}, "Record a finding")),
        field("nbClaim", "Finding", claim), field("nbSrc", "Source", srcSel),
        h("div", { class: "rt-row2" }, field("nbLoc", "Locator", loc), field("nbLim", "Limitation (optional)", lim)),
        h("div", { class: "row end" }, saveBtn))),
    draftCard,
    proposed.length || rejected.length ? section("Proposed — not yet accepted", "Model-drafted findings. Check each against its source, then accept or reject it.",
      ...(proposed.length ? proposed.map(propCard) : [h("p", { class: "muted" }, "No open proposals.")]),
      rejected.length ? h("details", { class: "card disclose" }, h("summary", {}, `Show rejected (${rejected.length})`), h("div", { class: "section" }, ...rejected.map(propCard))) : null) : null,
    section("Findings", "Each claim is tied to a numbered source and locator, or marked unsupported.",
      kept.length ? table(["Claim", "Source", "Locator", "Status", "Limitation"], kept.map((f) => h("tr", {}, h("td", { class: "wrap" }, f.claim), h("td", {}, srcNo(f.source_id)), h("td", {}, f.locator || ""), h("td", {}, statePill(f.status)), h("td", {}, f.limitation || ""))))
        : empty("note", "No findings yet", "Record what a source supports, with a locator, so it can be cited and checked later.")),
    section("Sources", null,
      nb.sources.length ? table(["#", "Title", "Publisher", "Locator", "Retrieved", "Status", "Visibility"], nb.sources.map((s, i) => h("tr", {}, h("td", { class: "num" }, i + 1), h("td", { class: "wrap" }, s.title), h("td", {}, s.publisher || ""), h("td", {}, s.locator), h("td", {}, fmtTime(s.retrieved_at)), h("td", {}, statePill(s.status)), h("td", {}, h("span", { class: "tag" }, s.private ? "private" : "public")))))
        : empty("link", "No sources yet", "Add a public page or a local document to start the research notebook.")));
  refreshRouteLabels();
}
// Chat answers feed the notebook: cited links become sources, an answer can prefill a finding.
const URLS_IN = (t) => [...new Set((String(t || "").match(/https?:\/\/[^\s<>()"'\]]+[^\s<>()"'.,;:!?\]]/g) || []))].slice(0, 8);
async function addLinksAsSources(pid, text) {
  const urls = URLS_IN(text); if (!urls.length) return;
  banner(`Adding ${urls.length} source${urls.length === 1 ? "" : "s"} (public pages only)…`);
  let ok = 0, bad = 0;
  for (const u of urls) { try { const r = await api("POST", `/api/projects/${pid}/notebook/sources`, { url: u }); if (r.status === "read") ok++; else bad++; } catch { bad++; } }
  banner(`Added ${ok} source${ok === 1 ? "" : "s"} to the research notebook${bad ? `; ${bad} could not be read` : ""}.`, ok ? "ok" : "bad");
  await openResearch();
}
function saveAsFinding(pid, text) {
  ssSet(`aesop.draft.nb.${pid}.claim`, String(text || "").replace(/\n+Sources:[\s\S]*$/, "").trim().slice(0, 1500));
  openResearch("textarea");
  banner("Finding prefilled in the research notebook: pick its source and locator, then Save finding.");
}

// ---------- memory ----------
// ---------- Arena (dual-lane compare; demos + pickers + cost; Run both for free routes) ----------
// Metered routes stay pickable for cost compare (READY_METERED_DISABLED) but Run both refuses them.
const ARENA_PICKABLE = USABLE.concat(["READY_METERED_DISABLED"]);
const ARENA = {
  demo: "alpine", a: "", b: "", mounts: { a: null, b: null }, demos: [], note: "",
  costGen: 0, runGen: 0, running: false, cancelPending: false, runPid: null,
  lanes: { a: null, b: null }, poll: null, pollBusy: false, eligible: false,
};
function arenaLaneEligible(routeId) {
  const r = S.routes[routeId];
  if (!r) return false;
  const state = String(r.state || "");
  if (/METERED/i.test(state)) return false;
  const basis = r.billing_basis || "unknown";
  return basis === "subscription_included" || basis === "local"
    || state === "READY_INCLUDED" || state === "READY_LOCAL" || state === "SIMULATED";
}
function arenaBothEligible() {
  return !!(ARENA.a && ARENA.b && arenaLaneEligible(ARENA.a) && arenaLaneEligible(ARENA.b));
}
function arenaRefuseHint() {
  if (!S.project) return "Run both needs an open project and two free lanes. Open or create a project first; demos and cost estimates work now.";
  if (arenaBothEligible()) return ARENA.note || "Dispatch two free-route chat turns side by side.";
  const bad = [ARENA.a, ARENA.b].filter((id) => id && !arenaLaneEligible(id));
  if (!bad.length) return "Pick two included, local, or simulated lanes to enable Run both.";
  return "Run both stays on free lanes only. A monthly limit or mission permit does not unlock a metered route — nothing is reserved. "
    + bad.map((id) => routeName(id) || id).join(", ") + " is not eligible.";
}
function arenaLaneKept(id) {
  const r = id && S.routes[id];
  return !!(r && routeOffered(id, r));
}
function arenaRouteOptions(selected) {
  return Object.entries(S.routes).filter(([id, r]) => routeOffered(id, r)).map(([id, r]) => {
    const pickable = ARENA_PICKABLE.includes(r.state);
    return h("option", { value: id, selected: id === selected, disabled: !pickable && id !== selected },
      `${routeName(id)} · ${access(r.state)}`);
  });
}
function arenaDefaultLanes() {
  const ids = Object.keys(S.routes).filter((id) => routeOffered(id, S.routes[id]));
  const usable = ids.filter((id) => ARENA_PICKABLE.includes(S.routes[id].state));
  const free = usable.filter((id) => arenaLaneEligible(id));
  const pick = free.length ? free : (usable.length ? usable : ids);
  const a = arenaLaneKept(ARENA.a) ? ARENA.a : (pick[0] || "");
  const b = arenaLaneKept(ARENA.b) ? ARENA.b : (pick.find((id) => id !== a) || pick[0] || a);
  ARENA.a = a; ARENA.b = b;
  return { a, b };
}
function arenaCostText(est) {
  if (!est) return "—";
  if (typeof est.estimate_usd === "number") return "≈ " + fmtCost(est.estimate_usd);
  if (est.estimate_kind === "metered_unknown") return "metered · see note";
  return "—";
}
function arenaStopPoll() {
  if (ARENA.poll) { clearInterval(ARENA.poll); ARENA.poll = null; }
}
function arenaDestroyMounts() {
  arenaStopPoll();
  for (const k of ["a", "b"]) {
    try { if (ARENA.mounts[k] && ARENA.mounts[k].destroy) ARENA.mounts[k].destroy(); } catch { /* detached */ }
    ARENA.mounts[k] = null;
  }
}
function arenaMountDemo(demoId) {
  arenaDestroyMounts();
  const demos = window.AesopArenaDemos;
  const aHost = $("arenaStageA"), bHost = $("arenaStageB");
  if (!demos || !aHost || !bHost) return;
  try {
    ARENA.mounts.a = demos.mount(demoId, aHost, { variant: "a" });
    ARENA.mounts.b = demos.mount(demoId, bHost, { variant: "b" });
  } catch (e) {
    banner(`Arena demo failed to load: ${e.message}`, "bad");
  }
}
function arenaUpdateRunControls() {
  const runBtn = $("arenaRunBoth"), stopBtn = $("arenaStopBoth"), hint = $("arenaRunHint");
  const demoSel = $("arenaDemoSel");
  ARENA.eligible = arenaBothEligible();
  const title = arenaRefuseHint();
  const busy = arenaRunActive();
  if (runBtn) {
    runBtn.disabled = busy || !ARENA.eligible || !S.project;
    if (ARENA.cancelPending) {
      runBtn.title = "Stop requested — Run both stays off until cancels finish";
      runBtn.textContent = "Stopping…";
    } else if (ARENA.running) {
      runBtn.title = "Dual run in progress";
      runBtn.textContent = "Running…";
    } else {
      runBtn.title = title;
      runBtn.textContent = "Run both";
    }
  }
  if (stopBtn) stopBtn.hidden = !ARENA.running || ARENA.cancelPending;
  if (hint) {
    hint.textContent = ARENA.cancelPending
      ? "Stop requested. Late-returned task IDs are cancelled; polling continues until each lane is terminal."
      : ARENA.running
        ? "Stop cancels both local process trees (remote stop is not provable)."
        : title;
  }
  if (demoSel) demoSel.disabled = busy;
  for (const sel of document.querySelectorAll(".arena-lane-pick select")) sel.disabled = busy;
}
function arenaPaintResult(side, lane) {
  const el = $(side === "a" ? "arenaResultA" : "arenaResultB");
  if (!el || !lane) return;
  const name = routeName(lane.route_id) || lane.route_id || "Lane";
  const st = lane.state || (lane.error ? "FAILED" : "…");
  const body = lane.text || lane.error || (DONE.includes(st) ? "(no text)" : "Waiting for the provider…");
  const has = !!(lane.text || lane.error); const key = JSON.stringify([name, st, !!lane.error, has]);
  const old = el.querySelector(".arena-result-body");
  if (old && el._key === key) { growText(old, body); return; } // keep a selection while the text streams
  const pre = h("pre", { class: "arena-result-body" + (lane.error ? " err" : "") }, body);
  el._key = key;
  el.replaceChildren(
    h("div", { class: "arena-result-head" },
      h("strong", {}, name), has ? copyBtn(() => pre.textContent, `${name} answer`) : null, statePill(st)), pre);
}
function arenaParseCheckpoint(task) {
  if (!task) return {};
  const raw = task.checkpoint;
  if (!raw) return {};
  if (typeof raw === "object") return raw;
  try { return JSON.parse(raw); } catch { return {}; }
}
async function arenaCancelOneLane(lane, runGen) {
  if (!lane || !lane.task_id || lane.done) return true;
  try {
    const r = await api("POST", `/api/tasks/${lane.task_id}/cancel`);
    if (runGen != null && runGen !== ARENA.runGen) return false;
    lane.cancelRequested = true;
    if (r && r.cancel_signalled) {
      lane.cancelSignalled = true;
      lane.error = lane.error || "Cancel signalled locally; remote work stop is not provable.";
      arenaPaintResult(lane.side || (lane === ARENA.lanes.a ? "a" : "b"), lane);
      return true;
    }
    // Not yet signalled (e.g. subprocess not registered): keep the handle and keep polling/retrying.
    lane.error = "Cancel not yet signalled — still waiting for the supervisor.";
    arenaPaintResult(lane.side || (lane === ARENA.lanes.a ? "a" : "b"), lane);
    return false;
  } catch (e) {
    if (runGen != null && runGen !== ARENA.runGen) return false;
    lane.cancelRequested = true;
    banner(`Could not cancel lane ${(lane.side || "").toUpperCase() || "?"}: ${e.message}`, "bad");
    return false;
  }
}
async function arenaCancelTasksFromLanes(lanes, runGen) {
  if (!lanes) return true;
  let allSignalled = true;
  for (const side of ["a", "b"]) {
    const lane = lanes[side];
    if (!lane) continue;
    lane.side = side;
    if (!(await arenaCancelOneLane(lane, runGen))) allSignalled = false;
    if (runGen != null && runGen !== ARENA.runGen) return false;
  }
  return allSignalled;
}
function arenaClearRunState() {
  ARENA.running = false;
  ARENA.cancelPending = false;
  ARENA.runPid = null;
  ARENA.lanes = { a: null, b: null };
  ARENA.pollBusy = false;
  arenaStopPoll();
}
function arenaRunActive() {
  return !!(ARENA.running || ARENA.cancelPending);
}
async function arenaRefreshCosts() {
  if (!ARENA.a || !ARENA.b) return;
  const gen = ++ARENA.costGen;
  const viewGen = S.viewGen;
  const demo = ARENA.demo, laneA = ARENA.a, laneB = ARENA.b;
  const stale = () => gen !== ARENA.costGen || viewGen !== S.viewGen || S.tab !== "arena" || S.global
    || ARENA.demo !== demo || ARENA.a !== laneA || ARENA.b !== laneB;
  arenaUpdateRunControls();
  try {
    const data = await api("GET", `/api/arena/compare?demo=${encodeURIComponent(demo)}&a=${encodeURIComponent(laneA)}&b=${encodeURIComponent(laneB)}`);
    if (stale()) return;
    const aEl = $("arenaCostA"), bEl = $("arenaCostB"), note = $("arenaCostNote");
    ARENA.note = data.live_note || "";
    ARENA.eligible = !!data.live_dual_generation;
    if (aEl) { aEl.textContent = arenaCostText(data.lanes.a); aEl.title = data.lanes.a.note || ""; }
    if (bEl) { bEl.textContent = arenaCostText(data.lanes.b); bEl.title = data.lanes.b.note || ""; }
    if (note) note.textContent = [data.lanes.a.note, data.lanes.b.note, data.live_note].filter(Boolean).join(" · ");
    arenaUpdateRunControls();
  } catch (e) {
    if (stale()) return;
    const note = $("arenaCostNote");
    if (note) note.textContent = e.message;
    arenaUpdateRunControls();
  }
}
async function arenaFetchLaneText(lane) {
  if (!lane || !S.project) return;
  try {
    const msgs = await api("GET", `/api/projects/${S.project.id}/conversations/${lane.conversation_id}/messages`);
    const m = (msgs || []).find((x) => x.id === lane.message_id) || (msgs || []).filter((x) => x.role === "assistant").pop();
    if (m) {
      if (m.content) lane.text = m.content;
      if (m.status === "failed" && !lane.cancelRequested) lane.error = m.content || lane.error || "failed";
    }
  } catch { /* task poll still advances state */ }
}
async function arenaRefreshRoutes() {
  try {
    S.routes = await api("GET", "/api/routes");
    for (const side of ["a", "b"]) {
      const sel = $(side === "a" ? "arenaPickA" : "arenaPickB");
      if (sel) sel.replaceChildren(...arenaRouteOptions(ARENA[side]));
    }
  } catch { /* the lane still shows its own error */ }
}
async function arenaPollTick(runGen, viewGen) {
  const stale = () => runGen !== ARENA.runGen || viewGen !== S.viewGen || S.tab !== "arena" || S.global || !arenaRunActive();
  if (stale() || ARENA.pollBusy) return;
  ARENA.pollBusy = true;
  try {
    let pending = 0;
    for (const side of ["a", "b"]) {
      const lane = ARENA.lanes[side];
      if (!lane || !lane.task_id) continue;
      if (lane.done) continue;
      pending++;
      lane.side = side;
      try {
        const r = await api("GET", `/api/tasks/${lane.task_id}?offset=${lane.offset || 0}`);
        if (stale()) return;
        const cp = arenaParseCheckpoint(r.task);
        // CLI chat can auto-retry: follow retried_as and reset offset; do not treat the original FAILED as final.
        if (cp.retried_as && cp.retried_as !== lane.task_id) {
          lane.task_id = cp.retried_as;
          lane.offset = 0;
          lane.state = "RUNNING";
          lane.done = false;
          lane.cancelSignalled = false;
          lane.error = lane.cancelRequested ? "Following automatic retry after cancel request…" : "Following automatic retry…";
          arenaPaintResult(side, lane);
          continue;
        }
        lane.offset = r.offset;
        if (r.output && r.stream_is_answer) lane.text = (lane.text || "") + r.output;
        if (r.task) {
          lane.state = r.task.state;
          if (DONE.includes(r.task.state) && !cp.retried_as) {
            lane.done = true;
            if (r.task.error) {
              lane.error = r.task.error;
              arenaRefreshRoutes(); // the failure may have changed what the route can do (Cursor signed out)
            }
            await arenaFetchLaneText(lane);
            if (stale()) return;
          }
        }
        if (ARENA.cancelPending && !lane.done && !lane.cancelSignalled) {
          await arenaCancelOneLane(lane, runGen);
          if (stale()) return;
        }
      } catch (e) {
        if (stale()) return;
        // Polling HTTP errors are not task failures — keep the handle and retry next tick.
        lane.pollError = e.message;
        lane.error = `Poll error (retrying): ${e.message}`;
      }
      arenaPaintResult(side, lane);
    }
    if (!pending) {
      const wasStop = ARENA.cancelPending;
      ARENA.running = false;
      ARENA.cancelPending = false;
      arenaStopPoll();
      arenaUpdateRunControls();
      banner(wasStop ? "Arena dual run stopped." : "Arena dual run finished.", wasStop ? "" : "ok");
    }
  } finally {
    ARENA.pollBusy = false;
  }
}
function arenaStartPoll(runGen, viewGen) {
  arenaStopPoll();
  ARENA.pollBusy = false;
  const timer = setInterval(() => {
    if (runGen !== ARENA.runGen || viewGen !== S.viewGen || S.tab !== "arena" || S.global || !arenaRunActive()) {
      clearInterval(timer);
      if (ARENA.poll === timer) ARENA.poll = null;
      return;
    }
    arenaPollTick(runGen, viewGen);
  }, 1000);
  ARENA.poll = timer;
  arenaPollTick(runGen, viewGen); // serialized via pollBusy; interval skips while a tick is in flight
}
async function arenaAcceptReturnedLanes(returned, runGen, pid) {
  for (const side of ["a", "b"]) if (returned[side]) returned[side].side = side;
  ARENA.lanes = returned;
  if (ARENA.cancelPending) {
    await arenaCancelTasksFromLanes(returned, runGen);
    if (runGen !== ARENA.runGen) return;
    ARENA.running = true; // keep polling until terminal; Run both stays disabled via cancelPending
    arenaPaintResult("a", ARENA.lanes.a);
    arenaPaintResult("b", ARENA.lanes.b);
    banner("Arena stop requested; cancelling returned tasks.", "");
    if (S.tab === "arena" && !S.global && S.project && S.project.id === pid) arenaStartPoll(runGen, S.viewGen);
    else arenaUpdateRunControls();
    return;
  }
  if (!S.project || S.project.id !== pid) {
    ARENA.cancelPending = true;
    await arenaCancelTasksFromLanes(returned, runGen);
    if (runGen !== ARENA.runGen) return;
    arenaClearRunState();
    arenaUpdateRunControls();
    return;
  }
  ARENA.running = true;
  arenaPaintResult("a", ARENA.lanes.a);
  arenaPaintResult("b", ARENA.lanes.b);
  banner("Arena dual run submitted on free routes.", "ok");
  if (S.tab === "arena" && !S.global) arenaStartPoll(runGen, S.viewGen);
  else arenaUpdateRunControls(); // keep task IDs; renderArena resumes polling on return
}
async function arenaRunBoth() {
  if (!S.project || arenaRunActive()) return;
  if (!arenaBothEligible()) {
    banner(arenaRefuseHint(), "bad");
    arenaUpdateRunControls();
    return;
  }
  const runGen = ++ARENA.runGen;
  const demo = ARENA.demo, laneA = ARENA.a, laneB = ARENA.b, pid = S.project.id;
  ARENA.running = true;
  ARENA.cancelPending = false;
  ARENA.runPid = pid;
  ARENA.lanes = { a: null, b: null };
  arenaUpdateRunControls();
  arenaPaintResult("a", { route_id: laneA, state: "STARTING", text: "", side: "a" });
  arenaPaintResult("b", { route_id: laneB, state: "STARTING", text: "", side: "b" });
  try {
    const data = await api("POST", `/api/projects/${pid}/arena/run`, { a: laneA, b: laneB, demo });
    if (runGen !== ARENA.runGen) return; // superseded by a newer Run both
    const returned = {
      a: { ...data.lanes.a, offset: 0, text: "", state: "RUNNING", side: "a" },
      b: { ...data.lanes.b, offset: 0, text: "", state: "RUNNING", side: "b" },
    };
    await arenaAcceptReturnedLanes(returned, runGen, pid);
  } catch (e) {
    if (runGen !== ARENA.runGen) return;
    ARENA.running = false;
    ARENA.cancelPending = false;
    arenaStopPoll();
    arenaUpdateRunControls();
    banner(e.message || "Arena Run both refused.", "bad");
    const named = /^lane ([ab]): (.+)$/is.exec(e.message || ""); // the server names the lane that could not start
    for (const [side, rid] of [["a", laneA], ["b", laneB]]) {
      if (named && named[1].toLowerCase() !== side) {
        arenaPaintResult(side, { route_id: rid, state: "NOT STARTED", text: `Not started, because Lane ${named[1].toUpperCase()} is not ready.`, side });
      } else arenaPaintResult(side, { route_id: rid, state: "FAILED", error: named ? named[2] : e.message, side });
    }
    arenaRefreshRoutes();
  }
}
async function arenaStopBoth() {
  if (!arenaRunActive()) return;
  const runGen = ARENA.runGen;
  ARENA.cancelPending = true; // honor Stop even while /arena/run is still pending
  ARENA.running = true; // keep Run both disabled and keep polling until lanes are terminal
  arenaUpdateRunControls();
  const hadTasks = !!(ARENA.lanes.a && ARENA.lanes.a.task_id) || !!(ARENA.lanes.b && ARENA.lanes.b.task_id);
  if (!hadTasks) {
    banner("Arena stop requested; will cancel tasks when dispatch returns.", "");
    return;
  }
  await arenaCancelTasksFromLanes(ARENA.lanes, runGen);
  if (runGen !== ARENA.runGen) return;
  // Keep cancelPending until poll sees terminal states (cancel_signalled may be false initially).
  if (S.tab === "arena" && !S.global) arenaStartPoll(runGen, S.viewGen);
  else arenaUpdateRunControls();
  banner("Arena stop requested; waiting for both lanes to finish cancelling.", "");
}
function arenaStartCard() {
  const openIn = (p) => { closeOverlay(false); openProject(p.id, "arena"); };
  const create = () => newProject("arena");
  return h("section", { class: "arena-start", "aria-label": "Get started with Arena" },
    h("div", { class: "arena-start-copy" },
      h("strong", {}, "Compare two lanes side by side"),
      h("p", {}, "Arena shows the same demo on Lane A and Lane B, each on a provider route you pick, with a cost estimate per lane. Run both sends one chat turn to each lane on free routes (included, local or simulated) and shows the answers next to each other."),
      h("p", { class: "muted" }, "Browse the demos below any time. To run both lanes, open or create a project first. Run both stays on free lanes. A monthly limit or mission permit does not unlock a metered route.")),
    h("div", { class: "arena-start-actions" },
      btn("Create project", create, "primary", "plus"),
      ...S.projects.slice(0, 4).map((p) => btn(`Open ${p.name}`, () => openIn(p), "outline", "folder")),
      S.projects.length > 4 ? h("span", { class: "muted" }, `+${S.projects.length - 4} more in the Projects list`) : null));
}
function arenaLane(side, routeId) {
  const label = side === "a" ? "Lane A" : "Lane B";
  const costId = side === "a" ? "arenaCostA" : "arenaCostB";
  const stageId = side === "a" ? "arenaStageA" : "arenaStageB";
  const resultId = side === "a" ? "arenaResultA" : "arenaResultB";
  const sel = h("select", { id: side === "a" ? "arenaPickA" : "arenaPickB", "aria-label": `${label} provider`, onchange: (e) => {
    ARENA[side] = e.target.value;
    try { localStorageSet("aesop.arena." + side, ARENA[side]); } catch { /* ignore */ }
    arenaRefreshCosts();
  } }, ...arenaRouteOptions(routeId));
  return h("section", { class: "arena-lane", "aria-label": label },
    h("header", { class: "arena-lane-head" },
      h("div", { class: "arena-lane-pick" }, h("span", { class: "ademo-k" }, label), sel),
      h("div", { class: "arena-cost", id: costId, title: "Estimate only — nothing reserved" }, "—")),
    h("div", { class: "arena-stage", id: stageId, role: "region", "aria-label": label + " demo" }),
    h("div", { class: "arena-result", id: resultId, role: "region", "aria-live": "polite",
      "aria-label": label + " dual-run answer" },
      h("p", { class: "muted" }, "Run both answers appear here for free lanes.")));
}
function reconnectPanel(pid) {
  const box = h("details", {class:"reconnect"});
  const content = h("div", {"aria-live":"polite"});
  const path = "/api/projects/" + pid + "/arena/reconnect";
  const button = (label, fn) => h("button", {type:"button", onclick:fn}, label);
  const detail = (label, node) => h("details",{},h("summary",{},label),node);
  box.append(h("summary", {}, "Bid Whist · reconnect comparison"), content);

  async function refresh(action, version, extra = {}) {
    content.replaceChildren(action === "run" ? "Executing the reviewed pair…" : "Loading project evidence…");
    if (action === "run") {
      const stop = button("Stop after current test",async()=>{
        stop.disabled = true;
        try {
          const {entries} = await api("GET",path);
          if (entries[0]?.status === "started" && entries[0]?.baseVersion === version) {
            await api("POST",path,{action:"stop",version:entries[0].id});
            stop.textContent = "Stopping after current test";
          } else stop.disabled = false;
        } catch { stop.disabled = false; }
      });
      content.append(stop);
    }
    try {
      const {enabled,entries,catalog} = await api(action ? "POST":"GET", path,
        action ? {action,version,...extra} : undefined);
      const latest = entries[0];
      const versionId = latest?.id || 0;
      const pending = ["started","stopping","unconfirmed"].includes(latest?.status);
      const act = (label,op,data) => button(label,()=>refresh(op,versionId,data));
      content.replaceChildren(h("p", {}, "Restore one seat’s view after a lost connection. Both programs must match the server on all 64 cases. Synthetic data only."));
      if (enabled && !pending) {
        const pair = Object.keys(latest?.candidates || {});
        const picks = ["A","B"].map((label,i)=>{
          const sel = h("select",{"aria-label":"Candidate "+label},
            ...Object.entries(catalog).map(([k,v])=>h("option",{value:k},v.author+" · "+v.label)));
          sel.value = catalog[pair[i]] ? pair[i] : ["snapshot","delta"][i];
          return sel;
        });
        const run = button("Run through Desk Code",()=>refresh("run",versionId,{pair:picks.map(s=>s.value)}));
        const update = () => { run.disabled = picks[0].value === picks[1].value; };
        picks.forEach(s=>s.onchange=update);
        update();
        content.append(h("div",{class:"reconnect-actions"},picks,run));
      } else if (!enabled) content.append("Offline review · execution disabled. ");
      content.append(button("Refresh",()=>refresh()));
      if (!latest) return;
      content.append(h("p",{}, fmtTime(latest.created)+" · "+latest.status+" · selected "+(latest.selected || "none")));
      if (latest.status === "started") content.append(act("Stop after current test","stop"));
      if (pending) {
        content.append(h("p",{},latest.request+" · "+(latest.fault || "pending")));
        if (latest.status === "unconfirmed" || latest.status === "stopping") {
          content.append(h("p",{},"Closing preserves the uncertain result. It cannot stop a running job or replay it."),
            act("Close without selecting","close"));
        }
      }
      const lanes = h("div",{class:"reconnect-pair"});
      for (const [name,r] of Object.entries(latest.receipts)) {
        const v = latest.candidates?.[name];
        lanes.append(h("article",{},
          h("strong",{},v ? v.author+" · "+v.label : name),
          h("p",{},r.samples+" passed · "+r.backend),
          h("p",{},"Warm "+r.warmBytes+" B · cold "+r.coldBytes+" B"),
          h("p",{},"p95 "+r.p95us+" µs · sampled heap growth "+r.heapGrowth+" B"),
          h("code",{},r.execution),
          latest.status === "complete" && latest.schema === 3 ? act("Choose "+name,name):null));
      }
      content.append(lanes);
      if (latest.selected && latest.schema === 3) content.append(act("Clear selection","clear"));
      if (latest.schema === 2) content.append(h("p", {}, "Earlier comparison. Run it again to select a result with verified ownership."));
      if (latest.schema === 2 || latest.schema === 3) {
        const code = h("div",{class:"reconnect-pair"});
        const src = detail("Compare saved source",code);
        src.ontoggle = async()=>{
          if (!src.open || code.childNodes.length) return;
          try {
            const saved = await api("GET",path+"/"+latest.run);
            for (const [name,text] of Object.entries(saved.sources)) {
              code.append(h("article",{}, h("strong",{},name),h("pre",{class:"receipt"},text)));
            }
          } catch { code.textContent="Saved source unavailable."; }
        };
        content.append(src);
      }
      const history = h("div",{});
      for (const entry of entries) {
        const row = h("p",{},fmtTime(entry.created)+" · "+entry.status+" · "+(entry.selected || "no choice"));
        if (!pending && entry.schema === 3 && entry.status==="complete" && entry.id !== versionId) {
          row.append(act("Restore #"+entry.id,"restore",{event:entry.id}));
        }
        history.append(row,detail("Evidence #"+entry.id,h("pre",{class:"receipt"},JSON.stringify(entry,null,2))));
      }
      content.append(detail("Decision history and source hashes",history));
    } catch {
      content.replaceChildren("Request unresolved. Refresh before trying again. ",button("Refresh",()=>refresh()));
    }
  }
  box.addEventListener("toggle",()=>{ if (box.open && !content.childNodes.length) refresh(); });
  return box;
}

async function renderArena() {
  if (S.global || S.tab !== "arena") return;
  const gen = ++S.viewGen;
  const pid = S.project ? S.project.id : null;
  // Preserve in-flight dual runs for this project; cancel + clear when the project changes.
  if (ARENA.runPid && ARENA.runPid !== pid) {
    const orphan = ARENA.lanes;
    const orphanGen = ARENA.runGen;
    arenaClearRunState();
    arenaCancelTasksFromLanes(orphan, orphanGen); // fire-and-forget; do not block paint
  }
  const resume = !!(ARENA.runPid === pid && arenaRunActive()
    && ARENA.lanes.a && ARENA.lanes.a.task_id && ARENA.lanes.b && ARENA.lanes.b.task_id);
  arenaDestroyMounts(); // stops poll; resume restarts it below when the run is still active
  const savedDemo = localStorageGet("aesop.arena.demo");
  const savedA = localStorageGet("aesop.arena.a");
  const savedB = localStorageGet("aesop.arena.b");
  if (savedDemo) ARENA.demo = savedDemo;
  if (savedA) ARENA.a = savedA;
  if (savedB) ARENA.b = savedB;
  let catalog = ARENA.demos;
  try {
    const d = await api("GET", "/api/arena/demos");
    if (gen !== S.viewGen || S.tab !== "arena" || S.global) return;
    catalog = ARENA.demos = d.demos || [];
    ARENA.note = d.live_note || "";
    if (!catalog.some((x) => x.id === ARENA.demo) && catalog[0]) ARENA.demo = catalog[0].id;
  } catch (e) {
    if (gen !== S.viewGen || S.tab !== "arena" || S.global) return;
    $("view").replaceChildren(errorView(`Could not load Arena demos: ${e.message}`, () => openArena()));
    return;
  }
  if (gen !== S.viewGen || S.tab !== "arena" || S.global) return;
  const { a, b } = arenaDefaultLanes();
  const demoSel = h("select", { id: "arenaDemoSel", "aria-label": "Loadable demo genre", onchange: (e) => {
    ARENA.demo = e.target.value;
    try { localStorageSet("aesop.arena.demo", ARENA.demo); } catch { /* ignore */ }
    setActivity(catalog.find((x) => x.id === ARENA.demo)?.title || "");
    arenaMountDemo(ARENA.demo);
    if (resume) arenaStartPoll(ARENA.runGen, gen);
    arenaRefreshCosts();
  } }, ...catalog.map((d) => h("option", { value: d.id, selected: d.id === ARENA.demo }, `${d.title} — ${d.subtitle}`)));
  const cur = catalog.find((x) => x.id === ARENA.demo) || catalog[0];
  setActivity(cur ? cur.title : "");
  const runBtn = h("button", { type: "button", id: "arenaRunBoth", class: "btn primary",
    disabled: true, title: arenaRefuseHint(), onclick: () => arenaRunBoth() }, "Run both");
  const stopBtn = h("button", { type: "button", id: "arenaStopBoth", class: "btn ghost danger",
    hidden: true, title: "Cancel both local process trees", onclick: () => arenaStopBoth() },
    icon("stop", "sm"), "Stop");
  $("view").replaceChildren(
    h("div", { class: "arena" },
      pid ? reconnectPanel(pid) : arenaStartCard(),
      h("header", { class: "arena-bar" },
        h("div", { class: "arena-title" }, icon("columns"), h("div", {},
          h("strong", {}, "Arena"),
          h("p", { class: "meta" }, cur ? cur.blurb : "Dual-lane compare shell"))),
        h("label", { class: "arena-demo-pick" }, h("span", {}, "Demo"), demoSel),
        h("div", { class: "arena-actions" }, runBtn, stopBtn)),
      h("p", { class: "arena-run-hint", id: "arenaRunHint", role: "note" }, arenaRefuseHint()),
      h("div", { class: "arena-split" }, arenaLane("a", a), arenaLane("b", b)),
      h("p", { class: "arena-note", id: "arenaCostNote", role: "note" }, ARENA.note || "")));
  if (gen !== S.viewGen) return;
  arenaMountDemo(ARENA.demo);
  if (resume) {
    arenaPaintResult("a", ARENA.lanes.a);
    arenaPaintResult("b", ARENA.lanes.b);
    arenaStartPoll(ARENA.runGen, gen);
  }
  arenaUpdateRunControls();
  await arenaRefreshCosts();
}

async function renderMemory() {
  if (!S.project || S.global || S.tab !== "memory") return;
  const pid = S.project.id;
  const gen = ++S.viewGen;
  const mem = await api("GET", `/api/projects/${pid}/memory`);
  if (gen !== S.viewGen) return;
  setActivity(`${mem.length} record(s)`);
  const dk = (k) => `aesop.draft.mem.${pid}.${k}`;
  const content = keepDraft(h("textarea", { placeholder: "Constraint, decision or state to remember for this project" }), dk("content"));
  const layer = keepDraft(h("select", {}, h("option", { value: "authoritative" }, "Authoritative record"), h("option", { value: "derived" }, "Derived summary (needs source IDs)")), dk("layer"));
  const srcs = keepDraft(h("input", { placeholder: "comma-separated record IDs" }), dk("srcs"));
  const act = (m, op, body) => guard(async () => { await api("POST", `/api/projects/${pid}/memory/${m.id}/${op}`, body); refresh("memory"); });
  const groups = ["authoritative", "derived", "shared"];
  const titles = { authoritative: "Authoritative records", derived: "Derived working summaries", shared: "Promoted shared knowledge" };
  const desc = { authoritative: "Source of truth for this project.", derived: "Summaries that cite the records they came from.", shared: "Explicitly promoted; visible beyond this project." };
  const proposed = mem.filter((m) => m.status === "proposed");
  const rejected = mem.filter((m) => m.status === "rejected");
  const kept = mem.filter((m) => m.status !== "proposed" && m.status !== "rejected");
  const after = () => refresh("memory");
  const propCard = (m) => h("div", { class: "card mem prop" }, h("div", { class: "row" }, statePill(m.status), h("code", {}, m.id), h("span", { class: "muted" }, fmtTime(m.created))),
    h("p", { class: "content" }, m.content),
    m.source_ids.length ? h("div", { class: "tags", "aria-label": "Cited messages" }, h("span", { class: "faint" }, "Cites"), ...m.source_ids.map((s) => h("span", { class: "tag route" }, s))) : h("p", { class: "faint" }, "No cited messages."),
    m.status === "proposed" ? h("div", { class: "acts" },
      abtn("Accept", () => decide(`/api/projects/${pid}/memory/${m.id}/accept`, "Summary accepted into memory", after), "sm", "check"),
      abtn("Reject", () => decide(`/api/projects/${pid}/memory/${m.id}/reject`, "Proposal rejected", after), "ghost sm", "x")) : null);
  const saveBtn = abtn("Save", () => guard(async () => {
    await api("POST", `/api/projects/${pid}/memory`, { layer: layer.value, kind: "note", content: content.value, source_ids: srcs.value.split(",").map((s) => s.trim()).filter(Boolean) });
    for (const k of ["content", "srcs"]) ssSet(dk(k), "");
    banner("Saved to project memory.", "ok"); refresh("memory");
  }), "primary", "check");
  $("view").replaceChildren(h("div", { class: "card" }, h("div", { class: "ttl" }, icon("layers"), h("h2", {}, "Add to project memory")),
    h("p", { class: "muted" }, "Memory belongs to this project only. Shared knowledge needs an explicit promotion. Corrections supersede old records but keep them for provenance."),
    field("memContent", "Content", content),
    h("div", { class: "rt-row2" }, field("memLayer", "Layer", layer), field("memSrcs", "Source record IDs", srcs)),
    h("div", { class: "row between" }, dlBtn("Download context packet", `/api/projects/${pid}/context-packet`, `context-packet-${pid}.json`), saveBtn)),
    h("div", { "data-deriv": "summary", class: "section" }, ...dView("summary")),
    proposed.length || rejected.length ? section("Proposed summaries", "Drafted by a model from a conversation. Not part of memory until you accept it.",
      ...(proposed.length ? proposed.map(propCard) : [h("p", { class: "muted" }, "No open proposals.")]),
      rejected.length ? h("details", { class: "card disclose" }, h("summary", {}, `Show rejected (${rejected.length})`), h("div", { class: "section" }, ...rejected.map(propCard))) : null) : null,
    ...groups.map((g) => { const rows = kept.filter((m) => m.layer === g); return section(titles[g], desc[g],
      ...(rows.length ? rows.map((m) => h("div", { class: "card mem" + (m.status === "superseded" ? " superseded" : "") }, h("div", { class: "row" }, statePill(m.status), h("code", {}, m.id), m.source_ids.length ? h("span", { class: "muted" }, "sources: " + m.source_ids.join(", ")) : null, h("span", { class: "muted" }, fmtTime(m.created))),
        h("p", { class: "content" }, m.content),
        m.project_id && m.status !== "superseded" ? h("div", { class: "acts" },
          h("button", { class: "linkish", type: "button", onclick: async () => { const v = await dialog("Correct this record", [{ name: "content", label: "Corrected content", type: "textarea", value: m.content }]); if (v) act(m, "correct", v); } }, "Correct"),
          h("button", { class: "linkish", type: "button", onclick: () => act(m, "mark", { status: "stale" }) }, "Mark stale"),
          h("button", { class: "linkish", type: "button", onclick: () => act(m, "mark", { status: "conflict" }) }, "Mark conflicting"),
          h("button", { class: "linkish", type: "button", onclick: () => act(m, "promote", {}) }, "Promote to shared")) : null))
        : [h("p", { class: "muted" }, "Nothing here yet.")])); }));
}

// ---------- saved ----------
async function renderArtifacts() {
  if (!S.project || S.global || S.tab !== "artifacts") return;
  const pid = S.project.id;
  const gen = ++S.viewGen;
  const arts = await api("GET", `/api/projects/${pid}/artifacts`);
  if (gen !== S.viewGen) return;
  setActivity(`${arts.length} item(s)`);
  const hist = h("section", { class: "section", id: "rtHistory" }, h("h2", {}, "Roundtables"), h("p", { class: "muted" }, "Loading sessions…"));
  $("view").replaceChildren(h("div", { class: "row between" }, h("div", { class: "section-head" }, h("h2", {}, "Saved items", h("span", { class: "count" }, String(arts.length)))),
    h("div", { class: "row" }, dlBtn("Export project (JSON)", `/api/projects/${pid}/export`, `aesop-${pid}.json`, "primary"),
      btn("Archive project", () => guard(async () => {
        const name = S.project.name;
        const v = await dialog("Archive project?", [{ name: "confirm", label: `Type the project name (${name}) to hide it. Files in the folder are never deleted.`, required: true }], "Archive");
        if (!v || v.confirm !== name || !S.project || S.project.id !== pid) return;
        await api("POST", `/api/projects/${pid}/archive`);
        if (S.project && S.project.id === pid) { S.project = null; stopWatch(); renderHeader(); await loadProjects(); renderWelcome(); } else loadProjects();
      }), "danger", "archive"))),
    ...(arts.length ? arts.map((a) => h("details", { class: "card" }, h("summary", {}, statePill(a.kind), h("span", { class: "st" }, a.title), h("span", { class: "faint" }, fmtTime(a.created)),
      h("button", { type: "button", class: "linkish", onclick: (e) => { e.preventDefault(); S.preview = a.id; openInspector("preview", e.currentTarget); } }, icon("eye", "sm"), "Preview"), copyBtn(() => a.content, "saved item")), h("pre", { class: "out" }, a.content)))
      : [empty("bookmark", "Nothing saved yet", "Save chat answers or task results to keep them here.")]),
    hist);
  loadRtHistory(hist, gen);
}
// Roundtable history across all projects; View opens the read-only room in the right project.
async function loadRtHistory(el, gen) {
  let rows;
  try { rows = await api("GET", "/api/roundtables"); } catch (e) { if (gen === S.viewGen) el.replaceChildren(h("h2", {}, "Roundtables"), h("div", { class: "note bad" }, icon("alert"), h("span", {}, e.message))); return; }
  if (gen !== S.viewGen) return;
  const sel = new Set(); const trs = {};
  const head = h("h2", { tabindex: "-1" }, "Roundtables", h("span", { class: "count" }, String(rows.length)));
  const delSel = abtn("Delete selected (0)", async () => {
    const ids = rows.filter((r) => sel.has(r.id)).map((r) => r.id); if (!ids.length) return;
    if (!(await confirmDelete("rt"))) return;
    let n = 0, m = 0, fail = "";
    for (const id of ids) {
      try { const res = await rtDeleteOne(id); if (res.ok) { n++; dropRow(id); } else m++; }
      catch (e) { m++; fail = e.message; }
    }
    banner(`${n} deleted, ${m} skipped (still running)${fail ? `. Last error: ${fail}` : ""}.`, m ? "" : "ok");
    setTimeout(() => (rows.length ? all : head).focus(), 0);
  }, "ghost danger sm del", "trash");
  delSel.id = "rtDelSel";
  const all = h("input", { type: "checkbox", class: "rtchk", id: "rtSelAll", onchange: (e) => {
    sel.clear(); if (e.target.checked) rows.forEach((r) => sel.add(r.id));
    el.querySelectorAll("tbody .rtchk").forEach((c) => { c.checked = e.target.checked; }); sync(); } });
  const sync = () => {
    delSel.lastChild.textContent = `Delete selected (${sel.size})`; delSel.disabled = !sel.size;
    all.checked = rows.length > 0 && sel.size === rows.length; all.indeterminate = sel.size > 0 && sel.size < rows.length;
  };
  const toolbar = h("div", { class: "row rt-bulk" }, h("label", { class: "chkl", for: "rtSelAll" }, all, "Select all"), delSel);
  const dropRow = (id) => {
    const i = rows.findIndex((r) => r.id === id); if (i >= 0) rows.splice(i, 1); sel.delete(id);
    if (trs[id]) trs[id].remove(); delete trs[id];
    head.querySelector(".count").textContent = String(rows.length);
    if (!rows.length) { const t = el.querySelector(".tablewrap"); if (t) t.replaceWith(h("p", { class: "muted" }, "No roundtable sessions yet.")); toolbar.hidden = true; }
    sync();
  };
  el.replaceChildren(h("div", { class: "section-head" }, head, h("p", {}, "Every session across projects.")),
    rows.length ? toolbar : null,
    rows.length ? table(["Select", "Project", "Mode", "Objective", "Status", "Messages", "Coverage", "Date", ""], rows.map((r) => trs[r.id] = h("tr", {},
      h("td", {}, h("input", { type: "checkbox", class: "rtchk", "aria-label": `Select roundtable ${r.id}`, onchange: (e) => { if (e.target.checked) sel.add(r.id); else sel.delete(r.id); sync(); } })),
      h("td", {}, r.project || r.project_id), h("td", {}, RT_MODES[r.mode] || r.mode), h("td", { class: "wrap" }, (r.objective || "").slice(0, 90)),
      h("td", {}, statePill(r.live_status || "DRAFT")), h("td", { class: "num" }, String(r.messages ?? "—")),
      h("td", {}, r.coverage ? h("span", { class: "pill " + (r.coverage.valid ? "ok" : "bad"), title: r.coverage.summary || "" }, r.coverage.valid ? "valid" : "not valid") : h("span", { class: "faint" }, "—")),
      h("td", {}, fmtTime(r.ended || r.started || r.updated)),
      h("td", {}, h("div", { class: "row" }, abtn("View", () => viewRoundtable(r), "sm", "eye"),
        abtn("Export record", () => guard(() => download(`/api/roundtables/${r.id}/record`, `roundtable-record-${r.id}.json`)), "ghost sm", "download"),
        delBtn("Delete", `Delete roundtable ${r.id}`, async () => {
          if (!(await confirmDelete("rt"))) return;
          try {
            const res = await rtDeleteOne(r.id);
            if (!res.ok) { banner(res.msg, "bad"); return; }
            const tr = trs[r.id]; const nx = tr && (tr.nextElementSibling || tr.previousElementSibling);
            dropRow(r.id); banner((res.r && res.r.note) || `Deleted ${r.id}.`, "ok");
            const f = (nx && nx.querySelector(".del")) || head; f.focus();
          } catch (e) { banner(e.message, "bad"); }
        }))))))
      : h("p", { class: "muted" }, "No roundtable sessions yet."));
  if (rows.length) sync();
}
async function viewRoundtable(r) {
  const opener = document.activeElement;
  if (!S.project || S.project.id !== r.project_id) await openProject(r.project_id);
  if (!S.project || S.project.id !== r.project_id) return;
  await openRoundtable(opener, { mode: r.mode });
  if (RT && RT.pid === r.project_id) rtRoom(r.id, true);
}

// ---------- global views ----------
function openGlobal(which) {
  navBump();
  S.global = which; markNav(); renderHeader();
  document.querySelectorAll("#tabs [data-tab]").forEach((b) => b.setAttribute("aria-selected", "false"));
  document.querySelectorAll("#projectList button").forEach((b) => b.setAttribute("aria-current", "false"));
  banner("");
  const p = which === "local-brain" ? renderLocalBrain() : which === "providers" ? renderProviders() : renderEvidence(); const g = S.viewGen;
  return Promise.resolve(p).catch((e) => {
    if (g === S.viewGen && S.global === which) $("view").replaceChildren(errorView(`Could not load ${GL[which]}: ${e.message}`, () => openGlobal(which)));
    banner(e.message, "bad");
  });
}
function goSpend() { openGlobal("evidence").then(() => { const el = $("spend"); if (el) { el.scrollIntoView({ block: "start" }); const i = el.querySelector("input"); if (i) i.focus({ preventScroll: true }); } }); }
// Per-route verification state for this session: { confirm, busy, started, result: {ok, detail, at, latency_s} }.
const VERIFY = {};
const VERIFIABLE_FALLBACK = ["cursor", "antigravity"]; // server sends r.verifiable
const canVerify = (id, r) => (r.verifiable ?? VERIFIABLE_FALLBACK.includes(id)) && r.installed !== false
  && r.next_step !== "recheck" && ["UNVERIFIED", "UNAVAILABLE"].includes(r.state);
function verifyBlock(id, r) {
  const v = VERIFY[id] || (VERIFY[id] = {}); const name = routeName(id);
  const result = v.result ? h("div", { class: "note " + (v.result.ok ? "ok" : "bad"), tabindex: "-1", id: "vres-" + id }, icon(v.result.ok ? "check" : "alert"),
    h("span", {}, v.result.ok ? `Verified${v.result.latency_s != null ? ` in ${v.result.latency_s}s` : ""}. ${v.result.detail || ""}` : `Verification failed: ${v.result.detail || "no detail returned"}`,
      v.result.at ? ` (${fmtTime(v.result.at)})` : "")) : null;
  if (v.busy) {
    const secs = h("span", { class: "faint" }, `${Math.max(0, Math.round((Date.now() - v.started) / 1000))}s`);
    const timer = setInterval(() => { if (!secs.isConnected || !v.busy) { clearInterval(timer); return; } secs.textContent = `${Math.round((Date.now() - v.started) / 1000)}s`; }, 1000);
    return h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", disabled: true }, icon("refresh"), "Verifying…"), secs);
  }
  if (!canVerify(id, r)) return result;
  if (v.confirm) {
    return h("div", { class: "verify-confirm", role: "group", "aria-label": `Confirm verifying ${name}` },
      h("p", { class: "muted", id: "vmsg-" + id }, "Sends one tiny test message using this provider's own plan quota (~10–40s)."),
      h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", id: "vgo-" + id, "aria-describedby": "vmsg-" + id, onclick: () => runVerify(id) }, icon("send"), "Send test message"),
        h("button", { type: "button", class: "btn ghost sm", onclick: () => { v.confirm = false; renderProviders(); const b = $("vbtn-" + id); if (b) b.focus(); } }, "Cancel")));
  }
  return h("div", { class: "section" }, result,
    h("div", { class: "row" }, h("button", { type: "button", class: "btn sm", id: "vbtn-" + id, onclick: () => { v.confirm = true; renderProviders(); const b = $("vgo-" + id); if (b) b.focus(); } }, icon("shield"), "Verify")));
}
// One live verification call; shared by the Providers panel and the War Room. `say` announces progress and result.
async function verifyRoute(id, say = banner) {
  const v = VERIFY[id] || (VERIFY[id] = {}); const name = routeName(id);
  v.confirm = false; v.busy = true; v.started = Date.now();
  if (S.global === "providers") renderProviders();
  say(`Verifying ${name} with one test message…`);
  try {
    const r = await api("POST", `/api/routes/${id}/verify`);
    if (r && r.routes) S.routes = r.routes;
    v.result = (r && r.verification) || { ok: false, detail: "No verification result returned." };
    say(v.result.ok ? `${name} verified.` : `${name} verification failed: ${v.result.detail || "no detail"}`, v.result.ok ? "ok" : "bad");
  } catch (e) {
    v.result = { ok: false, detail: e.message };
    say(`${name} verification failed: ${e.message}`, "bad");
  }
  v.busy = false;
  if (S.project) renderHeader();
  return v.result;
}
async function runVerify(id) {
  await verifyRoute(id);
  if (S.global === "providers") { renderProviders(); const n = $("vres-" + id); if (n) n.focus(); }
}
// Long URLs in cost text become short links instead of breaking mid-word.
function linkText(text) {
  const t = String(text || "—"); const re = /((?:https?:\/\/)?[a-z0-9-]+(?:\.[a-z0-9-]+)+\/[^\s),;]*)/gi;
  const out = []; let last = 0; let m;
  while ((m = re.exec(t))) {
    if (m.index > last) out.push(t.slice(last, m.index));
    const href = /^https?:/i.test(m[1]) ? m[1] : "https://" + m[1];
    let host = m[1]; try { host = new URL(href).host; } catch { /* keep raw */ }
    out.push(h("a", { href, target: "_blank", rel: "noopener noreferrer", class: "nowrap", title: m[1] }, host));
    last = m.index + m[1].length;
  }
  if (last < t.length) out.push(t.slice(last));
  return out;
}
async function renderLocalBrain() {
  const gen = ++S.viewGen;
  $("view").replaceChildren(h("p", { class: "muted", role: "status" }, "Asking Local Brain…"));
  const d = await api("GET", "/api/local-brain");
  if (gen !== S.viewGen || S.global !== "local-brain") return;
  const { approvals: ap, elevation, t7 } = d; const pid = S.project && S.project.id;
  $("view").replaceChildren(
    h("div", { class: "row between" }, h("div", { class: "section-head" }, h("h2", {}, "Local Brain", h("span", { class: "count" }, `${d.agents.length} agents`))),
      h("div", { class: "row" },
        pid && S.routes["local-brain"] ? btn(`Chat in ${S.project.name}`, () => guard(async () => { await setProvider(pid, "local-brain"); if (S.project && S.project.id === pid && S.global === "local-brain") await setTab("chat"); }), "primary", "chat") : null,
        btn("Refresh", () => openGlobal("local-brain"), "", "refresh"))),
    h("div", { class: "note info" }, icon("info"), h("span", {}, "In chat you talk to the front door, lb-brain. The model loads for each answer and unloads after it. It can't open files, use the web or run anything from here.")),
    h("div", { class: "tiles" },
      tile("Model", d.model),
      tile("Approvals waiting", ap.online ? String(ap.waiting) : "Offline", !ap.online ? "the Approvals service did not answer"
        : ap.page ? h("a", { href: ap.page, target: "_blank", rel: "noopener noreferrer" }, "Open the Approvals page") : "decided on Local Brain's own Approvals page"),
      tile("Screen control", !ap.online ? "Unknown" : ap.gui_stopped ? "Stopped" : "Allowed", "the stop switch is on the Approvals page"),
      tile("Admin helper", !ap.online ? "Unknown" : elevation.online ? "Online" : "Offline")),
    h("div", { class: "grid3" }, ...d.agents.map((a) => h("article", { class: "card", "aria-label": a.title },
      h("h3", {}, a.title), h("div", { class: "tags" }, h("span", { class: "tag" }, a.id), a.front_door ? h("span", { class: "tag route" }, "front door") : null),
      h("p", { class: "muted" }, a.certificates ? `${a.passing} of ${a.certificates} certificates pass` : "No certificates")))),
    h("div", { class: "card" }, h("h3", {}, "T7's conduct record"),
      !t7.online ? h("p", { class: "muted" }, "Not available.") : h("div", { class: "tags" }, ...t7.standings.map((s) => h("span", { class: "tag" }, `${s.provider}: ${s.standing}, ${s.strikes} strikes`))),
      t7.online ? h("ul", {}, ...t7.events.map((e) => h("li", {}, `${fmtTime(e.utc)} · ${e.severity} · ${e.provider} · ${e.rule} · ${e.action}`.replaceAll("_", " ")))) : null));
}
async function renderProviders() {
  if (S.global !== "providers") return;
  ++S.viewGen;
  const entries = Object.entries(S.routes).filter(([, r]) => !r.hidden);
  $("view").replaceChildren(h("div", { class: "row between" }, h("div", { class: "section-head" }, h("h2", {}, "Provider routes", h("span", { class: "count" }, String(entries.length)))),
    btn("Re-verify", () => guard(async () => { banner("Re-verifying via each official CLI. A provider whose last check failed or expired gets one tiny test message, so this can take a minute…"); S.routes = await api("POST", "/api/routes/reverify"); for (const v of Object.values(VERIFY)) v.result = null; renderProviders(); if (S.project) renderHeader(); banner("Routes re-verified.", "ok"); }), "primary", "refresh")),
    h("div", { class: "note info" }, icon("shield"), h("span", {}, "States come from each official CLI's own status command. Studio never reads credential files. Handoff routes are not counted as in-app integrations.")),
    entries.length ? h("div", { class: "grid3" }, ...entries.map(([id, r]) => {
      const metered = isMetered(r); const name = routeName(id);
      return h("article", { class: "card route", "aria-label": name },
        h("div", { class: "rhead" }, h("span", { class: "rico av" + hashIdx(id, 8), "aria-hidden": "true" }, initials(name)),
          h("div", { class: "rname" }, h("h3", {}, name), r.family && r.family !== name ? h("p", {}, r.family) : null), statePill(r.state)),
        h("div", { class: "tags" }, routeTag(r), ...(r.supported_modes || []).map((m) => h("span", { class: "tag" }, m))),
        h("dl", {}, h("dt", {}, "Version"), h("dd", {}, r.version || "—"), h("dt", {}, "Billing"), h("dd", {}, r.billing_basis || "—"),
          h("dt", {}, "Incremental cost"), h("dd", {}, ...linkText(r.incremental_cost_status)), h("dt", {}, "Verified"), h("dd", {}, fmtTime(r.last_verified_at)),
          h("dt", {}, "Effort"), h("dd", {}, r.effort || "—")),
        h("div", { class: "ev" }, h("span", {}, h("b", {}, "Evidence: "), r.evidence || "—"), r.limitations ? h("span", {}, h("b", {}, "Limitations: "), r.limitations) : null),
        r.model_in_use || r.models_exhausted?.length ? h("p", { class: "muted" },
          `Using ${r.model_in_use || "no verified model"}; exhausted: ${(r.models_exhausted || []).map((m) =>
            m.model + (m.reset_text ? ` (${m.reset_text})` : "")).join(", ") || "none"}`) : null,
        r.state === "READY_METERED_DISABLED" ? h("div", { class: "note" }, icon("info"), h("span", {}, "Not selectable. A monthly operating limit or mission permit does not enable this card.")) : null,
        verifyBlock(id, r),
        metered ? h("div", { class: "row" }, btn("Spend controls", goSpend, "sm", "dollar")) : null);
    })) : empty("providers", "No routes detected", "Re-verify to check each official CLI's status."));
}
async function postBudget(body, okMsg) {
  await guard(async () => {
    const r = await api("POST", "/api/budget", body);
    if (r && r.routes) S.routes = r.routes;
    if (S.project) renderHeader();
    await renderEvidence(r && r.budget);
    banner(okMsg, "ok");
  });
}
function tile(k, v, sub, cls = "") { return h("div", { class: "tile " + cls }, h("div", { class: "k" }, k), h("div", { class: "v" }, v), sub ? h("div", { class: "s" }, sub) : null); }
function usageWindowLines(p) {
  const lines = [];
  const al = p.allowance, w = al || p.window;
  if (al && al.remaining != null) lines.push(h("span", {}, h("b", {}, "Remaining "), usd(al.remaining), h("span", { class: "faint" }, ` of ${usd(al.limit)}, ${usd(al.used)} used across routes`)));
  if (w.resets_at != null) {
    const est = w.reset_kind === "estimate";
    lines.push(h("span", {}, h("b", {}, est ? "Resets (estimate) " : "Resets "), w.resets_at_text, h("span", { class: "faint" }, ` · ${w.resets_in_text} left`)));
  } else if (p.metered) lines.push(h("span", { class: "faint" }, "No reset: one-time allowance"));
  if (w.pace) lines.push(h("span", { class: "faint" }, w.pace));
  return lines;
}
function usageCard(p) {
  const w = p.window, al = p.allowance;
  const usedTxt = p.metered ? `${usd(w.used)} used this month` : `${p.runs} run${p.runs === 1 ? "" : "s"} this month`;
  const bar = al && al.percent_used != null ? (() => { const i = h("i"); i.style.width = `${al.percent_used}%`; return h("div", { class: "bar", role: "img", "aria-label": `${al.percent_used}% of the shared limit used` }, i); })() : null;
  return h("div", { class: "card usage" },
    h("div", { class: "card-head" }, h("div", { class: "row" }, h("strong", {}, p.name), h("span", { class: "tag " + (p.metered ? "billed" : "route") }, access(p.state))),
      h("span", { class: "pill " + (p.off_reason ? "warn" : "ok") }, p.off_reason ? "off" : "ready")),
    h("div", { class: "uval" }, usedTxt, p.metered && p.runs ? h("span", { class: "faint" }, ` · ${p.runs} call${p.runs === 1 ? "" : "s"}`) : null),
    bar,
    p.off_reason ? h("p", { class: "muted" }, p.off_reason) : h("div", { class: "ulines" }, ...usageWindowLines(p)),
    !p.off_reason && !p.metered ? h("p", { class: "faint" }, "Studio cannot see this plan's allowance, so no remaining amount is shown.") : null,
    p.limit_scope ? h("p", { class: "faint" }, `Limit: ${p.limit_scope}.`) : null,
    p.models.length ? h("div", { class: "umodels" }, ...p.models.map((m) => h("div", { class: "umodel" },
      h("code", {}, m.model),
      m.exhausted ? h("span", { class: "pill warn" }, "quota reached") : m.in_use ? h("span", { class: "pill ok" }, "in use") : null,
      h("span", { class: "faint" }, [m.runs ? `${m.runs} run${m.runs === 1 ? "" : "s"}` : null, m.used ? usd(m.used) : null,
        m.exhausted ? (m.window.resets_at != null ? `resets ${m.window.resets_at_text} · ${m.window.resets_in_text} left` : "reset time unknown (not reported)") : null].filter(Boolean).join(" · ") || "no runs yet")))) : null);
}
function usageSection(u) {
  const win = u.window;
  const idle = u.panels.every((p) => !p.runs);
  return section("Usage and resets", `Tracked per provider route, ${win.label}. Counts are local usage, not your account allowance.`,
    u.panels.length ? h("div", { class: "usagegrid" }, ...u.panels.map(usageCard)) : empty("evidence", "No usable provider routes yet", "Routes appear here once a provider is verified in Providers."),
    u.panels.length && idle ? h("p", { class: "muted" }, "No usage yet. Panels fill in as Studio dispatches runs.") : null,
    h("p", { class: "faint" }, u.note));
}
function fmtTok(n) {
  const v = Number(n) || 0;
  if (v >= 1_000_000) return `${(v / 1_000_000).toFixed(2)}M`;
  if (v >= 1_000) return `${(v / 1_000).toFixed(1)}k`;
  return String(Math.round(v));
}
function fmtDur(s) {
  const v = Number(s) || 0;
  if (v >= 3600) return `${(v / 3600).toFixed(1)}h`;
  if (v >= 60) return `${Math.round(v / 60)}m`;
  return `${Math.round(v)}s`;
}
function fitTone(status) {
  if (status === "fits_comfortably" || status === "zero_incremental") return "ok";
  if (status === "fits_tight" || status === "exceeds_p90" || status === "no_limit_set") return "warn";
  return "bad";
}
function buildCostPlanner(e, b) {
  const pl = e.planner || { projects: [], project_forecasts: [], saved_plans: [], strategies: {}, context_strategies: {}, calibration: {} };
  const activeProjId = (S.project && S.project.id) || (pl.project_forecasts[0] && pl.project_forecasts[0].project_id) || "";
  const srcSel = h("select", { "aria-label": "Plan source" },
    h("option", { value: "" }, "Custom goal / steps"),
    ...(pl.projects || []).map((p) => {
      const pf = (pl.project_forecasts || []).find((x) => x.project_id === p.id);
      const lbl = pf ? `${p.name} (${pf.open_steps} open plan step${pf.open_steps === 1 ? "" : "s"})` : `${p.name} (project context)`;
      return h("option", { value: p.id, selected: p.id === activeProjId ? "selected" : null }, lbl);
    }));
  const goalIn = h("textarea", {
    class: "planner-goal",
    "aria-label": "Goal or bullet steps",
    placeholder: "Describe a goal (auto-decomposed into steps) or paste one step per line, e.g.\n- Audit auth endpoints\n- Add rate limiting\n- Write integration tests",
  });
  const stratSel = h("select", { "aria-label": "Execution strategy" },
    ...Object.entries(pl.strategies || {}).map(([k, v]) => h("option", { value: k, selected: k === "hybrid_cascade" ? "selected" : null }, v.label)));
  const ctxSel = h("select", { "aria-label": "Context strategy" },
    ...Object.entries(pl.context_strategies || {}).map(([k, v]) => h("option", { value: k, selected: k === "step_isolation" ? "selected" : null }, v.label)));
  const outSel = h("select", { "aria-label": "Output verbosity" },
    h("option", { value: "concise" }, "Concise outputs"),
    h("option", { value: "standard", selected: "selected" }, "Standard outputs"),
    h("option", { value: "detailed" }, "Detailed outputs"));
  const cacheVal = h("span", { class: "muted" }, "75%");
  const cacheIn = h("input", { type: "range", min: "0", max: "90", step: "5", value: "75", "aria-label": "Prompt cache hit rate" });
  cacheIn.addEventListener("input", () => { cacheVal.textContent = `${cacheIn.value}%`; });
  const budgetIn = h("input", {
    type: "number", min: "0", step: "0.25", "aria-label": "Target budget cap USD",
    placeholder: b.runtime_limit ? `Remaining ${usd(b.runtime_month_remaining)}` : "Optional target ($)",
  });
  const resultsBox = h("div", { class: "planner-results" }, h("p", { class: "muted" }, "Computing dynamic plan forecast…"));
  let latestReq = 0;

  const currentPayload = () => {
    const body = {
      strategy: stratSel.value || "hybrid_cascade",
      context_strategy: ctxSel.value || "step_isolation",
      cache_hit_rate: Number(cacheIn.value) / 100,
      output_budget: outSel.value || "standard",
    };
    if (srcSel.value) body.project_id = srcSel.value;
    if (goalIn.value.trim()) body.goal = goalIn.value.trim();
    if (budgetIn.value !== "" && isFinite(Number(budgetIn.value))) body.budget_usd = Number(budgetIn.value);
    return body;
  };

  const renderResult = (est) => {
    const t = est.totals;
    const fit = est.budget_fit || {};
    const cal = est.calibration || {};
    const calTxt = cal.source === "empirical"
      ? `Calibrated from ${cal.terminal_tasks} local task(s) (observed retry ${Math.round((cal.observed_failure_rate || 0) * 100)}%)`
      : cal.source === "blended"
        ? `Blended with ${cal.terminal_tasks} local task(s) (retry ${Math.round((est.config.retry_rate || 0) * 100)}%)`
        : `Heuristic baseline (${Math.round((est.config.retry_rate || 0) * 100)}% retry prior; calibrates automatically after runs)`;
    const maxStepCost = Math.max(0.0001, ...est.steps.map((s) => s.cost_per_success_usd || s.api_equiv_p50_usd || 0));
    const maxWf = Math.max(0.0001, ...(est.waterfall || []).map((w) => w.cost_usd || 0));

    const summaryTiles = h("div", { class: "tiles" },
      tile("Expected (cost/success)", usd(t.cost_per_success_usd), `P10 ${usd(t.p10_usd)} – P90 ${usd(t.p90_with_retries_usd)}`, "lead"),
      tile("API-equiv benchmark", usd(t.api_equiv_p50_usd), t.p50_usd === 0 ? "$0 incremental on included/local" : `1-pass P50 ${usd(t.p50_usd)}`),
      tile("Token load (P50)", fmtTok(t.tokens_p50.total), `${t.turns_p50} turns · ${t.loop_context_multiplier}× loop growth`),
      tile("Budget fit", fit.status === "zero_incremental" ? "$0 included" : (fit.utilization_p50_pct != null ? `${fit.utilization_p50_pct}% of cap` : "No cap"),
        `${fit.label || ""} · ~${fmtDur(t.duration_p50_s)}`),
    );

    const metaStrip = h("div", { class: "planner-note" },
      h("span", { class: `pill ${fitTone(fit.status)}` }, fit.label || fit.status || "estimate"),
      h("span", {}, `${est.steps.length} step(s) · ${est.config.base_context_detail}`),
      h("span", {}, calTxt));

    const recsEl = (est.recommendations || []).length
      ? h("div", { class: "planner-recs" }, ...est.recommendations.map((r) => h("p", {}, r)))
      : null;

    const compRows = (est.comparisons || []).map((c) => {
      const tr = h("tr", {
        class: `planner-click ${c.selected ? "planner-row-sel" : ""}`,
        title: "Click to apply this strategy",
        onclick: () => {
          stratSel.value = c.strategy;
          ctxSel.value = c.context_strategy;
          runEstimate();
        },
      },
        h("td", {}, c.label, c.selected ? h("span", { class: "pill ok" }, "active") : null),
        h("td", { class: "num" }, usd(c.p50_usd)),
        h("td", { class: "num" }, usd(c.p90_usd)),
        h("td", { class: "num" }, usd(c.cost_per_success_usd)),
        h("td", { class: "num" }, `${fmtTok(c.tokens_p50)} (${c.loop_context_multiplier}×)`),
        h("td", {}, h("span", { class: `pill ${fitTone(c.budget_fit.status)}` }, c.budget_fit.status === "zero_incremental" ? "$0" : (c.budget_fit.utilization_p50_pct != null ? `${c.budget_fit.utilization_p50_pct}%` : "off"))));
      return tr;
    });

    const wfEl = (est.waterfall || []).length ? h("div", { class: "card envs" },
      h("h3", {}, "Optimization savings waterfall (vs. Naive O(N²) Frontier)"),
      ...est.waterfall.map((w) => {
        const barFill = h("i", { class: w.id === "selected" ? "ok" : "" });
        barFill.style.width = `${Math.max(2, (w.cost_usd / maxWf) * 100)}%`;
        const right = w.saved_pct > 0 ? `${usd(w.cost_usd)} (−${w.saved_pct}%)` : usd(w.cost_usd);
        return h("div", { class: "env" }, h("span", { class: "en" }, w.label), h("span", { class: "ev" }, right),
          h("div", { class: "bar", role: "img", "aria-label": `${w.label}: ${right}` }, barFill));
      })) : null;

    const stepBars = h("div", { class: "card envs" },
      h("h3", {}, `Per-step cost attribution (${est.steps.length} step${est.steps.length === 1 ? "" : "s"})`),
      ...est.steps.map((s) => {
        const val = s.cost_per_success_usd || s.api_equiv_p50_usd || 0;
        const barFill = h("i", { class: !s.billed ? "ok" : (s.share_pct >= 40 ? "warn" : "") });
        barFill.style.width = `${Math.max(3, (val / maxStepCost) * 100)}%`;
        const costTxt = s.billed
          ? `${usd(s.cost_per_success_usd)} (P10 ${usd(s.p10_usd)}–P90 ${usd(s.p90_usd)})`
          : `$0.00 (API eq. ${usd(s.api_equiv_p50_usd)})`;
        return h("div", { class: "env" },
          h("span", { class: "en" }, s.title),
          h("span", { class: "ev" }, costTxt),
          h("div", { class: "step-meta" },
            h("span", { class: "tag" }, s.kind_label),
            h("span", { class: "tag" }, s.model),
            h("span", {}, `${s.turns.p50}t · ${fmtTok(s.tokens_p50.total)} tok · retry ${Math.round(s.retry_risk * 100)}% · ${s.dominant_driver}`)),
          h("div", { class: "bar", role: "img", "aria-label": `${s.title}: ${costTxt}` }, barFill));
      }));

    resultsBox.replaceChildren(
      summaryTiles,
      metaStrip,
      recsEl,
      table(["Strategy (click to apply)", "P50", "P90", "Cost/success", "Tokens (loop)", "Cap fit"], compRows,
        "Non-binding forecast. Metered routes still reserve worst-case cost before dispatch."),
      wfEl,
      stepBars,
    );
  };

  const runEstimate = async () => {
    const id = ++latestReq;
    try {
      const est = await api("POST", "/api/cost-plan/estimate", currentPayload());
      if (id !== latestReq) return;
      renderResult(est);
    } catch (err) {
      if (id !== latestReq) return;
      resultsBox.replaceChildren(h("p", { class: "muted" }, err.message || "Could not compute forecast."));
    }
  };

  [srcSel, stratSel, ctxSel, outSel].forEach((el) => el.addEventListener("change", runEstimate));
  cacheIn.addEventListener("change", runEstimate);
  budgetIn.addEventListener("change", runEstimate);

  const saveScenario = async () => {
    const defTitle = goalIn.value.trim().split("\n")[0].slice(0, 60)
      || (srcSel.selectedOptions[0] ? srcSel.selectedOptions[0].textContent : "Goal cost plan");
    const v = await dialog("Save cost scenario", [
      { name: "title", label: "Scenario name", required: true, value: defTitle },
    ], "Save");
    if (!v || !v.title) return;
    await guard(async () => {
      await api("POST", "/api/cost-plan/scenarios", { ...currentPayload(), title: v.title });
      banner("Cost scenario saved.", "ok");
      await renderEvidence();
    });
  };

  const card = h("div", { class: "card planner-card" },
    h("div", { class: "planner-grid" },
      h("div", { class: "planner-field" }, h("label", {}, "Plan source"), srcSel),
      h("div", { class: "planner-field" }, h("label", {}, "Execution strategy"), stratSel),
      h("div", { class: "planner-field" }, h("label", {}, "Context strategy"), ctxSel),
      h("div", { class: "planner-field" }, h("label", {}, "Output budget"), outSel),
      h("div", { class: "planner-field" }, h("label", {}, "Prompt cache hit rate: ", cacheVal), cacheIn),
      h("div", { class: "planner-field" }, h("label", {}, "Target budget cap (USD)"), budgetIn),
    ),
    h("div", { class: "planner-field" }, h("label", {}, "Goal or step list (optional when using a project's live plan)"), goalIn),
    h("div", { class: "row" },
      btn("Recalculate", runEstimate, "primary", "refresh"),
      btn("Save scenario", saveScenario, "", "plus")),
    resultsBox,
  );

  // Trigger initial live estimate immediately (non-blocking)
  runEstimate();
  return { card, loadProject: (pid) => { srcSel.value = pid; goalIn.value = ""; runEstimate(); } };
}

async function renderEvidence(budgetOverride) {
  if (S.global !== "evidence") return;
  const gen = ++S.viewGen;
  const e = await api("GET", "/api/evidence");
  if (gen !== S.viewGen || S.global !== "evidence") return;
  const b = budgetOverride || e.budget;
  const pl = e.planner || { project_forecasts: [], saved_plans: [] };
  const m = { label: h("input", { "aria-label": "Workflow label", placeholder: "Label" }), workflow: h("select", { "aria-label": "Workflow" }, h("option", { value: "native" }, "Previous native workflow"), h("option", { value: "studio" }, "Aesop Studio")),
    elapsed_s: h("input", { type: "number", "aria-label": "Elapsed seconds", placeholder: "seconds" }), manual_steps: h("input", { type: "number", "aria-label": "Manual steps", placeholder: "steps" }), app_switches: h("input", { type: "number", "aria-label": "App switches", placeholder: "switches" }) };

  const limitIn = h("input", { type: "number", min: "0", step: "0.01", id: "limitIn", value: typeof b.runtime_limit === "number" ? String(b.runtime_limit) : "", placeholder: "0.00", class: "grow" });
  const saveLimit = () => { const n = Number(limitIn.value); if (limitIn.value === "" || !isFinite(n) || n < 0) { banner("Enter a monthly operating limit of 0 or more (USD).", "bad"); return; } postBudget({ runtime_limit_usd: n }, `Monthly operating limit set to ${usd(n)}.`); };
  limitIn.addEventListener("keydown", (ev) => { if (ev.key === "Enter") { ev.preventDefault(); saveLimit(); } });
  const permitOn = !!b.permit;
  let liveOn = false; try { liveOn = !!(await api("GET", "/api/roundtable/lanes")).live_authorized; } catch { /* shown as off */ }
  if (gen !== S.viewGen || S.global !== "evidence") return;
  const liveSw = h("button", { type: "button", class: "switch", role: "switch", "aria-checked": liveOn ? "true" : "false", "aria-labelledby": "liveLbl", "aria-describedby": "liveDesc",
    onclick: () => guard(async () => { const r = await api("POST", "/api/roundtable/live-authorization", { enabled: !liveOn }); banner(`Live roundtables turned ${r && r.live_authorized ? "on" : "off"}.`, "ok"); await renderEvidence(); }) }, h("span", { class: "knob" }));
  const sw = h("button", { type: "button", class: "switch", role: "switch", "aria-checked": permitOn ? "true" : "false", "aria-labelledby": "permitLbl", "aria-describedby": "permitDesc",
    onclick: () => postBudget({ mission_permit: !permitOn }, `Mission development permit turned ${!permitOn ? "on" : "off"}.`) }, h("span", { class: "knob" }));
  const spend = h("div", { class: "card", id: "spend" },
    h("div", { class: "ttl" }, icon("dollar"), h("h2", {}, "Spend controls")),
    h("div", { class: "grid2" },
      h("div", { class: "section" }, h("label", { for: "limitIn" }, "Monthly operating limit (USD)"),
        h("div", { class: "row" }, limitIn, btn("Save", saveLimit, "primary", "check")),
        h("p", { class: "muted" }, "Caps separately billed API spend for normal use this calendar month. Hidden metered API routes stay off until a monthly limit is set or the mission permit is on. Codex signed in with an API key stays disabled either way.")),
      h("div", { class: "section" }, h("div", { class: "row between" }, h("span", { id: "permitLbl" }, h("label", {}, "Legacy mission permit")), h("div", { class: "row" }, h("span", { class: "muted" }, permitOn ? "On" : "Off"), sw)),
        h("p", { class: "muted", id: "permitDesc" }, "Optional development test envelope. Turned off automatically every time Studio restarts.")),
      h("div", { class: "section" }, h("div", { class: "row between" }, h("span", { id: "liveLbl" }, h("label", {}, "Live roundtables")), h("div", { class: "row" }, h("span", { class: "muted" }, liveOn ? "On" : "Off"), liveSw)),
        h("p", { class: "muted", id: "liveDesc" }, "Lets approved providers talk to each other in brokered, time-boxed sessions. Off by default. Each session still needs your roster, sharing acknowledgement and caps."))),
    // Cancelled or cut-off API calls keep their reservation as unresolved exposure until the owner enters the real charge.
    ...(() => {
      const amb = (e.ledger || []).filter((r) => r.status === "ambiguous");
      if (!amb.length) return [];
      return [h("div", { class: "section" }, h("h3", {}, `Unresolved exposure (${amb.length})`),
        h("p", { class: "muted" }, "These calls stopped before the Codex API reported usage, so their full reservation is still held. Check the Codex API usage dashboard (platform.openai.com) and enter the real charge."),
        ...amb.map((r) => h("div", { class: "row between" },
          h("span", {}, `${routeLabel(r.route)} · ${r.purpose} · reserved ${fmtCost(r.reservation_usd)} · ${fmtTime(r.created)}`),
          btn("Resolve", async () => {
            const v = await dialog("Resolve unresolved exposure", [{ name: "actual_usd", label: "Actual charge from the Codex API usage dashboard (platform.openai.com), USD", required: true, value: "", placeholder: "e.g. 0.00004" },
              { name: "note", label: "Note (optional)", value: "" }], "Resolve");
            if (!v) return;
            const amt = Number(String(v.actual_usd).trim()); if (!isFinite(amt) || amt < 0) { banner("Enter the actual charge in USD, 0 or more.", "bad"); return; }
            await guard(async () => { await api("POST", `/api/ledger/${r.id}/resolve`, { actual_usd: amt, note: v.note }); banner("Exposure resolved from the usage dashboard.", "ok"); await renderEvidence(); });
          }, "sm", "check"))))];
    })());

  const plannerUi = buildCostPlanner(e, b);

  const projectForecastRows = (pl.project_forecasts || []).map((f) => h("tr", {},
    h("td", {}, f.name),
    h("td", { class: "num" }, `${f.open_steps} open / ${f.done_steps} done`),
    h("td", { class: "num" }, `${usd(f.hybrid_p50_usd)} – ${usd(f.hybrid_p90_usd)}`),
    h("td", { class: "num" }, `${usd(f.api_cascade_p50_usd)} – ${usd(f.api_cascade_p90_usd)}`),
    h("td", { class: "num" }, usd(f.actual_spend_usd)),
    h("td", {}, btn("Forecast", () => plannerUi.loadProject(f.project_id), "sm", "refresh"))));

  const savedPlanRows = (pl.saved_plans || []).map((s) => h("tr", {},
    h("td", {}, s.title),
    h("td", { class: "num" }, String(s.step_count)),
    h("td", {}, (s.config && s.config.strategy_label) || "—"),
    h("td", { class: "num" }, usd(s.totals && s.totals.cost_per_success_usd)),
    h("td", { class: "num" }, usd(s.budget_cap_usd)),
    h("td", { class: "num" }, usd(s.actual_usd)),
    h("td", {}, h("button", { class: "linkish", type: "button", onclick: () => guard(async () => {
      await api("POST", `/api/cost-plan/scenarios/${s.id}/archive`);
      banner("Scenario archived.", "ok");
      await renderEvidence();
    }) }, "Archive"))));

  const legacyMission = h("details", { class: "card legacy-mission" },
    h("summary", {}, `Legacy build mission envelope (settled ${usd(b.settled)} of ${usd(b.ceiling)} · permit ${b.permit ? "ON" : "off"})`),
    h("div", { class: "tiles" },
      tile("Mission ceiling", usd(b.ceiling), "historical dev envelope", "small"),
      tile("Settled (billed)", usd(b.settled), "actually charged", "small"),
      tile("Outstanding reservations", usd(b.outstanding), "held, not spent", "small"),
      tile("Unresolved exposure", usd(b.ambiguous), null, "small"),
      tile("Billable permit", b.permit ? "ON" : "off", null, "small"),
      tile("Phase", String(b.phase ?? "—"), null, "small")));

  const accCounts = { ok: 0, warn: 0, bad: 0, n: 0 };
  e.acceptance.forEach((a) => { accCounts[tone(a.status) || "n"]++; });
  const accBar = h("div", { class: "stackbar", role: "img", "aria-label": `Acceptance: ${accCounts.ok} passing, ${accCounts.warn} pending, ${accCounts.bad} failing, ${accCounts.n} other` },
    ...Object.entries(accCounts).filter(([, n]) => n).map(([k, n]) => { const i = h("i", { class: k }); i.style.flexGrow = String(n); return i; }));

  const topSections = [
    section("Plan & goal cost planner", "Dynamic pre-flight modeling with quadratic O(N²) agent-loop growth, retry cost-per-success, P10–P90 bands, and SQLite history calibration. Estimates are non-binding.",
      plannerUi.card),
    (projectForecastRows.length || savedPlanRows.length) ? section("Active project plans & saved scenarios", "Live rollups from open project checklists and archived-safe saved goal budgets.",
      projectForecastRows.length ? table(["Project", "Plan items", "Hybrid (P50–P90)", "API cascade (P50–P90)", "Actual spent", ""], projectForecastRows) : null,
      savedPlanRows.length ? table(["Saved scenario", "Steps", "Strategy", "Expected", "Cap", "Actual", ""], savedPlanRows) : null) : null,
    section("Actual spend & guardrails (this month)", "Live ledger figures for normal operating spend. Metered routes still reserve worst-case cost before dispatch.",
      h("div", { class: "tiles" },
        tile("Monthly operating limit", usd(b.runtime_limit), b.runtime_limit ? "set by you" : "not set", "lead"),
        tile("Settled this month", usd(b.runtime_month_settled)),
        tile("Outstanding this month", usd(b.runtime_month_outstanding)),
        tile("Remaining this month", usd(b.runtime_month_remaining))),
      h("div", { class: "tiles" },
        tile("Subscription-included runs ($0)", String(b.included_uses ?? "—"), "zero incremental spend", "small"),
        tile("Metered calls", String(b.metered_calls ?? "—"), null, "small"),
        tile("Unresolved exposure", usd(b.ambiguous), null, "small")),
      legacyMission),
    spend];
  const more = h("details", { class: "card", id: "evmore" },
    h("summary", {}, icon("evidence", "sm"), h("span", { class: "st" }, "More evidence"), h("span", { class: "faint" }, "Acceptance matrix, task outcomes, latency, workflow measurements, backup and restore test")),
    h("div", { class: "evmore-body" },
    section("Acceptance matrix", e.acceptance.length ? `${e.acceptance.length} requirement(s)` : null,
      e.acceptance.length ? h("div", { class: "card" }, accBar, h("div", { class: "legend" },
        h("span", {}, h("span", { class: "dot ok" }), `${accCounts.ok} passing`), h("span", {}, h("span", { class: "dot warn" }), `${accCounts.warn} pending`),
        h("span", {}, h("span", { class: "dot bad" }), `${accCounts.bad} failing`), accCounts.n ? h("span", {}, h("span", { class: "dot" }), `${accCounts.n} other`) : null)) : null,
      e.acceptance.length ? table(["ID", "Requirement", "Implementation", "Test", "Status", "Evidence / limitation"], e.acceptance.map((a) => h("tr", {}, h("td", {}, h("code", {}, a.id)), h("td", { class: "wrap" }, a.requirement), h("td", { class: "wrap" }, a.implementation), h("td", {}, a.test), h("td", {}, statePill(a.status)), h("td", { class: "wrap" }, a.evidence))))
        : empty("check", "No acceptance file", "The acceptance matrix appears once docs/acceptance.json is present.")),
    section("Task success and recovery", `${e.tasks.total} run(s) recorded.`,
      h("div", { class: "tiles" }, tile("Runs recorded", String(e.tasks.total), null, "small"), tile("Restart reconciliations", String(e.tasks.reconciliations), null, "small"),
        tile("Open repair packets", String(e.tasks.repairs.filter((r) => /^(OPEN|EXPORTED)/.test(r.status)).length), null, "small")),
      Object.keys(e.tasks.by_state).length ? h("div", { class: "row" }, ...Object.entries(e.tasks.by_state).map(([s, n]) => statePill(`${s}: ${n}`))) : null,
      e.tasks.total ? null : h("p", { class: "muted" }, "No runs yet. Counts appear after real use."),
      e.tasks.repairs.length ? table(["Repair", "Task", "Signature", "Contract", "Status", ""], e.tasks.repairs.map((r) => h("tr", {}, h("td", {}, h("code", {}, r.id)), h("td", {}, r.task_id), h("td", { class: "wrap" }, r.signature), h("td", {}, r.contract), h("td", {}, statePill(r.status)),
        h("td", {}, h("button", { class: "linkish", type: "button", onclick: () => guard(async () => { const x = await api("POST", `/api/repairs/${r.id}/export`); banner(`${x.note} ${x.packet}`, "ok"); await renderEvidence(); }) }, "Export packet"),
          /^(OPEN|EXPORTED)/.test(r.status) ? h("button", { class: "linkish", type: "button", onclick: async () => {
            const v = await dialog("Mark repair resolved", [{ name: "note", label: "What did you check?", type: "textarea", required: true, value: "", help: "This confirms you reviewed the uncertain effects of this task (for example, files it may have changed). It unblocks new agent tasks in this project." }], "Mark resolved");
            if (!v) return;
            await guard(async () => { await api("POST", `/api/repairs/${r.id}/resolve`, { note: v.note }); banner("Repair marked resolved by owner.", "ok"); await renderEvidence(); });
          } }, "Mark resolved") : null))), "Repair packets (Foreman). Studio never replays or repairs automatically.") : null),
    section("Provider latency (completed runs)", "Provider wait measured from process start to exit. Small samples are shown individually; no confidence claims.",
      e.latency.length ? table(["Route/mode", "n", "Median s", "Min", "Max", "Last samples"], e.latency.map((l) => h("tr", {}, h("td", {}, routeLabel(l.route)), h("td", { class: "num" }, l.n), h("td", { class: "num" }, l.median_s), h("td", { class: "num" }, l.min_s), h("td", { class: "num" }, l.max_s), h("td", {}, l.samples.join(", ")))))
        : h("p", { class: "muted" }, "No completed runs yet.")),
    section("Workflow measurements", "Record the same task done the old way and in Studio. Without owner trials, any time saving stays unverified; no time-saving claim is made here.",
      h("div", { class: "card" }, h("div", { class: "measure" }, m.label, m.workflow, m.elapsed_s, m.manual_steps, m.app_switches, btn("Record", () => guard(async () => { await api("POST", "/api/workflow-measure", Object.fromEntries(Object.entries(m).map(([k, el]) => [k, el.value]))); await renderEvidence(); }), "", "plus"))),
      e.workflow.length ? table(["Label", "Workflow", "Seconds", "Steps", "App switches", "When"], e.workflow.map((w) => h("tr", {}, h("td", {}, w.label || ""), h("td", {}, w.workflow || ""), h("td", { class: "num" }, w.elapsed_s || ""), h("td", { class: "num" }, w.manual_steps || ""), h("td", { class: "num" }, w.app_switches || ""), h("td", {}, fmtTime(w.at)))))
        : h("p", { class: "muted" }, "No measurements recorded.")),
    e.research.length ? section("Research background", "External studies are background, not Aesop Studio results.",
      table(["Source", "Context", "Method", "Result", "Limitations", "Decision"], e.research.map((r) => h("tr", {}, h("td", {}, h("a", { href: r.url, rel: "noopener noreferrer", target: "_blank" }, r.source)), h("td", { class: "wrap" }, r.context), h("td", { class: "wrap" }, r.method), h("td", { class: "wrap" }, r.result), h("td", { class: "wrap" }, r.limitations), h("td", { class: "wrap" }, r.decision))))) : null,
    section("Backup", "Archives Studio data locally; the restore test unpacks the latest backup into a separate folder.",
      h("div", { class: "row" }, btn("Create backup", () => guard(async () => { const r = await api("POST", "/api/backup"); banner(`Backup written: ${r.archive}`, "ok"); }), "", "db"),
        btn("Test restore of latest backup", () => guard(async () => { const r = await api("POST", "/api/backup/verify"); banner(r.ok ? `Restore test passed in ${r.target}. ${r.reauth}` : `Restore test FAILED: ${JSON.stringify(r)}`, r.ok ? "ok" : "bad"); }), "", "refresh")))));
  $("view").replaceChildren(...[usageSection(e.usage), ...topSections, more].filter(Boolean));
}

boot();
