/* Weekly planner: who does what on which day. Data: {title, people: [{id, name, color}],
   events: [{id, title, date: "YYYY-MM-DD", time: "HH:MM" or "", when: "date time", person, done}]}. Uses window.space. */
(function () {
  "use strict";
  const space = window.space;
  const TEXT = {
    en: { today: "This week", add: "New plan", edit: "Edit plan", what: "What", date: "Day", time: "Time (optional)", who: "Who",
      save: "Save", cancel: "Cancel", del: "Delete", free: "Nothing planned", person: "Person", name: "Name", addPerson: "+ Person", everyone: "Everyone" },
    ja: { today: "今週", add: "予定を追加", edit: "予定を編集", what: "内容", date: "日にち", time: "時刻（任意）", who: "担当",
      save: "保存", cancel: "キャンセル", del: "削除", free: "予定はありません", person: "メンバー", name: "名前", addPerson: "＋ メンバー", everyone: "全員" },
    ru: { today: "Эта неделя", add: "Новое дело", edit: "Изменить", what: "Что", date: "День", time: "Время (необязательно)", who: "Кто",
      save: "Сохранить", cancel: "Отмена", del: "Удалить", free: "Ничего не запланировано", person: "Участник", name: "Имя", addPerson: "+ Участник", everyone: "Все" },
  };
  const T = TEXT[space.lang] || TEXT.en;
  const locale = { en: "en-US", ja: "ja-JP", ru: "ru-RU" }[space.lang] || undefined;
  const COLORS = ["#8B5CF6", "#2F6FED", "#12A37F", "#F59E0B", "#EC4899", "#0EA5E9", "#E5162B", "#64748B"];
  const $ = (id) => document.getElementById(id);
  const iso = (d) => d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  const uid = (p) => p + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  let offset = 0, hidden = new Set(), editing = null, personColor = COLORS[1];

  document.documentElement.lang = space.lang;
  $("today").textContent = T.today;
  $("add-top").setAttribute("aria-label", T.add);
  [["f-title", "what"], ["f-date", "date"], ["f-time", "time"], ["f-person", "who"], ["e-save", "save"], ["e-cancel", "cancel"], ["e-delete", "del"],
    ["p-title", "person"], ["f-name", "name"], ["p-save", "save"], ["p-cancel", "cancel"]].forEach(([id, key]) => { $(id).textContent = T[key]; });

  function monday(off) {
    const d = new Date(); d.setHours(12, 0, 0, 0);
    d.setDate(d.getDate() - ((d.getDay() + 6) % 7) + off * 7);
    return d;
  }
  const people = () => (Array.isArray(space.data.people) ? space.data.people : []);
  const person = (id) => people().find((p) => p.id === id);

  function render() {
    const d = space.data;
    $("title").textContent = d.title || space.name;
    const start = monday(offset), end = new Date(start); end.setDate(start.getDate() + 6);
    $("range").textContent = start.toLocaleDateString(locale, { month: "short", day: "numeric" }) + " – " + end.toLocaleDateString(locale, { month: "short", day: "numeric" });
    const chips = $("people");
    chips.replaceChildren(...people().map((p) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "chip" + (hidden.has(p.id) ? " off" : "");
      b.style.setProperty("--c", p.color || COLORS[0]);
      const dot = document.createElement("i");
      b.append(dot, document.createTextNode(p.name));
      b.addEventListener("click", () => { hidden.has(p.id) ? hidden.delete(p.id) : hidden.add(p.id); render(); });
      return b;
    }));
    const addP = document.createElement("button");
    addP.type = "button"; addP.className = "chip add"; addP.textContent = T.addPerson;
    addP.addEventListener("click", openPerson);
    chips.append(addP);
    const today = iso(new Date());
    const events = (Array.isArray(d.events) ? d.events : []).filter((e) => !hidden.has(e.person));
    const days = $("days");
    days.replaceChildren();
    for (let i = 0; i < 7; i++) {
      const day = new Date(start); day.setDate(start.getDate() + i);
      const key = iso(day);
      const sec = document.createElement("article");
      sec.className = "day" + (key === today ? " today" : key < today ? " past" : "");
      const head = document.createElement("div");
      head.className = "day-head";
      const name = document.createElement("b");
      name.textContent = day.toLocaleDateString(locale, { weekday: "long" });
      const date = document.createElement("span");
      date.textContent = day.toLocaleDateString(locale, { month: "short", day: "numeric" });
      const plus = document.createElement("button");
      plus.type = "button"; plus.textContent = "+"; plus.setAttribute("aria-label", T.add);
      plus.addEventListener("click", () => openEvent(null, key));
      head.append(name, date, plus);
      sec.append(head);
      const list = document.createElement("ul");
      list.className = "events";
      const todays = events.filter((e) => e.date === key).sort((a, b) => String(a.time || "99").localeCompare(String(b.time || "99")));
      todays.forEach((e) => {
        const p = person(e.person);
        const li = document.createElement("li");
        li.className = "ev" + (e.done ? " done" : "");
        li.style.setProperty("--c", (p && p.color) || "var(--sl-accent)");
        const tick = document.createElement("button");
        tick.type = "button"; tick.className = "tick"; tick.textContent = e.done ? "✓" : "";
        tick.setAttribute("aria-label", e.title);
        tick.addEventListener("click", () => space.update({ op: "merge", path: "events", where: { id: e.id }, value: { done: !e.done } }));
        const main = document.createElement("button");
        main.type = "button"; main.className = "ev-main";
        const title = document.createElement("span");
        title.className = "ev-title"; title.textContent = e.title;
        const meta = document.createElement("span");
        meta.className = "ev-meta"; meta.textContent = [e.time, p && p.name].filter(Boolean).join(" · ");
        main.append(title, meta);
        main.addEventListener("click", () => openEvent(e));
        li.append(tick, main);
        list.append(li);
      });
      if (!todays.length) { const free = document.createElement("p"); free.className = "free"; free.textContent = T.free; sec.append(free); }
      else sec.append(list);
      days.append(sec);
    }
  }

  function openEvent(e, day) {
    editing = e;
    $("dialog-title").textContent = e ? T.edit : T.add;
    $("e-title").value = e ? e.title : "";
    $("e-date").value = e ? e.date : day || iso(new Date());
    $("e-time").value = e ? e.time || "" : "";
    const sel = $("e-person");
    sel.replaceChildren(...[{ id: "", name: T.everyone }].concat(people()).map((p) => { const o = document.createElement("option"); o.value = p.id; o.textContent = p.name; return o; }));
    sel.value = e ? e.person || "" : (people()[0] || {}).id || "";
    $("e-delete").hidden = !e;
    $("event-dialog").showModal();
    setTimeout(() => $("e-title").focus(), 50);
  }
  $("event-dialog").addEventListener("close", () => {
    const v = $("event-dialog").returnValue;
    if (v === "delete" && editing) space.update({ op: "remove", path: "events", where: { id: editing.id } });
    if (v !== "ok") return;
    const title = $("e-title").value.trim(), date = $("e-date").value, time = $("e-time").value;
    if (!title || !date) return;
    const fields = { title, date, time, when: (date + " " + (time || "")).trim(), person: $("e-person").value };
    if (editing) space.update({ op: "merge", path: "events", where: { id: editing.id }, value: fields });
    else space.update({ op: "append", path: "events", value: { id: uid("ev"), done: false, ...fields } });
  });

  function openPerson() {
    $("p-name").value = "";
    personColor = COLORS[people().length % COLORS.length];
    const sw = $("p-colors");
    sw.replaceChildren(...COLORS.map((c) => {
      const b = document.createElement("button");
      b.type = "button"; b.className = "swatch" + (c === personColor ? " on" : ""); b.style.setProperty("--c", c); b.setAttribute("aria-label", c);
      b.addEventListener("click", () => { personColor = c; sw.querySelectorAll(".swatch").forEach((x) => x.classList.toggle("on", x === b)); });
      return b;
    }));
    $("person-dialog").showModal();
  }
  $("person-dialog").addEventListener("close", () => {
    const name = $("p-name").value.trim();
    if ($("person-dialog").returnValue !== "ok" || !name) return;
    space.update({ op: "append", path: "people", value: { id: uid("p"), name, color: personColor } });
  });

  $("prev").addEventListener("click", () => { offset--; render(); });
  $("next").addEventListener("click", () => { offset++; render(); });
  $("today").addEventListener("click", () => { offset = 0; render(); });
  $("add-top").addEventListener("click", () => openEvent(null, offset ? iso(monday(offset)) : iso(new Date())));
  space.onChange(render);
  render();
})();
