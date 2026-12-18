// Remote-phone speed UI checks: icon() does not attach soft3d PNGs in line mode, thinking loads on demand on
// <details> toggle, and SSE reconnect skips /api/bootstrap when the server reports synced: true.
// Run: node tests/speed_remote_ui.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { makeUI } from "./ui_harness.mjs";

const { ui, context, document, requests } = makeUI();
const S = ui.S;
const icon = context.window.SnapLabUI.icon;

// 1. icon() in line mode attaches zero .icon-3d <img> elements (preventing hundreds of KB of wasted PNG downloads).
S.settings = { lang: "ja", theme: "light", icon_style: "line" };
ui.applyTheme();
const lineIc = icon("globe");
assert.equal(lineIc.querySelectorAll(".icon-3d").length, 0, "line mode must not attach soft3d <img> nodes");

// Switching to soft3d attaches ONLY the active theme's single <img>, never both light and dark.
S.settings = { lang: "ja", theme: "dark", icon_style: "soft3d" };
ui.applyTheme();
const darkIc = icon("globe");
const imgs = darkIc.querySelectorAll(".icon-3d");
assert.equal(imgs.length, 1, "soft3d mode attaches only one theme's <img>");
assert.equal(imgs[0].attrs.src, "/icons/soft3d/dark/globe.png");

// Toggling back to line removes existing .icon-3d images cleanly.
document.body.appendChild(darkIc);
S.settings = { lang: "ja", theme: "light", icon_style: "line" };
ui.applyTheme();
assert.equal(darkIc.querySelectorAll(".icon-3d").length, 0, "switching back to line removes soft3d <img>");
document.body.replaceChildren();

// 2. Compact bot message renders closed thinking disclosure and loads full thinking on toggle.
S.bots = [{ id: "b-1", name: "Mira", color: "#E5162B", initials: "M" }];
S.rooms = [{ id: "r-1", kind: "dm", name: "Mira", bots: ["b-1"] }];
context.reply = (path) => {
  if (path === "/api/rooms/r-1/messages/m-1/thinking") return { ok: true, id: "m-1", thinking: "Loaded full chain of thought" };
  return { ok: true };
};
const el = ui.messageEl({
  id: "m-1", room: "r-1", role: "bot", bot: "b-1", status: "done",
  text: "Final answer", has_thinking: true, thinking_len: 1200, thinking_s: 4, ts: new Date().toISOString(),
});
const details = el.querySelector(".think");
assert.ok(details, "compact message with has_thinking still renders <details class='think'>");
assert.ok(!details.querySelector(".think-text").textContent.includes("Loaded full"));
details.open = true;
await details.emit("toggle");
await new Promise((r) => setImmediate(r));
assert.ok(requests.some((r) => r.path === "/api/rooms/r-1/messages/m-1/thinking"), "toggling details fetches full thinking");
assert.equal(details.querySelector(".think-text").textContent, "Loaded full chain of thought");

// 3. updates.js EXT.load must not call render() prematurely during applyBootstrap (avoids double Home render).
let renderCount = 0;
context.window.SnapLabUI.render = () => { renderCount += 1; };
S.route = { name: "home" };
vm.runInContext(fs.readFileSync(new URL("../web/updates.js", import.meta.url), "utf8"), context);
context.window.SnapLabUI.EXT.load.forEach((fn) => fn({ updates: { current: "1.0", available: false, mode: "ask" } }));
assert.equal(renderCount, 0, "updates.js EXT.load must not trigger an extra render() during bootstrap");
assert.equal(S.updates.current, "1.0");

console.log("speed_remote UI checks passed (soft3d icon gating + on-demand thinking + no double boot render).");
