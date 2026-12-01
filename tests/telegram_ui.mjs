// Settings > Telegram (connect a bot, link people, chats, options) and the Telegram mark on messages.
// Run: node tests/telegram_ui.mjs. Dependency-free (see ui_harness.mjs); the real page is checked in a browser.
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { makeUI } from "./ui_harness.mjs";

const flush = () => new Promise((resolve) => setImmediate(resolve));
const all = (nodes, sel) => nodes.flatMap((n) => [...(n.matches(sel) ? [n] : []), ...n.querySelectorAll(sel)]);
const text = (nodes) => nodes.map((n) => n.textContent).join(" ");

for (const lang of ["en", "ja", "ru"]) {
  const { context, ui, document, requests } = makeUI(["telegramView", "telegramCard", "telegramBadge"]);
  for (const file of ["en", "ja", "ru", "core"]) vm.runInContext(fs.readFileSync(new URL(`../web/i18n/${file}.js`, import.meta.url), "utf8"), context);
  ui.S.lang = lang;
  const t = (key, vars) => context.window.snapT(lang, key, vars);
  const root = document.createElement("div"); root.setAttribute("id", "app"); document.body.appendChild(root);
  const toasts = document.createElement("div"); toasts.setAttribute("id", "toasts"); document.body.appendChild(toasts);
  ui.S.rooms = [{ id: "r-00000001", kind: "dm", name: "Marlin", bots: ["b-1"] }, { id: "r-00000002", kind: "group", name: "Team", bots: ["b-1"] }];
  const painted = [];
  const paint = (tg) => painted.push(tg);

  // every string the page uses exists in this language (no key shows through)
  for (const key of ["telegram.title", "telegram.how.body", "telegram.token.step2", "telegram.state.offline.note", "telegram.groups.note"]) {
    assert.notEqual(t(key), key, `${lang}: ${key}`);
  }

  // Settings shows one card that leads to the Telegram page
  const card = ui.telegramCard();
  assert.equal(card.querySelector("a").getAttribute("href"), "#/telegram");
  assert.ok(card.textContent.includes(t("telegram.title")));

  // not connected: the three BotFather steps, a hidden field for the token, nothing sent while it is empty
  let view = ui.telegramView({ configured: false, enabled: false, status: { state: "off" }, links: [], chats: [] }, paint);
  const input = all(view, "input")[0];
  assert.equal(input.getAttribute("type"), "password");
  assert.ok(all(view, "a").some((a) => a.getAttribute("href") === "https://t.me/BotFather"));
  assert.equal(all(view, "li").length, 3);
  const connect = all(view, "button").at(-1);
  input.value = "";
  await connect.emit("click");
  assert.equal(requests.filter((r) => r.path === "/api/telegram").length, 0, "an empty field sends nothing");
  context.reply = (path) => path === "/api/telegram" ? { ok: true, telegram: { configured: true, enabled: true, bot: { username: "snap_bot" },
    status: { state: "starting" }, links: [], chats: [] } } : {};
  input.value = "123:secret-token";
  await connect.emit("click");
  await flush();
  const sent = requests.filter((r) => r.path === "/api/telegram").at(-1);
  assert.deepEqual(JSON.parse(sent.options.body), { action: "token", token: "123:secret-token" });
  assert.equal(input.value, "", "the token leaves the page once it is saved");
  assert.equal(painted.at(-1).bot.username, "snap_bot");

  // 2026-12-01 (the owner: setup in a few steps): step 1 opens BotFather and offers what to send, each with Copy
  view = ui.telegramView({ configured: false, enabled: false, status: { state: "off" }, links: [], chats: [] }, paint);
  const rows = all(view, ".tg-copy");
  const codes = rows.map((r) => r.querySelector("code").textContent);
  assert.equal(codes[0], "/newbot");
  assert.ok(/^[a-z0-9_]{5,32}$/.test(codes[2]) && codes[2].endsWith("_snaplab_bot"), codes[2]);
  assert.equal(rows.filter((r) => r.querySelector("button")).length, 3);
  assert.ok(all(view, "a").filter((a) => a.getAttribute("href") === "https://t.me/BotFather").length >= 2, "the button and @BotFather in the text");
  assert.ok(text(view).includes(t("telegram.step3.later")), "what comes after the token is said before it");
  // a refused token: the reason in the user's language under the field, until the field is edited
  context.reply = (path) => path === "/api/telegram" ? { ok: false, error: "Paste the whole token from @BotFather (numbers, a colon, then letters).",
    error_code: "telegram.token_format" } : {};
  const field2 = all(view, "input")[0];
  field2.value = "123456:INVALID_TOKEN_TEST";
  await all(view, "button").at(-1).emit("click");
  await flush();
  const errEl = all(view, ".field-error")[0];
  assert.equal(errEl.textContent, t("err.req.telegram.token_format"));
  assert.equal(errEl.hidden, false);
  view = ui.telegramView({ configured: false, enabled: false, status: { state: "off" }, links: [], chats: [] }, paint);
  assert.equal(all(view, ".field-error")[0].textContent, t("err.req.telegram.token_format"), "it stays when the page is drawn again");
  const field3 = all(view, "input")[0];
  await field3.emit("input");
  assert.equal(all(view, ".field-error")[0].hidden, true, "editing the field clears it");
  // the whole BotFather message can be pasted: the token is found in it
  context.reply = (path) => path === "/api/telegram" ? { ok: true, telegram: { configured: true, enabled: true, bot: { username: "snap_bot" }, status: { state: "ok" }, links: [], chats: [] } } : {};
  const token = "123456789:AAH" + "x".repeat(32);
  await field3.emit("paste", { clipboardData: { getData: () => "Done! Use this token to access the HTTP API:\n" + token + "\nKeep your token secure" }, preventDefault() {} });
  await flush();
  assert.deepEqual(JSON.parse(requests.filter((r) => r.path === "/api/telegram").at(-1).options.body), { action: "token", token });

  // step 3: with the bot connected but nobody linked, a link code is asked for by itself, and the QR code shows on a PC
  const before = requests.filter((r) => r.path === "/api/telegram").length;
  view = ui.telegramView({ configured: true, enabled: true, bot: { username: "snap_bot", name: "Snap" }, status: { state: "ok" }, links: [], chats: [] }, paint);
  await flush(); await flush();
  assert.deepEqual(JSON.parse(requests.filter((r) => r.path === "/api/telegram").at(-1).options.body), { action: "pair" });
  assert.equal(requests.filter((r) => r.path === "/api/telegram").length, before + 1);
  assert.equal(all(view, ".tg-step").filter((x) => x.className.includes("done")).length, 2);
  assert.equal(all(view, ".tg-copy").length, 0, "a finished step keeps only its title");
  view = ui.telegramView({ configured: true, enabled: true, bot: { username: "snap_bot", name: "Snap" }, status: { state: "ok" }, links: [], chats: [],
    pairing: { code: "AbCdEf123456", link: "https://t.me/snap_bot?start=AbCdEf123456", qr: "<svg></svg>", expires: "2026-12-01T20:15:00+09:00" } }, paint);
  const nowStep = all(view, ".tg-step").find((x) => x.className.includes("now"));
  assert.ok(nowStep.querySelector(".phone-qr").html.includes("<svg"), "a PC shows the QR code");
  assert.ok(text(view).includes(t("telegram.step3.waiting")), "it says it waits for Start");
  assert.equal(all(view, ".telegram-people").length, 0, "people, chats and options come after the link");
  // linked: it says so, with the name
  view = ui.telegramView({ configured: true, enabled: true, bot: { username: "snap_bot" }, status: { state: "ok" }, links: [{ id: "1", name: "Sam" }], chats: [] }, paint);
  assert.ok(text(view).includes(t("telegram.connected.as", { names: "Sam", bot: "@snap_bot" })));
  assert.equal(all(view, ".telegram-setup").length, 0);

  // connected: the bot, its state, a way to link a person
  const connected = { configured: true, enabled: true, bot: { username: "snap_bot", name: "Snap" }, status: { state: "ok" },
    links: [{ id: "111", name: "Sam", username: "sam" }], mirror: false, notify: true,
    chats: [{ id: "111", kind: "private", title: "Sam", room: "r-00000001" }, { id: "-100", kind: "group", title: "Team chat", room: "r-00000002" }] };
  view = ui.telegramView(connected, paint);
  assert.ok(all(view, "a").some((a) => a.getAttribute("href") === "https://t.me/snap_bot"));
  assert.ok(all(view, ".tag").some((x) => /good/.test(x.className) && x.textContent === t("telegram.state.ok")));
  assert.ok(text(view).includes("Sam (@sam)"));
  const linkButton = all(view, "button").find((b) => b.textContent.includes(t("telegram.link")));
  assert.ok(linkButton, "link button");
  await linkButton.emit("click");
  await flush();
  assert.deepEqual(JSON.parse(requests.filter((r) => r.path === "/api/telegram").at(-1).options.body), { action: "pair" });

  // chats: each one says which room it talks to; a group can be disconnected
  const selects = all(view, "select");
  assert.equal(selects.length, 2);
  assert.ok(selects[1].querySelectorAll("option").find((o) => o.attrs.selected !== undefined).textContent === "Team");
  await selects[1].emit("change", { target: { value: "r-00000001" } });
  await flush();
  assert.deepEqual(JSON.parse(requests.filter((r) => r.path === "/api/telegram").at(-1).options.body), { action: "room", chat: "-100", room: "r-00000001" });
  assert.equal(all(view, "button").filter((b) => b.textContent === t("telegram.chats.forget")).length, 1, "only the group can be disconnected");

  // options: mirroring and notifications are switches
  const boxes = all(view, "input").filter((x) => x.getAttribute("type") === "checkbox");
  assert.equal(boxes.length, 3);                           // on/off, mirror, notify
  await boxes[1].emit("change", { target: { checked: true } });
  await flush();
  assert.deepEqual(JSON.parse(requests.filter((r) => r.path === "/api/telegram").at(-1).options.body), { action: "options", mirror: true });

  // a link code: the QR code, the t.me link and the /start line
  view = ui.telegramView({ ...connected, pairing: { code: "AbCdEf123456", link: "https://t.me/snap_bot?start=AbCdEf123456",
    qr: "<svg></svg>", expires: "2026-12-01T20:15:00+09:00" } }, paint);
  assert.ok(all(view, ".phone-qr")[0].html.includes("<svg"));
  assert.ok(all(view, "a").some((a) => a.getAttribute("href") === "https://t.me/snap_bot?start=AbCdEf123456"));
  assert.ok(text(view).includes("/start AbCdEf123456"));

  // a token Telegram no longer accepts: the state says what to do
  view = ui.telegramView({ ...connected, status: { state: "token" } }, paint);
  assert.ok(text(view).includes(t("telegram.state.token.note")));
  assert.ok(all(view, ".tag").some((x) => /bad/.test(x.className)));

  // a message written in Telegram carries a small mark (and the sender's name when several people are linked)
  ui.S.msgs = {};
  const plain = ui.messageEl({ id: "m-1", role: "user", text: "from the app", ts: "2026-12-01T10:00:00+09:00" });
  assert.equal(plain.querySelector(".telegram-badge"), null);
  const mine = ui.messageEl({ id: "m-2", role: "user", text: "hello", source: "telegram", tg: { chat: 111 }, ts: "2026-12-01T10:00:00+09:00" });
  assert.ok(mine.querySelector(".telegram-badge").textContent.includes("Telegram"));
  const theirs = ui.messageEl({ id: "m-3", role: "user", text: "hi", source: "telegram", tg: { chat: 222, name: "Rita" }, ts: "2026-12-01T10:00:00+09:00" });
  assert.ok(theirs.querySelector(".telegram-badge").textContent.includes("Rita"));
}
console.log("telegram_ui: ok");
