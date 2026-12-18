/* SnapLab Spaces: small apps bots build (a savings tracker, a weekly planner, a renovation board).
   - #/spaces: every space, templates, the phone widget links
   - #/space/<id>: one space full screen. Its app runs in a sandboxed frame with its own opaque origin and no
     network (snaplab/spaces.py); it talks only to this page through postMessage, and this page only reads and
     writes that one space's data, asks that space's bot, or shows a short notice (the bridge below).
   - pinned cards on Home and the dashboard, and "Add to phone home screen" (widgets, see docs/widgets.md).
   app.js calls SnapSpaces.init(ui) with its helpers (h, icon, t, api, sheet, screen, ...). */
(function () {
  "use strict";
  let ui = null;
  const SP = { list: [], templates: null, open: null, widgets: null };
  const QUEUE = "snaplab-space-queue:";
  const CACHE = "snaplab-space-data:";
  const store = {
    get(k, d) { try { const v = JSON.parse(localStorage.getItem(k) || "null"); return v === null ? d : v; } catch (e) { return d; } },
    set(k, v) { try { if (v === undefined || (Array.isArray(v) && !v.length)) localStorage.removeItem(k); else localStorage.setItem(k, JSON.stringify(v)); } catch (e) { /* storage blocked */ } },
  };

  function init(helpers) { ui = helpers; flushAllSoon(); }
  const t = (k, v) => ui.t(k, v);
  const h = function () { return ui.h.apply(null, arguments); };
  const icon = (n, c) => ui.icon(n, c);
  const find = (id) => SP.list.find((s) => s.id === id);
  function setList(list) { SP.list = Array.isArray(list) ? list : []; }
  function upsert(view) {
    const i = SP.list.findIndex((s) => s.id === view.id);
    if (i >= 0) SP.list[i] = view; else SP.list.unshift(view);
  }
  const route = () => ui.S.route || {};
  const lead = () => ui.S.bots.find((b) => b.orchestrator) || ui.S.bots[0];
  const botOf = (sp) => ui.bot(sp && sp.bot) || lead();
  const dmOf = (b) => b && ui.S.rooms.find((r) => r.kind === "dm" && r.bots[0] === b.id);
  const themeNow = () => (document.documentElement.dataset.iconTheme === "dark" ? "dark" : "light");
  const tplName = (id) => ((SP.templates || []).find((x) => x.id === id) || {}).name || id;

  // ---------------------------------------------------------------- a card (the compact view), as SnapLab draws it

  function cardEl(sp, opts) {
    opts = opts || {};
    const c = sp.card;
    let card;
    if (c) {
      // A space's checklist items are ticked in the space itself, so they show as text here.
      const shown = Object.assign({}, c, { id: "space-" + sp.id, size: opts.size || "half", _space: true });
      if (shown.items && shown.type === "list") shown.items = shown.items.map((it) => { const x = Object.assign({}, it); if (typeof x.done === "boolean") { x.text = (x.done ? "✓ " : "") + x.text; delete x.done; } return x; });
      card = ui.widgetEl(shown);
      const close = card.querySelector(".card-close");
      if (close) close.remove();
      const title = card.querySelector(".w-title");          // the head below already names the space
      if (title && title.textContent === sp.name) title.remove();
    } else {
      card = h("div", { class: "card widget dash-card w-note " + (opts.size === "full" ? "full" : "half") }, h("div", { class: "w-title" }, sp.name), h("p", { class: "w-text muted" }, sp.description || t("spaces.card.none")));
    }
    card.classList.add("spaces-card");
    card.style.setProperty("--space-c", sp.color || "#2F6FED");
    const head = h("a", { class: "spaces-card-head", href: "#/space/" + sp.id, "aria-label": t("spaces.open", { name: sp.name }) },
      h("span", { class: "spaces-emoji" }, sp.icon || "▦"), h("b", {}, sp.name), icon("right"));
    card.insertBefore(head, card.firstChild);
    if (opts.unpin) card.appendChild(h("button", { class: "icon-btn card-close", type: "button", "aria-label": t("spaces.unpin.dashboard"), title: t("spaces.unpin.dashboard"),
      onclick: (e) => { e.preventDefault(); e.stopPropagation(); pin(sp, { pin_dashboard: false }); } }, icon("x")));
    card.addEventListener("click", (e) => { if (!e.target.closest("a,button,input,label")) ui.go("#/space/" + sp.id); });
    return card;
  }

  // Home: the spaces pinned there, as a strip of small cards
  function homeSection() {
    const pinned = SP.list.filter((s) => s.pins && s.pins.home);
    if (!pinned.length) return null;
    return h("section", { class: "spaces-home" },
      h("div", { class: "home-heading-row" }, h("h2", { class: "home-heading" }, t("spaces.pinned")), h("a", { class: "btn ghost small", href: "#/spaces" }, t("spaces.all"), icon("right"))),
      h("div", { class: "spaces-strip" }, pinned.map((sp) => miniTile(sp))));
  }
  function miniTile(sp) {
    const c = sp.card || {};
    let big = "", sub = c.note || sp.description || "";
    if (c.type === "progress") big = Math.round(c.value || 0) + "%";
    else if (c.type === "stat") big = String(c.value) + (c.unit ? " " + c.unit : "");
    else if (c.type === "list") { const items = c.items || []; big = String(items.length); sub = items.slice(0, 2).map((x) => x.text).join(" · ") || sub; }
    else if (c.type === "note") sub = c.text || sub;
    else if (c.type === "bars" || c.type === "table") big = String((c.items || c.rows || []).length);
    return h("a", { class: "card spaces-tile mini", href: "#/space/" + sp.id, style: { "--space-c": sp.color || "#2F6FED" } },
      h("div", { class: "spaces-tile-top" }, h("span", { class: "spaces-emoji" }, sp.icon || "▦"), big ? h("b", { class: "spaces-big" }, big) : null),
      h("b", { class: "spaces-tile-name" }, c.title || sp.name),
      sub ? h("span", { class: "spaces-tile-sub" }, sub) : null,
      c.type === "progress" ? h("span", { class: "spaces-bar" }, h("span", { style: { width: Math.max(0, Math.min(100, c.value || 0)) + "%" } })) : null);
  }
  // Dashboard: the spaces pinned there, as cards on the board
  function dashboardCards() {
    return SP.list.filter((s) => s.pins && s.pins.dashboard).map((sp) => cardEl(sp, { unpin: true }));
  }
  // The small "on my phone's home screen" button on a dashboard card (app.js widgetEl)
  function cardButton(w) {
    if (!w || w._space) return null;
    return h("button", { class: "icon-btn spaces-card-phone", type: "button", "aria-label": t("spaces.widget.add"), title: t("spaces.widget.add"),
      onclick: (e) => { e.preventDefault(); e.stopPropagation(); widgetSheet({ kind: "card", target: w.id, title: w.title || w.id }); } }, icon("phone"));
  }

  // ---------------------------------------------------------------- the Spaces screen

  async function loadTemplates() {
    if (SP.templates) return SP.templates;
    try { const j = await ui.api("/api/spaces"); SP.templates = j.templates || []; setList(j.spaces); } catch (e) { SP.templates = SP.templates || []; }
    return SP.templates;
  }

  function renderList() {
    const tiles = SP.list.map((sp) => {
      const tile = h("a", { class: "card spaces-tile", href: "#/space/" + sp.id, style: { "--space-c": sp.color || "#2F6FED" } },
        h("div", { class: "spaces-tile-top" }, h("span", { class: "spaces-emoji big" }, sp.icon || "▦"),
          h("span", { class: "spaces-pins" }, sp.pins && sp.pins.home ? h("span", { class: "chip tiny", title: t("spaces.pin.home") }, icon("sail")) : null,
            sp.pins && sp.pins.dashboard ? h("span", { class: "chip tiny", title: t("spaces.pin.dashboard") }, icon("grid")) : null)),
        h("b", { class: "spaces-tile-name" }, sp.name),
        preview(sp),
        h("span", { class: "spaces-tile-meta" }, (botOf(sp) ? botOf(sp).name + " · " : "") + ui.relTime(sp.updated)));
      return tile;
    });
    const tplBox = h("div", { class: "spaces-templates" });
    const body = h("div", { class: "page spaces-page" },
      h("p", { class: "lead-text" }, t("spaces.lead")),
      SP.list.length ? h("div", { class: "spaces-grid" }, tiles) : emptyState(),
      h("h3", { class: "section" }, icon("spark"), t("spaces.templates")), tplBox,
      h("button", { class: "btn ghost small spaces-widgets-link", type: "button", onclick: () => widgetList() }, icon("phone"), t("spaces.widgets.all")));
    ui.screen({ title: t("spaces.title") }, body, ui.fab(t("spaces.new"), "plus", newSpaceSheet));
    loadTemplates().then((list) => { tplBox.replaceChildren(...list.map(templateRow)); });
  }
  function preview(sp) {
    const c = sp.card;
    if (!c) return h("span", { class: "spaces-tile-sub" }, sp.description || "");
    if (c.type === "progress") return h("div", { class: "spaces-prev" }, h("span", { class: "spaces-bar" }, h("span", { style: { width: Math.max(0, Math.min(100, c.value || 0)) + "%" } })), h("span", { class: "spaces-tile-sub" }, c.note || Math.round(c.value) + "%"));
    if (c.type === "stat") return h("div", { class: "spaces-prev" }, h("b", { class: "spaces-big" }, String(c.value) + (c.unit ? " " + c.unit : "")), c.note ? h("span", { class: "spaces-tile-sub" }, c.note) : null);
    if (c.type === "list") return h("ul", { class: "spaces-prev-list" }, (c.items || []).slice(0, 3).map((it) => h("li", { class: it.done ? "done" : "" }, it.text)));
    if (c.type === "note") return h("span", { class: "spaces-tile-sub" }, c.text);
    return h("span", { class: "spaces-tile-sub" }, c.title || "");
  }
  function emptyState() {
    const b = lead();
    return h("div", { class: "card spaces-empty" }, h("img", { src: "/brand/sail-blue.png", alt: "", class: "invite-art" }),
      h("div", {}, h("b", {}, t("spaces.empty.title")), h("p", { class: "muted" }, t("spaces.empty.body", { name: b ? b.name : "" }))),
      b ? h("button", { class: "btn primary", type: "button", onclick: newSpaceSheet }, icon("spark"), t("spaces.ask.build", { name: b.name })) : null);
  }
  function templateRow(tp) {
    const btn = h("button", { class: "btn ghost small", type: "button", onclick: async () => {
      btn.disabled = true;
      try {
        const j = await ui.api("/api/spaces", { template: tp.id, name: tp.name });
        upsert(j.space);
        ui.go("#/space/" + j.space.id);
      } catch (e) { ui.fail(e); btn.disabled = false; }
    } }, icon("plus"), t("spaces.template.use"));
    return h("div", { class: "card spaces-template", style: { "--space-c": tp.color || "#2F6FED" } },
      h("span", { class: "spaces-emoji big" }, tp.icon || "▦"),
      h("div", { class: "spaces-template-main" }, h("b", {}, tp.name), h("span", { class: "muted small" }, tp.description)), btn);
  }

  // "New space": tell a bot what it should do (it builds it), or start from a template at once
  function newSpaceSheet() {
    const bots = ui.S.bots;
    let chosen = (lead() || {}).id;
    const ta = h("textarea", { class: "input", rows: "3", placeholder: t("spaces.new.ph") });
    const pick = h("div", { class: "spaces-botpick" }, bots.map((b) => h("button", { type: "button", class: "spaces-bot" + (b.id === chosen ? " on" : ""), "data-bot": b.id,
      onclick: (e) => { chosen = b.id; pick.querySelectorAll(".spaces-bot").forEach((x) => x.classList.toggle("on", x.dataset.bot === b.id)); e.preventDefault(); } }, ui.avatar(b, "xs"), h("span", {}, b.name))));
    const go = h("button", { class: "btn primary wide", type: "button", onclick: async () => {
      const text = ta.value.trim();
      const b = ui.bot(chosen), room = dmOf(b);
      if (!text) { ta.focus(); return; }
      if (!room) { ui.toast(t("err.generic"), "bad"); return; }
      go.disabled = true;
      try {
        await ui.api("/api/rooms/" + room.id + "/send", { text: t("spaces.new.message", { text }) });
        sh.close();
        ui.go("#/room/" + room.id);
      } catch (e) { ui.fail(e); go.disabled = false; }
    } }, icon("spark"), t("spaces.new.ask"));
    const ideas = h("div", { class: "spaces-ideas" }, ["spaces.idea.1", "spaces.idea.2", "spaces.idea.3"].map((k) => h("button", { type: "button", class: "try-chip", onclick: () => { ta.value = t(k); ta.focus(); } }, t(k))));
    const tpls = h("div", { class: "spaces-templates" });
    const sh = ui.sheet(t("spaces.new"), [h("p", { class: "lead-text" }, t("spaces.new.lead")), ui.field(t("spaces.new.what"), ta), ideas,
      bots.length > 1 ? ui.field(t("spaces.new.who"), pick) : null, go, h("h3", { class: "section" }, icon("spark"), t("spaces.templates")), tpls]);
    loadTemplates().then((list) => tpls.replaceChildren(...list.map((tp) => {
      const row = templateRow(tp);
      row.querySelector("button").addEventListener("click", () => sh.close());
      return row;
    })));
  }

  // ---------------------------------------------------------------- one space, full screen

  async function renderSpace(id) {
    leave();
    let sp = find(id);
    if (!sp) {
      try { const j = await ui.api("/api/spaces/" + id); sp = j.space; upsert(sp); }
      catch (e) { ui.toast(t("spaces.gone"), "bad"); ui.go("#/spaces"); return; }
    }
    if (route().name !== "space" || route().id !== id) return;
    const src = "/spaces/" + sp.id + "/frame?v=" + sp.version + "&theme=" + themeNow() + "&lang=" + encodeURIComponent(ui.S.lang || "en");
    const frame = h("iframe", { class: "spaces-frame", src, title: sp.name, sandbox: "allow-scripts allow-forms allow-modals allow-popups allow-popups-to-escape-sandbox allow-downloads",
      referrerpolicy: "no-referrer", loading: "eager" });
    const banner = h("div", { class: "spaces-banner", hidden: true });
    const stage = h("div", { class: "spaces-stage" }, banner, frame);
    const titleEl = h("div", { class: "top-title spaces-title" }, h("span", { class: "spaces-emoji" }, sp.icon || "▦"), h("span", {}, sp.name));
    const b = botOf(sp);
    ui.screen({ back: "#/spaces", titleEl, noTabs: true, flush: true, cls: "space", tab: "spaces", actions: [
      b ? h("button", { class: "icon-btn", type: "button", "aria-label": t("spaces.chat", { name: b.name }), title: t("spaces.chat", { name: b.name }), onclick: () => openChat(sp) }, icon("chat")) : null,
      h("button", { class: "icon-btn", type: "button", "aria-label": t("spaces.menu"), onclick: () => menuSheet(find(sp.id) || sp) }, icon("more"))] }, stage);
    SP.open = bridge(sp, frame, banner);
  }

  function leave() {
    if (SP.open) { SP.open.close(); SP.open = null; }
  }

  function openChat(sp) {
    const room = dmOf(botOf(sp));
    if (room) ui.go("#/room/" + room.id);
  }

  // The bridge: the only way the app in the frame reaches SnapLab. One space, its data, its bot.
  function bridge(sp, frame, banner) {
    const id = sp.id;
    let version = sp.version, closed = false, flushing = false;
    const asks = [];
    const post = (msg) => { if (!closed && frame.contentWindow) frame.contentWindow.postMessage(Object.assign({ snaplabSpace: 1 }, msg), "*"); };
    const reply = (rid, ok, value, error, code) => post({ reply: rid, ok, value, error, code });
    const safeArea = () => {
      const probe = h("div", { class: "spaces-safe-probe" });
      document.body.appendChild(probe);
      const cs = getComputedStyle(probe);
      const v = { top: 0, bottom: parseFloat(cs.paddingBottom) || 0, left: parseFloat(cs.paddingLeft) || 0, right: parseFloat(cs.paddingRight) || 0 };
      probe.remove();
      return v;
    };
    const showBanner = (text, action, label) => {
      banner.replaceChildren(h("span", {}, text), action ? h("button", { class: "btn small primary", type: "button", onclick: action }, label) : null);
      banner.hidden = false;
    };
    const queue = () => store.get(QUEUE + id, []);
    const offlineNote = () => { if (queue().length) showBanner(t("spaces.offline.queued")); else if (banner.dataset.kind !== "version") banner.hidden = true; };
    const sendData = (data, rev, by) => { store.set(CACHE + id, { data, rev }); post({ event: "data", data, rev, by }); };

    async function write(body) {
      if (queue().length || navigator.onLine === false) { enqueue(body); return { queued: true }; }
      try {
        const j = await ui.api("/api/spaces/" + id + "/data", body);
        store.set(CACHE + id, { data: j.data, rev: j.rev });
        return { data: j.data, rev: j.rev };
      } catch (e) {
        if (!e.status || (e.status >= 502 && e.status <= 504)) { enqueue(body); return { queued: true }; }
        throw e;
      }
    }
    function enqueue(body) {
      const q = queue(); q.push(body); store.set(QUEUE + id, q);
      post({ event: "online", online: false });
      offlineNote();
      flushAllSoon();
    }
    async function handle(m) {
      const a = m.args && typeof m.args === "object" ? m.args : {};
      switch (m.op) {
        case "ready":
          post({ event: "theme", theme: themeNow() });
          post({ event: "safe", safe: safeArea() });
          post({ event: "online", online: !queue().length });
          return true;
        case "get": {
          const j = await ui.api("/api/spaces/" + id + "/data");
          store.set(CACHE + id, { data: j.data, rev: j.rev });
          return { data: j.data, rev: j.rev };
        }
        case "update": return write({ ops: Array.isArray(a.ops) ? a.ops : [] });
        case "set": return write({ set: a.data, base_rev: typeof a.base_rev === "number" ? a.base_rev : undefined });
        case "patch": return write({ patch: a.patch });
        case "card": { const j = await ui.api("/api/spaces/" + id + "/card", { card: a.card || null }); upsert(j.space); return true; }
        case "ask": {
          const j = await ui.api("/api/spaces/" + id + "/ask", { text: String(a.text || "") });
          return new Promise((resolve) => asks.push({ room: j.room, bot: j.bot, resolve }));
        }
        case "toast": ui.toast(String(a.text || "").slice(0, 200)); return true;
        case "chat": openChat(find(id) || sp); return true;
        default: throw new Error("unknown request");
      }
    }
    function onMessage(e) {
      if (closed || e.source !== frame.contentWindow) return;
      const m = e.data;
      if (!m || m.snaplabSpace !== 1 || !m.id || (m.space && m.space !== id)) return;
      Promise.resolve().then(() => handle(m)).then((v) => reply(m.id, true, v), (err) => reply(m.id, false, null, (err && err.message) || "failed", err && err.status === 409 ? "conflict" : ""));
    }
    window.addEventListener("message", onMessage);
    const themeWatch = new MutationObserver(() => post({ event: "theme", theme: themeNow() }));
    themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ["data-icon-theme"] });
    const onResize = () => post({ event: "safe", safe: safeArea() });
    window.addEventListener("resize", onResize);
    const onOnline = () => flushAll();
    window.addEventListener("online", onOnline);
    offlineNote();
    return {
      id,
      close() {
        closed = true;
        window.removeEventListener("message", onMessage);
        window.removeEventListener("resize", onResize);
        window.removeEventListener("online", onOnline);
        themeWatch.disconnect();
        asks.forEach((x) => x.resolve({ text: "" }));
      },
      event(ev) {
        if (ev.type === "spaces.data" && ev.space === id) sendData(ev.data, ev.rev, ev.by);
        else if (ev.type === "spaces.updated" && ev.space.id === id) {
          if (ev.space.version > version) {
            banner.dataset.kind = "version";
            showBanner(t("spaces.updated", { n: ev.space.version }), () => { version = ev.space.version; ui.render(); }, t("spaces.reload"));
          }
          const titleName = document.querySelector(".spaces-title span:last-child");
          if (titleName) titleName.textContent = ev.space.name;
        } else if (ev.type === "message.done" && ev.message && ev.message.role === "bot") {
          const i = asks.findIndex((x) => x.room === ev.room && x.bot === ev.message.bot);
          if (i >= 0) { const [x] = asks.splice(i, 1); x.resolve({ text: ev.message.hidden ? "" : String(ev.message.text || "") }); }
        }
      },
      flushed(data, rev) { sendData(data, rev, "you"); post({ event: "online", online: true }); offlineNote(); },
      offlineNote,
    };
  }

  // Changes made while the PC could not be reached wait on this phone and go out, in order, when it is back.
  let flushTimer = null;
  function flushAllSoon() { if (!flushTimer) flushTimer = setTimeout(() => { flushTimer = null; flushAll(); }, 4000); }
  async function flushAll() {
    let keys = [];
    try { keys = Object.keys(localStorage).filter((k) => k.startsWith(QUEUE)); } catch (e) { return; }
    for (const key of keys) {
      const id = key.slice(QUEUE.length);
      let q = store.get(key, []);
      while (q.length) {
        try {
          const j = await ui.api("/api/spaces/" + id + "/data", q[0]);
          q.shift(); store.set(key, q);
          store.set(CACHE + id, { data: j.data, rev: j.rev });
          if (SP.open && SP.open.id === id && !q.length) SP.open.flushed(j.data, j.rev);
        } catch (e) {
          if (!e.status || (e.status >= 502 && e.status <= 504)) { flushAllSoon(); return; }
          q.shift(); store.set(key, q);              // refused (the space is gone, the data changed under a replace)
          ui.toast(t("spaces.offline.dropped"), "bad");
          if (SP.open && SP.open.id === id) SP.open.offlineNote();
        }
      }
    }
  }

  // ---------------------------------------------------------------- the space's menu

  async function pin(sp, change) {
    try {
      const j = await ui.api("/api/spaces/" + sp.id, change);
      upsert(j.space);
      ui.toast(t(change.pin_home === true || change.pin_dashboard === true ? "spaces.pinned.done" : "spaces.unpinned.done"));
      const n = route().name;
      if (["spaces", "home", "dashboard"].includes(n)) ui.render();
      return j.space;
    } catch (e) { ui.fail(e); return sp; }
  }

  function menuSheet(sp) {
    const row = (ic, label, onclick, cls) => h("button", { class: "spaces-menu-row" + (cls ? " " + cls : ""), type: "button", onclick }, icon(ic), h("span", {}, label));
    const toggle = (label, key, on) => {
      const cb = h("input", { type: "checkbox", checked: on, onchange: async () => { cb.disabled = true; const s = await pin(sp, { [key]: cb.checked }); sp = s; cb.checked = !!(s.pins || {})[key === "pin_home" ? "home" : "dashboard"]; cb.disabled = false; } });
      return h("label", { class: "spaces-menu-row toggle" }, icon(key === "pin_home" ? "sail" : "grid"), h("span", {}, label), cb);
    };
    const b = botOf(sp);
    const sh = ui.sheet(sp.name, [
      sp.description ? h("p", { class: "lead-text" }, sp.description) : null,
      h("div", { class: "spaces-menu" },
        toggle(t("spaces.pin.home"), "pin_home", !!(sp.pins || {}).home),
        toggle(t("spaces.pin.dashboard"), "pin_dashboard", !!(sp.pins || {}).dashboard),
        row("phone", t("spaces.widget.add"), () => { sh.close(); widgetSheet({ kind: "space", target: sp.id, title: sp.name }); }),
        b ? row("chat", t("spaces.chat", { name: b.name }), () => { sh.close(); openChat(sp); }) : null,
        row("edit", t("spaces.rename"), () => { sh.close(); renameSheet(sp); }),
        row("repeat", t("spaces.versions"), () => { sh.close(); versionsSheet(sp); }),
        row("trash", t("spaces.delete"), async () => {
          sh.close();
          if (!(await ui.confirmSheet(t("spaces.delete.title", { name: sp.name }), h("p", {}, t("spaces.delete.body")), t("spaces.delete")))) return;
          try { await ui.api("/api/spaces/" + sp.id + "/delete", {}); SP.list = SP.list.filter((x) => x.id !== sp.id); store.set(QUEUE + sp.id, undefined); store.set(CACHE + sp.id, undefined); ui.toast(t("spaces.deleted")); ui.go("#/spaces"); }
          catch (e) { ui.fail(e); }
        }, "bad")),
      h("p", { class: "hint" }, t("spaces.menu.meta", { version: sp.version, bot: b ? b.name : "", when: (ui.whenAt || ui.relTime)(sp.updated) }))]);
  }

  function renameSheet(sp) {
    const name = h("input", { class: "input", value: sp.name, maxlength: "60" });
    const emoji = h("input", { class: "input spaces-emoji-input", value: sp.icon || "", maxlength: "8", "aria-label": t("spaces.icon") });
    const save = h("button", { class: "btn primary wide", type: "button", onclick: async () => {
      save.disabled = true;
      try { const j = await ui.api("/api/spaces/" + sp.id, { name: name.value, icon: emoji.value }); upsert(j.space); sh.close(); ui.render(); }
      catch (e) { ui.fail(e); save.disabled = false; }
    } }, icon("check"), t("spaces.save"));
    const sh = ui.sheet(t("spaces.rename"), [h("div", { class: "spaces-rename" }, ui.field(t("spaces.icon"), emoji), ui.field(t("spaces.name"), name)), save]);
  }

  async function versionsSheet(sp) {
    const body = h("div", { class: "spaces-versions" }, h("p", { class: "hint" }, h("span", { class: "spinner" })));
    const sh = ui.sheet(t("spaces.versions"), [h("p", { class: "lead-text" }, t("spaces.versions.lead")), body]);
    let j;
    try { j = await ui.api("/api/spaces/" + sp.id); } catch (e) { ui.fail(e); sh.close(); return; }
    const who = (by) => (by === "you" ? t("common.you") : by || "");
    const restore = (bodyReq, label) => async () => {
      if (!(await ui.confirmSheet(label, h("p", {}, t("spaces.restore.body")), t("spaces.restore")))) return;
      try { const r = await ui.api("/api/spaces/" + sp.id + "/restore", bodyReq); if (r.space) upsert(r.space); ui.toast(t("spaces.restored")); sh.close(); ui.render(); }
      catch (e) { ui.fail(e); }
    };
    // SnapLab's own notes ("before version 2") come with a key and are said in the user's language; a bot's note as written
    const known = (key) => { const all = window.SNAPLAB_I18N; return !!key && (!all || key in (all[ui.S.lang] || {}) || key in (all.en || {})); };
    const noteText = (key, vars, text) => (known(key) ? t(key, vars || {}) : text);
    // replaceChildren turns a null into the text "null" (review 2026-12-01), so the empty parts are left out first
    body.replaceChildren(...[
      h("h3", { class: "section" }, t("spaces.versions.app")),
      ...j.versions.map((v, i) => h("div", { class: "spaces-version" },
        h("div", {}, h("b", {}, t("spaces.version", { n: v.version }) + (i === 0 ? " · " + t("spaces.current") : "")),
          h("span", { class: "muted small" }, [who(v.by), ui.relTime(v.ts), noteText(v.note_key, v.note_vars, v.note)].filter(Boolean).join(" · "))),
        i === 0 ? null : h("button", { class: "btn ghost small", type: "button", onclick: restore({ version: v.version }, t("spaces.restore.version", { n: v.version })) }, icon("refresh"), t("spaces.restore")))),
      h("h3", { class: "section" }, t("spaces.versions.data")),
      j.data_history.length ? null : h("p", { class: "muted small" }, t("spaces.versions.nodata")),
      ...j.data_history.map((d) => h("div", { class: "spaces-version" },
        h("div", {}, h("b", {}, t("spaces.datarev", { n: d.rev })), h("span", { class: "muted small" }, [who(d.by), ui.relTime(d.ts), noteText(d.reason_key, d.reason_vars, d.reason)].filter(Boolean).join(" · "))),
        h("button", { class: "btn ghost small", type: "button", onclick: restore({ data_rev: d.rev }, t("spaces.restore.data", { n: d.rev })) }, icon("refresh"), t("spaces.restore"))))].filter(Boolean));
  }

  // ---------------------------------------------------------------- phone home-screen widgets

  const platformGuess = () => (/iPhone|iPad|iPod/.test(navigator.userAgent || "") ? "iphone" : /Android/.test(navigator.userAgent || "") ? "android" : "iphone");
  async function copy(text, done) {
    try { await navigator.clipboard.writeText(text); ui.toast(done || t("spaces.copied")); return; } catch (e) { /* not allowed here: show it to select */ }
    const ta = h("textarea", { class: "input spaces-copy-area", rows: "6", readonly: true }, text);
    ui.sheet(t("spaces.copy.manual"), [h("p", { class: "lead-text" }, t("spaces.copy.manual.body")), ta]);
    setTimeout(() => { ta.focus(); ta.select(); }, 100);
  }
  function copyRow(label, value, done) {
    return h("div", { class: "spaces-copy" }, h("code", {}, value), h("button", { class: "btn ghost small", type: "button", onclick: () => copy(value, done) }, icon("check"), label));
  }

  function widgetSheet(target) {
    let platform = platformGuess(), made = null;
    const out = h("div", { class: "spaces-widget-out" });
    const links = h("div", { class: "spaces-widget-links" });
    const seg = h("div", { class: "spaces-seg", role: "tablist" }, ["iphone", "android"].map((p) => h("button", { type: "button", role: "tab", class: p === platform ? "on" : "", "data-p": p,
      onclick: () => { platform = p; seg.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x.dataset.p === p)); paint(); } }, t("spaces.widget." + p))));
    const make = h("button", { class: "btn primary wide", type: "button", onclick: async () => {
      make.disabled = true;
      try { made = await ui.api("/api/widgets", { kind: target.kind, target: target.target, platform }); paint(); fillLinks(); }
      catch (e) { ui.fail(e); }
      make.disabled = false;
    } }, icon("phone"), t("spaces.widget.make"));
    function steps(keys, extra) { return h("ol", { class: "spaces-steps" }, keys.map((k, i) => h("li", {}, t(k), (extra || {})[i] || null))); }
    function paint() {
      if (!made) { out.replaceChildren(h("p", { class: "hint" }, t("spaces.widget.before." + platform))); return; }
      const formula = (field) => '$wg("' + made.url + '", json, ".flat.' + field + '")$';
      if (platform === "iphone") out.replaceChildren(
        steps(["spaces.ios.1", "spaces.ios.2", "spaces.ios.3", "spaces.ios.4", "spaces.ios.5", "spaces.ios.6"], {
          1: h("div", { class: "spaces-copy-buttons" }, h("button", { class: "btn primary small", type: "button", onclick: () => copy(made.script, t("spaces.copied.script")) }, icon("check"), t("spaces.copy.script"))),
          5: copyRow(t("spaces.copy.link"), made.url) }),
        h("p", { class: "hint" }, t("spaces.ios.note")));
      else out.replaceChildren(
        steps(["spaces.android.1", "spaces.android.2", "spaces.android.3", "spaces.android.4", "spaces.android.5", "spaces.android.6"], {
          2: h("div", { class: "spaces-copy-list" }, copyRow(t("spaces.copy.title"), formula("title")), copyRow(t("spaces.copy.value"), formula("value")), copyRow(t("spaces.copy.lines"), formula("lines"))),
          3: copyRow(t("spaces.copy.open"), made.open_url || "") }),
        h("p", { class: "hint" }, t("spaces.android.note")), copyRow(t("spaces.copy.link"), made.url));
    }
    async function fillLinks() {
      let list = [];
      try { const j = await ui.api("/api/widgets"); list = (j.widgets || []).filter((w) => w.kind === target.kind && w.target === target.target); } catch (e) { list = []; }
      links.replaceChildren(...(list.length ? [h("h3", { class: "section" }, t("spaces.widget.links")), ...list.map((w) => widgetRow(w, fillLinks))] : []));
    }
    paint(); fillLinks();
    ui.sheet(t("spaces.widget.title", { name: target.title }), [h("p", { class: "lead-text" }, t("spaces.widget.lead")), seg, make, out,
      h("p", { class: "hint" }, t("spaces.widget.safe")), links]);
  }
  function widgetRow(w, after) {
    return h("div", { class: "spaces-version" },
      h("div", {}, h("b", {}, w.label || w.target), h("span", { class: "muted small" },
        [w.platform ? t("spaces.widget." + w.platform) : "", t("spaces.widget.made", { when: (ui.whenAt || ui.relTime)(w.created) }), w.last_used ? t("spaces.widget.used", { when: (ui.whenAt || ui.relTime)(w.last_used) }) : t("spaces.widget.unused")].filter(Boolean).join(" · "))),
      h("button", { class: "btn ghost small", type: "button", onclick: async () => {
        if (!(await ui.confirmSheet(t("spaces.widget.revoke.title"), h("p", {}, t("spaces.widget.revoke.body")), t("spaces.widget.revoke")))) return;
        try { await ui.api("/api/widgets/" + w.id + "/revoke", {}); ui.toast(t("spaces.widget.revoked")); if (after) after(); } catch (e) { ui.fail(e); }
      } }, icon("x"), t("spaces.widget.revoke")));
  }
  async function widgetList() {
    const body = h("div", { class: "spaces-widget-links" }, h("span", { class: "spinner" }));
    ui.sheet(t("spaces.widgets.all"), [h("p", { class: "lead-text" }, t("spaces.widgets.lead")), body]);
    const fill = async () => {
      try {
        const j = await ui.api("/api/widgets");
        const list = j.widgets || [];
        body.replaceChildren(...(list.length ? list.map((w) => widgetRow(w, fill)) : [h("p", { class: "muted" }, t("spaces.widgets.none"))]));
      } catch (e) { ui.fail(e); }
    };
    fill();
  }

  // ---------------------------------------------------------------- live events (from app.js onEvent)

  function onEvent(ev) {
    const n = route().name;
    if (ev.type === "spaces.updated") {
      const before = find(ev.space.id);
      upsert(ev.space);
      if (SP.open) SP.open.event(ev);
      const visible = n === "spaces" || (n === "home" && ((before && before.pins.home) || ev.space.pins.home)) || (n === "dashboard" && ((before && before.pins.dashboard) || ev.space.pins.dashboard));
      if (visible && !ui.typing()) ui.render();
    } else if (ev.type === "spaces.deleted") {
      SP.list = SP.list.filter((s) => s.id !== ev.space);
      if (n === "space" && route().id === ev.space) { ui.toast(t("spaces.gone"), "bad"); ui.go("#/spaces"); }
      else if (["spaces", "home", "dashboard"].includes(n) && !ui.typing()) ui.render();
    } else if (SP.open && (ev.type === "spaces.data" || ev.type === "message.done")) SP.open.event(ev);
  }

  window.SnapSpaces = { init, setList, onEvent, renderList, renderSpace, leave, homeSection, dashboardCards, cardButton, widgetSheet, cardEl, _sp: SP };
  if (window._snapSpacesHelpers) {
    init(window._snapSpacesHelpers);
    const list = (ui.S && ui.S.spacesList) || [];
    if (list.length) setList(list);
    const rn = route().name;
    if (ui.S && ui.S.settings && !ui.typing() && (rn === "spaces" || rn === "space" || rn === "dashboard" || (rn === "home" && SP.list.some((s) => s.pins && s.pins.home)))) {
      ui.render();
    }
  }
})();
