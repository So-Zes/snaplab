/* Updates (1.3): Settings > Updates and the update card on Home. The server part is snaplab/updater.py.
   Loaded after app.js; drawn with app.js's helpers (window.SnapLabUI) and added through its extension points
   (EXT.about in Settings, EXT.home, EXT.load, EXT.events). Release notes come from GitHub and are drawn with md(),
   which escapes everything first and keeps only http(s) links. */
(function () {
  "use strict";
  const U = window.SnapLabUI;
  if (!U) return;
  const { S, EXT, h, t, api, icon, fail, toast, md, whenAt } = U;
  const MODES = ["ask", "auto", "off"];   // 1.3.6: "ask" is the default, so it comes first
  let polling = null, down = false, checking = false;

  const V = () => S.updates || null;
  function setView(v, quiet) {
    if (!v) return;
    const was = V();
    S.updates = v;
    down = false;
    if (v.busy && !polling) poll();
    if (quiet || (was && JSON.stringify(was) === JSON.stringify(v))) return;
    repaint();
  }
  // While an update runs, the server goes away for a moment; keep asking, and app.js's update.js reloads the page
  // when the new version answers.
  function poll() {
    if (polling) return;
    polling = setInterval(async () => {
      try {
        const j = await api("/api/updates");
        setView(j.updates);
        if (!j.updates.busy) { clearInterval(polling); polling = null; }
      } catch (e) { if (!down) { down = true; repaint(); } }
    }, 3000);
  }
  function load() { api("/api/updates").then((j) => setView(j.updates)).catch(() => {}); }
  // During applyBootstrap() app.js renders immediately after EXT.load; painting here would render Home twice
  // (first with default language/theme, then again once applyBootstrap finishes).
  EXT.load.push((j) => { if (j && j.updates !== undefined) { if (j.updates) setView(j.updates, true); } else load(); });
  if (S._boot && S._boot.updates) setView(S._boot.updates);
  EXT.events["updates.updated"] = (ev) => setView(ev.updates);

  function repaint() {
    const old = document.getElementById("set-updates");
    if (old && old.replaceWith) old.replaceWith(settingsCard());
    document.querySelectorAll("#upd-pill").forEach((el) => { if (el.replaceWith) el.replaceWith(pill()); });
    const home = document.getElementById("home-update");
    if (S.route && S.route.name === "home" && !U.typingIn(U.$("#app"))) {
      if (home && home.replaceWith) home.replaceWith(homeCard() || h("div", { id: "home-update", hidden: true }));
      else if (!home) U.render();
    }
  }

  // ------------------------------------------------------------------ words
  const why = (code, v) => t("updates.why." + (code || "error"), { version: (v && v.to) || (v && v.version) || "", old: (v && v.from) || "" });
  function resultText(r) {
    if (!r) return "";
    if (r.ok) return t("updates.done", { version: r.to });
    if (r.down) return t("updates.down", { old: r.from });
    return t("updates.kept", { old: r.from, reason: why(r.reason, r) });
  }
  function workerText(r) {
    if (!r || !r.ok || !r.worker || r.worker === "done") return "";
    return t("updates.worker." + r.worker, { command: r.worker_command || "" });
  }
  function stepText(b) {
    if (down) return t("updates.restarting");
    return t("updates.step." + (b.step || "start"), { version: b.to || "", old: b.from || "" });
  }

  // ------------------------------------------------------------------ actions
  async function act(body, after) {
    try {
      const j = await api("/api/updates", body);
      setView(j.updates);
      if (after) after(j.updates);
    } catch (e) { fail(e); }
  }
  const install = () => act({ action: "apply" }, () => poll());
  async function check(btn) {
    if (checking) return;
    checking = true;
    if (btn) { btn.disabled = true; btn.textContent = t("updates.checking"); }
    await act({ action: "check" }, (v) => { if (!v.available && !v.error) toast(t("updates.uptodate")); });
    checking = false;
    repaint();
  }

  // ------------------------------------------------------------------ Settings > Updates
  function notes(v, open) {
    const lt = v.latest;
    if (!lt) return null;
    const box = h("div", { class: "md upd-notes-body" });
    box.innerHTML = lt.notes ? md(lt.notes) : "";
    return h("details", { class: "upd-notes", open: open || null },
      h("summary", {}, t("updates.notes", { version: lt.version })),
      lt.notes ? box : h("p", { class: "hint" }, t("updates.notes.empty")),
      lt.url ? h("a", { class: "btn ghost small", href: lt.url, target: "_blank", rel: "noopener noreferrer" }, icon("globe"), t("updates.notes.page")) : null);
  }

  function settingsCard() {
    const v = V();
    const card = h("div", { class: "card form upd-card", id: "set-updates" }, h("h3", { class: "card-h" }, icon("sail"), t("updates.title")));
    if (!v) { card.appendChild(h("p", { class: "hint" }, h("span", { class: "spinner" }))); return card; }
    const lt = v.latest;
    const rows = h("div", { class: "upd-rows" },
      h("div", { class: "kv" }, h("span", {}, t("updates.current")), h("code", {}, "SnapLab " + v.current)),
      h("div", { class: "kv" }, h("span", {}, t("updates.latest")),
        h("code", {}, lt ? "SnapLab " + lt.version : t("updates.latest.unknown"))));
    card.appendChild(rows);
    if (v.checked) card.appendChild(h("p", { class: "hint upd-checked" }, t("updates.checked", { when: whenAt(v.checked) })));
    if (v.error) card.appendChild(h("p", { class: "hint warn" }, t("updates.error." + v.error)));
    const b = v.busy;
    if (b) {
      card.appendChild(h("div", { class: "upd-busy", role: "status" }, h("span", { class: "spinner" }),
        h("div", {}, h("b", {}, t("updates.busy", { version: b.to || "" })), h("p", { class: "hint" }, stepText(b)))));
    } else if (v.available) {
      card.appendChild(h("p", { class: "upd-ready" }, t("updates.ready", { version: lt.version })));
      if ((v.skipped || []).includes(lt.version)) card.appendChild(h("p", { class: "hint" }, t("updates.skipped", { version: lt.version })));
      else if (v.mode === "auto" && v.installable) card.appendChild(h("p", { class: "hint" }, t("updates.waiting", { version: lt.version })));
    } else if (lt) {
      card.appendChild(h("p", { class: "upd-ok" }, icon("check"), h("span", {}, t("updates.uptodate"))));
    }
    if (!v.installable && v.why_not) {
      card.appendChild(h("p", { class: "hint warn" }, t("updates.cannot", { reason: why(v.why_not, lt) })));
      if ((v.changed || []).length) card.appendChild(h("p", { class: "hint upd-files" }, v.changed.slice(0, 6).join(", ")));
    }
    if (v.refused && !b && lt && v.refused.version === lt.version && v.available)
      card.appendChild(h("p", { class: "hint warn" }, t("updates.refused", { version: v.refused.version, reason: why(v.refused.code, v.refused) })));
    const r = v.last_result;
    if (r && !b) {
      card.appendChild(h("p", { class: "upd-result " + (r.ok ? "good" : "bad") }, icon(r.ok ? "check" : "alert"), h("span", {}, resultText(r))));
      const w = workerText(r);
      if (w) card.appendChild(h("p", { class: "hint" }, w));
    }
    if (lt && (v.available || (r && r.ok && r.to === lt.version))) card.appendChild(notes(v, false));
    const checkBtn = h("button", { class: "btn ghost", type: "button", onclick: () => check(checkBtn) }, icon("search"), t("updates.check"));
    const canInstall = v.available && v.installable && !b;
    card.appendChild(h("div", { class: "upd-actions" }, checkBtn,
      canInstall ? h("button", { class: "btn primary", type: "button", onclick: install }, icon("refresh"), t("updates.install")) : null));
    card.appendChild(h("h4", { class: "upd-mode-h" }, t("updates.mode")));
    card.appendChild(h("div", { class: "upd-modes", role: "radiogroup" }, MODES.map((m) =>
      h("button", { type: "button", class: "upd-mode" + (v.mode === m ? " on" : ""), role: "radio", "aria-checked": String(v.mode === m),
        onclick: () => { if (v.mode !== m) act({ action: "mode", mode: m }); } },
        h("b", {}, t("updates.mode." + m)), h("span", { class: "hint" }, t("updates.mode." + m + ".d"))))));
    return card;
  }
  EXT.about.push(settingsCard);

  // ------------------------------------------------------------------ the card on Home
  function homeCard() {
    const v = V();
    if (!v) return null;
    const lt = v.latest, b = v.busy, r = v.last_result;
    const wrap = (cls, ...kids) => h("section", { class: "upd-home " + cls, id: "home-update" }, ...kids);
    const more = h("a", { class: "btn ghost small", href: "#/settings/updates" }, t("updates.home.whatsnew"));
    if (b) return wrap("busy", h("div", { class: "card upd-home-card" }, h("div", { class: "upd-busy", role: "status" }, h("span", { class: "spinner" }),
      h("div", {}, h("b", {}, t("updates.busy", { version: b.to || "" })), h("p", { class: "hint" }, stepText(b))))));
    if (r && !v.result_seen) {
      const w = workerText(r);
      return wrap(r.ok ? "done" : "kept", h("div", { class: "card upd-home-card" },
        h("b", {}, r.ok ? t("updates.home.done", { version: r.to }) : t("updates.home.kept", { version: r.from })),
        h("p", { class: "hint" }, r.ok ? (w || t("updates.home.done.d")) : resultText(r)),
        h("div", { class: "qcard-actions" }, more,
          h("button", { class: "btn ghost small", type: "button", onclick: () => act({ action: "dismiss" }) }, t("common.close")))));
    }
    return null;      // a version that is ready but not installed yet is the button at the top right (pill below)
  }
  EXT.home.unshift(() => homeCard() || h("div", { id: "home-update", hidden: true }));    // first: it is about SnapLab itself

  // ------------------------------------------------------------------ the button at the top right (2026-12-02)
  // So: "when an update has come, install it in the background while SnapLab is not working, or show at the top
  // right that an update has come when the app is opened". Both: "auto" installs it when nothing is running, and
  // until then (and always in "ask") this button shows that it has come; it opens the notes and Update now.
  const ready = (v) => v && !v.busy && v.available && v.installable && v.mode !== "off" && v.latest &&
    !(v.skipped || []).includes(v.latest.version);
  function pill() {
    const v = V();
    if (v && v.busy) {
      return h("button", { class: "upd-pill busy", id: "upd-pill", type: "button", "aria-label": t("updates.busy", { version: v.busy.to || "" }),
        onclick: () => U.go("#/settings/updates") }, h("span", { class: "spinner" }), h("span", { class: "upd-pill-t" }, t("updates.pill.busy")));
    }
    if (!ready(v)) return h("span", { id: "upd-pill", hidden: true });
    return h("button", { class: "upd-pill", id: "upd-pill", type: "button", title: t("updates.home.ready", { version: v.latest.version }),
      "aria-label": t("updates.home.ready", { version: v.latest.version }), onclick: readySheet },
      icon("refresh"), h("span", { class: "upd-pill-t" }, t("updates.pill")));
  }
  function readySheet() {
    const v = V();
    if (!ready(v)) return;
    const lt = v.latest;
    let sh = null;
    const now = h("button", { class: "btn primary wide", type: "button", onclick: () => { if (sh) sh.close(); install(); } }, icon("refresh"), t("updates.install"));
    const later = h("button", { class: "btn ghost wide", type: "button", onclick: () => { if (sh) sh.close(); } }, t("updates.home.later"));
    sh = U.sheet(t("updates.home.ready", { version: lt.version }), [
      h("p", { class: "lead-text" }, t("updates.home.ready.d")),
      v.mode === "auto" ? h("p", { class: "hint" }, t("updates.waiting", { version: lt.version })) : null,
      notes(v, true), now, later].filter(Boolean));
  }
  EXT.top.push(pill);

  window.SnapLabUpdates = { settingsCard, homeCard, pill, readySheet, setView, resultText, poll: () => poll(), isDown: () => down };
})();
