// SnapLab 1.3 (web/teamwork.js): the Skills, People and Team work screens, the Now and skills cards on a bot's screen,
// the dashboard entry, and handoff notes in a chat. Dependency-free (see ui_harness.mjs). Run: node tests/teamwork_ui.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import vm from "node:vm";
import { makeUI } from "./ui_harness.mjs";

const settle = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setImmediate(r)); };

function load() {
  const made = makeUI();
  const { context, document } = made;
  const root = document.createElement("div"); root.setAttribute("id", "app"); document.body.appendChild(root);
  const toasts = document.createElement("div"); toasts.setAttribute("id", "toasts"); document.body.appendChild(toasts);
  context.btoa = (s) => Buffer.from(s, "binary").toString("base64");
  vm.runInContext(fs.readFileSync(new URL("../web/teamwork.js", import.meta.url), "utf8"), context);
  const shown = {};
  context.window.snapUI.screen = (opts, body) => { shown.opts = opts; shown.body = body; return body; };
  made.ui.S.bots = [{ id: "b-00000001", name: "Lead", initials: "L", orchestrator: true }, { id: "b-00000002", name: "Wi", initials: "W" }];
  made.ui.S.rooms = [];
  return { ...made, shown, tw: context.window.snapTeamwork, ext: context.window.snapExt };
}
const posts = (requests, path) => requests.filter((r) => r.path === path && r.options.method === "POST").map((r) => JSON.parse(r.options.body));
const byText = (root, tag, text) => root.querySelectorAll(tag).find((x) => x.textContent.includes(text));

{ // the extension is registered: three screens, the bot cards, the dashboard entry and the events
  const { ext } = load();
  assert.deepEqual(Object.keys(ext.screens).sort(), ["people", "skills", "teamwork"]);
  assert.equal(typeof ext.botCards, "function");
  assert.equal(typeof ext.teamLinks, "function");
  assert.equal(typeof ext.onEvent, "function");
}

{ // the dashboard's one Team fold: the bots, then Team work, Skills and People (review 2026-12-01: two folds started
  // with the same icon). Reachable on the phone's dashboard tab and the PC's rail.
  const { ui } = load();
  ui.S.sessions = []; ui.S.projects = []; ui.S.tasks = []; ui.S.activity = [];
  const body = ui.dashboard();
  const folds = body.querySelectorAll("details").filter((d) => ["team", "teamwork"].includes(d.attrs["data-section"]));
  assert.equal(folds.length, 1, "one fold for the team");
  const links = folds[0].querySelectorAll("a").map((a) => a.attrs.href);
  assert.ok(links.includes("#/bot/b-00000001") && links.includes("#/bots"), "the bots are there");
  assert.deepEqual(links.filter((x) => ["#/teamwork", "#/skills", "#/people"].includes(x)), ["#/teamwork", "#/skills", "#/people"]);
  assert.ok(folds[0].textContent.includes("teamwork.link.work"), "each link says what it is for");
}

{ // Skills: the list, the search, a skill's page, pinning, and importing a file
  const { context, requests, shown, tw, ui } = load();
  const skills = [{ name: "weekly-report", description: "Write the weekly report.", files: ["scripts/x.py"], pinned: ["b-00000001"], origin: {} },
                  { name: "deploy-site", description: "Deploy the site.", files: [], pinned: [], origin: { session: "s-00000009" } }];
  context.reply = (path, opts) => {
    if (path === "/api/skills" && !opts.method) return { skills, bots: { "b-00000001": ["weekly-report"] } };
    if (path === "/api/skills/weekly-report") return { skill: { ...skills[0], body: "## Steps\n1. Read.", text: "---\nname: weekly-report\n---\n## Steps", updated_by: "you" } };
    if (path === "/api/skills") return { imported: ["imported-one", "imported-two"] };
    return {};
  };
  tw.renderSkills(); await settle();
  assert.equal(shown.opts.title, "skills.title");
  const rows = shown.body.querySelectorAll(".skills-row");
  assert.deepEqual(rows.map((r) => r.attrs.href), ["#/skills/weekly-report", "#/skills/deploy-site"], shown.body.textContent);
  assert.ok(rows[1].textContent.includes("skills.from.session"), "a skill written by SnapCode says so");
  const search = shown.body.querySelector("input");
  search.value = "deploy"; await search.emit("input");
  assert.deepEqual(shown.body.querySelectorAll(".skills-row").map((r) => r.attrs.href), ["#/skills/deploy-site"]);

  tw.renderSkill("weekly-report"); await settle();
  assert.ok(shown.body.querySelector(".skills-md").html.includes('class="md-h">Steps'), "the body is shown rendered");
  const toggles = shown.body.querySelectorAll("input").filter((i) => i.attrs.type === "checkbox");
  assert.equal(toggles.length, 2, "one pin switch per bot");
  toggles[1].checked = true; await toggles[1].emit("change"); await settle();
  assert.deepEqual(posts(requests, "/api/skills").at(-1), { action: "pin", name: "weekly-report", bot: "b-00000002", pinned: true });

  context.FileReader = class { readAsArrayBuffer() { this.result = new TextEncoder().encode("---\nname: x\n---\nbody").buffer; this.onload(); } };
  await tw.importSkills([{ name: "SKILL.md", webkitRelativePath: "" }]); await settle();
  const imp = posts(requests, "/api/skills").at(-1);
  assert.equal(imp.action, "import");
  assert.equal(imp.files[0].path, "SKILL.md");
  assert.equal(Buffer.from(imp.files[0].data, "base64").toString(), "---\nname: x\n---\nbody");
  ui.onEvent({ type: "skills.updated", skills: [], bots: {} });
  assert.deepEqual(tw.X.skills.skills, [], "skills.updated reaches the extension");
}

{ // People: the list (forgotten people folded away), a card, adding a fact, showing a forgotten person again
  const { context, requests, shown, tw } = load();
  const people = [{ id: "pe-00000001", name: "Ana", relationship: "sister", aliases: ["Annie"], facts: [{ id: "pf-1", field: "diet", value: "vegetarian", kind: "preference" }] },
                  { id: "pe-00000002", name: "Ken", hidden: true, facts: [] },
                  { id: "pe-00000003", name: "Bob", merged_into: "pe-00000001", facts: [] }];
  context.reply = (path, opts) => {
    if (path === "/api/people" && !opts.method) return { people };
    if (path === "/api/people/pe-00000001") return { person: { ...people[0], dates: [{ id: "pd-1", label: "birthday", date: "05-02" }], notes: "", known_facts: [], interactions: [{ id: "a-00000001", ts: "2026-12-01T10:00:00+09:00", where: "chat", ref: "#/room/r-1", snippet: "Ana visits" }] } };
    if (path === "/api/people/pe-00000002") return { person: { ...people[1], dates: [], known_facts: [], interactions: [] } };
    return { person: people[0] };
  };
  tw.renderPeople(); await settle();
  const visible = shown.body.querySelectorAll(".people-row").filter((r) => !r.className.includes("people-hidden"));
  assert.deepEqual(visible.map((r) => r.attrs.href), ["#/people/pe-00000001"], "merged cards are not listed");
  assert.ok(shown.body.querySelector(".people-hidden-list").textContent.includes("people.hidden.n"));

  tw.renderPerson("pe-00000001"); await settle();
  assert.ok(shown.body.textContent.includes("vegetarian"), shown.body.textContent);
  assert.ok(shown.body.textContent.includes("Ana visits"), "the last conversations are linked");
  const form = shown.body.querySelector(".people-addfact");
  const [field, value] = form.querySelectorAll("input");
  field.value = "gift ideas"; value.value = "orchids";
  await byText(form, "button", "people.fact.add").emit("click"); await settle();
  assert.deepEqual(posts(requests, "/api/people").at(-1), { action: "update", id: "pe-00000001", facts: [{ field: "gift ideas", value: "orchids", kind: "preference" }] });

  tw.renderPerson("pe-00000002"); await settle();
  await byText(shown.body, "button", "people.show").emit("click"); await settle();
  assert.deepEqual(posts(requests, "/api/people").at(-1), { action: "hide", id: "pe-00000002", hidden: false });
}

{ // Team work: every bot's open work, and handing an item over with a note
  const { context, requests, shown, tw, ui } = load();
  context.reply = (path, opts) => {
    if (path === "/api/teamwork" && !opts.method) return { bots: [
      { id: "b-00000001", name: "Lead", lead: true, replying_in: ["Lead"], items: [
        { id: "session:s-00000001", kind: "session", title: "Fix login", status: "review", can_hand_off: true, owner: "b-00000001", ref: "#/session/s-00000001" },
        { id: "card:q-00000001", kind: "card", title: "Which colour?", can_hand_off: false, owner: "b-00000001" }] },
      { id: "b-00000002", name: "Wi", lead: false, replying_in: [], items: [
        { id: "goal:g-1", kind: "goal", title: "Trip", status: "active", detail: "0/3 steps, due 2026-12-06", can_hand_off: true, owner: "b-00000002",
          ui: { steps_done: 0, steps_total: 3, due: "2026-12-06" } },
        { id: "trigger:tr-1", kind: "trigger", title: "Parcel", status: "active", detail: "webhook trigger", can_hand_off: true, owner: "b-00000002", ui: { source: "webhook" } },
        { id: "task:t-1", kind: "task", title: "Check in", status: "active", detail: "every day at 19:00, next 2026-12-02T19:00:00+09:00", can_hand_off: true,
          owner: "b-00000002", ui: { schedule: { kind: "daily", time: "19:00" }, next_run: "2026-12-02T19:00:00+09:00", skill: null } }] }], unowned: [], recent_handoffs: [] };
    return { to: "Wi" };
  };
  tw.renderTeamwork(); await settle();
  assert.ok(shown.body.textContent.includes("teamwork.replying"));
  // Review 2026-12-01: kinds, states and details are said in the user's language, never as keys or English lines
  const text = shown.body.textContent;
  for (const k of ["teamwork.kind.goal", "goal.status.active", "goal.steps", "goal.due", "teamwork.kind.trigger", "teamwork.src.webhook", "task.when.daily", "task.next"]) assert.ok(text.includes(k), k);
  for (const raw of ["0/3 steps", "webhook trigger", "every day at", "T19:00:00", " · active"]) assert.ok(!text.includes(raw), raw);
  const buttons = shown.body.querySelectorAll("button").filter((b) => b.textContent.includes("teamwork.hand"));
  assert.equal(buttons.length, 4, "a card for the user cannot be handed over (the session, goal, trigger and task can)");
  await buttons[0].emit("click");
  const sheet = ui.activeSheets.at(-1).panel;
  sheet.querySelector("textarea").value = "Please finish it";
  sheet.querySelector("select").value = "b-00000002";
  await byText(sheet, "button", "teamwork.hand.go").emit("click"); await settle();
  assert.deepEqual(posts(requests, "/api/teamwork/handoff").at(-1), { item: "session:s-00000001", to: "b-00000002", note: "Please finish it" });
}

{ // a bot's screen: Now (what it does, what it can use, its permissions) and its pinned skills
  const { context, tw } = load();
  context.reply = (path) => {
    if (path === "/api/teamwork/now/b-00000002") return { now: {
      now: { replying: [], sessions: [{ id: "s-00000001", title: "Fix login", status: "running", step: "2/5", doing: "Writing tests" }],
             tasks: [{ id: "t-1", title: "Morning news", kind: "task", when: "every day at 08:00", next_run: "2030-01-01T08:00:00+09:00", ui: { schedule: { kind: "daily", time: "08:00" } } }], waiting_cards: [],
             other_work: [{ id: "goal:g-1", kind: "goal", title: "Trip", status: "active", detail: "no steps yet", ref: "#/goal/g-1", ui: { steps_done: 0, steps_total: 0 } }], handoffs: [] },
      access: { tools: ["web_search", "hand_off"], mcp_servers: [{ server: "notes", label: "Notes", tools: 3 }], permissions: "Every bot in SnapLab has every tool.", skills: { pinned: [] } } } };
    if (path === "/api/skills") return { skills: [{ name: "weekly-report", description: "d" }], bots: { "b-00000002": ["weekly-report"] } };
    return {};
  };
  const now = tw.nowCard({ id: "b-00000002", name: "Wi" });
  const sk = tw.skillsCard({ id: "b-00000002", name: "Wi" });
  await settle();
  assert.ok(now.textContent.includes("Fix login") && now.textContent.includes("home.steps") && now.textContent.includes('"done":"2"'), "running work with its progress");
  assert.ok(now.textContent.includes("session.status.running"), "the state in words");
  assert.ok(now.textContent.includes("Morning news"));
  assert.ok(now.textContent.includes("task.when.daily") && now.textContent.includes("task.next") && !now.textContent.includes("every day at"), "the schedule in words");
  assert.ok(now.textContent.includes("teamwork.kind.goal") && now.textContent.includes("teamwork.d.nosteps") && !now.textContent.includes("no steps yet"));
  assert.ok(now.textContent.includes("Every bot in SnapLab has every tool."), "the permissions are said plainly");
  assert.ok(now.textContent.includes("Notes (3)"));
  assert.deepEqual(sk.querySelectorAll("a").map((a) => a.attrs.href).filter((x) => x.startsWith("#/skills/")), ["#/skills/weekly-report"]);
}

{ // a handoff note in a chat shows its whole line and the note
  const { ui } = load();
  const el = ui.messageEl({ id: "m-1", role: "system", key: "teamwork.handoff.received", handoff: "session:s-1", note: "Please finish it",
    vars: { who: "Lead", kind: "@teamwork.kind.session", title: "Fix login", to: "Wi" }, text: "long text for the bot" });
  const pill = el.querySelector(".sys-pill");
  assert.ok(pill.className.includes("wrap"));
  assert.ok(pill.textContent.includes("teamwork.handoff.received") && pill.textContent.includes("Please finish it"));
  assert.ok(!el.textContent.includes("long text for the bot"), "the context written for the bot is not shown in the pill");
}

console.log("teamwork_ui: ok");
