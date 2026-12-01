// Spaces (1.3), dependency-free: the bridge between SnapLab's page and a space's sandboxed frame (web/spaces.js),
// the space object inside the frame (snaplab/spaces_assets/sdk.js) and the Scriptable widget script.
// Run: node tests/spaces_ui.mjs. The real sandbox in Chrome is checked by python tests/spaces_browser.py.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

const read = (p) => fs.readFileSync(new URL(p, import.meta.url), "utf8");
const settle = async (n = 6) => { for (let i = 0; i < n; i++) await new Promise((r) => setImmediate(r)); };

// ---------------------------------------------------------------- web/spaces.js: the bridge
function makeEl(tag, attrs) {
  const el = { tag, attrs: attrs || {}, children: [], style: { setProperty() {} }, dataset: {}, hidden: false, events: {},
    classList: { add() {}, remove() {}, toggle() {} }, appendChild(c) { this.children.push(c); return c; }, insertBefore(c) { this.children.unshift(c); },
    replaceChildren(...c) { this.children = c; }, remove() {}, querySelector() { return null; }, querySelectorAll() { return []; },
    addEventListener(t, f) { (this.events[t] ||= []).push(f); } };
  return el;
}
function loadSpaces() {
  const listeners = {}, timers = [], posted = [], requests = [];
  // like the browser's: stored items are the object's own keys (Object.keys(localStorage) lists them)
  const storage = {};
  Object.defineProperties(storage, { getItem: { value: (k) => (Object.hasOwn(storage, k) ? storage[k] : null) },
    setItem: { value: (k, v) => { storage[k] = String(v); } }, removeItem: { value: (k) => { delete storage[k]; } } });
  let frame = null, reply = () => ({});
  const window = { addEventListener: (t, f) => (listeners[t] ||= []).push(f), removeEventListener: (t, f) => { listeners[t] = (listeners[t] || []).filter((x) => x !== f); } };
  const context = vm.createContext({
    window, navigator: { onLine: true, userAgent: "iPhone" }, console,
    document: { documentElement: { dataset: { iconTheme: "light" } }, body: { appendChild() {} }, querySelector: () => null },
    getComputedStyle: () => ({ paddingBottom: "34px", paddingLeft: "0px", paddingRight: "0px" }),
    MutationObserver: class { observe() {} disconnect() {} },
    localStorage: storage,
    setTimeout: (fn) => { timers.push(fn); return timers.length; }, clearTimeout() {},
  });
  vm.runInContext(read("../web/spaces.js"), context);
  const S = { route: { name: "space", id: "sp-00000001" }, bots: [{ id: "b-1", name: "Marlin", orchestrator: true }], rooms: [{ id: "r-1", kind: "dm", bots: ["b-1"] }], lang: "en" };
  const ui = {
    S, t: (k, v) => k + (v ? JSON.stringify(v) : ""), icon: () => makeEl("span"),
    h: (tag, attrs, ...kids) => { const el = makeEl(tag, attrs); el.children = kids.flat(); if (tag === "iframe") { el.contentWindow = { postMessage: (m) => posted.push(m) }; frame = el; } return el; },
    api: async (path, body) => { requests.push({ path, body }); const r = await reply(path, body); if (r instanceof Error) throw r; return r; },
    toast: (text) => posted.push({ toast: text }), fail() {}, sheet() { return { close() {} }; }, screen() {}, go: (x) => { S.went = x; },
    bot: (id) => S.bots.find((b) => b.id === id), relTime: () => "now", render() {}, typing: () => false, fab: () => makeEl("button"), field: () => makeEl("label"),
    widgetEl: () => makeEl("div"), avatar: () => makeEl("span"), confirmSheet: async () => true,
  };
  const SP = window.SnapSpaces;
  SP.init(ui);
  return { SP, ui, S, listeners, timers, storage, posted, requests, get frame() { return frame; }, set reply(fn) { reply = fn; } };
}
const send = (t, data, source) => (t.listeners.message || []).forEach((f) => f({ source: source || t.frame.contentWindow, data }));

{ // the bridge answers the space's own app only, for that space only
  const t = loadSpaces();
  t.SP.setList([{ id: "sp-00000001", name: "Trip", version: 2, bot: "b-1", pins: { home: false, dashboard: false } }]);
  await t.SP.renderSpace("sp-00000001");
  assert.ok(t.frame, "a frame was made");
  assert.match(t.frame.attrs.src, /^\/spaces\/sp-00000001\/frame\?v=2&theme=light&lang=en$/);
  assert.equal(t.frame.attrs.sandbox.includes("allow-same-origin"), false, "never the same origin as SnapLab");
  t.reply = (path) => (path.endsWith("/data") ? { data: { n: 1 }, rev: 5 } : {});
  send(t, { snaplabSpace: 1, space: "sp-00000001", id: 1, op: "update", args: { ops: [{ op: "inc", path: "n" }] } }, { postMessage() {} });
  send(t, { snaplabSpace: 1, space: "sp-99999999", id: 2, op: "update", args: { ops: [] } });
  await settle();
  assert.equal(t.requests.length, 0, "messages from another window or another space are ignored");
  send(t, { snaplabSpace: 1, space: "sp-00000001", id: 3, op: "update", args: { ops: [{ op: "inc", path: "n" }] } });
  await settle();
  assert.deepEqual(JSON.parse(JSON.stringify(t.requests.at(-1))), { path: "/api/spaces/sp-00000001/data", body: { ops: [{ op: "inc", path: "n" }] } });
  const r3 = t.posted.find((m) => m.reply === 3);
  assert.equal(r3.ok, true);
  assert.equal(r3.value.rev, 5);
  send(t, { snaplabSpace: 1, id: 4, op: "evil", args: {} });
  await settle();
  assert.equal(t.posted.find((m) => m.reply === 4).ok, false, "unknown requests are refused");
  send(t, { snaplabSpace: 1, id: 5, op: "ready", args: {} });
  await settle();
  assert.deepEqual(JSON.parse(JSON.stringify(t.posted.find((m) => m.event === "safe").safe)), { top: 0, bottom: 34, left: 0, right: 0 });
  assert.ok(t.posted.some((m) => m.event === "theme" && m.theme === "light"));

  // live data from another device or a bot reaches the frame
  t.SP.onEvent({ type: "spaces.data", space: "sp-00000001", data: { n: 9 }, rev: 9, by: "Marlin" });
  assert.ok(t.posted.some((m) => m.event === "data" && m.rev === 9 && m.by === "Marlin"));

  // ask: posted to the bot's chat, answered by the bot's next finished reply in that room
  t.reply = (path) => (path.endsWith("/ask") ? { room: "r-1", bot: "b-1", message: "m-1" } : {});
  send(t, { snaplabSpace: 1, id: 6, op: "ask", args: { text: "Tip?" } });
  await settle();
  assert.equal(t.posted.find((m) => m.reply === 6), undefined, "waits for the reply");
  t.SP.onEvent({ type: "message.done", room: "r-other", message: { role: "bot", bot: "b-1", text: "no" } });
  t.SP.onEvent({ type: "message.done", room: "r-1", message: { role: "bot", bot: "b-1", text: "Save 10% of each pay." } });
  await settle();
  assert.equal(t.posted.find((m) => m.reply === 6).value.text, "Save 10% of each pay.");

  // offline: the change waits on the phone and goes out when the PC is back
  t.reply = () => new TypeError("Failed to fetch");
  send(t, { snaplabSpace: 1, id: 7, op: "update", args: { ops: [{ op: "append", path: "entries", value: { id: "x" } }] } });
  await settle();
  assert.equal(t.posted.find((m) => m.reply === 7).value.queued, true);
  assert.equal(JSON.parse(t.storage["snaplab-space-queue:sp-00000001"]).length, 1);
  assert.ok(t.posted.some((m) => m.event === "online" && m.online === false));
  t.reply = (path, body) => ({ data: { entries: [{ id: "x" }] }, rev: 10 });
  while (t.timers.length) t.timers.shift()();
  await settle(12);
  assert.equal(Object.hasOwn(t.storage, "snaplab-space-queue:sp-00000001"), false, "the queue is sent and emptied");
  assert.ok(t.posted.some((m) => m.event === "data" && m.rev === 10));
  t.SP.leave();
  assert.equal((t.listeners.message || []).length, 0, "leaving the space removes the bridge");
}

{ // a space's checklist on the dashboard is text (it is ticked inside the space), and the card opens the space
  const t = loadSpaces();
  let shown = null;
  t.ui.widgetEl = (w) => { shown = w; return makeEl("div"); };
  t.SP.setList([{ id: "sp-00000002", name: "Week", color: "#8B5CF6", pins: { home: true, dashboard: true },
    card: { type: "list", title: "Week", items: [{ text: "Swim", done: false }, { text: "Shop", done: true }] } }]);
  const cards = t.SP.dashboardCards();
  assert.equal(cards.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(shown.items)), [{ text: "Swim" }, { text: "✓ Shop" }]);
  assert.ok(t.SP.homeSection(), "a space pinned to Home shows there");
  assert.equal(t.SP.cardButton({ id: "x", _space: true }), null, "no phone button on a space's own card");
  assert.ok(t.SP.cardButton({ id: "groceries", title: "Groceries" }), "a bot's card can go on the phone's home screen");
}

// ---------------------------------------------------------------- sdk.js: window.space inside the frame
{
  const host = { posted: [], postMessage(m) { this.posted.push(m); } };
  const listeners = [];
  const root = { attrs: {}, setAttribute(k, v) { this.attrs[k] = v; }, style: { props: {}, setProperty(k, v) { this.props[k] = v; } } };
  const win = { __snaplabSpace: { id: "sp-00000001", name: "Trip", data: { goal: 10, entries: [{ id: "a", amount: 1 }] }, rev: 3, theme: "dark", lang: "ja", bot: "Marlin", files: { "notes.md": "# hi" } },
    addEventListener: (t, f) => listeners.push(f) };
  win.parent = host;
  const ctx = vm.createContext({ window: win, document: { documentElement: root }, setTimeout, Promise, JSON, Object, Array, Number, String, Error });
  vm.runInContext(read("../snaplab/spaces_assets/sdk.js"), ctx);
  const space = win.space;
  assert.equal(root.attrs["data-theme"], "dark");
  assert.equal(space.lang, "ja");
  assert.equal(space.file("notes.md"), "# hi");
  assert.equal(win.__snaplabSpace, undefined, "the boot data is not left on window");
  assert.equal(host.posted[0].op, "ready");
  const seen = [];
  space.onChange((d, by) => seen.push([JSON.stringify(d), by]));
  const done = space.update([{ op: "append", path: "entries", value: { id: "b", amount: 4 } }, { op: "inc", path: "goal", value: 5 },
    { op: "merge", path: "entries", where: { id: "a" }, value: { amount: 2 } }, { op: "remove", path: "entries", where: { id: "zz" } }]);
  assert.deepEqual(JSON.parse(JSON.stringify(space.data)), { goal: 15, entries: [{ id: "a", amount: 2 }, { id: "b", amount: 4 }] }, "applied at once");
  const msg = host.posted.at(-1);
  assert.equal(msg.op, "update");
  assert.equal(msg.space, "sp-00000001");
  listeners.forEach((f) => f({ source: { other: true }, data: { snaplabSpace: 1, reply: msg.id, ok: true, value: { data: { forged: true }, rev: 99 } } }));
  assert.equal(space.data.forged, undefined, "replies from anything but SnapLab's page are ignored");
  listeners.forEach((f) => f({ source: host, data: { snaplabSpace: 1, reply: msg.id, ok: true, value: { data: { goal: 15, entries: [] }, rev: 4 } } }));
  await done;
  assert.equal(space.rev, 4);
  listeners.forEach((f) => f({ source: host, data: { snaplabSpace: 1, event: "data", data: { old: true }, rev: 2 } }));
  assert.equal(space.data.old, undefined, "older data does not replace newer");
  listeners.forEach((f) => f({ source: host, data: { snaplabSpace: 1, event: "safe", safe: { bottom: 34 } } }));
  assert.equal(root.style.props["--sl-safe-bottom"], "34px");
  await assert.rejects(space.update({ op: "append", path: "goal", value: 1 }), /append needs a list/);
  assert.equal(space.data.goal, 15, "a change that fails leaves the data as it was");
  assert.ok(seen.length >= 2);
}

// ---------------------------------------------------------------- the Scriptable widget script
{
  const src = read("../snaplab/spaces_assets/scriptable.js").replace("__SNAPLAB_WIDGET_URL__", "https://pc.tail.ts.net:8445/widget/abc.json")
    .replace("__SNAPLAB_WIDGET_TITLE__", "Trip").replace("__SNAPLAB_LANG__", "en");
  const AsyncFunction = Object.getPrototypeOf(async function () {}).constructor;
  const cards = [{ type: "progress", value: 42, note: "$420 / $1000" }, { type: "stat", value: "12", unit: "kg", note: "n" },
    { type: "list", items: [{ text: "a", done: true }, { text: "b", meta: "m" }] }, { type: "note", text: "hello" },
    { type: "table", columns: ["a"], rows: [["1"], ["2"]] }, { type: "bars", items: [{ label: "x", value: 3 }, { label: "y", value: 0 }], unit: "h" }];
  for (const family of ["small", "medium", "large", "accessoryRectangular", "accessoryInline", "accessoryCircular"]) {
    for (const card of cards) {
      let widget = null, offline = false;
      const stack = () => ({ addText: (t) => ({ text: t }), addSpacer() {}, addStack: stack, addImage: () => ({}), centerAlignContent() {}, bottomAlignContent() {} });
      class ListWidget { constructor() { widget = this; Object.assign(this, stack()); this.setPadding = () => {}; } }
      const files = {};
      const api = {
        args: { widgetParameter: family === "large" ? "https://other.tail.ts.net/widget/xyz.json" : "" }, config: { widgetFamily: family, runsInWidget: true },
        FileManager: { local: () => ({ joinPath: (a, b) => a + "/" + b, documentsDirectory: () => "/docs", writeString: (p, s) => { files[p] = s; }, fileExists: (p) => p in files, readString: (p) => files[p] }) },
        Color: Object.assign(class { constructor(h) { this.h = h; } }, { dynamic: (a, b) => ({ a, b }) }),
        Request: class { constructor(url) { this.url = url; this.response = { statusCode: 200 }; } async loadJSON() { if (offline) throw new Error("offline"); this.seen = this.url;
          return { v: 1, kind: "space", title: "Trip", icon: "💰", color: "#12A37F", open_url: "https://pc/#/space/sp-1", card, flat: { title: "Trip", value: "42%", note: "", percent: 42, lines: "", updated_hm: "09:00" } }; } },
        ListWidget, DrawContext: class { setFillColor() {} addPath() {} fillPath() {} getImage() { return {}; } }, Size: class {}, Path: class { addRoundedRect() {} }, Rect: class {},
        Font: new Proxy({}, { get: () => () => ({}) }), Script: { setWidget: (w) => { api.set = w; }, complete() {} },
      };
      await new AsyncFunction(...Object.keys(api).filter((k) => k !== "set"), src)(...Object.keys(api).filter((k) => k !== "set").map((k) => api[k]));
      assert.equal(api.set, widget, `${family} ${card.type}: the widget is set`);
      assert.equal(widget.url, "https://pc/#/space/sp-1", "a tap opens the space");
      assert.ok(widget.refreshAfterDate instanceof Date);
    }
  }
}
console.log("spaces_ui ok");
