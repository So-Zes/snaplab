// Settings > Connectors and the Connect card in chats (web/app.js, connectors*). Run: node tests/connectors_ui.mjs
// The shared harness (ui_harness.mjs) is loaded with the connector functions added to its `ui` object, so this file
// needs no change there.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";

let harness = fs.readFileSync(new URL("./ui_harness.mjs", import.meta.url), "utf8");
assert.ok(harness.includes("globalThis.ui = {"));
harness = harness.replace('new URL("../web/app.js", import.meta.url)', JSON.stringify(new URL("../web/app.js", import.meta.url).href).replace(/^"/, 'new URL("').replace(/"$/, '")'))
  .replace("globalThis.ui = {", "globalThis.ui = { connectorsCard, connectorsMsgCard, connectorsStart, connectorsChanged, connectorsClientSheet, connectorsAccountSheet,");
const { makeUI } = await import("data:text/javascript," + encodeURIComponent(harness));
const settle = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };
const text = (el) => el.textContent;
const find = (root, pred) => { const all = [root, ...root.querySelectorAll("button"), ...root.querySelectorAll("a")]; return all.find(pred); };

function view(extra) {
  return Object.assign({
    catalog: [
      { id: "notion", name: "Notion", category: "work", about: "Pages", auth: "dynamic", note: "", docs: "", verified: "docs", token_ok: false, client_saved: false, provider: "", connection: null },
      { id: "gmail", name: "Gmail", category: "mail", about: "Mail", auth: "client", note: "", docs: "", verified: "docs", token_ok: false, client_saved: false, provider: "google", connection: null },
      { id: "linear", name: "Linear", category: "work", about: "Issues", auth: "dynamic", note: "", docs: "", verified: "docs", token_ok: false, client_saved: false, provider: "",
        connection: { name: "linear", service: "linear", label: "Linear", status: "needs_signin", account: "sam@example.com", tools: ["linear_list"], chat: true, connected_at: "2026-12-01T10:00:00" } },
    ],
    custom: [], checked: "2026-12-01", accounts: [{ id: "mail1", kind: "mail", label: "Home", address: "sam@example.com", preset: "gmail" }],
    mail_presets: { gmail: { label: "Gmail", imap_host: "imap.gmail.com", imap_port: 993, imap_security: "ssl", smtp_host: "smtp.gmail.com", smtp_port: 465, smtp_security: "ssl", help: "https://support.google.com/accounts/answer/185833" },
      other: { label: "Other", imap_port: 993, imap_security: "ssl", smtp_port: 465, smtp_security: "ssl" } },
    calendar_presets: { icloud: { label: "iCloud", url: "https://caldav.icloud.com/" }, ics: { label: "iCal", url: "" } },
    redirects: { pc: "http://127.0.0.1:18445/connectors/callback", phone: "https://pc.tailnet.ts.net:8445/connectors/callback" },
    templates: [{ id: "mail_morning", needs: "mail", available: true, added: false }, { id: "calendar_tomorrow", needs: "calendar", available: false, added: false }],
    categories: ["mail", "work"], via_phone: false,
  }, extra || {});
}

function setup(hostname) {
  const env = makeUI();
  const { context, document } = env;
  for (const file of ["en", "ja", "ru", "core"]) vm.runInContext(fs.readFileSync(new URL(`../web/i18n/${file}.js`, import.meta.url), "utf8"), context);
  context.location.hostname = hostname;
  document.getElementById = (id) => document.querySelector("#" + id);
  const root = document.createElement("div"); root.setAttribute("id", "app"); document.body.appendChild(root);
  const toasts = document.createElement("div"); toasts.setAttribute("id", "toasts"); document.body.appendChild(toasts);
  env.opened = [];
  context.window.open = () => { const w = { location: {}, closed: false, close() { this.closed = true; } }; env.opened.push(w); return w; };
  return env;
}

{ // the Settings card: connected services, groups of services, accounts and ready-made tasks
  const { ui } = setup("127.0.0.1");
  ui.S.lang = "en";
  const card = ui.connectorsCard(view());
  assert.equal(card.attrs.id, "set-connectors");
  assert.match(text(card), /Linear/);
  assert.match(text(card), /Needs you to sign in again/);
  assert.match(text(card), /Signed in as sam@example.com/);
  assert.match(text(card), /Notion/);
  assert.match(text(card), /Needs your own sign-in app/);          // Gmail
  assert.match(text(card), /Morning mail summary/);
  assert.match(text(card), /Home/);
  assert.ok(find(card, (b) => text(b) === "Sign in again"));
}

{ // Connect on the PC: a window opens at once and goes to the sign-in page; the sheet closes when it is connected
  const env = setup("127.0.0.1");
  const { ui, context, requests } = env;
  ui.S.lang = "en";
  let current = view();
  context.reply = (path, opt) => {
    if (path === "/api/connectors" && opt.method === "POST") return { ok: true, url: "https://auth.example.com/authorize?x=1", name: "notion", service: "notion", connectors: current };
    if (path === "/api/connectors") return { ok: true, connectors: current };
    return {};
  };
  const card = ui.connectorsCard(current);
  const row = card.querySelectorAll(".connectors-row").find((r) => /^Notion/.test(text(r)));
  const connect = find(row, (b) => b.tag === "button" && text(b) === "Connect");
  await connect.emit("click");
  await settle();
  const sent = requests.find((r) => r.path === "/api/connectors" && r.options.method === "POST");
  assert.deepEqual(JSON.parse(sent.options.body), { action: "connect", service: "notion" });
  assert.equal(env.opened.length, 1);
  assert.equal(env.opened[0].location.href, "https://auth.example.com/authorize?x=1");
  assert.equal(env.opened[0].opener, null);
  assert.equal(ui.activeSheets.length, 1);
  current = view({ catalog: view().catalog.map((e) => e.id === "notion" ? { ...e, connection: { name: "notion", service: "notion", label: "Notion", status: "connected", account: "", tools: ["notion_search"], chat: true, connected_at: "2026-12-01T11:00:00" } } : e) });
  ui.onEvent({ type: "connectors.updated" });
  await settle();
  assert.equal(ui.activeSheets.length, 0, "the waiting sheet closes by itself");
}

{ // on a phone: no pop-up; the sheet offers the sign-in link and a field for the address the browser ended on
  const env = setup("pc.tailnet.ts.net");
  const { ui, context, requests, document } = env;
  ui.S.lang = "en";
  context.reply = (path, opt) => {
    const body = opt.body ? JSON.parse(opt.body) : {};
    if (body.action === "connect") return { ok: true, url: "https://auth.example.com/authorize?p=1", name: "notion", service: "notion", connectors: view() };
    if (body.action === "finish") return { ok: true, label: "Notion", connectors: view() };
    return { ok: true, connectors: view() };
  };
  await ui.connectorsStart("notion", {});
  await settle();
  assert.equal(env.opened.length, 0);
  const sheetPanel = ui.activeSheets[0].panel;
  const link = sheetPanel.querySelectorAll("a").find((a) => a.attrs.href === "https://auth.example.com/authorize?p=1");
  assert.ok(link, "the sheet links the sign-in page");
  assert.equal(link.attrs.target, "_blank");
  const input = sheetPanel.querySelectorAll("input")[0];
  input.value = "http://127.0.0.1:18445/connectors/callback?code=abc&state=xyz";
  await find(sheetPanel, (b) => b.tag === "button" && text(b) === "Finish").emit("click");
  await settle();
  const fin = requests.map((r) => r.options.body && JSON.parse(r.options.body)).find((b) => b && b.action === "finish");
  assert.equal(fin.url, "http://127.0.0.1:18445/connectors/callback?code=abc&state=xyz");
  assert.equal(ui.activeSheets.length, 0);
  // A service that refuses the tailnet address: one tap signs in again with this PC's address.
  await ui.connectorsStart("notion", {});
  await settle();
  const again = ui.activeSheets[0].panel;
  await find(again, (b) => b.tag === "button" && /PC's address/.test(text(b))).emit("click");
  await settle();
  const connects = requests.map((r) => r.options.body && JSON.parse(r.options.body)).filter((b) => b && b.action === "connect");
  assert.deepEqual(connects[connects.length - 1], { action: "connect", service: "notion", pc_redirect: true });
  const pcSheet = ui.activeSheets[ui.activeSheets.length - 1].panel;
  assert.match(text(pcSheet), /cannot open the last page/);
  assert.ok(!find(pcSheet, (b) => b.tag === "button" && /PC's address/.test(text(b))), "no second offer once it uses the PC's address");
}

{ // Atlassian (a service that accepts only this PC's address) signs in with it from a phone straight away
  const env = setup("pc.tailnet.ts.net");
  const { ui, context, requests } = env;
  ui.S.lang = "en";
  const v = view({ catalog: [...view().catalog, { id: "atlassian", name: "Atlassian", category: "work", about: "", auth: "dynamic", note: "pc_signin",
    docs: "", verified: "docs", token_ok: false, client_saved: false, provider: "", connection: null }] });
  context.reply = (path, opt) => (opt.body ? { ok: true, url: "https://auth.atlassian.com/x", name: "atlassian", service: "atlassian", connectors: v } : { ok: true, connectors: v });
  await ui.connectorsChanged(); await settle();
  await ui.connectorsStart("atlassian", {});
  await settle();
  const body = requests.map((r) => r.options.body && JSON.parse(r.options.body)).find((b) => b && b.action === "connect");
  assert.deepEqual(body, { action: "connect", service: "atlassian", pc_redirect: true });
}

{ // a service that needs the user's own sign-in app: the client sheet comes first, then the sign-in
  const env = setup("127.0.0.1");
  const { ui, context, requests } = env;
  ui.S.lang = "en";
  context.reply = (path, opt) => {
    const body = opt.body ? JSON.parse(opt.body) : {};
    if (body.action === "client") return { ok: true, connectors: view({ catalog: view().catalog.map((e) => e.id === "gmail" ? { ...e, client_saved: true } : e) }) };
    if (body.action === "connect") return { ok: true, url: "https://accounts.google.com/o/oauth2/v2/auth?x", name: "gmail", service: "gmail", connectors: view() };
    return { ok: true, connectors: view() };
  };
  ui.connectorsCard(view());                         // the card is drawn once (Settings) and knows the catalog
  await ui.connectorsChanged(); await settle();
  await ui.connectorsStart("gmail", {});
  await settle();
  const sh = ui.activeSheets[0].panel;
  assert.match(text(sh), /Sign-in app for Gmail/);
  assert.match(text(sh), /https:\/\/pc.tailnet.ts.net:8445\/connectors\/callback/);
  const [id, secret] = sh.querySelectorAll("input");
  id.value = "123.apps.googleusercontent.com"; secret.value = "GOCSPX-x";
  await find(sh, (b) => b.tag === "button" && text(b) === "Save and connect").emit("click");
  await settle();
  const bodies = requests.filter((r) => r.options.body).map((r) => JSON.parse(r.options.body));
  assert.deepEqual(bodies.find((b) => b.action === "client"), { action: "client", service: "gmail", client_id: "123.apps.googleusercontent.com", client_secret: "GOCSPX-x" });
  assert.ok(bodies.find((b) => b.action === "connect" && b.service === "gmail"));
  assert.equal(secret.value, "", "the secret leaves the field once it is saved");
}

{ // the Connect card in a chat
  const env = setup("127.0.0.1");
  const { ui, context, requests } = env;
  ui.S.lang = "en";
  context.reply = (path, opt) => ({ ok: true, url: "https://auth.example.com/a", name: "notion", service: "notion", connectors: view() });
  const m = { id: "m-1", room: "r-00000001", role: "system", key: "connectors.card.asked", vars: { bot: "Marlin", service: "Notion" },
    connector_card: { service: "notion", label: "Notion", reason: "read the team notes", bot: "b-1", state: "open" } };
  let el = ui.messageEl(m);
  assert.match(text(el), /Marlin asks you to connect Notion/);
  assert.match(text(el), /For: read the team notes/);
  await find(el, (b) => b.tag === "button" && text(b) === "Connect").emit("click");
  await settle();
  const body = JSON.parse(requests.find((r) => r.options.body && JSON.parse(r.options.body).action === "connect").options.body);
  assert.deepEqual(body, { action: "connect", service: "notion", room: "r-00000001", card: "m-1" });
  el = ui.messageEl({ ...m, connector_card: { ...m.connector_card, state: "connected", account: "sam@example.com" } });
  assert.match(text(el), /Connected as sam@example.com/);
  assert.ok(!find(el, (b) => b.tag === "button" && text(b) === "Connect"));
  el = ui.messageEl({ ...m, connector_card: { ...m.connector_card, state: "failed", error: "The user said no" } });
  assert.match(text(el), /Not connected: The user said no/);
  assert.ok(find(el, (b) => b.tag === "button" && text(b) === "Try again"));
  el = ui.messageEl({ ...m, connector_card: { ...m.connector_card, state: "dismissed" } });
  assert.match(text(el), /Closed/);
}

{ // every connectors.* string exists in English, Japanese and Russian, also the ones made from a value
  const strings = {};
  for (const lang of ["en", "ja", "ru"]) {
    const src = fs.readFileSync(new URL(`../web/i18n/${lang}.js`, import.meta.url), "utf8");
    strings[lang] = new Set([...src.matchAll(/^\s*"(connectors\.[^"]+)"\s*:/gm)].map((x) => x[1]));
  }
  assert.deepEqual([...strings.ja].sort(), [...strings.en].sort());
  assert.deepEqual([...strings.ru].sort(), [...strings.en].sort());
  const app = fs.readFileSync(new URL("../web/app.js", import.meta.url), "utf8");
  for (const [, key] of app.matchAll(/t\("(connectors\.[a-z_.]+[a-z_])"/g)) assert.ok(strings.en.has(key), key);
  const py = fs.readFileSync(new URL("../snaplab/connectors.py", import.meta.url), "utf8")
    + fs.readFileSync(new URL("../snaplab/server.py", import.meta.url), "utf8");
  for (const [, key] of py.matchAll(/"(connectors\.(?:card|act|cb|tpl)\.[a-z_.]+)"/g)) assert.ok(strings.en.has(key), key);
  const catalog = fs.readFileSync(new URL("../snaplab/connector_catalog.py", import.meta.url), "utf8");
  for (const [, note] of catalog.matchAll(/"note": "([a-z_]+)"/g)) assert.ok(strings.en.has("connectors.note." + note), note);
  for (const [, cat] of catalog.matchAll(/"category": "([a-z_]+)"/g)) assert.ok(strings.en.has("connectors.cat." + cat), cat);
  for (const id of ["mail_morning", "mail_important", "calendar_tomorrow"]) assert.ok(strings.en.has("connectors.tpl." + id), id);
  // Japanese is written in full sentences, not clipped.
  const ja = fs.readFileSync(new URL("../web/i18n/ja.js", import.meta.url), "utf8");
  assert.match(ja, /"connectors.flow.wait": "開いたページでサインインしてください。/);
}
console.log("connectors_ui: ok");
