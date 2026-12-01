// The browser panel (#/browser/<session>) on a PC: live frames, Take over, clicks, keys straight to the page (IME text
// arrives finished), Ctrl+C to this PC, Ctrl+wheel zoom and the address bar. The phone's gestures, typing bar and key
// row are checked in a real Chrome with touch: python tests/browser_touch_check.py.
// Run: node tests/browser_panel_ui.mjs
import assert from "node:assert/strict";
import { makeUI } from "./ui_harness.mjs";

const { ui, requests, sources, context } = makeUI();
ui.S.sessions = [{ id: "s-0000abcd", title: "Sign in", harness: "codex" }];
ui.S.sessionDetail = ui.S.sessionDetail || {};
context.reply = (path, options) => {
  const body = options.body ? JSON.parse(options.body) : {};
  if (body.action === "copy") return { ok: true, text: "words from the page" };
  if (body.action === "input" && body.focus) return { ok: true, done: body.events.length, focus: { tag: "input", type: "email", editable: true, label: "Email" } };
  return { ok: true };
};
let clip = null;
context.navigator.clipboard = { writeText: async (text) => { clip = text; } };
const settle = () => new Promise((r) => setImmediate(r));
const posts = () => requests.filter((r) => r.options.method === "POST" && r.path === "/api/browser/s-0000abcd")
  .map((r) => JSON.parse(r.options.body));
const inputs = () => posts().filter((p) => p.action === "input").flatMap((p) => p.events);

const body = ui.browser("s-0000abcd");
assert.equal(sources.length, 1);
assert.equal(sources[0].url, "/api/browser/s-0000abcd/live?q=sharp", "a PC asks for the sharp picture");
const canvas = body.querySelector(".bp-canvas");
const typing = body.querySelector(".bp-type");
const chip = body.querySelector(".bp-drive");
const control = body.querySelector(".bp-control");
const fill = body.querySelector(".bp-fill");
assert.equal(body.querySelector(".bp-compose"), null, "a PC types straight into the page, without the phone's bar");
const state = (s) => sources[0].handlers.state({ data: JSON.stringify(s) });

// The agent's turn: the page is shown, input is off until Take over, and the bot's driving is plain to see.
state({ status: "ready", mode: "turn", holder: "agent", can_input: false, version: 1,
  tabs: [{ id: "T1", url: "https://example.com/login", title: "Log in", active: true }] });
assert.equal(chip.textContent, "browser.agent");
assert.ok(chip.className.includes("agent"));
assert.ok(!body.querySelector(".bp-watching").className.includes("hide"), "the 'bot is driving' band shows");
assert.equal(control.textContent, "browser.takeover");
assert.ok(fill.className.includes("hide"), "Fill login waits for the user to drive");
assert.equal(body.querySelector(".bp-url").value, "https://example.com/login");
assert.equal(typing.disabled, true);
sources[0].handlers.frame({ data: JSON.stringify({ seq: 1, w: 1000, h: 500, jpeg: "BBBB" }) });
assert.ok(canvas.drawn, "the frame is drawn");
await canvas.emit("pointerdown", { pointerType: "mouse", clientX: 64, clientY: 0, button: 0, buttons: 1, detail: 1 });
await settle();
assert.equal(inputs().length, 0, "no input before Take over");

await control.emit("click");
await settle();
assert.deepEqual(posts().at(-1), { action: "control", holder: "user" });

// The user drives: a click goes down and up (and asks what has the focus), keys go to the page as they are pressed.
state({ status: "ready", mode: "turn", holder: "user", can_input: true, version: 2,
  tabs: [{ id: "T1", url: "https://example.com/login", title: "Log in", active: true }] });
assert.equal(chip.textContent, "browser.you");
assert.ok(chip.className.includes("user"));
assert.ok(body.querySelector(".bp-watching").className.includes("hide"));
assert.equal(control.textContent, "browser.handback");
assert.ok(!fill.className.includes("hide"), "Fill login is offered while the user drives");
await canvas.emit("pointerdown", { pointerType: "mouse", clientX: 64, clientY: 0, button: 0, buttons: 1, detail: 1 });
await canvas.emit("pointerup", { pointerType: "mouse", clientX: 64, clientY: 0, button: 0, buttons: 0, detail: 1 });
await settle(); await settle();
const clicks = inputs().filter((e) => e.t === "down" || e.t === "up");
assert.deepEqual(clicks.map((e) => [e.t, e.x, e.y, e.button]), [["down", 0.25, 0, "left"], ["up", 0.25, 0, "left"]]);
assert.ok(posts().some((p) => p.action === "input" && p.focus === true), "a click asks what has the focus");

// Keys: a letter is a real key press with its text (games and shortcuts see it), Ctrl+A is a shortcut, Shift is held.
await typing.emit("keydown", { key: "a", code: "KeyA", keyCode: 65 });
await typing.emit("keyup", { key: "a", code: "KeyA", keyCode: 65 });
await typing.emit("keydown", { key: "a", code: "KeyA", keyCode: 65, ctrlKey: true });
await typing.emit("keyup", { key: "a", code: "KeyA", keyCode: 65, ctrlKey: true });
await typing.emit("keydown", { key: "F12", code: "F12", keyCode: 123 });
await typing.emit("keyup", { key: "F12", code: "F12", keyCode: 123 });
await settle(); await settle();
let keys = inputs().filter((e) => e.t === "key");
assert.deepEqual(keys.map((e) => [e.type, e.key, e.text || "", e.mods]),
  [["down", "a", "a", 0], ["up", "a", "", 0], ["down", "a", "a", 2], ["up", "a", "", 2], ["down", "F12", "", 0], ["up", "F12", "", 0]]);

// IME: the composed text goes once, when finished; Enter after it is a key.
await typing.emit("compositionstart");
typing.value = "にほんご";
await typing.emit("input", { isComposing: true, inputType: "insertCompositionText", data: "にほんご" });
await typing.emit("keydown", { key: "Process", keyCode: 229, isComposing: true });
await typing.emit("compositionend", { data: "日本語" });
await typing.emit("input", { isComposing: false, inputType: "insertCompositionText", data: "日本語" });
await typing.emit("keydown", { key: "Enter", code: "Enter", keyCode: 13 });
await typing.emit("keyup", { key: "Enter", code: "Enter", keyCode: 13 });
await settle(); await settle();
assert.deepEqual(inputs().filter((e) => e.t === "text"), [{ t: "text", text: "日本語" }], "composed text is sent once, when finished");
keys = inputs().filter((e) => e.t === "key").slice(6);
assert.deepEqual(keys.map((e) => [e.type, e.key, e.text || ""]), [["down", "Enter", "\r"], ["up", "Enter", ""]]);

// Ctrl+C copies the page's selection to this PC (never the page's own clipboard); Ctrl+V pastes this PC's text.
await typing.emit("keydown", { key: "c", code: "KeyC", keyCode: 67, ctrlKey: true });
await settle(); await settle(); await settle();
assert.ok(posts().some((p) => p.action === "copy"));
assert.equal(clip, "words from the page");
await typing.emit("paste", { clipboardData: { getData: () => "from this PC" } });
await settle(); await settle();
assert.ok(inputs().some((e) => e.t === "text" && e.text === "from this PC"));

// The wheel scrolls the page; Ctrl+wheel (a trackpad pinch) zooms the picture here instead.
const zoomTag = body.querySelector(".bp-zoomtag");
await canvas.emit("wheel", { clientX: 10, clientY: 10, deltaX: 0, deltaY: 120, deltaMode: 0 });
await settle(); await settle();
assert.ok(inputs().some((e) => e.t === "wheel" && e.dy === 120));
const wheels = inputs().filter((e) => e.t === "wheel").length;
await canvas.emit("wheel", { clientX: 10, clientY: 10, deltaX: 0, deltaY: -200, deltaMode: 0, ctrlKey: true });
await settle();
assert.equal(inputs().filter((e) => e.t === "wheel").length, wheels, "Ctrl+wheel is not sent to the page");
assert.ok(!zoomTag.className.includes("hide"), "the zoom shows");

// The address bar opens a page; Ctrl+L goes there instead of to the page.
body.querySelector(".bp-url").value = "example.org";
await body.querySelector(".bp-bar").emit("submit");
await settle();
assert.deepEqual(posts().at(-1), { action: "nav", to: "go", url: "example.org" });

// Between turns there is no agent to hand back to, and the user drives their own browser.
state({ status: "ready", mode: "host", holder: "user", can_input: true, version: 3, tabs: [] });
assert.equal(chip.textContent, "browser.host");
assert.ok(control.className.includes("hide"));

// Leaving the panel closes the stream.
ui.closeBrowserStream();
assert.equal(sources[0].closed, true);
console.log("Browser panel (PC): frames, who drives, Take over, clicks, keys and shortcuts, IME text, copy and paste, wheel and zoom, the address bar; the stream closes on leave.");
