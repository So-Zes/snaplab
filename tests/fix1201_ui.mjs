// 2026-12-01 (1.2.0): review fixes. Links cannot add attributes, IME Enter does not send, checklists tick,
// a finished reply is not brought back by an older room snapshot, model names without dots, MCP name field.
// Run: node tests/fix1201_ui.mjs
import assert from "node:assert/strict";
import { makeUI } from "./ui_harness.mjs";

const settle = () => new Promise((r) => setImmediate(r));

{ // Markdown: a link inside a link no longer closes the outer href and adds attributes
  const { ui } = makeUI();
  const html = ui.md("[look](https://x.com/(https://y.com/style=position:fixed;inset:0;z-index:99;opacity:0)");
  assert.equal((html.match(/<a /g) || []).length, 1, html);
  assert.ok(!/" style=|"style=/.test(html), html);
  const two = ui.md("see https://a.com/x?a=1&b=2 and [b](https://b.com)");
  assert.equal((two.match(/<a /g) || []).length, 2, two);
  assert.ok(!ui.md("\u00010\u0001 hi").includes("undefined"));
}

{ // Enter that confirms an IME conversion (Safari: isComposing false, keyCode 229) is not a send
  const { ui } = makeUI();
  assert.equal(ui.imeEnter({ isComposing: false, keyCode: 229 }), true);
  assert.equal(ui.imeEnter({ isComposing: true, keyCode: 13 }), true);
  assert.equal(ui.imeEnter({ isComposing: false, keyCode: 13 }), false);
}

{ // a checklist item is ticked on the board
  const { ui, requests, context } = makeUI();
  context.reply = (path) => (path === "/api/dashboard/tick" ? { dashboard: { widgets: [] } } : {});
  const card = ui.widgetEl({ id: "pack", type: "list", title: "Pack", items: [{ text: "Wallet", done: false }, { text: "Note" }] });
  const boxes = card.querySelectorAll("input");
  assert.equal(boxes.length, 1, "only items with done get a checkbox");
  boxes[0].checked = true;
  await boxes[0].emit("change", {});
  await settle(); await settle();
  const tick = requests.find((r) => r.path === "/api/dashboard/tick");
  assert.deepEqual(JSON.parse(tick.options.body), { id: "pack", index: 0, done: true });
}

{ // model names: no leading dot when the model name is empty (an app on this PC)
  const { ui } = makeUI();
  ui.S.models = [{ name: "codex-1", model: "", provider: "codex-cli", provider_label: "Codex CLI", label: "ChatGPT (Codex CLI default)" }];
  assert.equal(ui.modelDescription("codex-1"), "Codex CLI");
}

{ // a reply that finished while the room snapshot was on its way stays finished
  const { ui, context } = makeUI();
  const room = "r-00000001";
  let release;
  context.reply = (path) => (path.includes("/messages") ? new Promise((r) => { release = () => r({
    messages: [], live: [{ id: "m-1", room, bot: "b-1", status: "streaming", text: "Hal", ts: new Date().toISOString() }], busy: true }); }) : {});
  ui.S.msgs[room] = [];
  const pending = ui.refreshRoom(room);
  await settle();
  ui.onEvent({ type: "message.done", room, message: { id: "m-1", room, bot: "b-1", status: "done", text: "Hello", ts: new Date().toISOString() } });
  release();
  await pending; await settle();
  assert.equal(Object.keys(ui.S.live[room] || {}).length, 0, "the finished reply is not streaming again");
  assert.equal(ui.S.busy.has(room), false, "the stop button does not come back");
}
console.log("fix1201_ui ok");
