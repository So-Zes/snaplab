"""The bots' tools for Spaces (small apps the user opens in SnapLab): list_spaces, read_space, create_space,
update_space, delete_space. Mixed into tools.Toolbox. No card or approval by default: a space runs sandboxed
(spaces.py), and every change of its files is a version that can be restored.
"""
from __future__ import annotations

import json

from .agent import ToolResult, clip
from .dashboard import WidgetError
from .spaces import MISSING, SpaceError, Spaces

S = {"type": "string"}
OBJ = {"type": "object"}


def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


OPS = {"type": "array", "items": {"type": "object"},
       "description": "changes in order: {op: set|merge|append|remove|inc, path: \"entries\" or \"a.b.0\", value, where: {field: value}}"}
FILES = {"type": "object", "description": "file name -> full text (index.html required; style.css and app.js are put inline). "
                                          "In update_space, null deletes a file and files you leave out stay."}
TEMPLATE = {"type": "string", "description": "tracker (a goal and deposits), planner (a week of plans per person) or board "
                                              "(cards in columns with costs)"}
CARD = {"type": "object", "description": "the compact view on Home, the dashboard and phone widgets: a dashboard widget "
                                         "shape (stat, progress, list, note, table, bars) whose strings may use {{bindings}} "
                                         "to the data (read_space guide=true). null removes it."}

SPACE_TOOLS = [
    _fn("list_spaces", "List the spaces (small apps such as trackers, planners and boards that the user opens in SnapLab).", {}, []),
    _fn("read_space", "Read a space: its data, its files (or only their names), its versions and earlier data. "
        "guide=true returns how to write a space's app (the space API, the sandbox, card bindings); template=<name> "
        "returns a template's files.",
        {"space": S, "files": {"type": "boolean", "description": "include the full text of the files (default false: names only)"},
         "version": {"type": "integer", "description": "an earlier version's files"},
         "guide": {"type": "boolean"}, "template": TEMPLATE}, []),
    _fn("create_space", "Build a space: a small app the user opens full screen in SnapLab and keeps using (a savings "
        "tracker, a weekly family planner, a renovation board...). Start from a template (tracker, planner, board) for a "
        "polished result: its files are used unless you give your own, and you can change them later with update_space. "
        "The app runs sandboxed in its own origin (it may use https services) and reads and writes its data through the "
        "`space` object; the user and you "
        "share that data. Read read_space guide=true before writing your own files.",
        {"name": S, "template": TEMPLATE, "files": FILES,
         "data": {"type": "object", "description": "the starting data (default: the template's)"}, "card": CARD,
         "icon": {"type": "string", "description": "one emoji"}, "color": {"type": "string", "description": "#RRGGBB"},
         "description": S, "pin": {"type": "array", "items": {"type": "string", "enum": ["home", "dashboard"]}}},
        ["name"]),
    _fn("update_space", "Change a space: its app (files, card: a new version, the old one is kept), its data (ops, "
        "data, patch; the data before your change is kept), its name, icon, colour or pins. restore_version brings back "
        "an earlier version's files; restore_data brings back earlier data (read_space lists both).",
        {"space": S, "files": FILES, "card": CARD, "ops": OPS,
         "data": {"type": "object", "description": "replace the whole data"},
         "patch": {"type": "object", "description": "merge into the data (null removes a key)"},
         "name": S, "icon": S, "color": S, "description": S,
         "note": {"type": "string", "description": "what changed in this version (shown in the version list)"},
         "pin": {"type": "array", "items": {"type": "string", "enum": ["home", "dashboard"]},
                 "description": "where the space is pinned (replaces the current pins)"},
         "restore_version": {"type": "integer"}, "restore_data": {"type": "integer", "description": "a data rev from read_space"}},
        ["space"]),
    _fn("delete_space", "Delete a space (its folder is kept aside on the PC).", {"space": S}, ["space"]),
]
SPACE_TOOL_NAMES = {t["function"]["name"] for t in SPACE_TOOLS}

GUIDE = """How a space's app works
- Files: index.html (required), usually style.css and app.js. <link rel="stylesheet" href="style.css"> and
  <script src="app.js"></script> are put inline; other files (json, txt, md, csv, svg) are read with
  space.file(name) or used as <img src="x.svg">. Write plain classic scripts (no imports between files).
- Sandbox: the app has its own origin. It may load https scripts, styles, fonts and images and call https services
  with fetch (a public API, a map, a chart library from a CDN), unless the owner turned that off (config spaces.web
  false; then use data: URLs or inline SVG). It cannot reach SnapLab itself, and has no localStorage and no cookies:
  keep every state in space.data. Forms, <dialog>, alert/confirm and links that open in a new tab work.
- window.space (ready before your code runs):
  space.data / space.rev: the data object, kept current.
  space.update([{op, path, value, where}]): op set | merge | append | remove | inc; path "goal", "entries",
    "items.0.done" ("" = the whole data); where {id: "x"} picks list items (set, merge, remove). Applied at once on
    the phone, then saved; changes from several phones and bots all apply. Returns a promise of the new data.
  space.set(obj) replaces the whole data; space.patch(obj) merges (null removes a key).
  space.onChange(fn(data, by)): after every change, also by a bot or another phone. Render from space.data in it.
  space.ask(text): sends text to your chat as a message from this space; resolves with your reply text.
  space.setCard(card): sets the compact card (usually not needed: use bindings, below).
  space.lang ("en", "ja", "ru"), space.theme ("light"/"dark") and space.onTheme(fn), space.toast(text),
  space.openChat(), space.name, space.bot, space.online and space.onOnline(fn).
- Look: CSS variables --sl-bg --sl-surface --sl-surface-2 --sl-ink --sl-ink-2 --sl-muted --sl-line --sl-accent
  --sl-accent-soft --sl-good --sl-warn --sl-bad --sl-radius --sl-font follow SnapLab's light/dark theme; pad the
  bottom with var(--sl-safe-bottom). Design for a phone first (16px inputs, big touch targets), then wider screens.
- Card (compact view on Home, the dashboard and phone home-screen widgets): a dashboard widget shape
  stat{value, unit?, note?} | progress{value 0-100, note?} | list{items} | note{text} | table{columns, rows} |
  bars{items, unit?}, plus title. Strings can read the data, so the card stays current whoever changes it:
  {{path}}, {{count:list}}, {{count:list|field=value}}, {{sum:list|field}}, {{min:...}}, {{max:...}}, {{avg:...}},
  {{pct:A,B}} (A/B in percent, A and B are bindings without braces). A list's items, a table's rows or bars from data:
  "items": {"from": "events", "where": {"done": false}, "from_today": "date", "sort": "date,time" (or "-amount"),
  "limit": 5, "text": "{{title}}", "meta": "{{date}}", "done": "done"}; "rows": {"from": "x", "cells": ["{{a}}", "{{b}}"]};
  bars: "items": {"from": "x", "label": "{{name}}", "value": "amount"}.
- Templates (read_space template=<name> shows their files): tracker (goal and deposits), planner (week of events per
  person), board (cards in columns with costs). Start from one and change what the user asked for."""


class SpaceTools:
    """Mixed into tools.Toolbox (self.app, self.bot, self.room)."""

    def _spaces(self) -> Spaces:
        return self.app.spaces

    def _space_ref(self, meta: dict) -> dict:
        return {"detail": f"{meta.get('icon') or ''} {meta.get('name')}".strip(), "ref": f"#/space/{meta['id']}"}

    def t_list_spaces(self) -> ToolResult:
        views = self._spaces().list_view()
        if not views:
            return ToolResult("No spaces yet. create_space builds one (templates: tracker, planner, board).")
        rows = [{k: v.get(k) for k in ("id", "name", "icon", "template", "version", "rev", "pins", "updated")} for v in views]
        return ToolResult(json.dumps(rows, ensure_ascii=False), chip={"detail": f"{len(rows)}"})

    def t_read_space(self, space: str = "", files: bool = False, version: int | None = None, guide: bool = False,
                     template: str = "") -> ToolResult:
        if guide:
            return ToolResult(GUIDE, chip={"detail": "guide"})
        if template:
            t = Spaces.template(template)
            return ToolResult(json.dumps({"template": template, "files": t["files"], "data": t.get("data"),
                                          "card": t.get("card")}, ensure_ascii=False), chip={"detail": template})
        if not space:
            raise ValueError("give space (its id), or guide=true, or template=<name>")
        sp = self._spaces()
        meta = sp.find(space)
        detail = sp.detail(meta["id"])
        all_files = sp.files(meta["id"], version)
        out = {"space": detail["space"], "card": detail["card_raw"], "data": detail["data"], "rev": detail["rev"],
               "versions": detail["versions"][:20], "earlier_data": detail["data_history"][:20],
               "files": all_files if files else {k: f"{len(v)} characters" for k, v in all_files.items()}}
        return ToolResult(json.dumps(out, ensure_ascii=False), chip=self._space_ref(meta))

    def t_create_space(self, name: str, template: str = "", files: dict | None = None, data: dict | None = None,
                       card=MISSING, icon: str = "", color: str = "", description: str = "", pin: list | None = None) -> ToolResult:
        sp = self._spaces()
        try:
            meta = sp.create(name=name, by=self.bot["name"], bot=self.bot["id"], template=template or "", files=files,
                             data=data, card=card, icon=icon, color=color, description=description, pins=pin or [],
                             lang=self.app.lang)
        except (SpaceError, WidgetError) as e:
            return ToolResult(f"Error: {e}. Fix it and call create_space again.", chip={"status": "error", "detail": clip(str(e), 120)})
        view = sp.view(meta)
        note = f" The card could not be filled: {view['card_error']}" if view.get("card_error") else ""
        return ToolResult(json.dumps({"ok": True, "space": meta["id"], "name": meta["name"], "version": 1,
                                      "open": f"#/space/{meta['id']}"}, ensure_ascii=False)
                          + " The user finds it under Spaces." + note, chip=self._space_ref(meta))

    def t_update_space(self, space: str, files: dict | None = None, card=MISSING, ops: list | None = None,
                       data: dict | None = None, patch: dict | None = None, name: str | None = None, icon: str | None = None,
                       color: str | None = None, description: str | None = None, note: str = "", pin: list | None = None,
                       restore_version: int | None = None, restore_data: int | None = None) -> ToolResult:
        sp = self._spaces()
        meta = sp.find(space)
        sid, who = meta["id"], self.bot["name"]
        done = []
        try:
            if restore_version is not None:
                meta = sp.restore(sid, int(restore_version), by=who)
                done.append(f"restored version {int(restore_version)} as version {meta['version']}")
            if restore_data is not None:
                _, rev = sp.restore_data(sid, int(restore_data), by=who)
                done.append(f"restored the data of rev {int(restore_data)} (now rev {rev})")
            if data is not None or patch is not None or ops:
                kwargs = {"ops": ops, "patch": patch, "snapshot": True, "reason": f"before {who} changed it"}
                if data is not None:
                    kwargs["set_"] = data
                new, rev = sp.write_data(sid, by=who, **kwargs)
                done.append(f"data saved (rev {rev})")
            if files is not None or card is not MISSING or any(v is not None for v in (name, icon, color, description)):
                before = meta.get("version")
                meta = sp.update(sid, by=who, files=files, card=card, name=name, icon=icon, color=color,
                                 description=description, note=note)
                if meta.get("version") != before:
                    done.append(f"version {meta['version']}")
                else:
                    done.append("details saved")
            if pin is not None:
                meta = sp.set_pins(sid, home="home" in pin, dashboard="dashboard" in pin)
                done.append("pins: " + (", ".join(pin) or "none"))
        except (SpaceError, WidgetError) as e:
            return ToolResult(f"Error: {e}. Nothing after the error was changed{' (done before it: ' + '; '.join(done) + ')' if done else ''}. "
                              "Fix it and call update_space again.", chip={"status": "error", "detail": clip(str(e), 120)})
        if not done:
            raise ValueError("nothing to change: give files, card, ops, data, patch, name, icon, color, pin or a restore")
        view = sp.view(sp.need(sid))
        warn = f" The card could not be filled from the data: {view['card_error']}" if view.get("card_error") else ""
        return ToolResult(json.dumps({"ok": True, "space": sid, "done": done}, ensure_ascii=False) + warn,
                          chip=self._space_ref(meta))

    def t_delete_space(self, space: str) -> ToolResult:
        meta = self._spaces().find(space)
        self._spaces().delete(meta["id"], by=self.bot["name"])
        return ToolResult(json.dumps({"ok": True, "deleted": meta["id"], "name": meta.get("name")}, ensure_ascii=False),
                          chip={"detail": meta.get("name") or meta["id"]})
