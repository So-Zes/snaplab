// 1.3: triggers, change-only results, suggestions and goals in the phone app (web/auto.js on top of app.js).
// Dependency-free (see ui_harness.mjs). Run: node tests/auto_ui.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { makeUI } from "./ui_harness.mjs";

const settle = () => new Promise((r) => setImmediate(r));
const text = (el) => el.textContent;
const find = (root, cls) => root.querySelectorAll("." + cls);
const byText = (root, tag, words) => root.querySelectorAll(tag).find((b) => text(b).includes(words));
const body = (req) => JSON.parse(req.options.body);

function load() {
  const env = makeUI();
  const { context, document } = env;
  const proto = Object.getPrototypeOf(document.createElement("x"));
  proto.replaceWith = function (n) { const p = this.parentNode; if (!p) return; const i = p.children.indexOf(this); p.children[i] = n; n.parentNode = p; };
  proto.closest = function () { return null; };
  context.location.origin = "https://pc.example.ts.net";
  const toasts = document.createElement("div"); toasts.setAttribute("id", "toasts"); document.body.appendChild(toasts);
  const app = document.createElement("div"); app.setAttribute("id", "app"); document.body.appendChild(app);
  vm.runInContext(fs.readFileSync(new URL("../web/auto.js", import.meta.url), "utf8"), context);
  const auto = context.window.SnapLabAuto;
  assert.ok(auto, "auto.js registered itself");
  const { ui } = env;
  ui.S.bots = [{ id: "b-00000001", name: "Marlin", initials: "M", orchestrator: true }, { id: "b-00000002", name: "Coral", initials: "C" }];
  ui.S.rooms = [{ id: "r-00000001", kind: "dm", bots: ["b-00000001"], name: "Marlin" }];
  ui.S.projects = [{ id: "p-00000001", name: "App" }];
  ui.S.settings = { onboarded: true, tour_done: true };
  return { ...env, auto };
}

const GOAL = { id: "g-00000001", title: "Run a half marathon", bot: "b-00000001", status: "active", progress_pct: 40, steps_done: 2, steps_total: 5,
  due: "2027-03-15", steps: [{ id: "s-1", text: "Buy shoes", done: true }, { id: "s-2", text: "Run 5 km", done: true }, { id: "s-3", text: "Run 10 km", done: false, due: "2026-12-20" },
    { id: "s-4", text: "Run 15 km", done: false }, { id: "s-5", text: "Race", done: false }], next: { index: 3, id: "s-3", text: "Run 10 km", due: "2026-12-20" },
  linked_tasks: [], linked_triggers: [], updates: [{ at: "2026-12-01T09:00:00+09:00", by: "Marlin", text: "Good week" }], checkin: { kind: "weekly", time: "09:00", days: ["mon"] } };

{ // the bootstrap fills S.auto, and Home shows the open suggestion and the next step of each goal
  const { ui, requests, context } = load();
  ui.S.auto = { triggers: [], trigger_kinds: [], goals: [GOAL], suggestions: [
    { id: "sg-00000001", bot: "b-00000001", room: "r-00000001", title: "Plan the week", text: "Want me to plan your training week?", status: "open", created: new Date().toISOString() },
    { id: "sg-00000002", bot: "b-00000001", text: "Old one", status: "dismissed" }], tools: [] };
  const home = ui.home();
  const cards = find(home, "sug-card");
  assert.equal(cards.length, 1, "only open suggestions are on Home");
  assert.ok(text(cards[0]).includes("Want me to plan your training week?"));
  const rows = find(home, "goal-step-row");
  assert.equal(rows.length, 1);
  assert.ok(text(rows[0]).includes("Run 10 km") && text(rows[0]).includes("Run a half marathon"));
  // "Do it" sends the go-ahead
  context.reply = (path) => (path === "/api/suggestions" ? { suggestions: [{ ...ui.S.auto.suggestions[0], status: "accepted" }] } : {});
  await byText(cards[0], "button", "suggest.do_it").emit("click");
  await settle();
  const req = requests.find((r) => r.path === "/api/suggestions");
  assert.deepEqual(body(req), { action: "accept", id: "sg-00000001" });
  assert.equal(context.location.hash, "#/room/r-00000001", "the chat opens where the bot starts on it");
  // ticking the next step on Home marks it done
  context.reply = (path) => (path.startsWith("/api/goals/") ? { goal: { ...GOAL, steps_done: 3 } } : {});
  await rows[0].querySelector(".goal-tick").emit("click");
  await settle();
  assert.deepEqual(body(requests.find((r) => r.path === "/api/goals/g-00000001")), { action: "step", index: 3, done: true });
}

{ // "Not now" closes the card
  const { ui, requests, context, auto } = load();
  ui.S.auto = { triggers: [], goals: [], suggestions: [{ id: "sg-00000003", bot: "b-00000002", text: "Want me to tidy the notes?", status: "open" }] };
  const card = auto.suggestionCard(ui.S.auto.suggestions[0]);
  context.reply = () => ({ suggestions: [{ id: "sg-00000003", bot: "b-00000002", text: "Want me to tidy the notes?", status: "dismissed" }] });
  await byText(card, "button", "suggest.not_now").emit("click");
  await settle();
  assert.deepEqual(body(requests.at(-1)), { action: "dismiss", id: "sg-00000003" });
  assert.equal(ui.S.auto.suggestions[0].status, "dismissed");
  assert.ok(text(auto.suggestionCard(ui.S.auto.suggestions[0])).includes("suggest.state.dismissed"));
}

{ // goals: the list shows progress and the next step; the detail page ticks steps and adds one
  const { ui, requests, context, auto } = load();
  ui.S.auto = { triggers: [], goals: [GOAL, { ...GOAL, id: "g-00000002", title: "Old", status: "done", next: null }], suggestions: [] };
  let shown, extra;
  ui.S.route = { name: "goals", id: null, q: {} };
  // auto.js draws through the shared helpers, so the screen can be captured there
  context.window.SnapLabUI.screen = (o, b, x) => { context.__shown = [o, b, x]; return b; };
  auto.renderGoals();
  [, shown, extra] = context.__shown;
  const cards = find(shown, "goal-card");
  assert.equal(cards.length, 1, "finished goals are under Finished");
  assert.ok(text(cards[0]).includes("40%"));
  assert.ok(text(cards[0]).includes("goal.next"));
  assert.ok(extra && text(extra).includes("goal.new"), "a button makes a new goal");
  ui.S.route = { name: "goal", id: "g-00000001", q: {} };
  auto.renderGoal("g-00000001");
  [, shown] = context.__shown;
  const steps = find(shown, "goal-step");
  assert.equal(steps.length, 5);
  assert.ok(steps[2].className.includes("next"), "the next step is marked");
  context.reply = () => ({ goal: GOAL });
  const box = steps[3].querySelector("input");
  box.checked = true;
  await box.emit("change");
  await settle();
  assert.deepEqual(body(requests.at(-1)), { action: "step", index: 4, done: true });
  const add = shown.querySelector(".goal-plan").querySelectorAll("input")[5];
  assert.ok(add, "a field adds a step");
  add.value = "Taper";
  await byText(shown.querySelector(".goal-plan"), "button", "goal.step.add").emit("click");
  await settle();
  assert.deepEqual(body(requests.at(-1)).add_steps, [{ text: "Taper" }]);
}

{ // the trigger editor: a web page trigger with a selector, and a GitHub trigger with its events
  const { ui, requests, context, auto, document } = load();
  ui.S.auto = { triggers: [], goals: [], suggestions: [], trigger_kinds: [
    { kind: "web", polled: true, minutes: 15, help: "web: {url}" }, { kind: "rss", polled: true, minutes: 15 },
    { kind: "webhook", polled: false }, { kind: "files", polled: true, minutes: 1 }, { kind: "mcp", polled: true, minutes: 15 },
    { kind: "github", polled: true, minutes: 5 }, { kind: "email", polled: false, help: "email: {from}" }] };
  context.reply = () => ({ trigger: { id: "tr-00000001" } });
  auto.triggerSheet(null);
  let sheet = document.body.children.at(-1);
  const inputs = sheet.querySelectorAll("input");
  const url = inputs.find((i) => i.attrs.type === "url");
  url.value = "https://example.com/kettle";
  inputs.find((i) => (i.attrs.placeholder || "").includes("selector")).value = ".price";
  sheet.querySelector("textarea").value = "Tell me the new price.";
  const every = inputs.find((i) => i.attrs.type === "number");
  every.value = "30";
  await byText(sheet, "button", "trigger.create").emit("click");
  await settle();
  const made = body(requests.find((r) => r.path === "/api/triggers"));
  assert.equal(made.bot, "b-00000001");
  assert.deepEqual(made.source, { kind: "web", url: "https://example.com/kettle", selector: ".price", pattern: "" });
  assert.equal(made.every_minutes, 30);
  assert.equal(made.prompt, "Tell me the new price.");
  // GitHub: the events can be chosen
  auto.triggerSheet(null);
  sheet = document.body.children.at(-1);
  const kind = sheet.querySelectorAll("select")[0];
  kind.value = "github";
  await kind.emit("change");
  const boxes = sheet.querySelector(".trg-checks").querySelectorAll("input");
  assert.equal(boxes.length, 4);
  boxes[2].checked = false; await boxes[2].emit("change");
  sheet.querySelectorAll("input").find((i) => (i.attrs.placeholder || "") === "trigger.f.repo.ph").value = "octo/app";
  sheet.querySelector("textarea").value = "Summarize it.";
  await byText(sheet, "button", "trigger.create").emit("click");
  await settle();
  const gh = body(requests.filter((r) => r.path === "/api/triggers").at(-1));
  assert.deepEqual(gh.source, { kind: "github", repo: "octo/app", events: ["issues", "pulls", "releases"], branch: "" });
  // a webhook is called, not checked: no "check every N minutes" (review 2026-12-01)
  auto.triggerSheet(null);
  sheet = document.body.children.at(-1);
  const k3 = sheet.querySelectorAll("select")[0];
  const everyField = () => sheet.querySelectorAll("label").find((l) => text(l).includes("trigger.f.every"));
  assert.equal(everyField().hidden, false);
  k3.value = "webhook"; await k3.emit("change");
  assert.equal(everyField().hidden, true);
  // a kind another part registered gets a JSON settings field
  auto.triggerSheet(null);
  sheet = document.body.children.at(-1);
  const k2 = sheet.querySelectorAll("select")[0];
  k2.value = "email"; await k2.emit("change");
  assert.ok(text(sheet).includes("email: {from}"));
  // a prompt is needed
  auto.triggerSheet(null);
  sheet = document.body.children.at(-1);
  const before = requests.length;
  await byText(sheet, "button", "trigger.create").emit("click");
  await settle();
  assert.equal(requests.length, before, "nothing is sent without an instruction");
}

{ // trigger rows: the webhook address with copy, the last error, and pause
  const { ui, requests, context, auto } = load();
  ui.S.auto = { goals: [], suggestions: [], trigger_kinds: [{ kind: "webhook", polled: false }, { kind: "web", polled: true, minutes: 15 }], triggers: [
    { id: "tr-00000001", bot: "b-00000001", title: "Deploys", status: "active", source: { kind: "webhook" }, hook_path: "/hook/abcdefghijklmnopqrstuvwxyz", fired: 2,
      last_fired: new Date().toISOString(), last_event: "Webhook call (push)" },
    { id: "tr-00000002", bot: "b-00000002", title: "Kettle", status: "active", source: { kind: "web", url: "https://example.com/k" }, every_minutes: 30,
      last_error: "the address answered HTTP 500", last_error_kind: "http", last_error_vars: { status: "500" }, only_changes: true }] };
  const card = auto.triggersCard(null);
  const rows = find(card, "trg-row");
  assert.equal(rows.length, 2);
  assert.ok(text(rows[0]).includes("https://pc.example.ts.net/hook/abcdefghijklmnopqrstuvwxyz"));
  assert.ok(!text(rows[0]).includes("trigger.check"), "a webhook is not polled");
  assert.ok(text(rows[1]).includes("HTTP 500"));
  // review 2026-12-01: the failure in plain words first, the technical message under Details; a webhook call in words
  assert.ok(text(rows[1]).includes('trigger.fail.http{"status":"500"}') && rows[1].querySelector(".trg-error-more"));
  assert.ok(text(rows[0]).includes('trigger.ev.webhook.kind{"kind":"push"}') && !text(rows[0]).includes("Webhook call"));
  assert.ok(text(rows[1]).includes("trigger.only_changes.short"));
  assert.equal(find(auto.triggersCard("b-00000002"), "trg-row").length, 1, "a bot's screen shows its own triggers");
  context.reply = () => ({ trigger: null });
  await byText(rows[1], "button", "task.pause").emit("click");
  await settle();
  assert.equal(requests.at(-1).path, "/api/triggers/tr-00000002");
  assert.deepEqual(body(requests.at(-1)), { action: "pause" });
}

{ // chat cards: quiet runs stay hidden, a trigger's events link only to web addresses, a changed result is marked
  const { ui } = load();
  ui.S.auto = { goals: [], suggestions: [], triggers: [{ id: "tr-00000001", title: "Kettle", source: { kind: "web" } }] };
  const quiet = ui.messageEl({ id: "m-1", role: "system", quiet: true, text: "[Scheduled task]" });
  assert.ok(quiet.className.includes("silent"));
  const note = ui.messageEl({ id: "m-2", role: "system", trigger: "tr-00000001", vars: { title: "Kettle" }, ts: new Date().toISOString(),
    events: [{ title: "Price changed", url: "https://example.com/k", what: "1200 to 990 yen" }, { title: "Bad", url: "javascript:alert(1)" }] });
  const links = note.querySelectorAll("a");
  assert.equal(links.length, 1, "only http(s) addresses become links");
  assert.equal(links[0].attrs.href, "https://example.com/k");
  assert.ok(text(note).includes("1200 to 990 yen"));
  const changed = ui.messageEl({ id: "m-3", role: "bot", bot: "b-00000001", status: "done", text: "Now 990 yen", ts: new Date().toISOString(),
    change: { kind: "task", title: "Kettle price", what: "dropped to 990 yen" } });
  const badge = changed.querySelector(".chg-badge");
  assert.ok(badge && text(badge).includes("change.changed") && text(badge).includes("dropped to 990 yen"));
  const sug = ui.messageEl({ id: "m-4", role: "system", suggestion: "sg-00000009", bot: "b-00000001", vars: { text: "Want me to book it?" } });
  assert.ok(text(sug).includes("Want me to book it?"));
  assert.equal(sug.querySelectorAll("button").length, 0, "a suggestion that is no longer listed has no buttons");
}

{ // a repeating task can report only changes; a wake-up cannot
  const { ui, requests, context } = load();
  ui.S.tasks = [{ id: "t-00000001", bot: "b-00000001", title: "Price", status: "active", schedule: { kind: "daily", time: "08:00" }, next_run: new Date().toISOString() },
    { id: "t-00000002", bot: "b-00000001", title: "Wake", status: "active", schedule: { kind: "once", at: new Date().toISOString() } }];
  ui.S.auto = { goals: [], suggestions: [], triggers: [] };
  const dash = ui.dashboard();
  const toggles = find(dash, "chg-toggle");
  assert.equal(toggles.length, 1, "only the repeating task has the switch");
  context.reply = () => ({ task: {} });
  const cb = toggles[0].querySelector("input");
  cb.checked = true;
  await cb.emit("change");
  await settle();
  assert.equal(requests.at(-1).path, "/api/tasks/t-00000001/options");
  assert.deepEqual(body(requests.at(-1)), { only_changes: true });
  assert.ok(text(dash).includes("trigger.title"), "triggers sit next to the scheduled tasks");
  assert.ok(text(dash).includes("goal.title"), "the dashboard has a goals section");
}

{ // the suggestions dial: Settings for all bots, the bot screen for one
  const { ui, requests, context, document } = load();
  ui.S.auto = { goals: [], suggestions: [], triggers: [], suggest_dial: "fewer", notify_changes: true };
  const ext = context.window.SnapLabUI.EXT;
  const card = ext.settings[0]();
  const seg = card.querySelector(".auto-seg");
  context.reply = () => ({ dial: "more" });
  await byText(seg, "button", "suggest.dial.more").emit("click");
  await settle();
  assert.deepEqual(body(requests.at(-1)), { action: "dial", dial: "more" });
  assert.equal(ui.S.auto.suggest_dial, "more");
  const b = ui.S.bots[1];
  const [goalsCard, botCard] = ext.bot[0](b);
  assert.ok(text(goalsCard).includes("goal.bot.none"));
  const botSeg = botCard.querySelector(".auto-seg");
  assert.equal(botSeg.querySelectorAll("button").length, 5, "default plus the four steps");
  context.reply = () => ({ dial: "off" });
  await byText(botSeg, "button", "suggest.dial.off").emit("click");
  await settle();
  assert.deepEqual(body(requests.at(-1)), { action: "dial", bot: "b-00000002", dial: "off" });
  assert.equal(b.suggest_dial, "off");
  void document;
}

{ // every icon auto.js uses has a file
  const src = fs.readFileSync(new URL("../web/auto.js", import.meta.url), "utf8");
  const used = new Set([...src.matchAll(/icon\("([a-z0-9-]+)"/g)].map((m) => m[1]));
  for (const m of src.matchAll(/: "([a-z0-9-]+)"/g)) if (/KIND_ICON/.test(src.slice(0, m.index).split("\n").at(-1))) used.add(m[1]);
  const have = new Set(fs.readdirSync(new URL("../web/icons/ui/", import.meta.url)).map((f) => f.replace(/\.svg$/, "")));
  for (const name of ["globe", "page", "connection", "folder", "layers", "branch", ...used]) assert.ok(have.has(name), "missing icon " + name);
}
console.log("auto_ui ok");
