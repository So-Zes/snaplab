/* Savings tracker: a goal, the deposits (and withdrawals) and how far along it is.
   Data: {title, goal, currency, entries: [{id, amount, note, date}]}. Uses window.space (SnapLab). */
(function () {
  "use strict";
  const space = window.space;
  const TEXT = {
    en: { saved: "Saved", goal: "Goal", left: "Still to go", reached: "Goal reached", of: "of the goal", add: "Add", deposit: "Put in", withdraw: "Take out",
      amount: "Amount", note: "What for (optional)", history: "History", none: "Nothing saved yet. Add the first amount above.",
      edit: "Edit", editTitle: "Goal", name: "Name", goalField: "Goal amount", currency: "Currency sign", cancel: "Cancel", save: "Save",
      ask: "Ask {bot} for a saving tip", asking: "Asking…", entries: "{n} entries", remove: "Remove",
      prompt: "Look at the savings in this space (the goal, what is saved and the latest entries) and give me one short, practical tip to reach the goal sooner." },
    ja: { saved: "貯めた額", goal: "目標", left: "あと", reached: "目標に届きました", of: "目標まで", add: "記録する", deposit: "入れる", withdraw: "出す",
      amount: "金額", note: "メモ（任意）", history: "記録", none: "まだ記録がありません。上から最初の金額を入れてください。",
      edit: "編集", editTitle: "目標", name: "名前", goalField: "目標額", currency: "通貨の記号", cancel: "キャンセル", save: "保存",
      ask: "{bot}に節約のコツを聞く", asking: "聞いています…", entries: "{n}件", remove: "削除",
      prompt: "このスペースの貯金（目標、貯めた額、最近の記録）を見て、目標に早く届くための短くて実用的なコツを一つ教えてください。" },
    ru: { saved: "Накоплено", goal: "Цель", left: "Осталось", reached: "Цель достигнута", of: "от цели", add: "Добавить", deposit: "Внести", withdraw: "Снять",
      amount: "Сумма", note: "На что (необязательно)", history: "История", none: "Пока ничего не отложено. Добавьте первую сумму выше.",
      edit: "Изменить", editTitle: "Цель", name: "Название", goalField: "Сумма цели", currency: "Знак валюты", cancel: "Отмена", save: "Сохранить",
      ask: "Спросить у {bot} совет", asking: "Спрашиваю…", entries: "{n} записей", remove: "Удалить",
      prompt: "Посмотри на накопления в этом пространстве (цель, сколько накоплено, последние записи) и дай один короткий практичный совет, как быстрее дойти до цели." },
  };
  const T = TEXT[space.lang] || TEXT.en;
  const tx = (key, vars) => String(T[key] || TEXT.en[key] || key).replace(/\{(\w+)\}/g, (_, k) => (vars && vars[k] !== undefined ? vars[k] : ""));
  const $ = (id) => document.getElementById(id);
  const locale = { en: "en-US", ja: "ja-JP", ru: "ru-RU" }[space.lang] || undefined;
  const money = (n) => (space.data.currency || "") + Number(n || 0).toLocaleString(locale, { maximumFractionDigits: 2 });
  let sign = 1;

  document.documentElement.lang = space.lang;
  [["saved-label", "saved"], ["goal-label", "goal"], ["left-label", "left"], ["history-title", "history"], ["sign-in", "deposit"], ["sign-out", "withdraw"],
    ["add-btn", "add"], ["edit-goal", "edit"], ["goal-dialog-title", "editTitle"], ["name-field", "name"], ["goal-field", "goalField"],
    ["currency-field", "currency"], ["cancel", "cancel"], ["save", "save"]].forEach(([id, key]) => { $(id).textContent = tx(key); });
  $("amount").placeholder = tx("amount");
  $("note").placeholder = tx("note");
  $("ask").textContent = tx("ask", { bot: space.bot || "Bot" });
  if (!space.bot) $("ask").parentElement.hidden = true;

  function render() {
    const d = space.data;
    const entries = Array.isArray(d.entries) ? d.entries : [];
    const saved = entries.reduce((s, e) => s + (Number(e.amount) || 0), 0);
    const goal = Number(d.goal) || 0;
    const pct = goal > 0 ? Math.max(0, Math.min(100, Math.round(saved / goal * 100))) : 0;
    $("title").textContent = d.title || space.name;
    $("saved").textContent = money(saved);
    $("goal").textContent = money(goal);
    $("left").textContent = saved >= goal && goal > 0 ? tx("reached") : money(Math.max(0, goal - saved));
    $("pct").textContent = pct + "%";
    $("pct-label").textContent = tx("of");
    $("ring").style.setProperty("--p", pct * 3.6 + "deg");
    $("ring").setAttribute("aria-label", pct + "% " + tx("of"));
    $("count").textContent = entries.length ? tx("entries", { n: entries.length }) : "";
    const list = $("entries");
    list.replaceChildren();
    entries.slice().sort((a, b) => String(b.date || "").localeCompare(String(a.date || ""))).forEach((e) => {
      const li = document.createElement("li");
      const main = document.createElement("div");
      main.className = "entry-main";
      const title = document.createElement("b");
      title.textContent = e.note || (Number(e.amount) < 0 ? tx("withdraw") : tx("deposit"));
      const when = document.createElement("span");
      when.textContent = e.date ? new Date(e.date + "T12:00:00").toLocaleDateString(locale, { month: "short", day: "numeric", year: "numeric" }) : "";
      main.append(title, when);
      const amt = document.createElement("span");
      amt.className = "amount " + (Number(e.amount) < 0 ? "out" : "in");
      amt.textContent = (Number(e.amount) < 0 ? "−" : "+") + money(Math.abs(Number(e.amount) || 0));
      const del = document.createElement("button");
      del.type = "button"; del.className = "del"; del.textContent = "×";
      del.setAttribute("aria-label", tx("remove"));
      del.addEventListener("click", () => space.update({ op: "remove", path: "entries", where: { id: e.id } }));
      li.append(main, amt, del);
      list.append(li);
    });
    $("empty").textContent = entries.length ? "" : tx("none");
  }

  document.querySelectorAll(".seg-btn").forEach((b) => b.addEventListener("click", () => {
    sign = Number(b.dataset.sign);
    document.querySelectorAll(".seg-btn").forEach((x) => x.classList.toggle("on", x === b));
  }));
  $("add").addEventListener("submit", (ev) => {
    ev.preventDefault();
    const amount = Math.abs(parseFloat($("amount").value));
    if (!amount) { $("amount").focus(); return; }
    const today = new Date();
    const date = today.getFullYear() + "-" + String(today.getMonth() + 1).padStart(2, "0") + "-" + String(today.getDate()).padStart(2, "0");
    const id = "e" + Date.now().toString(36) + Math.random().toString(36).slice(2, 6);
    space.update({ op: "append", path: "entries", value: { id, amount: sign * amount, note: $("note").value.trim(), date } });
    $("amount").value = ""; $("note").value = "";
  });
  $("edit-goal").addEventListener("click", () => {
    $("goal-name").value = space.data.title || space.name;
    $("goal-input").value = space.data.goal || "";
    $("currency-input").value = space.data.currency || "";
    $("goal-dialog").showModal();
  });
  $("goal-dialog").addEventListener("close", () => {
    if ($("goal-dialog").returnValue !== "ok") return;
    space.update([{ op: "set", path: "title", value: $("goal-name").value.trim() },
      { op: "set", path: "goal", value: Math.max(0, parseFloat($("goal-input").value) || 0) },
      { op: "set", path: "currency", value: $("currency-input").value.trim() }]);
  });
  $("ask").addEventListener("click", async () => {
    const btn = $("ask"), out = $("answer");
    btn.disabled = true; btn.textContent = tx("asking");
    try {
      const reply = await space.ask(tx("prompt"));
      out.hidden = !reply; out.textContent = reply;
    } catch (e) { space.toast(e.message); }
    btn.disabled = false; btn.textContent = tx("ask", { bot: space.bot || "Bot" });
  });
  space.onChange(render);
  render();
})();
