// 2026-12-01: fixes from the hands-on review of the 1.3 candidate (docs/CHANGELOG.md, "Review fixes").
// Markdown tables in chat replies, times inside sentences. Run: node tests/review1201_ui.mjs
import assert from "node:assert/strict";
import { makeUI } from "./ui_harness.mjs";

{ // a GitHub-style table becomes a real table in a box that scrolls sideways
  const { ui } = makeUI();
  const html = ui.md("Here is the list:\n\n| Kind | Items |\n|---|:---:|\n| Must | Wallet, phone |\n| Nice | Umbrella |\n\nDone.");
  assert.ok(html.includes('<div class="md-table"><table><thead><tr><th>Kind</th><th class="al-c">Items</th></tr></thead>'), html);
  assert.ok(html.includes("<tbody><tr><td>Must</td><td class=\"al-c\">Wallet, phone</td></tr><tr><td>Nice</td><td class=\"al-c\">Umbrella</td></tr></tbody>"), html);
  assert.ok(!html.includes("|---"), "no raw separator row");
  assert.ok(html.includes("<p>Here is the list:</p>") && html.includes("<p>Done.</p>"), "text around the table stays");
}

{ // the review's reply: blank lines between the rows, Japanese text, a missing cell and an extra one
  const { ui } = makeUI();
  const html = ui.md("まずは持ち物案です。\n\n| 区分 | 持ち物 |\n\n|---|---|\n\n| 必須 | 財布・身分証 |\n\n| あると便利 |\n\n| 現地調達 | 飲み物 | 余分 |\n\nタオルは確認します。");
  const rows = html.match(/<tr>/g) || [];
  assert.equal(rows.length, 4, html);
  assert.ok(html.includes("<td>あると便利</td><td></td>"), "a short row is filled with an empty cell");
  assert.ok(!html.includes("余分"), "cells beyond the header are left out, as on GitHub");
  assert.ok(html.includes("<p>タオルは確認します。</p>"));
}

{ // everything stays escaped: no HTML from the model, inline code and links keep their pipes
  const { ui } = makeUI();
  const html = ui.md("| a | b |\n|---|---|\n| <img src=x onerror=alert(1)> | `x | y` |\n| [site](https://example.com/a|b) | c \\| d |");
  assert.ok(!html.includes("<img"), html);
  assert.ok(html.includes("&lt;img src=x onerror=alert(1)&gt;"), html);
  assert.ok(html.includes("<td><code>x | y</code></td>"), "a pipe inside inline code is not a column");
  assert.ok(html.includes("<td>c | d</td>"), "an escaped pipe is text");
  assert.equal((html.match(/<a /g) || []).length, 1, html);
}

{ // not a table: a lone pipe, a separator without pipes (a rule), a list item
  const { ui } = makeUI(["plain"]);
  assert.ok(!ui.md("a | b\nno separator").includes("<table"));
  assert.ok(!ui.md("Title\n---\ntext").includes("<table"));
  assert.ok(!ui.md("- one | two\n- three").includes("<table"));
  assert.equal(ui.plain("| a | b |\n|---|---|\n| 1 | 2 |").replace(/\s+/g, " ").trim(), "a b 1 2", "previews drop the table marks");
}

{ // a time inside a sentence carries its own particle (the language files), never "now" + "に"
  const { ui } = makeUI(["whenAt"]);
  const now = new Date();
  assert.equal(ui.whenAt(now.toISOString()), "when.now");
  assert.ok(ui.whenAt(new Date(now - 5 * 60000).toISOString()).startsWith("when.min"));
  assert.equal(ui.whenAt(""), "");
}

console.log("review1201_ui: ok");
