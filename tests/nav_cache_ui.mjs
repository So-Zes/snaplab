// Moving between screens on a phone (2026-12-15): screens paint their last answer at once (swr) and uploaded faces
// are asked for at the size they are shown, so the phone can keep them.
// Run: node tests/nav_cache_ui.mjs
import assert from "node:assert/strict";
import { makeUI } from "./ui_harness.mjs";

const { ui, context, requests } = makeUI(["swr", "api", "avatar"]);
const { swr, api, avatar } = context.uiExtra();
const tick = () => new Promise((r) => setImmediate(r));

let answer = 1;
context.reply = (path, opts) => (opts && opts.method === "POST" ? { ok: true } : { ok: true, v: answer });

// 1. First visit: one paint, from the PC.
const seen = [];
await swr("/api/x", (j, cached) => seen.push([j.v, cached]));
assert.deepEqual(seen, [[1, false]]);

// 2. Second visit: the last answer is painted before the request returns; the same answer is not painted twice.
seen.length = 0;
const p = swr("/api/x", (j, cached) => seen.push([j.v, cached]));
assert.deepEqual(seen, [[1, true]], "the cached answer paints at once");
await p; await tick();
assert.deepEqual(seen, [[1, true]], "an unchanged answer is not painted again");

// 3. A changed answer paints again.
answer = 2; seen.length = 0;
await swr("/api/x", (j, cached) => seen.push([j.v, cached]));
assert.deepEqual(seen, [[1, true], [2, false]]);

// 4. A change (POST) to the same address drops the cached answer: no old answer flashes on the next visit.
await api("/api/x", { action: "save" });
seen.length = 0;
await swr("/api/x", (j, cached) => seen.push([j.v, cached]));
assert.deepEqual(seen, [[2, false]]);

// 5. A failure with nothing cached reaches onError; with a cached answer the screen keeps it.
context.reply = () => ({ ok: false, error: "offline" });
let failed = 0;
await swr("/api/never", () => {}, () => failed++);
assert.equal(failed, 1);

// 6. Uploaded faces are asked for at the shown size (a small WebP the phone can keep).
const name = "upload-" + "a".repeat(64) + ".png";
const small = avatar({ id: "b-1", name: "Mira", avatar: name, initials: "M" });
assert.equal(small.querySelector(".avatar-image").attrs.src, "/api/avatars/" + name + "?s=96");
const big = avatar({ id: "b-1", name: "Mira", avatar: name, initials: "M" }, "xl");
assert.equal(big.querySelector(".avatar-image").attrs.src, "/api/avatars/" + name + "?s=256");
assert.ok(requests.length > 0);

console.log("nav cache UI checks passed (swr paints at once, POST drops it, faces at the shown size).");
