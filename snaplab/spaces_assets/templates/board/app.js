/* Project board: cards in columns. Data: {title, currency, budget, columns: [{id, name}],
   cards: [{id, title, note, cost, col}]}. Uses window.space (SnapLab). */
(function () {
  "use strict";
  const space = window.space;
  const TEXT = {
    en: { add: "+ Add a card", new: "New card", edit: "Card", title: "Title", note: "Notes", cost: "Cost (optional)", save: "Save", cancel: "Cancel",
      del: "Delete", done: "{done} of {total} done", spent: "Cost {sum}", budget: "Budget", currency: "Currency sign", of: "{sum} of {budget}", move: "Move to", setBudget: "Set a budget" },
    ja: { add: "＋ カードを追加", new: "新しいカード", edit: "カード", title: "タイトル", note: "メモ", cost: "費用（任意）", save: "保存", cancel: "キャンセル",
      del: "削除", done: "{total}件のうち{done}件が完了", spent: "費用 {sum}", budget: "予算", currency: "通貨の記号", of: "予算 {budget} のうち {sum}", move: "移動先", setBudget: "予算を決める" },
    ru: { add: "+ Добавить карточку", new: "Новая карточка", edit: "Карточка", title: "Название", note: "Заметки", cost: "Стоимость (необязательно)", save: "Сохранить", cancel: "Отмена",
      del: "Удалить", done: "Готово {done} из {total}", spent: "Расходы {sum}", budget: "Бюджет", currency: "Знак валюты", of: "{sum} из {budget}", move: "Перенести в", setBudget: "Задать бюджет" },
  };
  const T = TEXT[space.lang] || TEXT.en;
  const tx = (key, vars) => String(T[key]).replace(/\{(\w+)\}/g, (_, k) => (vars && vars[k] !== undefined ? vars[k] : ""));
  const locale = { en: "en-US", ja: "ja-JP", ru: "ru-RU" }[space.lang] || undefined;
  const $ = (id) => document.getElementById(id);
  const money = (n) => (space.data.currency || "") + Number(n || 0).toLocaleString(locale, { maximumFractionDigits: 2 });
  const uid = () => "c" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
  let editing = null, moveTo = null;

  document.documentElement.lang = space.lang;
  [["f-title", "title"], ["f-note", "note"], ["f-cost", "cost"], ["c-save", "save"], ["c-cancel", "cancel"], ["c-delete", "del"],
    ["b-title", "budget"], ["f-budget", "budget"], ["f-currency", "currency"], ["b-save", "save"], ["b-cancel", "cancel"]].forEach(([id, key]) => { $(id).textContent = T[key]; });

  const columns = () => (Array.isArray(space.data.columns) && space.data.columns.length ? space.data.columns : [{ id: "todo", name: "To do" }]);
  const cards = () => (Array.isArray(space.data.cards) ? space.data.cards : []);

  function render() {
    const d = space.data, all = cards(), cols = columns();
    $("title").textContent = d.title || space.name;
    const last = cols[cols.length - 1].id;
    const done = all.filter((c) => c.col === last).length;
    $("bar-fill").style.width = (all.length ? Math.round(done / all.length * 100) : 0) + "%";
    $("bar").setAttribute("aria-label", tx("done", { done, total: all.length }));
    $("progress").textContent = tx("done", { done, total: all.length });
    const sum = all.reduce((s, c) => s + (Number(c.cost) || 0), 0);
    $("money").textContent = d.budget ? tx("of", { sum: money(sum), budget: money(d.budget) }) : sum ? tx("spent", { sum: money(sum) }) : tx("setBudget");
    const board = $("board"), scroll = board.scrollLeft;
    board.replaceChildren(...cols.map((col) => {
      const mine = all.filter((c) => c.col === col.id || (col === cols[0] && !cols.some((x) => x.id === c.col)));
      const sec = document.createElement("section");
      sec.className = "col" + (col.id === last && cols.length > 1 ? " done" : "");
      const head = document.createElement("div");
      head.className = "col-head";
      const name = document.createElement("b");
      name.textContent = col.name;
      const count = document.createElement("span");
      count.className = "count"; count.textContent = String(mine.length);
      head.append(name, count);
      sec.append(head);
      mine.forEach((c) => {
        const b = document.createElement("button");
        b.type = "button"; b.className = "card";
        const t = document.createElement("b"); t.textContent = c.title;
        b.append(t);
        if (c.note) { const n = document.createElement("span"); n.className = "note"; n.textContent = c.note; b.append(n); }
        if (Number(c.cost)) { const m = document.createElement("span"); m.className = "cost"; m.textContent = money(c.cost); b.append(m); }
        b.addEventListener("click", () => openCard(c));
        sec.append(b);
      });
      const quick = document.createElement("form");
      quick.className = "quick";
      const input = document.createElement("input");
      input.placeholder = T.add; input.maxLength = 100; input.setAttribute("aria-label", T.new);
      const go = document.createElement("button");
      go.type = "submit"; go.textContent = "+"; go.setAttribute("aria-label", T.new);
      quick.append(input, go);
      quick.addEventListener("submit", (ev) => {
        ev.preventDefault();
        const title = input.value.trim();
        if (!title) return;
        space.update({ op: "append", path: "cards", value: { id: uid(), title, note: "", cost: 0, col: col.id } });
        input.value = "";
      });
      sec.append(quick);
      return sec;
    }));
    board.scrollLeft = scroll;
  }

  function openCard(c) {
    editing = c; moveTo = c.col;
    $("d-title").textContent = T.edit;
    $("c-title").value = c.title || "";
    $("c-note").value = c.note || "";
    $("c-cost").value = Number(c.cost) ? c.cost : "";
    const move = $("c-move");
    const label = document.createElement("span");
    label.className = "muted"; label.textContent = T.move;
    move.replaceChildren(label, ...columns().map((col) => {
      const b = document.createElement("button");
      b.type = "button"; b.textContent = col.name; b.className = col.id === moveTo ? "on" : "";
      b.addEventListener("click", () => { moveTo = col.id; move.querySelectorAll("button").forEach((x) => x.classList.toggle("on", x === b)); });
      return b;
    }));
    $("card-dialog").showModal();
  }
  $("card-dialog").addEventListener("close", () => {
    const v = $("card-dialog").returnValue;
    if (!editing) return;
    if (v === "delete") space.update({ op: "remove", path: "cards", where: { id: editing.id } });
    else if (v === "ok" && $("c-title").value.trim())
      space.update({ op: "merge", path: "cards", where: { id: editing.id },
        value: { title: $("c-title").value.trim(), note: $("c-note").value.trim(), cost: Math.max(0, parseFloat($("c-cost").value) || 0), col: moveTo } });
    editing = null;
  });
  $("money").addEventListener("click", () => {
    $("b-budget").value = space.data.budget || "";
    $("b-currency").value = space.data.currency || "";
    $("budget-dialog").showModal();
  });
  $("budget-dialog").addEventListener("close", () => {
    if ($("budget-dialog").returnValue !== "ok") return;
    space.update([{ op: "set", path: "budget", value: Math.max(0, parseFloat($("b-budget").value) || 0) },
      { op: "set", path: "currency", value: $("b-currency").value.trim() }]);
  });
  space.onChange(render);
  render();
})();
