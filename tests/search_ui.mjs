// Settings > Web search: the order of sources with their pauses, saving a key, removing it.
// Run: node tests/search_ui.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { makeUI } from "./ui_harness.mjs";

const flush = () => new Promise((resolve) => setImmediate(resolve));
for (const lang of ["en", "ja", "ru"]) {
  const { context, ui, document, requests } = makeUI();
  for (const file of ["en", "ja", "ru", "core"]) vm.runInContext(fs.readFileSync(new URL(`../web/i18n/${file}.js`, import.meta.url), "utf8"), context);
  ui.S.lang = lang;
  const root = document.createElement("div"); root.setAttribute("id", "app"); document.body.appendChild(root);
  const toasts = document.createElement("div"); toasts.setAttribute("id", "toasts"); document.body.appendChild(toasts);

  ui.S.search = null;
  assert.equal(ui.searchCard(), null);

  // no key: DuckDuckGo paused, Tavily keyless in use; the hint points to app.tavily.com; nothing to remove
  ui.S.search = { mode: "auto", keys: { tavily: false, brave: false }, paused_minutes: 0, order: [
    { name: "duckduckgo", label: "DuckDuckGo", paused_minutes: 12 }, { name: "tavily-keyless", label: "Tavily (no key)", paused_minutes: 0 }] };
  let card = ui.searchCard();
  const tags = card.querySelectorAll(".tag");
  assert.equal(tags.length, 2);
  assert.match(tags[0].className, /bad/);
  assert.match(tags[0].textContent, /12/);
  assert.match(tags[1].className, /good/);
  assert.equal(card.querySelector("a").getAttribute("href"), "https://app.tavily.com");
  assert.equal(card.querySelector("input").getAttribute("type"), "password");
  assert.equal(card.querySelector(".model-actions"), null);

  // saving sends the chosen service and the key, then clears the field
  context.reply = (path) => path === "/api/search" ? { ok: true, search: { mode: "auto", keys: { tavily: true, brave: false }, paused_minutes: 0,
    order: [{ name: "tavily", label: "Tavily", paused_minutes: 0 }, { name: "duckduckgo", label: "DuckDuckGo", paused_minutes: 0 }] } } : {};
  const input = card.querySelector("input");
  input.value = "tvly-synthetic";
  card.querySelector("select").value = "tavily";
  const save = card.querySelectorAll("button").find((b) => b.className === "btn");
  await save.emit("click");
  assert.ok(!toasts.querySelector(".bad"), "no error toast");
  await flush(); await flush();
  const sent = requests.find((r) => r.path === "/api/search");
  assert.ok(sent, "posted");
  assert.deepEqual(JSON.parse(sent.options.body), { action: "save", provider: "tavily", key: "tvly-synthetic" });
  assert.equal(input.value, "");
  assert.equal(ui.S.search.keys.tavily, true);

  // with a key: a remove button for it, and the other hint
  card = ui.searchCard();
  assert.equal(card.querySelector(".model-actions").querySelectorAll("button").length, 1);
  assert.match(card.querySelectorAll(".kv")[0].textContent, /Tavily/);
  assert.match(card.querySelectorAll(".tag")[0].className, /good/);
}
// SearXNG not installed: the box explains it and its button asks the PC to install it
{
  const { context, ui, document, requests } = makeUI();
  for (const file of ["en", "ja", "ru", "core"]) vm.runInContext(fs.readFileSync(new URL(`../web/i18n/${file}.js`, import.meta.url), "utf8"), context);
  ui.S.lang = "ja";
  const root = document.createElement("div"); root.setAttribute("id", "app"); document.body.appendChild(root);
  const toasts = document.createElement("div"); toasts.setAttribute("id", "toasts"); document.body.appendChild(toasts);
  const base = { mode: "auto", keys: { tavily: false, brave: false }, paused_minutes: 0, order: [{ name: "duckduckgo", label: "DuckDuckGo", paused_minutes: 0 }] };
  const sx = (more) => ({ state: "absent", supported: true, installed: false, error: "", step: "", version: "2026.12.1+6438ff578",
    where: "wsl", profile: "full", profiles: ["full", "standard", "clean"], ...more });
  ui.S.search = { ...base, searxng: sx({}) };
  let card = ui.searchCard();
  let box = card.querySelector(".searxng-box");
  assert.ok(box, "box shown");
  assert.match(box.textContent, /WSL/);
  assert.equal(box.querySelector(".seg"), null, "no profile before it is installed");
  context.reply = (path) => path === "/api/search" ? { ok: true, search: { ...base, searxng: sx({ state: "installing", step: "system" }) } } : {};
  await box.querySelector("button").emit("click");
  let sent = requests.find((r) => r.path === "/api/search");
  assert.deepEqual(JSON.parse(sent.options.body), { action: "searxng" });
  // installing: the step is shown and the button waits
  ui.S.search = { ...base, searxng: sx({ state: "installing", step: "packages" }) };
  box = ui.searchCard().querySelector(".searxng-box");
  assert.match(box.textContent, /Python のパッケージ/);
  assert.equal(box.querySelector("button").getAttribute("disabled"), "");
  // ready: listed under its own name, the version, the profile switch (full first) and a restart button
  ui.S.search = { ...base, order: [...base.order, { name: "searxng", label: "SearXNG", paused_minutes: 0 }],
    searxng: sx({ state: "ready", installed: true, installed_version: "2026.12.1+6438ff578" }) };
  card = ui.searchCard();
  assert.match(card.querySelectorAll(".kv")[1].textContent, /SearXNG（この PC）/);
  box = card.querySelector(".searxng-box");
  assert.match(box.textContent, /2026\.12\.1\+6438ff578/);
  const seg = box.querySelector(".seg");
  assert.ok(seg, "profile switch shown");
  const buttons = seg.querySelectorAll("button");
  assert.equal(buttons.length, 3);
  assert.equal(buttons[0].className, "on");
  assert.match(box.textContent, /約 260。Google、Bing、Brave、Yahoo、Yandex、Naver/);
  context.reply = (path) => path === "/api/search" ? { ok: true, search: { ...base, searxng: sx({ state: "starting", installed: true, profile: "standard" }) } } : {};
  requests.length = 0;
  await buttons[1].emit("click");
  assert.deepEqual(JSON.parse(requests.find((r) => r.path === "/api/search").options.body), { action: "searxng_profile", profile: "standard" });
  const restart = box.querySelectorAll("button")[3];             // after the three profile buttons
  assert.match(restart.textContent, /起動し直す/);
  requests.length = 0;
  await restart.emit("click");
  assert.deepEqual(JSON.parse(requests.find((r) => r.path === "/api/search").options.body), { action: "searxng" });
  // a failure says why and offers to try again
  ui.S.search = { ...base, searxng: sx({ state: "error", installed: true, error: "download failed: timed out" }) };
  box = ui.searchCard().querySelector(".searxng-box");
  assert.match(box.textContent, /download failed: timed out/);
  assert.match(box.textContent, /もう一度試す/);
  // a 32-bit system, turned off, or one the user runs elsewhere
  ui.S.search = { ...base, searxng: sx({ state: "unsupported", supported: false, reason: "32bit", where: null }) };
  box = ui.searchCard().querySelector(".searxng-box");
  assert.match(box.textContent, /64 ビット/);
  assert.equal(box.querySelector("button"), null);
  ui.S.search = { ...base, searxng: sx({ state: "off" }) };
  assert.equal(ui.searchCard().querySelector(".searxng-box"), null);
  ui.S.search = { ...base, searxng: sx({ state: "ready", where: "external", url: "http://192.0.2.7:8080", installed: true }) };
  box = ui.searchCard().querySelector(".searxng-box");
  assert.match(box.textContent, /192\.0\.2\.7:8080/);
  assert.equal(box.querySelector("button"), null);
  // an earlier RustXNG on this PC: one note that it cannot be downloaded any more; no RustXNG note otherwise
  ui.S.search = { ...base, searxng: sx({ state: "ready", installed: true }), rustxng: { state: "ready", installed: true } };
  assert.match(ui.searchCard().textContent, /GitHub から消えた/);
  ui.S.search = { ...base, searxng: sx({ state: "ready", installed: true }), rustxng: { state: "absent", installed: false } };
  assert.doesNotMatch(ui.searchCard().textContent, /RustXNG/);
}
console.log("search_ui: ok");
