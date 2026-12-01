/* SnapLab space API: put into every space's document by snaplab/spaces.py (frame_html), before the app's own code.
   The document runs in its own opaque origin (CSP sandbox) with no network, so it cannot reach SnapLab's pages,
   cookies or API. Everything goes through postMessage to the SnapLab page that shows it (web/spaces.js), which
   only reads and writes this one space's data and can ask this space's bot. See docs/spaces.md.

   window.space:
     data, rev                     the data object (kept current) and its revision
     update(ops)                   [{op: set|merge|append|remove|inc, path: "a.b.0", value, where: {field: value}}]
     set(data), patch(obj)         replace the whole data; merge into it (null removes a key)
     get()                         read it again from the PC
     onChange(fn(data, by))        after any change: this app, a bot, another phone
     ask(text)                     ask the space's bot (in its chat); resolves with the reply text
     setCard(card)                 the compact view on Home, the dashboard and phone widgets
     theme, onTheme(fn), lang, toast(text), openChat(), file(name), online, onOnline(fn) */
(function () {
  "use strict";
  var boot = window.__snaplabSpace || {};
  try { delete window.__snaplabSpace; } catch (e) { window.__snaplabSpace = undefined; }
  var host = window.parent;
  var root = document.documentElement;
  var seq = 0, pending = {}, changeFns = [], themeFns = [], onlineFns = [];

  function setTheme(theme) { root.setAttribute("data-theme", theme === "dark" ? "dark" : "light"); }
  setTheme(boot.theme);
  function safeCall(fn, a, b) { try { fn(a, b); } catch (e) { setTimeout(function () { throw e; }); } }
  function clone(v) { return v === undefined ? undefined : JSON.parse(JSON.stringify(v)); }

  function call(op, args) {
    return new Promise(function (resolve, reject) {
      if (!host || host === window) { reject(new Error("This space only runs inside SnapLab.")); return; }
      var id = ++seq;
      pending[id] = { resolve: resolve, reject: reject };
      host.postMessage({ snaplabSpace: 1, space: boot.id, id: id, op: op, args: args === undefined ? null : args }, "*");
    });
  }

  // ---- the same changes as spaces.apply_op on the PC, applied here at once so the app answers without waiting
  function parts(path) {
    if (path === undefined || path === null || path === "") return [];
    return (Array.isArray(path) ? path : String(path).split(".")).map(function (p) { return /^-?\d+$/.test(String(p)) ? Number(p) : String(p); });
  }
  function getPath(doc, path) {
    var cur = doc, ps = parts(path);
    for (var i = 0; i < ps.length; i++) {
      var p = ps[i];
      if (Array.isArray(cur) && typeof p === "number") cur = cur[p < 0 ? cur.length + p : p];
      else if (cur && typeof cur === "object" && !Array.isArray(cur)) cur = cur[String(p)];
      else return undefined;
      if (cur === undefined) return undefined;
    }
    return cur;
  }
  function mergePatch(target, patch) {
    if (!patch || typeof patch !== "object" || Array.isArray(patch)) return clone(patch);
    var out = target && typeof target === "object" && !Array.isArray(target) ? Object.assign({}, target) : {};
    Object.keys(patch).forEach(function (k) { if (patch[k] === null) delete out[k]; else out[k] = mergePatch(out[k], patch[k]); });
    return out;
  }
  function matches(item, where) {
    return !!item && typeof item === "object" && Object.keys(where).every(function (k) { return JSON.stringify(item[k]) === JSON.stringify(where[k]); });
  }
  function applyOp(doc, op) {
    var ps = parts(op.path), kind = op.op, value = op.value, where = op.where;
    if (where) {
      var lst = getPath(doc, ps);
      if (!Array.isArray(lst)) throw new Error("where needs a list at " + op.path);
      for (var i = lst.length - 1; i >= 0; i--) {
        if (!matches(lst[i], where)) continue;
        if (kind === "remove") lst.splice(i, 1);
        else if (kind === "set") lst[i] = clone(value);
        else if (kind === "merge") lst[i] = mergePatch(lst[i], value);
        else throw new Error(kind + " cannot be used with where");
      }
      return doc;
    }
    if (!ps.length) {
      if (kind === "set") return clone(value);
      if (kind === "merge") return mergePatch(doc, value);
      throw new Error(kind + " needs a path");
    }
    var cur = doc;
    for (var j = 0; j < ps.length - 1; j++) {
      var p = ps[j], next = ps[j + 1];
      if (Array.isArray(cur)) cur = cur[p < 0 ? cur.length + p : p];
      else {
        if (cur[p] === undefined || cur[p] === null) { if (kind === "remove") return doc; cur[p] = typeof next === "number" ? [] : {}; }
        cur = cur[p];
      }
      if (!cur || typeof cur !== "object") throw new Error("nothing at " + ps.slice(0, j + 1).join("."));
    }
    var last = ps[ps.length - 1];
    if (Array.isArray(cur) && typeof last === "number" && last < 0) last = cur.length + last;
    if (kind === "set") cur[last] = clone(value);
    else if (kind === "merge") cur[last] = mergePatch(cur[last], value);
    else if (kind === "remove") { if (Array.isArray(cur)) cur.splice(last, 1); else delete cur[last]; }
    else if (kind === "inc") cur[last] = (Number(cur[last]) || 0) + (value === undefined || value === null ? 1 : Number(value));
    else if (kind === "append") { if (cur[last] === undefined || cur[last] === null) cur[last] = []; if (!Array.isArray(cur[last])) throw new Error("append needs a list"); cur[last].push(clone(value)); }
    else throw new Error("op must be set, merge, append, remove or inc");
    return doc;
  }

  function setData(data, rev, by) {
    if (typeof rev === "number" && rev < space.rev) return;
    space.data = data && typeof data === "object" ? data : {};
    if (typeof rev === "number") space.rev = rev;
    changeFns.forEach(function (fn) { safeCall(fn, space.data, by || ""); });
  }
  function settle(result) {
    if (result && result.data) setData(result.data, result.rev, "you");
    return space.data;
  }
  function local(fn) {
    var before = clone(space.data);
    try { space.data = fn(clone(space.data)); } catch (e) { space.data = before; return Promise.reject(e); }
    changeFns.forEach(function (f) { safeCall(f, space.data, "you"); });
    return null;
  }

  var space = {
    id: boot.id, name: boot.name, icon: boot.icon, color: boot.color, version: boot.version, bot: boot.bot,
    lang: boot.lang || "en", theme: boot.theme === "dark" ? "dark" : "light",
    data: boot.data && typeof boot.data === "object" ? boot.data : {}, rev: boot.rev || 0, online: true,
    get: function () { return call("get").then(function (r) { setData(r.data, r.rev, r.by); return space.data; }); },
    update: function (ops) {
      ops = Array.isArray(ops) ? ops : [ops];
      var failed = local(function (d) { ops.forEach(function (op) { d = applyOp(d, op); }); return d; });
      return failed || call("update", { ops: ops }).then(settle);
    },
    set: function (data) {
      var failed = local(function () { return clone(data); });
      return failed || call("set", { data: data, base_rev: space.rev }).then(settle);
    },
    patch: function (obj) {
      var failed = local(function (d) { return mergePatch(d, obj); });
      return failed || call("patch", { patch: obj }).then(settle);
    },
    onChange: function (fn) { changeFns.push(fn); return function () { changeFns = changeFns.filter(function (f) { return f !== fn; }); }; },
    onTheme: function (fn) { themeFns.push(fn); return function () { themeFns = themeFns.filter(function (f) { return f !== fn; }); }; },
    onOnline: function (fn) { onlineFns.push(fn); return function () { onlineFns = onlineFns.filter(function (f) { return f !== fn; }); }; },
    ask: function (text) { return call("ask", { text: String(text || "") }).then(function (r) { return (r && r.text) || ""; }); },
    setCard: function (card) { return call("card", { card: card || null }); },
    toast: function (text) { call("toast", { text: String(text || "") }).catch(function () {}); },
    openChat: function () { call("chat").catch(function () {}); },
    file: function (name) { return (boot.files || {})[name]; },
  };

  window.addEventListener("message", function (e) {
    if (e.source !== host) return;
    var m = e.data;
    if (!m || m.snaplabSpace !== 1) return;
    if (m.reply) {
      var p = pending[m.reply];
      if (!p) return;
      delete pending[m.reply];
      if (m.ok) p.resolve(m.value);
      else { var err = new Error(m.error || "failed"); err.code = m.code || ""; p.reject(err); }
      return;
    }
    if (m.event === "data") setData(m.data, m.rev, m.by);
    else if (m.event === "theme") { space.theme = m.theme === "dark" ? "dark" : "light"; setTheme(space.theme); themeFns.forEach(function (fn) { safeCall(fn, space.theme); }); }
    else if (m.event === "safe") ["top", "bottom", "left", "right"].forEach(function (k) { root.style.setProperty("--sl-safe-" + k, (Number((m.safe || {})[k]) || 0) + "px"); });
    else if (m.event === "online") { space.online = !!m.online; onlineFns.forEach(function (fn) { safeCall(fn, space.online); }); }
  });
  window.space = space;
  window.snaplab = space;
  call("ready", { version: boot.version }).catch(function () {});
})();
