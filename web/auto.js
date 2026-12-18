/* Things that happen by themselves (1.3): triggers, change-only results, suggestions and goals. */
// Loaded after app.js; it draws its screens and cards with the helpers app.js shares (window.SnapLabUI) and
// registers them in app.js's extension points (EXT): routes #/goals and #/goal/<id>, Home sections, the triggers
// card next to the scheduled tasks, the bot screen, Settings, and the cards inside a chat.
(function () {
  "use strict";
  const U = window.SnapLabUI;
  if (!U) return;
  const { S, EXT, h, t, api, icon, toast, fail, go, append, avatar, bot, relTime, field, autosize, $$ } = U;
  const EMPTY = () => ({ triggers: [], trigger_kinds: [], goals: [], next_steps: [], suggestions: [], tools: [], suggest_dial: "fewer", notify_changes: true });
  const A = () => S.auto || (S.auto = EMPTY());
  const KIND_ICON = { web: "globe", rss: "page", webhook: "connection", files: "folder", mcp: "layers", github: "branch" };
  const DIALS = ["off", "fewer", "normal", "more"];
  const kindIcon = (k) => KIND_ICON[k] || "connection";
  const kindLabel = (k) => { const key = "trigger.kind." + k, v = t(key); return v === key ? k : v; };
  const kindInfo = (k) => (A().trigger_kinds || []).find((x) => x.kind === k) || { kind: k, polled: false, minutes: 15 };
  const safeUrl = (u) => (/^https?:\/\//i.test(String(u || "")) ? String(u) : "");
  const lead = () => S.bots.find((b) => b.orchestrator) || S.bots[0];

  // ------------------------------------------------------------------ data and live updates

  const applyAuto = (j) => { S.auto = Object.assign(EMPTY(), j.auto || {}); };
  EXT.load.push(applyAuto);
  if (S._boot) { applyAuto(S._boot); }
  const busy = () => U.typingIn(U.$("#app"));
  function rerender(names) { if (names.includes(S.route.name) && !busy()) U.render(); }
  function nextSteps() {
    return A().goals.filter((g) => g.status === "active" && g.next)
      .map((g) => ({ goal: g.id, title: g.title, bot: g.bot, step: g.next, progress_pct: g.progress_pct }))
      .sort((a, b) => String(a.step.due || "9999").localeCompare(String(b.step.due || "9999")) || a.title.localeCompare(b.title));
  }
  function putGoal(g) { if (!g) return; const list = A().goals; const i = list.findIndex((x) => x.id === g.id); if (i >= 0) list[i] = g; else list.push(g); }
  EXT.events["triggers.updated"] = (ev) => {
    A().triggers = ev.triggers || [];
    rerender(["dashboard", "goal"]);
    if (S.route.name === "bot") U.refreshInside();
  };
  EXT.events["goals.updated"] = (ev) => {
    A().goals = ev.goals || [];
    rerender(["home", "goals", "goal", "dashboard"]);
    paintBotGoals();
  };
  EXT.events["suggestions.updated"] = (ev) => {
    A().suggestions = ev.suggestions || [];
    if (ev.dial) A().suggest_dial = ev.dial;
    rerender(["home"]);
    repaintSuggestionCards();
  };

  // ------------------------------------------------------------------ small parts

  function dateText(d) {
    const day = new Date(d + "T00:00:00");
    if (isNaN(day)) return d;
    const same = day.getFullYear() === new Date().getFullYear();
    return day.toLocaleDateString(U.loc(), same ? { month: "short", day: "numeric" } : { year: "numeric", month: "short", day: "numeric" });
  }
  function dueChip(d) {
    const today = new Date().toISOString().slice(0, 10);
    return h("span", { class: "goal-due" + (d < today ? " overdue" : d === today ? " today" : "") }, icon("calendar"), dateText(d));
  }
  function bar(pct, label) {
    return h("span", { class: "goal-bar", role: "progressbar", "aria-valuenow": String(pct), "aria-valuemin": "0", "aria-valuemax": "100", "aria-label": label || pct + "%" },
      h("span", { style: { width: Math.max(0, Math.min(100, pct)) + "%" } }));
  }
  function ring(pct) {
    // the share of the plan that is done, with its % sign (a bare "0" said nothing, review 2026-12-01)
    return h("span", { class: "goal-ring", style: { "--p": Math.round(Math.max(0, Math.min(100, pct)) * 3.6) + "deg" }, title: t("goal.progress", { n: pct }) },
      h("span", {}, String(pct) + "%"));
  }
  function seg(values, current, labelOf, onPick, cls) {
    const wrap = h("div", { class: "seg auto-seg " + (cls || ""), role: "group" });
    const paint = (v) => $$("button", wrap).forEach((b) => { const on = b.dataset.v === v; b.className = on ? "on" : ""; b.setAttribute("aria-pressed", String(on)); });
    values.forEach((v) => wrap.appendChild(h("button", { type: "button", "data-v": v, class: v === current ? "on" : "", "aria-pressed": String(v === current), onclick: async () => {
      const before = wrap.dataset.current;
      paint(v); wrap.dataset.current = v;
      try { await onPick(v); } catch (e) { paint(before); wrap.dataset.current = before; fail(e); }
    } }, labelOf(v))));
    wrap.dataset.current = current;
    return wrap;
  }
  function switchRow(label, on, onChange) {
    const cb = h("input", { type: "checkbox", checked: !!on });
    cb.addEventListener("change", async () => { try { await onChange(cb.checked); } catch (e) { cb.checked = !cb.checked; fail(e); } });
    return h("label", { class: "toggle-row" }, h("span", {}, label), h("span", { class: "switch" }, cb, h("span", { class: "knob" })));
  }
  function choose(items, current, attrs) {
    const sel = h("select", Object.assign({ class: "input" }, attrs || {}), items.map(([v, label]) => h("option", { value: v, selected: v === current }, label)));
    if (items.some(([v]) => v === current)) sel.value = current; else if (items.length) sel.value = items[0][0];
    return sel;
  }
  function everyText(m) {
    m = Number(m || 0);
    if (m >= 60 && m % 60 === 0) return t("task.when.hours", { n: m / 60 });
    return t("task.when.every", { n: m });
  }

  // ------------------------------------------------------------------ suggestions

  function suggestionCard(s) {
    const b = bot(s.bot);
    const open = s.status === "open";
    const card = h("div", { class: "sug-card" + (open ? "" : " decided"), "data-sug": s.id },
      h("div", { class: "sug-head" }, h("span", { class: "sug-ic" }, icon("spark")), avatar(b, "xs"),
        h("b", {}, t("suggest.from", { name: b ? b.name : (s.bot_name || "") })), s.created ? h("span", { class: "sug-when" }, relTime(s.created)) : null),
      h("p", { class: "sug-text" }, s.text || ""));
    if (open) {
      const no = h("button", { class: "btn ghost small", type: "button" }, t("suggest.not_now"));
      const yes = h("button", { class: "btn primary small", type: "button" }, icon("check"), t("suggest.do_it"));
      no.addEventListener("click", () => decide(s, false, card));
      yes.addEventListener("click", () => decide(s, true, card));
      card.appendChild(h("div", { class: "sug-actions" }, no, yes));
      card.appendChild(h("span", { class: "sug-stamp yes", "aria-hidden": "true" }, t("suggest.do_it")));
      card.appendChild(h("span", { class: "sug-stamp no", "aria-hidden": "true" }, t("suggest.not_now")));
      swipeable(card, s);
    } else {
      card.appendChild(h("div", { class: "sug-state" }, icon(s.status === "accepted" ? "check" : "x"), t("suggest.state." + (s.status || "closed"))));
    }
    return card;
  }
  async function decide(s, yes, card) {
    $$("button", card).forEach((b) => { b.disabled = true; });
    try {
      const j = await api("/api/suggestions", { action: yes ? "accept" : "dismiss", id: s.id });
      A().suggestions = j.suggestions || A().suggestions;
      toast(t(yes ? "suggest.sent" : "suggest.dismissed"));
      repaintSuggestionCards();
      if (yes && s.room && S.route.name !== "room") go("#/room/" + s.room);
      else if (S.route.name === "home") U.render();
    } catch (e) { $$("button", card).forEach((b) => { b.disabled = false; }); settle(card); fail(e); }
  }

  // Swipe an offer like a card (So 12/07): right is "Do it", left is "Not now", a long press (or a right click)
  // shows all of it. Vertical moves still scroll the page (touch-action: pan-y); the buttons stay for mouse and keys.
  function settle(card) {
    card.classList.remove("dragging", "flying");
    card.style.transform = "";
    card.style.removeProperty("--sug-yes"); card.style.removeProperty("--sug-no");
  }
  function swipeable(card, s) {
    // 1.3.6 (2026-12-11, reported: "on the phone a slow drag does not move the card, on the PC it does"): a finger that moved less than
    // 10 px in the first half second counted as a long press, the detail sheet opened at once, and the rest of the
    // drag was ignored. A careful, slow drag on a phone is just that. Now the half-second hold only arms the card
    // (a short buzz, it lifts a little): lifting the finger then shows all of it, moving it sideways drags the card,
    // however slowly. Android's own long-press menu (contextmenu from a touch) is ignored; a right click still opens.
    let start = null, dx = 0, dragging = false, held = false, timer = null, kind = "";
    const stop = () => { if (timer) clearTimeout(timer); timer = null; };
    const hold = () => { held = true; stop(); if (navigator.vibrate) navigator.vibrate(12); card.classList.add("held"); };
    card.addEventListener("pointerdown", (e) => {
      if (e.button != null && e.button !== 0 || e.target.closest("button, a")) return;
      start = { x: e.clientX, y: e.clientY, id: e.pointerId }; dx = 0; dragging = false; held = false; stop();
      kind = e.pointerType || "";
      timer = setTimeout(hold, 500);
    });
    card.addEventListener("pointermove", (e) => {
      if (!start || e.pointerId !== start.id) return;
      const mx = e.clientX - start.x, my = e.clientY - start.y;
      if (!held && Math.hypot(mx, my) > 10) stop();
      if (!dragging && (held ? Math.abs(mx) > 4 : Math.abs(mx) > 12 && Math.abs(mx) > Math.abs(my) * 1.2)) {
        dragging = true; card.classList.add("dragging"); card.classList.remove("held");
        try { card.setPointerCapture(e.pointerId); } catch (_) { /* old browsers */ }
      }
      if (!dragging) return;
      dx = mx;
      const far = Math.min(1, Math.abs(dx) / limit());
      card.style.transform = `translateX(${dx}px) rotate(${dx / 24}deg)`;
      card.style.setProperty("--sug-yes", dx > 0 ? far : 0);
      card.style.setProperty("--sug-no", dx < 0 ? far : 0);
    });
    const limit = () => Math.min(140, (card.offsetWidth || 300) * 0.32);
    const end = (e) => {
      stop();
      if (!start || e.pointerId !== start.id) return;
      start = null;
      card.classList.remove("held");
      if (!dragging) {
        if (held && e.type === "pointerup") { if (U.guardClicks) U.guardClicks(); details(s, card); }
        held = false;
        return;
      }
      dragging = false; held = false;
      if (U.guardClicks) U.guardClicks();             // the lift after a drag is not a tap on the card
      if (e.type === "pointerup" && Math.abs(dx) >= limit()) {
        const yes = dx > 0;
        card.classList.remove("dragging"); card.classList.add("flying");
        card.style.transform = `translateX(${yes ? 140 : -140}%) rotate(${yes ? 16 : -16}deg)`;
        setTimeout(() => decide(s, yes, card), 180);
      } else settle(card);
    };
    card.addEventListener("pointerup", end);
    card.addEventListener("pointercancel", end);
    card.addEventListener("contextmenu", (e) => {
      if (e.target.closest("button, a")) return;
      e.preventDefault();
      if (kind === "mouse" || !start) { stop(); details(s, card); }   // a right click; a touch's long press is the hold above
    });
  }
  function details(s, card) {
    const b = bot(s.bot);
    const room = s.room ? (S.rooms || []).find((r) => r.id === s.room) : null;
    const rows = [
      h("div", { class: "sug-head" }, avatar(b, "sm"), h("b", {}, b ? b.name : (s.bot_name || "")),
        s.created ? h("span", { class: "sug-when" }, relTime(s.created)) : null),
      h("p", { class: "sug-text full" }, s.text || ""),
    ];
    if (s.request && s.request.trim() !== (s.text || "").trim()) {
      rows.push(h("span", { class: "field-label" }, t("suggest.detail.request")), h("p", { class: "sug-request" }, s.request));
    }
    if (s.room) rows.push(h("a", { class: "btn ghost small sug-room", href: "#/room/" + s.room, onclick: () => sh.close() }, icon("chat"),
      t("suggest.detail.room", { name: room ? room.name : (b ? b.name : "") })));
    const open = s.status === "open";
    if (open) {
      const no = h("button", { class: "btn ghost", type: "button" }, t("suggest.not_now"));
      const yes = h("button", { class: "btn primary", type: "button" }, icon("check"), t("suggest.do_it"));
      no.addEventListener("click", () => { sh.close(); decide(s, false, card); });
      yes.addEventListener("click", () => { sh.close(); decide(s, true, card); });
      rows.push(h("div", { class: "sug-actions" }, no, yes));
    }
    const sh = U.sheet(s.title || t("suggest.detail.title"), [h("div", { class: "sug-detail" }, rows)]);
  }
  function repaintSuggestionCards() {
    $$("[data-sug]").forEach((el) => { const s = A().suggestions.find((x) => x.id === el.dataset.sug); if (s) el.replaceWith(suggestionCard(s)); });
  }
  function suggestionsSection() {
    const open = A().suggestions.filter((s) => s.status === "open");
    if (!open.length) return null;
    const deck = open.slice(0, 3).map(suggestionCard).reverse();   // the first one is drawn last, so it is on top
    deck.forEach((c, i) => { c.style.setProperty("--depth", deck.length - 1 - i); if (i < deck.length - 1) c.inert = true; });
    return h("section", { class: "sug-home" }, h("h2", { class: "home-heading" }, icon("spark"), t("suggest.home.title"),
        open.length > 1 ? h("span", { class: "sug-count" }, t("suggest.count", { n: open.length })) : null),
      h("div", { class: "sug-deck" }, deck),
      h("p", { class: "hint sug-swipe-hint" }, t("suggest.swipe.hint")));
  }
  const dialLabel = (v) => t("suggest.dial." + v);
  function dialHint(v) { return h("p", { class: "hint sug-dial-hint" }, t("suggest.dial." + v + ".d")); }

  // ------------------------------------------------------------------ messages in a chat

  EXT.message.push((m) => {
    if (m.quiet) return h("div", { class: "msg silent", "data-mid": m.id });     // shown only when the result changed
    if (m.role !== "system") return null;
    if (m.suggestion) {
      const s = A().suggestions.find((x) => x.id === m.suggestion) || { id: m.suggestion, bot: m.bot, text: (m.vars || {}).text || "", status: "closed", created: m.ts };
      return h("div", { class: "msg sys", "data-mid": m.id }, suggestionCard(s));
    }
    if (m.trigger) return triggerNote(m);
    if (m.goal && m.key === "goal.note.new") {
      return h("div", { class: "msg sys", "data-mid": m.id }, h("a", { class: "sys-pill wrap", href: "#/goal/" + m.goal }, icon("steps"),
        h("span", {}, t("goal.note.new", m.vars || {})), icon("right")));
    }
    return null;
  });
  // An event's title from SnapLab itself (a webhook call) in the user's language; titles from a page or feed as they are
  function evTitle(title) {
    const m = /^Webhook call(?: \((.+)\))?$/.exec(String(title || ""));
    return m ? t(m[1] ? "trigger.ev.webhook.kind" : "trigger.ev.webhook", { kind: m[1] || "" }) : title;
  }
  function triggerNote(m) {
    const tr = A().triggers.find((x) => x.id === m.trigger);
    const v = m.vars || {}, evs = m.events || [];
    return h("div", { class: "msg sys", "data-mid": m.id }, h("div", { class: "trg-note" },
      h("div", { class: "trg-note-head" }, icon(kindIcon(tr && tr.source && tr.source.kind)), h("b", {}, t("trigger.note.fired", { title: v.title || (tr && tr.title) || "" })),
        h("span", { class: "sug-when" }, U.clockTime(m.ts))),
      evs.length ? h("ul", { class: "trg-events" }, evs.slice(0, 6).map((e) => h("li", {},
        safeUrl(e.url) ? h("a", { href: safeUrl(e.url), target: "_blank", rel: "noopener noreferrer" }, evTitle(e.title)) : h("span", {}, evTitle(e.title)),
        e.what ? h("span", { class: "trg-what" }, e.what) : null))) : null,
      evs.length > 6 ? h("p", { class: "hint" }, t("trigger.note.more", { n: evs.length - 6 })) : null));
  }
  EXT.decorate.push((m, el) => {
    if (!m.change || m.role !== "bot") return;
    const col = el.querySelector(".msg-col");
    if (!col) return;
    const c = m.change;
    const key = c.first ? "change.first" : c.kind === "trigger" ? "change.trigger" : "change.changed";
    col.prepend(h("div", { class: "chg-badge" + (c.kind === "trigger" ? " trg" : "") }, icon(c.kind === "trigger" ? "connection" : "repeat"),
      h("span", {}, t(key, { title: c.title || "" })), c.what ? h("span", { class: "chg-what" }, c.what) : null));
  });

  // ------------------------------------------------------------------ scheduled tasks: report only changes

  EXT.taskRow.push((tk) => {
    if (!tk.schedule || tk.schedule.kind === "once") return null;
    const cb = h("input", { type: "checkbox", checked: !!tk.only_changes });
    cb.addEventListener("change", async () => {
      try { await api("/api/tasks/" + tk.id + "/options", { only_changes: cb.checked }); tk.only_changes = cb.checked; toast(t(cb.checked ? "change.task.on" : "change.task.off")); }
      catch (e) { cb.checked = !cb.checked; fail(e); }
    });
    return h("label", { class: "chg-toggle", title: t("change.task.note") }, cb, h("span", {}, t("change.task.label")));
  });

  // ------------------------------------------------------------------ triggers

  function sourceText(tr) {
    const s = tr.source || {};
    if (s.kind === "web") return s.url + (s.selector ? " · " + s.selector : "") + (s.pattern ? " · /" + s.pattern + "/" : "");
    if (s.kind === "rss") return s.url;
    if (s.kind === "webhook") return t("trigger.kind.webhook.d");
    if (s.kind === "files") { const p = S.projects.find((x) => x.id === s.project); return t("trigger.files.in", { project: p ? p.name : s.project }) + (s.path ? " / " + s.path : "") + (s.pattern ? " · " + s.pattern : ""); }
    if (s.kind === "mcp") return t("trigger.mcp.tool", { tool: s.tool });
    if (s.kind === "github") return s.repo + " · " + (s.events || []).map((e) => t("trigger.github." + e)).join(t("list.sep"));
    return tr.what || s.kind;
  }
  function copyText(text) {
    const done = () => toast(t("common.copied"));
    if (navigator.clipboard && navigator.clipboard.writeText) navigator.clipboard.writeText(text).then(done, () => toast(text));
    else toast(text);
  }
  function hookBox(tr) {
    const url = location.origin + tr.hook_path;
    const again = async () => {
      if (!(await U.confirmSheet(t("trigger.hook.new"), h("p", {}, t("trigger.hook.new.body")), t("trigger.hook.new")))) return;
      try { await api("/api/triggers/" + tr.id, { action: "new_hook" }); toast(t("trigger.hook.renewed")); } catch (e) { fail(e); }
    };
    return h("div", { class: "trg-hook" },
      h("span", { class: "field-label" }, t("trigger.hook.label")),
      h("div", { class: "trg-hook-row" }, h("code", {}, url), h("button", { class: "btn ghost small", type: "button", onclick: () => copyText(url) }, icon("page"), t("common.copy"))),
      tr.hook_local && tr.hook_local !== url ? h("div", { class: "trg-hook-row" }, h("code", {}, tr.hook_local),
        h("button", { class: "btn ghost small", type: "button", onclick: () => copyText(tr.hook_local) }, icon("page"), t("common.copy"))) : null,
      h("p", { class: "hint" }, t("trigger.hook.how")),
      h("button", { class: "btn ghost small", type: "button", onclick: again }, icon("refresh"), t("trigger.hook.new")));
  }
  // A failed check in plain words first; the technical message stays one tap away (review 2026-12-01)
  function errorBox(tr) {
    const kind = tr.last_error_kind || "other";
    return h("div", { class: "trg-error", role: "status" }, icon("alert"),
      h("div", { class: "trg-error-main" }, h("span", {}, t("trigger.fail." + kind, tr.last_error_vars || {})),
        h("details", { class: "trg-error-more" }, h("summary", {}, t("trigger.fail.details")), h("code", {}, tr.last_error))));
  }
  function triggerRow(tr) {
    const b = bot(tr.bot);
    const kind = (tr.source || {}).kind;
    const polled = kindInfo(kind).polled;
    const act = async (action) => {
      if (action === "delete" && !(await U.confirmSheet(t("trigger.delete.title"), h("p", {}, t("trigger.delete.body", { title: tr.title })), t("trigger.delete")))) return;
      try { await api("/api/triggers/" + tr.id, { action }); toast(t("trigger.done." + action)); } catch (e) { fail(e); }
    };
    const btn = (ic, key, fn) => h("button", { class: "btn ghost small", type: "button", onclick: fn }, icon(ic), t(key));
    const meta = [tr.status === "paused" ? t("trigger.paused") : tr.last_fired ? t("trigger.last", { when: U.whenAt(tr.last_fired) }) : t("trigger.never")];
    if (polled && tr.every_minutes) meta.push(everyText(tr.every_minutes));
    if (tr.only_changes) meta.push(t("trigger.only_changes.short"));
    if (tr.skipped) meta.push(t("trigger.skipped", { n: tr.skipped }));
    return h("div", { class: "trg-row" + (tr.status === "paused" ? " paused" : "") + (tr.last_error ? " has-error" : ""), "data-trg": tr.id },
      h("div", { class: "trg-main" },
        h("div", { class: "trg-title" }, h("span", { class: "trg-kind", title: kindLabel(kind) }, icon(kindIcon(kind))), h("b", {}, tr.title)),
        h("span", { class: "trg-what" }, sourceText(tr)),
        h("span", { class: "trg-meta" }, meta.join(" · "), b ? h("span", { class: "who" }, avatar(b, "xs"), b.name) : null),
        tr.last_event && tr.last_fired ? h("span", { class: "trg-last" }, icon("right"), evTitle(tr.last_event)) : null,
        tr.last_error ? errorBox(tr) : null,
        tr.hook_path ? hookBox(tr) : null),
      h("div", { class: "task-acts" },
        tr.status === "paused" ? btn("play", "task.resume", () => act("resume")) : btn("pause", "task.pause", () => act("pause")),
        polled && tr.status !== "paused" ? btn("refresh", "trigger.check", () => act("check")) : null,
        btn("edit", "trigger.edit", () => triggerSheet(tr)),
        h("button", { class: "icon-btn", type: "button", "aria-label": t("trigger.delete"), onclick: () => act("delete") }, icon("trash"))));
  }
  function triggersCard(botId, goalId) {
    const list = A().triggers.filter((x) => (!botId || x.bot === botId) && (!goalId || x.goal === goalId));
    const add = h("button", { class: "btn ghost small" + (goalId ? "" : " right"), type: "button", onclick: () => triggerSheet(null, botId, goalId) }, icon("plus"), t("trigger.new"));
    if (goalId) {          // on a goal's page: its triggers only, without the card around them
      return h("div", { class: "trg-card in-goal" }, list.length ? h("div", { class: "trg-list" }, list.map(triggerRow)) : null, add);
    }
    return h("div", { class: "card trg-card" },
      h("div", { class: "card-h row" }, icon("connection"), h("span", {}, t("trigger.title")), add),
      h("p", { class: "hint trg-lead" }, t("trigger.lead")),
      list.length ? h("div", { class: "trg-list" }, list.map(triggerRow)) : h("p", { class: "lead-text" }, t("trigger.empty")));
  }
  EXT.taskCards.push((botId) => triggersCard(botId));

  function kindFields(kind, src) {
    src = src || {};
    const input = (key, value, attrs) => h("input", Object.assign({ class: "input", value: value || "", placeholder: t("trigger.f." + key + ".ph") }, attrs || {}));
    if (kind === "web" || kind === "rss") {
      const url = input("url", src.url, { type: "url", inputmode: "url", autocomplete: "off" });
      if (kind === "rss") return { els: [field(t("trigger.f.url"), url)], get: () => ({ url: url.value.trim() }) };
      const sel = input("selector", src.selector, { autocomplete: "off" }), pat = input("pattern", src.pattern, { autocomplete: "off" });
      return { els: [field(t("trigger.f.url"), url), field(t("trigger.f.selector"), sel, t("trigger.f.selector.note")), field(t("trigger.f.pattern"), pat, t("trigger.f.pattern.note"))],
        get: () => ({ url: url.value.trim(), selector: sel.value.trim(), pattern: pat.value.trim() }) };
    }
    if (kind === "webhook") return { els: [h("p", { class: "hint" }, icon("connection"), t("trigger.f.webhook.note"))], get: () => ({}) };
    if (kind === "files") {
      const proj = choose(S.projects.map((p) => [p.id, p.name]), src.project);
      const path = input("path", src.path, { autocomplete: "off" }), pat = input("glob", src.pattern, { autocomplete: "off" });
      return { els: S.projects.length ? [field(t("trigger.f.project"), proj), field(t("trigger.f.path"), path), field(t("trigger.f.glob"), pat)] : [h("p", { class: "hint" }, t("trigger.f.noproject"))],
        get: () => ({ project: proj.value, path: path.value.trim(), pattern: pat.value.trim() }) };
    }
    if (kind === "mcp") {
      const tools = A().tools || [];
      const tool = choose(tools.map((x) => [x.name, x.server ? x.name + " (" + x.server + ")" : x.name]), src.tool);
      const args = autosize(h("textarea", { class: "input mono", rows: "3", placeholder: "{}" }), 200);
      args.value = src.args && Object.keys(src.args).length ? JSON.stringify(src.args, null, 1) : "";
      return { els: tools.length ? [field(t("trigger.f.tool"), tool), field(t("trigger.f.args"), args, t("trigger.f.args.note"))] : [h("p", { class: "hint" }, t("trigger.f.notools"))],
        get: () => { let a = {}; if (args.value.trim()) { try { a = JSON.parse(args.value); } catch (e) { throw new Error(t("trigger.f.args.bad")); } } return { tool: tool.value, args: a }; } };
    }
    if (kind === "github") {
      const repo = input("repo", src.repo, { autocomplete: "off" }), branch = input("branch", src.branch, { autocomplete: "off" });
      const chosen = new Set(src.events || ["issues", "pulls", "pushes", "releases"]);
      const boxes = h("div", { class: "trg-checks" }, ["issues", "pulls", "pushes", "releases"].map((e) => {
        const cb = h("input", { type: "checkbox", checked: chosen.has(e), onchange: () => (cb.checked ? chosen.add(e) : chosen.delete(e)) });
        return h("label", { class: "chg-toggle" }, cb, h("span", {}, t("trigger.github." + e)));
      }));
      return { els: [field(t("trigger.f.repo"), repo), field(t("trigger.f.events"), boxes), field(t("trigger.f.branch"), branch),
        h("p", { class: "hint" }, t(A().github_token ? "trigger.f.github.token" : "trigger.f.github.notoken"))],
        get: () => ({ repo: repo.value.trim(), events: [...chosen], branch: branch.value.trim() }) };
    }
    const raw = autosize(h("textarea", { class: "input mono", rows: "3", placeholder: "{}" }), 200);
    const rest = Object.assign({}, src); delete rest.kind;
    raw.value = Object.keys(rest).length ? JSON.stringify(rest, null, 1) : "";
    const info = kindInfo(kind);
    return { els: [info.help ? h("p", { class: "hint" }, info.help) : null, field(t("trigger.f.settings"), raw)],
      get: () => { try { return raw.value.trim() ? JSON.parse(raw.value) : {}; } catch (e) { throw new Error(t("trigger.f.args.bad")); } } };
  }

  function triggerSheet(tr, botId, goalId) {
    const kinds = (A().trigger_kinds || []).map((k) => k.kind);
    let kind = tr ? tr.source.kind : (kinds.includes("web") ? "web" : kinds[0]);
    const title = h("input", { class: "input", value: tr ? tr.title : "", maxlength: "80", placeholder: t("trigger.f.title.ph") });
    const who = tr ? tr.bot : (botId || (lead() || {}).id);
    const botSel = choose(S.bots.map((b) => [b.id, b.name]), who, { disabled: !!tr });
    const kindSel = choose(kinds.map((k) => [k, kindLabel(k)]), kind, { disabled: !!tr });
    const kindNote = h("p", { class: "hint" });
    const host = h("div", { class: "trg-fields" });
    const every = h("input", { class: "input", type: "number", min: "0", step: "any", inputmode: "decimal", value: tr && tr.every_minutes ? String(tr.every_minutes) : "" });
    const everyField = field(t("trigger.f.every"), every, t("trigger.f.every.note"));
    const only = h("input", { type: "checkbox", checked: !!(tr && tr.only_changes) });
    const onlyRow = h("div", { class: "trg-only" }, h("label", { class: "toggle-row" }, h("span", {}, t("trigger.f.only_changes")), h("span", { class: "switch" }, only, h("span", { class: "knob" }))),
      h("p", { class: "hint" }, t("trigger.f.only_changes.note")));
    const prompt = autosize(h("textarea", { class: "input", rows: "3", placeholder: t("trigger.f.prompt.ph") }), 240);
    prompt.value = tr ? tr.prompt : "";
    const goals = A().goals.filter((g) => ["active", "paused"].includes(g.status));
    const goalSel = choose([["", t("trigger.f.goal.none")]].concat(goals.map((g) => [g.id, g.title])), (tr ? tr.goal : goalId) || "");
    let current = null;
    const paint = () => {
      const info = kindInfo(kind);
      current = kindFields(kind, tr && tr.source.kind === kind ? tr.source : null);
      host.replaceChildren(...current.els.filter(Boolean));
      kindNote.textContent = t("trigger.kind." + kind + ".d") !== "trigger.kind." + kind + ".d" ? t("trigger.kind." + kind + ".d") : (info.help || "");
      everyField.hidden = !info.polled;
      every.placeholder = String(info.minutes || 15);
      onlyRow.hidden = !["web", "mcp"].includes(kind);
    };
    kindSel.addEventListener("change", () => { kind = kindSel.value; paint(); });
    paint();
    const save = h("button", { class: "btn primary wide", type: "button" }, icon("check"), t(tr ? "common.save" : "trigger.create"));
    save.addEventListener("click", async () => {
      let settings;
      try { settings = current.get(); } catch (e) { toast(e.message, "bad"); return; }
      const body = { title: title.value.trim(), prompt: prompt.value.trim(), source: Object.assign({ kind }, settings), only_changes: only.checked, goal: goalSel.value };
      if (kindInfo(kind).polled && every.value) body.every_minutes = Number(every.value);
      if (!body.prompt) { toast(t("trigger.f.prompt.need"), "bad"); prompt.focus(); return; }
      save.disabled = true;
      try {
        if (tr) await api("/api/triggers/" + tr.id, Object.assign({ action: "update" }, body));
        else await api("/api/triggers", Object.assign({ bot: botSel.value }, body));
        sh.close();
        toast(t(tr ? "trigger.saved" : "trigger.created"));
      } catch (e) { fail(e); save.disabled = false; }
    });
    const sh = U.sheet(t(tr ? "trigger.edit" : "trigger.new"), [h("div", { class: "form trg-form" },
      field(t("trigger.f.kind"), kindSel), kindNote, host,
      field(t("trigger.f.prompt"), prompt, t("trigger.f.prompt.note")),
      field(t("trigger.f.title"), title),
      field(t("trigger.f.bot"), botSel, t("trigger.f.bot.note")),
      everyField, onlyRow,
      goals.length ? field(t("trigger.f.goal"), goalSel) : null,
      save)]);
    return sh;
  }

  // ------------------------------------------------------------------ goals: Home

  function stepRow(x) {
    const b = bot(x.bot);
    const tick = h("button", { class: "goal-tick", type: "button", "aria-label": t("goal.step.done", { step: x.step.text }) }, icon("check"));
    tick.addEventListener("click", async (e) => {
      e.preventDefault(); tick.disabled = true;
      try { const j = await api("/api/goals/" + x.goal, { action: "step", index: x.step.index, done: true }); putGoal(j.goal); toast(t("goal.step.ticked")); U.render(); }
      catch (err) { tick.disabled = false; fail(err); }
    });
    return h("div", { class: "goal-step-row" }, tick,
      h("a", { class: "goal-step-main", href: "#/goal/" + x.goal }, h("b", {}, x.step.text),
        h("span", { class: "goal-step-sub" }, x.step.due ? dueChip(x.step.due) : null, h("span", {}, x.title))),
      h("a", { class: "goal-step-who", href: "#/goal/" + x.goal, "aria-label": x.title }, ring(x.progress_pct || 0), avatar(b, "xs")));
  }
  function goalsSection() {
    const steps = nextSteps().slice(0, 5);
    const active = A().goals.filter((g) => g.status === "active");
    return h("section", { class: "goal-home" },
      h("div", { class: "home-heading-row" }, h("h2", { class: "home-heading" }, t("goal.home.title")),
        h("a", { class: "btn ghost small", href: "#/goals" }, t(active.length ? "goal.home.all" : "goal.title"), icon("right"))),
      steps.length ? h("div", { class: "card goal-steps" }, steps.map(stepRow))
        : active.length ? h("p", { class: "agenda-empty" }, t("goal.home.nosteps"))
        : h("button", { class: "home-empty goal-empty", type: "button", onclick: () => goalSheet(null) }, icon("steps"), h("p", {}, t("goal.home.empty"))));
  }
  EXT.home.push(suggestionsSection, goalsSection);

  // ------------------------------------------------------------------ goals: list and detail screens

  function goalCard(g) {
    const b = bot(g.bot), pct = g.progress_pct || 0;
    return h("a", { class: "card goal-card st-" + g.status + (g.overdue ? " overdue" : ""), href: "#/goal/" + g.id, "data-goal": g.id },
      h("div", { class: "goal-top" }, h("b", { class: "goal-title" }, g.title), g.status !== "active" ? h("span", { class: "chip goal-st" }, t("goal.status." + g.status)) : null),
      h("div", { class: "goal-prog" }, bar(pct), h("span", { class: "goal-pct" }, pct + "%")),
      g.next ? h("div", { class: "goal-next" }, icon("steps"), h("span", {}, t("goal.next", { step: g.next.text })), g.next.due ? dueChip(g.next.due) : null)
        : h("div", { class: "goal-next muted" }, t(g.steps_total ? "goal.all_done" : "goal.no_plan")),
      h("div", { class: "goal-meta" }, b ? h("span", { class: "who" }, avatar(b, "xs"), b.name) : null,
        g.due ? h("span", { class: "goal-chip" + (g.overdue ? " overdue" : "") }, icon("calendar"), t("goal.due", { date: dateText(g.due) })) : null,
        g.project_name ? h("span", { class: "goal-chip" }, icon("folder"), g.project_name) : null,
        (g.linked_tasks || []).length ? h("span", { class: "goal-chip", title: t("goal.links.tasks") }, icon("repeat"), String(g.linked_tasks.length)) : null,
        (g.linked_triggers || []).length ? h("span", { class: "goal-chip", title: t("goal.links.triggers") }, icon("connection"), String(g.linked_triggers.length)) : null));
  }
  function renderGoals() {
    const show = (S.route.q || {}).show || "active";
    const shown = A().goals.filter((g) => show === "all" || (show === "done" ? ["done", "dropped"].includes(g.status) : ["active", "paused"].includes(g.status)));
    const filter = h("div", { class: "seg three goal-filter" }, ["active", "done", "all"].map((k) =>
      h("button", { type: "button", class: show === k ? "on" : "", "aria-pressed": String(show === k), onclick: () => go("#/goals?show=" + k) }, t("goal.filter." + k))));
    const body = h("div", { class: "page goals" }, h("p", { class: "lead-text" }, t("goal.lead")), filter,
      shown.length ? h("div", { class: "goal-list" }, shown.map(goalCard))
        : h("div", { class: "home-empty" }, icon("steps"), h("p", {}, t(show === "active" ? "goal.empty" : "goal.empty.other"))));
    U.screen({ back: "#/home", title: t("goal.title"), tab: "home", cls: "goals" }, body, U.fab(t("goal.new"), "plus", () => goalSheet(null)));
  }
  EXT.routes.goals = renderGoals;

  async function goalAction(g, fields, okKey) {
    try { const j = await api("/api/goals/" + g.id, Object.assign({ action: "update" }, fields)); putGoal(j.goal); if (okKey) toast(t(okKey)); if (!busy()) U.render(); return j.goal; }
    catch (e) { fail(e); return null; }
  }
  function renderGoal(id) {
    const g = A().goals.find((x) => x.id === id);
    if (!g) {
      U.screen({ back: "#/goals", title: t("goal.one"), tab: "home", cls: "goal" }, h("div", { class: "page" }, h("p", { class: "lead-text" }, h("span", { class: "spinner" }))));
      api("/api/goals/" + id).then((j) => { putGoal(j.goal); if (S.route.name === "goal" && S.route.id === id) U.render(); }).catch(() => go("#/goals"));
      return;
    }
    const b = bot(g.bot), pct = g.progress_pct || 0;
    const project = g.project ? S.projects.find((p) => p.id === g.project) : null;
    const statusBtns = (g.status === "active" ? [["done", "check", "goal.mark.done"], ["paused", "pause", "goal.mark.paused"], ["dropped", "x", "goal.mark.dropped"]]
      : [["active", "play", g.status === "paused" ? "goal.mark.resume" : "goal.mark.reopen"]]).map(([st, ic, key]) =>
      h("button", { class: "btn ghost small", type: "button", onclick: () => goalAction(g, { status: st }, "goal.status.saved") }, icon(ic), t(key)));
    const ask = h("button", { class: "btn small", type: "button" }, icon("chat"), t("goal.ask", { name: b ? b.name : "" }));
    ask.addEventListener("click", async () => {
      ask.disabled = true;
      try { const j = await api("/api/goals/" + g.id, { action: "ask" }); go("#/room/" + j.room); } catch (e) { fail(e); ask.disabled = false; }
    });
    const hero = h("div", { class: "card goal-hero st-" + g.status },
      h("div", { class: "goal-top" }, h("h2", { class: "goal-title" }, g.title), h("span", { class: "chip goal-st" }, t("goal.status." + g.status))),
      h("div", { class: "goal-prog big" }, bar(pct, t("goal.progress", { n: pct })), h("b", { class: "goal-pct" }, pct + "%")),
      h("div", { class: "goal-meta" }, h("span", {}, t("goal.steps", { done: g.steps_done || 0, total: g.steps_total || 0 })),
        b ? h("a", { class: "who", href: "#/bot/" + b.id }, avatar(b, "xs"), b.name) : null,
        g.due ? h("span", { class: "goal-chip" + (g.overdue ? " overdue" : "") }, icon("calendar"), t("goal.due", { date: dateText(g.due) })) : null,
        project ? h("a", { class: "goal-chip", href: "#/project/" + project.id }, icon("folder"), project.name) : null),
      g.description ? h("div", { class: "goal-desc md", html: U.md(g.description) }) : null,
      h("div", { class: "goal-actions" }, ask, h("button", { class: "btn ghost small", type: "button", onclick: () => goalSheet(g) }, icon("edit"), t("goal.edit")), statusBtns));
    // the plan
    const steps = g.steps || [];
    const plan = h("div", { class: "card goal-plan" }, h("div", { class: "card-h row" }, icon("steps"), h("span", {}, t("goal.plan"))));
    if (steps.length) {
      plan.appendChild(h("ol", { class: "goal-step-list" }, steps.map((s, i) => {
        const cb = h("input", { type: "checkbox", checked: !!s.done, "aria-label": s.text });
        cb.addEventListener("change", async () => {
          cb.disabled = true;
          try { const j = await api("/api/goals/" + g.id, { action: "step", index: i + 1, done: cb.checked }); putGoal(j.goal); U.render(); }
          catch (e) { cb.checked = !cb.checked; cb.disabled = false; fail(e); }
        });
        return h("li", { class: "goal-step" + (s.done ? " done" : "") + (g.next && g.next.index === i + 1 ? " next" : "") },
          h("label", { class: "goal-step-label" }, cb, h("span", {}, s.text)), s.due ? dueChip(s.due) : null);
      })));
    } else {
      plan.appendChild(h("p", { class: "lead-text" }, t("goal.plan.none", { name: b ? b.name : "" })));
    }
    const newStep = h("input", { class: "input", placeholder: t("goal.step.add.ph"), maxlength: "300" });
    const newDue = h("input", { class: "input goal-date", type: "date", "aria-label": t("goal.f.due") });
    const addStep = h("button", { class: "btn ghost small", type: "button" }, icon("plus"), t("goal.step.add"));
    addStep.addEventListener("click", async () => {
      const text = newStep.value.trim();
      if (!text) { newStep.focus(); return; }
      addStep.disabled = true;
      await goalAction(g, { add_steps: [{ text, due: newDue.value || undefined }] }, "goal.step.added");
      addStep.disabled = false;
    });
    plan.appendChild(h("div", { class: "goal-add" }, newStep, newDue, addStep));
    // check-in
    const task = (g.linked_tasks || []).find((x) => x.id === g.checkin_task);
    const checkin = h("div", { class: "card goal-checkin" }, h("div", { class: "card-h row" }, icon("repeat"), h("span", {}, t("goal.checkin"))),
      h("p", { class: "lead-text" }, g.checkin ? U.whenText(g.checkin) + (task && task.next_run ? " · " + t("task.next", { when: U.relDay(task.next_run) }) : "") : t("goal.checkin.none", { name: b ? b.name : "" })),
      h("button", { class: "btn ghost small", type: "button", onclick: () => checkinSheet(g) }, icon("edit"), t(g.checkin ? "goal.checkin.change" : "goal.checkin.set")));
    // links
    const tasks = (g.linked_tasks || []).filter((x) => x.id !== g.checkin_task);
    const linked = tasks.length + A().triggers.filter((x) => x.goal === g.id).length;
    const links = h("div", { class: "card goal-links" }, h("div", { class: "card-h row" }, icon("layers"), h("span", {}, t("goal.links"))),
      linked ? null : h("p", { class: "hint" }, t("goal.links.none")),
      tasks.length ? h("div", { class: "goal-link-list" }, tasks.map((x) => h("div", { class: "goal-link" }, icon("repeat"), h("b", {}, x.title), h("span", { class: "muted" }, x.when)))) : null,
      triggersCard(null, g.id));
    // notes
    const notes = (g.updates || []).slice().reverse();
    const note = autosize(h("textarea", { class: "input", rows: "2", placeholder: t("goal.note.ph") }), 160);
    const addNote = h("button", { class: "btn ghost small", type: "button" }, icon("plus"), t("goal.note.add"));
    addNote.addEventListener("click", async () => {
      if (!note.value.trim()) { note.focus(); return; }
      addNote.disabled = true;
      if (await goalAction(g, { note: note.value.trim() }, "goal.note.added")) note.value = "";
      addNote.disabled = false;
    });
    const updates = h("div", { class: "card goal-updates" }, h("div", { class: "card-h row" }, icon("clock"), h("span", {}, t("goal.updates"))),
      notes.length ? h("div", { class: "goal-update-list" }, notes.slice(0, 30).map((u) => h("div", { class: "goal-update" },
        h("span", { class: "goal-update-when" }, relTime(u.at) + " · " + (u.by === "you" ? t("common.you") : u.by)), h("span", {}, u.text)))) : h("p", { class: "hint" }, t("goal.updates.none")),
      h("div", { class: "goal-add" }, note, addNote));
    const del = h("button", { class: "btn ghost small goal-delete", type: "button" }, icon("trash"), t("goal.delete"));
    del.addEventListener("click", async () => {
      if (!(await U.confirmSheet(t("goal.delete.title"), h("p", {}, t("goal.delete.body", { title: g.title })), t("goal.delete")))) return;
      try { await api("/api/goals/" + g.id, { action: "delete" }); A().goals = A().goals.filter((x) => x.id !== g.id); toast(t("goal.deleted")); go("#/goals"); } catch (e) { fail(e); }
    });
    const body = h("div", { class: "page goal" }, hero, plan, h("div", { class: "goal-side" }, checkin, links, updates), del);
    U.screen({ back: "#/goals", title: t("goal.one"), tab: "home", cls: "goal" }, body);
  }
  EXT.routes.goal = (r) => renderGoal(r.id);

  function goalSheet(g, botId) {
    const title = h("input", { class: "input", value: g ? g.title : "", maxlength: "120", placeholder: t("goal.f.title.ph") });
    const desc = autosize(h("textarea", { class: "input", rows: "3", placeholder: t("goal.f.desc.ph") }), 220);
    desc.value = g ? g.description || "" : "";
    const who = g ? g.bot : (botId || (lead() || {}).id);
    const botSel = choose(S.bots.map((b) => [b.id, b.name]), who);
    const due = h("input", { class: "input goal-date", type: "date", value: g && g.due ? g.due : "" });
    const proj = choose([["", t("goal.f.project.none")]].concat(S.projects.map((p) => [p.id, p.name])), (g && g.project) || "");
    const save = h("button", { class: "btn primary wide", type: "button" }, icon("check"), t(g ? "common.save" : "goal.create"));
    save.addEventListener("click", async () => {
      if (!title.value.trim()) { title.focus(); return; }
      const body = { title: title.value.trim(), description: desc.value.trim(), bot: botSel.value, due: due.value || "", project: proj.value || "" };
      save.disabled = true;
      try {
        const j = g ? await api("/api/goals/" + g.id, Object.assign({ action: "update" }, body)) : await api("/api/goals", body);
        putGoal(j.goal); sh.close();
        toast(t(g ? "goal.saved" : "goal.created", { name: (bot(j.goal.bot) || {}).name || "" }));
        if (!g) go("#/goal/" + j.goal.id); else U.render();
      } catch (e) { fail(e); save.disabled = false; }
    });
    const sh = U.sheet(t(g ? "goal.edit" : "goal.new"), [h("div", { class: "form goal-form" },
      field(t("goal.f.title"), title), field(t("goal.f.desc"), desc, g ? null : t("goal.f.desc.note")),
      field(t("goal.f.bot"), botSel, g ? null : t("goal.f.bot.note")), field(t("goal.f.due"), due), S.projects.length ? field(t("goal.f.project"), proj) : null, save)]);
  }

  function checkinSheet(g) {
    const sch = g.checkin || { kind: "weekly", time: "09:00", days: ["mon"] };
    let kind = sch.kind === "every" ? "every" : sch.kind === "daily" ? "daily" : "weekly";
    const time = h("input", { class: "input", type: "time", value: sch.time || "09:00" });
    const days = new Set(sch.days || ["mon"]);
    const dayBox = h("div", { class: "trg-checks" }, ["mon", "tue", "wed", "thu", "fri", "sat", "sun"].map((d) => {
      const cb = h("input", { type: "checkbox", checked: days.has(d), onchange: () => (cb.checked ? days.add(d) : days.delete(d)) });
      return h("label", { class: "chg-toggle" }, cb, h("span", {}, t("day." + d)));
    }));
    const hours = h("input", { class: "input", type: "number", min: "0", step: "any", value: sch.kind === "every" ? String((sch.every_minutes || 1440) / 60) : "24" });
    const timeF = field(t("goal.checkin.time"), time), daysF = field(t("goal.checkin.days"), dayBox), hoursF = field(t("goal.checkin.hours"), hours);
    const paint = () => { timeF.hidden = kind === "every"; daysF.hidden = kind !== "weekly"; hoursF.hidden = kind !== "every"; };
    const kinds = seg(["daily", "weekly", "every"], kind, (k) => t("goal.checkin.kind." + k), (k) => { kind = k; paint(); }, "three");
    paint();
    const save = h("button", { class: "btn primary wide", type: "button" }, icon("check"), t("common.save"));
    save.addEventListener("click", async () => {
      const checkin = kind === "every" ? { kind, every_minutes: Math.round(Number(hours.value || 0) * 60) } : kind === "weekly" ? { kind, time: time.value, days: [...days] } : { kind, time: time.value };
      save.disabled = true;
      if (await goalAction(g, { checkin }, "goal.checkin.saved")) sh.close(); else save.disabled = false;
    });
    const off = g.checkin ? h("button", { class: "btn ghost wide", type: "button" }, icon("x"), t("goal.checkin.remove")) : null;
    if (off) off.addEventListener("click", async () => { off.disabled = true; if (await goalAction(g, { checkin: {} }, "goal.checkin.removed")) sh.close(); else off.disabled = false; });
    const sh = U.sheet(t("goal.checkin"), [h("div", { class: "form" }, h("p", { class: "hint" }, t("goal.checkin.note")), kinds, timeF, daysF, hoursF, save, off)]);
  }

  // the dashboard: goals next to projects and tasks
  EXT.dash.push((fold) => {
    const goals = A().goals.filter((g) => ["active", "paused"].includes(g.status));
    return fold("goals", "steps", t("goal.title") + " · " + goals.length, h("div", { class: "goal-dash" },
      goals.length ? h("div", { class: "goal-list compact" }, goals.slice(0, 6).map(goalCard)) : h("p", { class: "lead-text" }, t("goal.empty")),
      h("div", { class: "goal-dash-acts" }, h("a", { class: "btn ghost small", href: "#/goals" }, t("goal.home.all"), icon("right")),
        h("button", { class: "btn ghost small", type: "button", onclick: () => goalSheet(null) }, icon("plus"), t("goal.new")))));
  });

  // ------------------------------------------------------------------ the bot screen: its suggestions dial and goals

  let botGoalsHost = null;
  function botGoalsCard(b) {
    const goals = A().goals.filter((g) => g.bot === b.id && ["active", "paused"].includes(g.status));
    return h("div", { class: "card goal-bot-card" }, h("div", { class: "card-h row" }, icon("steps"), h("span", {}, t("goal.bot.title")),
      h("button", { class: "btn ghost small right", type: "button", onclick: () => goalSheet(null, b.id) }, icon("plus"), t("goal.new"))),
      goals.length ? h("div", { class: "goal-list compact" }, goals.map(goalCard)) : h("p", { class: "lead-text" }, t("goal.bot.none", { name: b.name })));
  }
  function paintBotGoals() {
    if (!botGoalsHost || S.route.name !== "bot" || !document.body.contains(botGoalsHost)) return;
    const b = bot(S.route.id);
    if (b) botGoalsHost.replaceChildren(botGoalsCard(b));
  }
  EXT.bot.push((b) => {
    const own = b.suggest_dial || "default";
    const global = A().suggest_dial || "fewer";
    const hint = dialHint(own === "default" ? global : own);
    const dial = seg(["default"].concat(DIALS), own, (v) => (v === "default" ? t("suggest.dial.default", { dial: dialLabel(global) }) : dialLabel(v)), async (v) => {
      await api("/api/suggestions", { action: "dial", bot: b.id, dial: v });
      if (v === "default") delete b.suggest_dial; else b.suggest_dial = v;
      hint.replaceWith(dialHint(v === "default" ? global : v));
    }, "five");
    const look = h("button", { class: "btn ghost small", type: "button" }, icon("spark"), t("suggest.look"));
    look.addEventListener("click", async () => {
      look.disabled = true;
      try { const j = await api("/api/suggestions", { action: "look", bot: b.id }); toast(t(j.suggestion ? "suggest.look.made" : "suggest.look.none", { name: b.name })); if (j.suggestion) repaintSuggestionCards(); }
      catch (e) { fail(e); } finally { look.disabled = false; }
    });
    botGoalsHost = h("div", {}, botGoalsCard(b));
    return [botGoalsHost, h("div", { class: "card form sug-bot-card" }, h("div", { class: "card-h row" }, icon("spark"), h("span", {}, t("suggest.bot.title", { name: b.name }))),
      h("p", { class: "hint" }, t("suggest.bot.note")), dial, hint, look)];
  });

  // ------------------------------------------------------------------ Settings

  EXT.settings.push(() => {
    const a = A();
    const hint = dialHint(a.suggest_dial || "fewer");
    const dial = seg(DIALS, a.suggest_dial || "fewer", dialLabel, async (v) => {
      await api("/api/suggestions", { action: "dial", dial: v });
      a.suggest_dial = v;
      const fresh = dialHint(v); hint.replaceWith(fresh);
    });
    const notify = switchRow(t("change.notify"), a.notify_changes !== false, async (on) => { const j = await api("/api/auto/settings", { notify_changes: on }); Object.assign(a, j); });
    const token = h("input", { class: "input mono", type: "password", autocomplete: "off", placeholder: t(a.github_token ? "auto.github.set" : "auto.github.ph") });
    const tokenState = h("span", { class: "chip" + (a.github_token ? " good" : "") }, t(a.github_token ? "auto.github.on" : "auto.github.off"));
    const saveToken = h("button", { class: "btn ghost small", type: "button" }, icon("check"), t("common.save"));
    const removeToken = h("button", { class: "btn ghost small", type: "button", hidden: !a.github_token }, icon("trash"), t("auto.github.remove"));
    const putToken = async (value) => {
      try { const j = await api("/api/auto/settings", { github_token: value }); Object.assign(a, j); token.value = "";
        tokenState.textContent = t(a.github_token ? "auto.github.on" : "auto.github.off"); tokenState.className = "chip" + (a.github_token ? " good" : "");
        removeToken.hidden = !a.github_token; toast(t(value ? "auto.github.saved" : "auto.github.removed")); } catch (e) { fail(e); }
    };
    saveToken.addEventListener("click", () => { if (token.value.trim()) putToken(token.value.trim()); else token.focus(); });
    removeToken.addEventListener("click", () => putToken(""));
    return h("div", { class: "card form", id: "set-auto" }, h("h3", { class: "card-h" }, icon("spark"), t("auto.settings.title")),
      h("p", { class: "hint" }, t("auto.settings.note")),
      h("span", { class: "field-label" }, t("suggest.dial")), dial, hint,
      notify, h("p", { class: "hint" }, t("change.notify.note")),
      h("div", { class: "auto-github" }, h("div", { class: "auto-github-head" }, h("span", { class: "field-label" }, t("auto.github")), tokenState),
        h("p", { class: "hint" }, t("auto.github.note")), h("div", { class: "goal-add" }, token, saveToken, removeToken)));
  });

  // for the UI checks (tests/auto_ui.mjs)
  window.SnapLabAuto = { triggerSheet, goalSheet, checkinSheet, suggestionCard, triggerRow, triggersCard, goalCard, renderGoals, renderGoal, goalsSection, suggestionsSection, nextSteps, sourceText };
})();
