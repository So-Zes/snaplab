/* SnapLab 1.3: the Skills, People and Team work screens, the "Now" and skills cards on a bot's screen, and their
   dashboard entries. Drawn with app.js's helpers (window.snapUI) and added through window.snapExt (no build step). */
(function () {
  "use strict";
  const U = window.snapUI;
  if (!U) return;
  const { h, t, icon, api } = U;
  const X = { skills: null, people: null };
  // Fill an element anew. Kids may be null (left out) or lists, as with h(); replaceChildren would add "null".
  const put = (el, ...kids) => { el.replaceChildren(); U.append(el, kids); return el; };

  const kindIcon = { session: "terminal", task: "calendar", wakeup: "clock", project: "folder", card: "help", goal: "steps", trigger: "connection" };
  const botName = (id) => (U.bot(id) || {}).name || "";
  // Whether a string exists (in this language or in English). Without the language files (the UI tests) every key does.
  const has = (key) => { const all = window.SNAPLAB_I18N; return !all || key in (all[U.S.lang] || {}) || key in (all.en || {}); };
  const dayText = (d) => { const x = new Date(String(d) + "T00:00:00"); return isNaN(x) ? String(d) : x.toLocaleDateString(t("lang.locale"), { month: "short", day: "numeric" }); };
  const normSt = (st) => (["running", "queued"].includes(st) ? st : st === "done" || st === "idle" ? "done" : st);

  // A work item said in the user's language: its kind, its state and a few details (the server sends the raw values in
  // "ui"; "detail" is the English line the bots read, shown only for a kind this screen does not know).
  function kindText(it) { return has("teamwork.kind." + it.kind) ? t("teamwork.kind." + it.kind) : it.kind; }
  function statusText(it) {
    const st = it.status || "";
    if (it.kind === "session") return has("session.status." + normSt(st)) ? t("session.status." + normSt(st)) : st;
    if (it.kind === "goal") return has("goal.status." + st) ? t("goal.status." + st) : st;
    if (["task", "wakeup", "trigger"].includes(it.kind)) return st === "paused" ? t("task.paused") : "";
    if (it.kind === "project") return t("teamwork.status.owner");
    if (it.kind === "card") return t("teamwork.now.waiting");
    return has("teamwork.status." + st) ? t("teamwork.status." + st) : st;
  }
  function detailParts(it) {
    const u = it.ui;
    if (!u) return it.detail ? [it.detail] : [];
    if (it.kind === "task" || it.kind === "wakeup") return [u.schedule ? U.whenText(u.schedule) : "",
      u.next_run && it.status !== "paused" ? t("task.next", { when: U.relDay(u.next_run) }) : "", u.skill ? t("teamwork.d.skill", { name: u.skill }) : ""];
    if (it.kind === "goal") return [u.steps_total ? t("goal.steps", { done: u.steps_done || 0, total: u.steps_total }) : t("teamwork.d.nosteps"),
      u.due ? t("goal.due", { date: dayText(u.due) }) : ""];
    if (it.kind === "trigger") return [has("teamwork.src." + u.source) ? t("teamwork.src." + u.source) : t("teamwork.src.other", { kind: u.source || "" })];
    if (it.kind === "session") return [u.project ? t("teamwork.d.project", { name: u.project }) : "",
      u.plan && u.plan.total ? t("home.steps", { done: u.plan.done || 0, total: u.plan.total }) + (u.plan.now ? " · " + u.plan.now : "") : ""];
    if (it.kind === "project") return [u.description || "", (u.shared || []).length ? t("teamwork.d.shared", { names: u.shared.map((id) => botName(id) || id).join(t("list.sep")) }) : ""];
    if (it.kind === "card") return [];
    return it.detail ? [it.detail] : [];
  }
  function itemLine(it) { return [kindText(it), statusText(it), ...detailParts(it)].filter(Boolean).join(" · "); }

  async function loadSkills() { X.skills = await api("/api/skills"); return X.skills; }
  async function loadPeople() { X.people = await api("/api/people"); return X.people; }

  // ------------------------------------------------------------------ files picked on the phone or PC -> base64

  function readFile(file) {
    return new Promise((resolve, reject) => {
      const r = new FileReader();
      r.onload = () => {
        const bytes = new Uint8Array(r.result);
        let bin = "";
        for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode.apply(null, bytes.subarray(i, i + 0x8000));
        resolve({ path: file.webkitRelativePath || file.name, data: btoa(bin) });
      };
      r.onerror = () => reject(r.error || new Error(t("skills.import.failed")));
      r.readAsArrayBuffer(file);
    });
  }
  async function importSkills(files) {
    if (!files || !files.length) return;
    try {
      const items = [];
      for (const f of Array.from(files)) items.push(await readFile(f));
      const j = await api("/api/skills", { action: "import", files: items });
      U.toast(t("skills.imported", { n: (j.imported || []).length, names: (j.imported || []).join(", ") }));
      await loadSkills();
      if ((j.imported || []).length === 1) U.go("#/skills/" + j.imported[0]); else U.render();
    } catch (e) { U.fail(e); }
  }
  function importButtons() {
    const one = h("input", { type: "file", accept: ".md,.zip,text/markdown,application/zip", multiple: true, hidden: true,
      onchange: (e) => importSkills(e.target.files) });
    const dir = h("input", { type: "file", webkitdirectory: true, multiple: true, hidden: true, onchange: (e) => importSkills(e.target.files) });
    return h("div", { class: "skills-import" }, one, dir,
      h("button", { class: "btn ghost", type: "button", onclick: () => one.click() }, icon("file"), t("skills.import.file")),
      h("button", { class: "btn ghost", type: "button", onclick: () => dir.click() }, icon("folder"), t("skills.import.folder")));
  }

  // ------------------------------------------------------------------ Skills

  const TEMPLATE = "---\nname: {name}\ndescription: {desc}\n---\n\n## When to use\n\n## Steps\n1. \n\n## Decision rules\n- \n\n## Output requirements\n- \n";

  function skillEditor(skill) {
    const name = h("input", { class: "input", type: "text", value: skill ? skill.name : "", placeholder: "weekly-report",
      autocapitalize: "off", spellcheck: "false", disabled: !!skill });
    const text = U.autosize(h("textarea", { class: "input skills-raw", rows: "14", spellcheck: "false" }), 520);
    text.value = skill ? skill.text : TEMPLATE.replace("{name}", "").replace("{desc}", "");
    if (!skill) name.addEventListener("input", () => { text.value = text.value.replace(/^name:.*$/m, "name: " + name.value.trim()); });
    const save = h("button", { class: "btn primary wide", type: "button" }, icon("check"), t("common.save"));
    const sh = U.sheet(skill ? t("skills.edit", { name: skill.name }) : t("skills.new"), [
      h("p", { class: "hint" }, t("skills.format")),
      skill ? null : U.field(t("skills.name"), name, t("skills.name.note")),
      U.field("SKILL.md", text), save]);
    save.addEventListener("click", async () => {
      const n = skill ? skill.name : name.value.trim();
      if (!n) { name.focus(); return; }
      save.disabled = true;
      try {
        const j = await api("/api/skills", { action: "save", name: n, text: text.value });
        sh.close(); U.toast(t("skills.saved")); await loadSkills(); U.go("#/skills/" + j.skill.name);
      } catch (e) { U.fail(e); save.disabled = false; }
    });
  }

  function skillRow(s) {
    const origin = s.origin || {};
    return h("a", { class: "card skills-row", href: "#/skills/" + s.name },
      h("div", { class: "skills-row-top" }, icon("spark"), h("b", {}, s.name),
        origin.session ? h("span", { class: "tag skills-from" }, t("skills.from.session", { session: origin.session })) : null,
        h("span", { class: "skills-pins" }, (s.pinned || []).map((id) => U.avatar(U.bot(id), "xs")))),
      h("p", { class: "skills-desc" }, s.description),
      (s.files || []).length ? h("span", { class: "muted" }, icon("file"), t("skills.files.n", { n: s.files.length })) : null);
  }

  function renderSkills() {
    const list = h("div", { class: "skills-list" }, h("p", { class: "hint" }, h("span", { class: "spinner" })));
    const q = h("input", { class: "input", type: "search", placeholder: t("skills.search") });
    const paint = () => {
      const all = (X.skills && X.skills.skills) || [];
      const words = (q.value || "").trim().toLowerCase().split(/\s+/).filter(Boolean);
      const shown = all.filter((s) => words.every((w) => (s.name + " " + s.description).toLowerCase().includes(w)));
      put(list, ...(all.length ? (shown.length ? shown.map(skillRow) : [h("p", { class: "hint" }, t("skills.none.match"))])
        : [h("div", { class: "empty-state" }, h("p", {}, t("skills.empty")))]));
    };
    q.addEventListener("input", paint);
    const body = h("div", { class: "page skills-page" },
      h("p", { class: "lead-text" }, t("skills.lead")), q,
      h("div", { class: "skills-actions" }, h("button", { class: "btn primary", type: "button", onclick: () => skillEditor(null) }, icon("plus"), t("skills.new")),
        importButtons()),
      list);
    U.screen({ back: "#/dashboard", title: t("skills.title"), tab: "dashboard", cls: "skills" }, body);
    loadSkills().then(paint).catch((e) => put(list, h("p", { class: "hint" }, e.message)));
  }

  function renderSkill(name) {
    const host = h("div", { class: "page skills-page" }, h("p", { class: "hint" }, h("span", { class: "spinner" })));
    U.screen({ back: "#/skills", title: name, tab: "dashboard", cls: "skills" }, host);
    api("/api/skills/" + encodeURIComponent(name)).then((j) => {
      const s = j.skill;
      const origin = s.origin || {};
      const pins = h("div", { class: "skills-pinbots" }, U.S.bots.map((b) => {
        const cb = h("input", { type: "checkbox", checked: (s.pinned || []).includes(b.id), onchange: async () => {
          try { await api("/api/skills", { action: "pin", name: s.name, bot: b.id, pinned: cb.checked }); U.toast(t(cb.checked ? "skills.pinned" : "skills.unpinned", { bot: b.name })); }
          catch (e) { U.fail(e); cb.checked = !cb.checked; }
        } });
        return h("label", { class: "toggle-row" }, h("span", { class: "who" }, U.avatar(b, "xs"), b.name), h("span", { class: "switch" }, cb, h("span", { class: "knob" })));
      }));
      const files = (s.files || []).map((f) => h("button", { class: "chip", type: "button", onclick: async () => {
        try {
          const r = await api("/api/skills/" + encodeURIComponent(s.name) + "/file?path=" + encodeURIComponent(f));
          U.sheet(f, r.binary ? h("p", { class: "hint" }, t("skills.file.binary", { n: r.size })) : h("pre", { class: "skills-file" }, r.text));
        } catch (e) { U.fail(e); }
      } }, icon("file"), f));
      put(host, 
        h("div", { class: "card skills-head" }, h("div", { class: "card-h row" }, icon("spark"), h("span", {}, s.name)),
          h("p", { class: "lead-text" }, s.description),
          h("p", { class: "hint" }, t("skills.by", { who: s.updated_by === "you" ? t("srv.you") : (s.updated_by || "-"), when: U.relTime(s.updated) })
            + (origin.session ? " · " + t("skills.from.session", { session: origin.session }) : "")),
          h("div", { class: "qcard-actions" },
            h("button", { class: "btn", type: "button", onclick: () => skillEditor(s) }, icon("edit"), t("skills.edit.btn")),
            h("button", { class: "btn ghost", type: "button", onclick: async () => {
              if (!(await U.confirmSheet(t("skills.delete.title", { name: s.name }), h("p", {}, t("skills.delete.body")), t("skills.delete")))) return;
              try { await api("/api/skills", { action: "delete", name: s.name }); U.toast(t("skills.deleted")); U.go("#/skills"); } catch (e) { U.fail(e); }
            } }, icon("trash"), t("skills.delete")))),
        h("div", { class: "card skills-md md", html: U.md(s.body) }),
        files.length ? h("div", { class: "card" }, h("div", { class: "card-h row" }, icon("file"), h("span", {}, t("skills.files"))), h("div", { class: "chips" }, files)) : null,
        h("div", { class: "card form" }, h("div", { class: "card-h row" }, icon("users"), h("span", {}, t("skills.pin.title"))),
          h("p", { class: "hint" }, t("skills.pin.note")), pins),
        h("details", { class: "card skills-rawview" }, h("summary", {}, t("skills.raw")), h("pre", { class: "skills-file" }, s.text)));
    }).catch((e) => put(host, h("p", { class: "hint" }, e.message), h("a", { class: "btn ghost", href: "#/skills" }, t("skills.title"))));
  }

  // ------------------------------------------------------------------ People

  function personSheet(p) {
    const name = h("input", { class: "input", type: "text", value: p ? p.name : "", maxlength: "80" });
    const aliases = h("input", { class: "input", type: "text", value: p ? (p.aliases || []).join(", ") : "", placeholder: t("people.aliases.ph") });
    const rel = h("input", { class: "input", type: "text", value: p ? p.relationship || "" : "", placeholder: t("people.rel.ph") });
    const save = h("button", { class: "btn primary wide", type: "button" }, icon("check"), t("common.save"));
    const sh = U.sheet(p ? t("people.edit") : t("people.new"), [U.field(t("people.name"), name), U.field(t("people.aliases"), aliases),
      U.field(t("people.rel"), rel), save]);
    save.addEventListener("click", async () => {
      if (!name.value.trim()) { name.focus(); return; }
      save.disabled = true;
      const al = aliases.value.split(/[,、]/).map((x) => x.trim()).filter(Boolean);
      try {
        const j = await api("/api/people", p ? { action: "update", id: p.id, name: name.value, aliases: al, relationship: rel.value }
          : { action: "create", name: name.value, aliases: al, relationship: rel.value });
        sh.close(); await loadPeople(); U.go("#/people/" + j.person.id); U.render();
      } catch (e) { U.fail(e); save.disabled = false; }
    });
  }

  function personRow(p) {
    const facts = (p.facts || []).filter((f) => f.kind !== "contact").slice(0, 3).map((f) => f.field + ": " + f.value).join(" · ");
    return h("a", { class: "card people-row" + (p.hidden ? " people-hidden" : ""), href: "#/people/" + p.id },
      h("div", { class: "people-row-top" }, icon("person"), h("b", {}, p.name), p.relationship ? h("span", { class: "muted" }, p.relationship) : null,
        p.hidden ? h("span", { class: "tag" }, t("people.hidden")) : null),
      (p.aliases || []).length ? h("span", { class: "muted" }, t("people.aka", { names: p.aliases.join(", ") })) : null,
      facts ? h("p", { class: "people-facts" }, facts) : null);
  }

  function renderPeople() {
    const list = h("div", { class: "people-list" }, h("p", { class: "hint" }, h("span", { class: "spinner" })));
    const q = h("input", { class: "input", type: "search", placeholder: t("people.search") });
    const paint = () => {
      const all = ((X.people && X.people.people) || []).filter((p) => !p.merged_into);
      const w = (q.value || "").trim().toLowerCase();
      const hit = (p) => !w || [p.name, p.relationship, ...(p.aliases || []), ...(p.facts || []).map((f) => f.value)].join(" ").toLowerCase().includes(w);
      const shown = all.filter((p) => !p.hidden && hit(p)), hidden = all.filter((p) => p.hidden && hit(p));
      put(list, ...(all.length ? [...shown.map(personRow),
        hidden.length ? h("details", { class: "card people-hidden-list" }, h("summary", {}, t("people.hidden.n", { n: hidden.length })), hidden.map(personRow)) : null]
        : [h("div", { class: "empty-state" }, h("p", {}, t("people.empty")))]).filter(Boolean));
    };
    q.addEventListener("input", paint);
    const body = h("div", { class: "page people-page" }, h("p", { class: "lead-text" }, t("people.lead")), q,
      h("button", { class: "btn primary", type: "button", onclick: () => personSheet(null) }, icon("plus"), t("people.new")), list);
    U.screen({ back: "#/dashboard", title: t("people.title"), tab: "dashboard", cls: "people" }, body);
    loadPeople().then(paint).catch((e) => put(list, h("p", { class: "hint" }, e.message)));
  }

  function factForm(p) {
    const field = h("input", { class: "input", type: "text", placeholder: t("people.fact.field.ph") });
    const value = h("input", { class: "input", type: "text", placeholder: t("people.fact.value.ph") });
    const kind = h("select", { class: "input" }, ["preference", "contact", "other"].map((k) => h("option", { value: k }, t("people.kind." + k))));
    const add = h("button", { class: "btn ghost", type: "button" }, icon("plus"), t("people.fact.add"));
    add.addEventListener("click", async () => {
      if (!field.value.trim() || !value.value.trim()) { (field.value.trim() ? value : field).focus(); return; }
      add.disabled = true;
      try { await api("/api/people", { action: "update", id: p.id, facts: [{ field: field.value, value: value.value, kind: kind.value || "preference" }] }); U.render(); }
      catch (e) { U.fail(e); add.disabled = false; }
    });
    return h("div", { class: "people-addfact" }, field, value, kind, add);
  }

  function dateForm(p) {
    const label = h("input", { class: "input", type: "text", placeholder: t("people.date.label.ph") });
    const date = h("input", { class: "input", type: "text", placeholder: "2026-05-02 / 05-02" });
    const add = h("button", { class: "btn ghost", type: "button" }, icon("plus"), t("people.date.add"));
    add.addEventListener("click", async () => {
      if (!label.value.trim() || !date.value.trim()) { (label.value.trim() ? date : label).focus(); return; }
      add.disabled = true;
      try { await api("/api/people", { action: "update", id: p.id, dates: [{ label: label.value, date: date.value }] }); U.render(); }
      catch (e) { U.fail(e); add.disabled = false; }
    });
    return h("div", { class: "people-addfact" }, label, date, add);
  }

  function mergeSheet(p) {
    const others = ((X.people && X.people.people) || []).filter((x) => x.id !== p.id && !x.merged_into);
    const sh = U.sheet(t("people.merge.title", { name: p.name }), [h("p", { class: "hint" }, t("people.merge.note", { name: p.name })),
      h("div", { class: "people-list" }, others.length ? others.map((o) => h("button", { class: "card people-row", type: "button", onclick: async () => {
        if (!(await U.confirmSheet(t("people.merge.confirm", { other: o.name, name: p.name }), h("p", {}, t("people.merge.body")), t("people.merge")))) return;
        try { await api("/api/people", { action: "merge", keep: p.id, other: o.id }); sh.close(); U.toast(t("people.merged")); await loadPeople(); U.render(); }
        catch (e) { U.fail(e); }
      } }, h("b", {}, o.name), o.relationship ? h("span", { class: "muted" }, " " + o.relationship) : null)) : h("p", { class: "hint" }, t("people.merge.none")))]);
  }

  function renderPerson(id) {
    const host = h("div", { class: "page people-page" }, h("p", { class: "hint" }, h("span", { class: "spinner" })));
    U.screen({ back: "#/people", title: t("people.title"), tab: "dashboard", cls: "people" }, host);
    if (!X.people) loadPeople().catch(() => {});
    api("/api/people/" + id).then((j) => {
      const p = j.person;
      if (p.id !== id) { U.go("#/people/" + p.id); return; }
      const del = (key, itemId) => h("button", { class: "icon-btn", type: "button", "aria-label": t("people.remove"), onclick: async () => {
        try { await api("/api/people", { action: "update", id: p.id, [key]: [itemId] }); U.render(); } catch (e) { U.fail(e); }
      } }, icon("x"));
      const group = (kind) => (p.facts || []).filter((f) => (f.kind || "preference") === kind);
      const factList = (kind) => {
        const fs = group(kind);
        return fs.length ? h("div", { class: "people-facts-list" }, fs.map((f) => h("div", { class: "people-fact" },
          h("span", { class: "people-field" }, f.field), h("span", { class: "people-value" }, f.value),
          h("span", { class: "muted people-by" }, f.by === "you" ? t("srv.you") : f.by), del("remove_facts", f.id)))) : null;
      };
      const notes = U.autosize(h("textarea", { class: "input", rows: "3", placeholder: t("people.notes.ph") }), 260);
      notes.value = p.notes || "";
      const saveNotes = h("button", { class: "btn ghost", type: "button", onclick: async () => {
        try { await api("/api/people", { action: "update", id: p.id, notes: notes.value }); U.toast(t("people.saved")); } catch (e) { U.fail(e); }
      } }, icon("check"), t("common.save"));
      put(host, 
        h("div", { class: "card people-head" + (p.hidden ? " people-hidden" : "") },
          h("div", { class: "card-h row" }, icon("person"), h("span", {}, p.name), p.hidden ? h("span", { class: "tag" }, t("people.hidden")) : null),
          p.relationship ? h("p", { class: "lead-text" }, p.relationship) : null,
          (p.aliases || []).length ? h("p", { class: "hint" }, t("people.aka", { names: p.aliases.join(", ") })) : null,
          p.hidden ? h("p", { class: "hint" }, t("people.hidden.note")) : null,
          h("div", { class: "qcard-actions" },
            h("button", { class: "btn", type: "button", onclick: () => personSheet(p) }, icon("edit"), t("people.edit")),
            h("button", { class: "btn ghost", type: "button", onclick: () => mergeSheet(p) }, icon("layers"), t("people.merge")),
            h("button", { class: "btn ghost", type: "button", onclick: async () => {
              if (!p.hidden && !(await U.confirmSheet(t("people.forget.title", { name: p.name }), h("p", {}, t("people.forget.body")), t("people.forget")))) return;
              try { await api("/api/people", { action: "hide", id: p.id, hidden: !p.hidden }); U.toast(t(p.hidden ? "people.shown" : "people.forgotten")); U.render(); }
              catch (e) { U.fail(e); }
            } }, icon(p.hidden ? "eye" : "x"), t(p.hidden ? "people.show" : "people.forget")))),
        h("div", { class: "card form" }, h("div", { class: "card-h row" }, icon("spark"), h("span", {}, t("people.prefs"))),
          factList("preference") || h("p", { class: "hint" }, t("people.prefs.none")),
          group("other").length ? [h("h4", {}, t("people.kind.other")), factList("other")] : null,
          h("h4", {}, t("people.contact")), factList("contact") || h("p", { class: "hint" }, t("people.contact.none")),
          factForm(p)),
        h("div", { class: "card form" }, h("div", { class: "card-h row" }, icon("calendar"), h("span", {}, t("people.dates"))),
          (p.dates || []).length ? h("div", { class: "people-facts-list" }, p.dates.map((d) => h("div", { class: "people-fact" },
            h("span", { class: "people-field" }, d.label), h("span", { class: "people-value" }, d.date), del("remove_dates", d.id)))) : h("p", { class: "hint" }, t("people.dates.none")),
          dateForm(p)),
        h("div", { class: "card form" }, h("div", { class: "card-h row" }, icon("edit"), h("span", {}, t("people.notes"))), notes, saveNotes),
        (p.known_facts || []).length ? h("div", { class: "card" }, h("div", { class: "card-h row" }, icon("brain"), h("span", {}, t("people.known"))),
          h("p", { class: "hint" }, t("people.known.note")),
          p.known_facts.map((f) => h("p", { class: "people-known" }, h("b", {}, f.field || ""), " ", f.text || "", f.bot ? h("span", { class: "muted" }, " · " + botName(f.bot)) : null))) : null,
        h("div", { class: "card" }, h("div", { class: "card-h row" }, icon("chat"), h("span", {}, t("people.recent"))),
          (p.interactions || []).length ? p.interactions.map((r) => h("a", { class: "people-recent", href: r.ref || "#/chats" },
            h("span", { class: "muted" }, [U.relTime(r.ts), r.place && has("people.where." + r.place.kind) ? t("people.where." + r.place.kind, { name: r.place.name || "" }) : r.where].filter(Boolean).join(" · ")),
            h("span", {}, r.snippet))) : h("p", { class: "hint" }, t("people.recent.none"))));
    }).catch((e) => put(host, h("p", { class: "hint" }, e.message), h("a", { class: "btn ghost", href: "#/people" }, t("people.title"))));
  }

  // ------------------------------------------------------------------ Team work (every bot's open work, handing over)

  function handSheet(item, onDone) {
    const pick = h("select", { class: "input" }, U.S.bots.filter((b) => b.id !== item.owner).map((b) => h("option", { value: b.id }, b.name)));
    const note = U.autosize(h("textarea", { class: "input", rows: "3", placeholder: t("teamwork.hand.note.ph") }), 220);
    const go = h("button", { class: "btn primary wide", type: "button" }, icon("users"), t("teamwork.hand.go"));
    const sh = U.sheet(t("teamwork.hand.title"), [h("p", { class: "lead-text" }, item.title), U.field(t("teamwork.hand.to"), pick), U.field(t("teamwork.hand.note"), note), go]);
    go.addEventListener("click", async () => {
      go.disabled = true;
      try { const j = await api("/api/teamwork/handoff", { item: item.id, to: pick.value, note: note.value }); sh.close(); U.toast(t("teamwork.handed", { to: j.to })); if (onDone) onDone(); }
      catch (e) { U.fail(e); go.disabled = false; }
    });
  }

  function itemRow(it, onDone) {
    return h("div", { class: "teamwork-item" },
      h("a", { class: "teamwork-item-main", href: it.ref || "#/dashboard" }, icon(kindIcon[it.kind] || "spark"),
        h("span", { class: "teamwork-item-text" }, h("b", {}, it.title), h("span", { class: "muted" }, itemLine(it)))),
      it.can_hand_off ? h("button", { class: "btn ghost small", type: "button", onclick: () => handSheet(it, onDone) }, icon("users"), t("teamwork.hand")) : null);
  }

  function renderTeamwork() {
    const host = h("div", { class: "page teamwork-page" }, h("p", { class: "hint" }, h("span", { class: "spinner" })));
    U.screen({ back: "#/dashboard", title: t("teamwork.title"), tab: "dashboard", cls: "teamwork" }, host);
    const load = () => api("/api/teamwork").then((j) => {
      put(host, h("p", { class: "lead-text" }, t("teamwork.lead")),
        ...j.bots.map((b) => h("div", { class: "card teamwork-bot" },
          h("a", { class: "card-h row", href: "#/bot/" + b.id }, U.avatar(U.bot(b.id), "sm"), h("span", {}, b.name), b.lead ? h("span", { class: "tag" }, t("bots.orchestrator")) : null),
          b.replying_in.length ? h("p", { class: "teamwork-live" }, h("span", { class: "spinner sm" }), t("teamwork.replying", { where: b.replying_in.join(", ") })) : null,
          b.items.length ? b.items.map((it) => itemRow(it, load)) : h("p", { class: "hint" }, t("teamwork.idle")))),
        j.unowned.length ? h("div", { class: "card" }, h("div", { class: "card-h row" }, h("span", {}, t("teamwork.unowned"))), j.unowned.map((it) => itemRow(it, load))) : null,
        (j.recent_handoffs || []).length ? h("div", { class: "card" }, h("div", { class: "card-h row" }, icon("users"), h("span", {}, t("teamwork.recent"))),
          j.recent_handoffs.map((r) => h("p", { class: "teamwork-handoff" }, h("span", { class: "muted" }, U.relTime(r.at) + " · "),
            t("teamwork.handoff.line", { title: r.title, from: botName(r.from_owner) || "-", to: botName(r.to), who: r.by_bot ? botName(r.by_bot) : t("srv.you") }),
            r.note ? h("span", { class: "muted" }, " — " + r.note) : null))) : null);
    }).catch((e) => put(host, h("p", { class: "hint" }, e.message)));
    X.reloadTeam = load;
    load();
  }

  // ------------------------------------------------------------------ a bot's screen: Now, and its pinned skills

  function nowCard(b) {
    const card = h("div", { class: "card teamwork-now", "data-now": b.id }, h("div", { class: "card-h row" }, icon("progress"), h("span", {}, t("teamwork.now"))),
      h("p", { class: "hint" }, h("span", { class: "spinner" })));
    const fill = (v) => {
      const n = v.now, a = v.access, rows = [];
      n.replying.forEach((r) => rows.push(h("p", { class: "teamwork-live" }, h("span", { class: "spinner sm" }),
        t("teamwork.now.replying", { where: r.room_name || r.room }) + ((r.tools || []).length ? " · " + r.tools.map((c) => c.name).join(", ") : ""))));
      n.sessions.forEach((s) => rows.push(h("a", { class: "teamwork-item-main", href: "#/session/" + s.id }, icon("terminal"),
        h("span", { class: "teamwork-item-text" }, h("b", {}, s.title || s.id), h("span", { class: "muted" },
          [statusText({ kind: "session", status: s.status }), s.step ? t("home.steps", { done: s.step.split("/")[0], total: s.step.split("/")[1] }) : "", s.doing || ""].filter(Boolean).join(" · "))))));
      n.tasks.slice(0, 4).forEach((x) => rows.push(h("div", { class: "teamwork-item-main" }, icon(x.kind === "wake-up" ? "clock" : "calendar"),
        h("span", { class: "teamwork-item-text" }, h("b", {}, x.title), h("span", { class: "muted" },
          [x.ui && x.ui.schedule ? U.whenText(x.ui.schedule) : x.when, x.status === "paused" ? t("task.paused") : x.next_run ? t("task.next", { when: U.relDay(x.next_run) }) : ""].filter(Boolean).join(" · "))))));
      n.waiting_cards.forEach((q) => rows.push(h("a", { class: "teamwork-item-main", href: "#/room/" + q.room }, icon("help"),
        h("span", { class: "teamwork-item-text" }, h("b", {}, q.question), h("span", { class: "muted" }, t("teamwork.now.waiting"))))));
      (n.other_work || []).forEach((x) => rows.push(h(x.ref ? "a" : "div", { class: "teamwork-item-main", href: x.ref || null }, icon(kindIcon[x.kind] || "spark"),
        h("span", { class: "teamwork-item-text" }, h("b", {}, x.title), h("span", { class: "muted" }, itemLine(x))))));
      if (!rows.length) rows.push(h("p", { class: "hint" }, t("teamwork.now.idle", { name: b.name })));
      put(card, h("div", { class: "card-h row" }, icon("progress"), h("span", {}, t("teamwork.now"))), ...rows,
        h("details", { class: "teamwork-access" }, h("summary", {}, t("teamwork.access", { n: a.tools.length, m: a.mcp_servers.length })),
          h("p", { class: "hint" }, a.permissions),
          a.mcp_servers.length ? h("p", {}, a.mcp_servers.map((s) => s.label + " (" + s.tools + ")").join(", ")) : h("p", { class: "hint" }, t("teamwork.access.nomcp")),
          h("p", { class: "muted teamwork-tools" }, a.tools.join(", "))));
    };
    const onErr = (e) => put(card, h("p", { class: "hint" }, e.message));
    if (U.swr) U.swr("/api/teamwork/now/" + b.id, (j) => fill(j.now), onErr);
    else api("/api/teamwork/now/" + b.id).then((j) => fill(j.now)).catch(onErr);
    return card;
  }

  function pinSheet(b, onDone) {
    loadSkills().then((v) => {
      const mine = new Set((v.bots || {})[b.id] || []);
      U.sheet(t("skills.pin.for", { name: b.name }), [h("p", { class: "hint" }, t("skills.pin.note")),
        (v.skills || []).length ? v.skills.map((s) => {
          const cb = h("input", { type: "checkbox", checked: mine.has(s.name), onchange: async () => {
            try { await api("/api/skills", { action: "pin", name: s.name, bot: b.id, pinned: cb.checked }); if (onDone) onDone(); }
            catch (e) { U.fail(e); cb.checked = !cb.checked; }
          } });
          return h("label", { class: "toggle-row" }, h("span", {}, h("b", {}, s.name), h("span", { class: "muted" }, " " + s.description.slice(0, 80))), h("span", { class: "switch" }, cb, h("span", { class: "knob" })));
        }) : h("p", { class: "hint" }, t("skills.empty")), h("a", { class: "btn ghost", href: "#/skills" }, t("skills.title"), icon("right"))]);
    }).catch(U.fail);
  }

  function skillsCard(b) {
    const card = h("div", { class: "card skills-botcard" });
    const fill = () => loadSkills().then((v) => {
      const mine = (v.bots || {})[b.id] || [];
      put(card, h("div", { class: "card-h row" }, icon("spark"), h("span", {}, t("skills.bot.title")),
          h("a", { class: "btn ghost small right", href: "#/skills" }, t("skills.bot.all", { n: (v.skills || []).length }), icon("right"))),
        mine.length ? h("div", { class: "chips" }, mine.map((n) => h("a", { class: "chip", href: "#/skills/" + n }, icon("spark"), n)))
          : h("p", { class: "hint" }, t("skills.bot.none", { name: b.name })),
        h("button", { class: "btn ghost small", type: "button", onclick: () => pinSheet(b, fill) }, icon("plus"), t("skills.bot.pin")));
    }).catch(() => {});
    fill();
    return card;
  }

  // ------------------------------------------------------------------ dashboard entries

  // Under the Dashboard's one "Team" fold, after the bots (app.js): Team work, Skills and People, each with a line that
  // says what it is for. Until 2026-12-01 this was a second fold that also started with the team icon.
  function teamLinks() {
    const link = (href, ic, key, note) => h("a", { class: "row teamwork-link", href }, icon(ic),
      h("span", { class: "teamwork-link-text" }, h("b", {}, t(key)), h("span", { class: "muted" }, t(note))), icon("right"));
    return h("div", { class: "card teamwork-links" },
      link("#/teamwork", "progress", "teamwork.title", "teamwork.link.work"), link("#/skills", "spark", "skills.title", "teamwork.link.skills"),
      link("#/people", "person", "people.title", "teamwork.link.people"));
  }

  // ------------------------------------------------------------------ registration

  function onEvent(ev) {
    const r = U.S.route;
    if (ev.type === "skills.updated") {
      X.skills = ev;
      if (r.name === "skills" && !U.typingIn(U.$("#app"))) U.render();
    } else if (ev.type === "people.updated") {
      X.people = null;
      if (r.name === "people" && !U.typingIn(U.$("#app"))) U.render();
    } else if (ev.type === "teamwork.updated") {
      if (r.name === "teamwork" && X.reloadTeam) X.reloadTeam();
    }
  }

  window.snapExt = Object.assign(window.snapExt || {}, {
    screens: Object.assign((window.snapExt || {}).screens || {}, {
      skills: (r) => (r.id ? renderSkill(decodeURIComponent(r.id)) : renderSkills()),
      people: (r) => (r.id ? renderPerson(r.id) : renderPeople()),
      teamwork: () => renderTeamwork(),
    }),
    botCards: (b) => [nowCard(b), skillsCard(b)],
    teamLinks, onEvent,
  });
  window.snapTeamwork = { renderSkills, renderSkill, renderPeople, renderPerson, renderTeamwork, nowCard, skillsCard, importSkills, readFile, X };
})();
