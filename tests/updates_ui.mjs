// 1.3: Settings > Updates and the update card on Home (web/updates.js on top of app.js).
// Dependency-free (see ui_harness.mjs). Run: node tests/updates_ui.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { makeUI } from "./ui_harness.mjs";

const settle = () => new Promise((r) => setImmediate(r));
const text = (el) => el.textContent;
const byText = (root, tag, words) => root.querySelectorAll(tag).find((b) => text(b).includes(words));
const body = (req) => JSON.parse(req.options.body);

function load() {
  const env = makeUI();
  const { context, document } = env;
  const proto = Object.getPrototypeOf(document.createElement("x"));
  proto.replaceWith = function (n) { const p = this.parentNode; if (!p) return; const i = p.children.indexOf(this); p.children[i] = n; n.parentNode = p; };
  proto.closest = function () { return null; };
  document.getElementById = (id) => document.querySelector("#" + id);
  const app = document.createElement("div"); app.setAttribute("id", "app"); document.body.appendChild(app);
  const toasts = document.createElement("div"); toasts.setAttribute("id", "toasts"); document.body.appendChild(toasts);
  vm.runInContext(fs.readFileSync(new URL("../web/updates.js", import.meta.url), "utf8"), context);
  const upd = context.window.SnapLabUpdates;
  assert.ok(upd, "updates.js registered itself");
  env.ui.S.route = { name: "settings" };
  return { ...env, upd };
}

const LATEST = { version: "1.3.1", tag: "v1.3.1", name: "SnapLab 1.3.1", url: "https://github.com/So-Zes/snaplab/releases/tag/v1.3.1",
  notes: "**New:** automatic updates\n<img src=x onerror=alert(1)>", published: "2026-12-02T00:00:00Z" };
const VIEW = { current: "1.3.0", latest: LATEST, available: true, mode: "auto", checked: "2026-12-02T09:00:00+09:00", error: null,
  installable: true, why_not: null, changed: [], busy: null, last_result: null, result_seen: true, skipped: [], dismissed: null };

{ // Settings: versions, notes drawn safely, Update now, Check now, and the three modes
  const { upd, requests, context } = load();
  upd.setView(VIEW);
  const card = upd.settingsCard();
  assert.equal(card.attrs.id, "set-updates");
  assert.ok(text(card).includes("SnapLab 1.3.0") && text(card).includes("SnapLab 1.3.1"), text(card));
  assert.ok(text(card).includes("updates.ready"));
  assert.ok(text(card).includes("updates.waiting"), "auto mode says when it installs");
  const notes = card.querySelector(".upd-notes-body");
  assert.ok(notes.html.includes("<strong>New:</strong>"));
  assert.ok(!notes.html.includes("<img"), "release notes are escaped: " + notes.html);
  context.reply = (path, opts) => (path === "/api/updates" ? { updates: { ...VIEW, busy: { step: "prepare", to: "1.3.1", from: "1.3.0" } } } : {});
  await byText(card, "button", "updates.install").emit("click");
  await settle();
  assert.deepEqual(body(requests.find((r) => r.path === "/api/updates" && r.options.method === "POST")), { action: "apply" });
  const modes = card.querySelectorAll(".upd-mode");
  assert.equal(modes.length, 3);
  assert.ok(text(modes[0]).includes("updates.mode.ask"), "1.3.6: the default (ask) comes first");
  assert.ok(text(modes[1]).includes("updates.mode.auto"));
  assert.equal(modes[1].attrs["aria-checked"], "true");
  assert.equal(modes[0].attrs["aria-checked"], "false");
  context.reply = () => ({ updates: { ...VIEW, mode: "ask" } });
  await modes[0].emit("click");
  await settle();
  assert.deepEqual(body(requests.filter((r) => r.options.method === "POST").at(-1)), { action: "mode", mode: "ask" });
  context.reply = () => ({ updates: { ...VIEW, available: false, latest: { ...LATEST, version: "1.3.0" } } });
  await byText(upd.settingsCard(), "button", "updates.check").emit("click");
  await settle(); await settle();
  assert.deepEqual(body(requests.filter((r) => r.options.method === "POST").at(-1)), { action: "check" });
}

{ // a copy that cannot be updated says why, and offers no Update button
  const { upd } = load();
  upd.setView({ ...VIEW, installable: false, why_not: "local_edits", changed: ["snaplab/app.py"] });
  const card = upd.settingsCard();
  assert.ok(text(card).includes("updates.cannot") && text(card).includes("snaplab/app.py"));
  assert.equal(byText(card, "button", "updates.install"), undefined);
}

{ // progress while it runs, and "restarting" while the PC does not answer
  const { upd } = load();
  upd.setView({ ...VIEW, busy: { step: "check", to: "1.3.1", from: "1.3.0" } });
  const card = upd.settingsCard();
  assert.ok(text(card).includes("updates.busy") && text(card).includes("updates.step.check"), text(card));
  assert.equal(byText(card, "button", "updates.install"), undefined, "no second update while one runs");
  const home = upd.homeCard();
  assert.ok(text(home).includes("updates.step.check"));
}

{ // the result: "Updated to 1.3.1" or "Kept 1.3.0 because ..."
  const { upd, requests, context } = load();
  upd.setView({ ...VIEW, available: false, latest: LATEST, current: "1.3.1", result_seen: false,
    last_result: { id: "u-1", ok: true, from: "1.3.0", to: "1.3.1", now: "1.3.1" } });
  assert.ok(text(upd.settingsCard()).includes('updates.done{"version":"1.3.1"}'));
  const home = upd.homeCard();
  assert.ok(text(home).includes("updates.home.done"));
  context.reply = () => ({ updates: { ...VIEW, result_seen: true } });
  await byText(home, "button", "common.close").emit("click");
  await settle();
  assert.deepEqual(body(requests.at(-1)), { action: "dismiss" });
  upd.setView({ ...VIEW, result_seen: false, skipped: ["1.3.1"],
    last_result: { id: "u-2", ok: false, from: "1.3.0", to: "1.3.1", now: "1.3.0", reason: "not_started", rolled_back: true } });
  const kept = upd.resultText({ ok: false, from: "1.3.0", to: "1.3.1", reason: "not_started" });
  assert.ok(kept.startsWith("updates.kept"), kept);
  assert.ok(kept.includes("updates.why.not_started"), kept);
  assert.ok(text(upd.settingsCard()).includes("updates.skipped"));
  assert.ok(text(upd.homeCard()).includes("updates.home.kept"));
}

{ // 1.3.1: a version that is ready is the Update button at the top right (ask and auto), not a card on Home
  const { upd, ui, requests, context } = load();
  const EXT = context.window.SnapLabUI.EXT;
  assert.ok(Array.isArray(EXT.top), "app.js has the top bar extension point");
  assert.ok(EXT.top.includes(upd.pill), "updates.js put its button in the top bar");
  upd.setView({ ...VIEW, mode: "ask" });
  assert.equal(upd.homeCard(), null, "no card on Home");
  const p = upd.pill();
  assert.equal(p.attrs.id, "upd-pill");
  assert.ok(!("hidden" in p.attrs) && text(p).includes("updates.pill"), text(p));
  await p.emit("click");
  const sh = ui.activeSheets.at(-1).panel;
  assert.ok(text(sh).includes('updates.home.ready{"version":"1.3.1"}'), text(sh));
  assert.ok(sh.querySelector(".upd-notes-body").html.includes("<strong>New:</strong>"), "the notes are in it");
  context.reply = () => ({ updates: { ...VIEW, busy: { step: "prepare", to: "1.3.1", from: "1.3.0" } } });
  await byText(sh, "button", "updates.install").emit("click");
  await settle();
  assert.deepEqual(body(requests.filter((r) => r.options.method === "POST").at(-1)), { action: "apply" });
  assert.ok(text(upd.pill()).includes("updates.pill.busy"), "while it runs, the button says so");
  upd.setView({ ...VIEW, mode: "auto" });
  assert.ok(!("hidden" in upd.pill().attrs), "auto: shown until it installs by itself");
  assert.ok(text(upd.settingsCard()).includes("updates.waiting"));
  for (const v of [{ ...VIEW, mode: "off" }, { ...VIEW, available: false }, { ...VIEW, installable: false, why_not: "local_edits" },
                   { ...VIEW, skipped: ["1.3.1"] }]) {
    upd.setView(v);
    assert.ok("hidden" in upd.pill().attrs, JSON.stringify(v).slice(0, 80));
  }
}

{ // the language files have every string the screen and the server use
  const read = (code) => fs.readFileSync(new URL(`../web/i18n/${code}.js`, import.meta.url), "utf8");
  const src = fs.readFileSync(new URL("../web/updates.js", import.meta.url), "utf8") + fs.readFileSync(new URL("../snaplab/updater.py", import.meta.url), "utf8");
  const keys = new Set([...src.matchAll(/"((?:updates|push\.update|act\.update)\.[a-z_.]+)"/g)].map((m) => m[1]));
  keys.delete("updates.updated");              // the event name, not a string
  for (const k of [...keys]) if (k.endsWith(".")) keys.delete(k);   // prefixes such as "updates.why." + code
  const reasons = ["not_started", "switch_failed", "packages_failed", "stop_failed", "error", "fetch_failed", "verify_failed",
    "local_commits", "local_edits", "not_official", "branch", "detached", "not_git", "no_git", "git_error"];
  reasons.forEach((r) => keys.add("updates.why." + r));
  ["prepare", "stop", "switch", "packages", "start", "check", "rollback", "worker"].forEach((s) => keys.add("updates.step." + s));
  ["running", "failed", "needs_you"].forEach((w) => keys.add("updates.worker." + w));
  ["auto", "ask", "off"].forEach((m) => { keys.add("updates.mode." + m); keys.add("updates.mode." + m + ".d"); });
  for (const code of ["en", "ja", "ru"]) {
    const file = read(code);
    for (const k of keys) assert.ok(file.includes(`"${k}":`), `${code}.js lacks ${k}`);
  }
  const ja = read("ja");
  assert.ok(ja.includes('"updates.kept": "{reason}ため、{old} のままにしました。"'));
}

{ // 1.3.6: "ask" is the default. Its Update button is shown (desktop and phone draw the same top bar), opens the
  // notes and Update now, and the settings name ask as the default in every language.
  const { upd, ui, requests, context } = load();
  upd.setView({ ...VIEW, mode: "ask" });
  const card = upd.settingsCard();
  assert.ok(!text(card).includes("updates.waiting"), "ask mode does not promise to install by itself");
  const modes = card.querySelectorAll(".upd-mode");
  assert.equal(modes[0].attrs["aria-checked"], "true");
  const p = upd.pill();
  assert.ok(!("hidden" in p.attrs) && text(p).includes("updates.pill") && p.attrs.id === "upd-pill", "the Update button is visible: " + JSON.stringify(p.attrs));
  await p.emit("click");
  const sh = ui.activeSheets.at(-1).panel;
  assert.ok(!text(sh).includes("updates.waiting"));
  context.reply = () => ({ updates: { ...VIEW, mode: "ask", busy: { step: "prepare", to: "1.3.1", from: "1.3.0" } } });
  await byText(sh, "button", "updates.install").emit("click");
  await settle();
  assert.deepEqual(body(requests.filter((r) => r.options.method === "POST").at(-1)), { action: "apply" });
  const css = fs.readFileSync(new URL("../web/app.css", import.meta.url), "utf8");
  assert.ok(!/\.upd-pill\s*\{[^}]*display:\s*none/.test(css), "the button is never hidden by the stylesheet");
  const read = (code) => fs.readFileSync(new URL(`../web/i18n/${code}.js`, import.meta.url), "utf8");
  assert.ok(read("en").includes('"updates.mode.ask": "Ask me first (default)"'));
  assert.ok(read("ja").includes('"updates.mode.ask": "先に聞く（既定）"'));
  assert.ok(read("ru").includes('"updates.mode.ask": "Сначала спросить меня (по умолчанию)"'));
  for (const code of ["en", "ja", "ru"]) assert.ok(!/"updates\.mode\.auto": "[^"]*(recommended|おすすめ|рекомендуется)/.test(read(code)), code);
}

console.log("updates_ui ok");
