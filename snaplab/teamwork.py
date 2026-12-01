"""Teamwork: every bot's open work in one view, handing work to another bot, and "what are you doing / what can you
access?".

- Work items: one list of the open work in SnapLab, made by providers. Built in: SnapCode sessions (running, waiting,
  failed, ready for review), scheduled tasks and wake-ups, projects (owner and shares), and question cards waiting for
  the user. Another feature adds its own kind with register(kind, collect, reassign) (see docs/extending.md), and
  it then shows in team_overview, the Now card and the Team work screen, and can be handed over.
- team_overview: each bot with what it is replying to right now and its work items. Meant for the lead bot, which
  has full authority; like every tool it is every bot's (So's decision: every bot has every permission).
- hand_off: give a work item to another bot ("this is yours now", with a note). A session's follow-up (its result
  card and the bot that reports and continues it), a task's bot and chat, a project's owner. The receiving bot is
  woken in its chat with the note and what it needs to carry on; the handoff is written into the rooms involved and
  data/handoffs.jsonl. The user does the same on the Team work screen.
- status: a bot's live state (the reply it is writing, its sessions with progress, tasks and wake-ups, waiting
  cards, handoffs), its tools, MCP servers and permissions. The tool my_status answers "what are you doing / what
  can you access?" from it, and the bot's screen shows it as "Now".
"""
from __future__ import annotations

import json

from .agent import ToolResult
from .store import new_id, now_iso

OPEN_SESSION = ("running", "queued", "waiting", "failed", "review", "stopped")
PROVIDERS: dict[str, dict] = {}


def register(kind: str, collect, reassign=None) -> None:
    """Add a kind of work item. collect(app) -> [{id: "<kind>:<id>", kind, title, owner (bot id or None), status,
    room?, detail?, ref?, since?}]. reassign(app, item, to_bot) -> (room id where the new owner hears about it, a few
    lines of context for it); without reassign the kind is shown but cannot be handed over."""
    PROVIDERS[kind] = {"collect": collect, "reassign": reassign}


def _bot_owner(s: dict) -> str | None:
    for k in ("bot", "started_by"):
        v = s.get(k)
        if isinstance(v, str) and v.startswith("b-"):
            return v
    return None


# ------------------------------------------------------------------ built-in providers

def _sessions(app) -> list[dict]:
    out = []
    names = {p["id"]: p["name"] for p in app.store.projects()}
    for s in app.store.sessions():
        if s.get("status") not in OPEN_SESSION or s.get("merged"):
            continue
        pl = s.get("plan") or {}
        detail = f"project {names.get(s.get('project'), s.get('project'))}"
        if pl.get("total"):
            detail += f", step {pl.get('done', 0)}/{pl['total']}" + (f": {pl['now']}" if pl.get("now") else "")
        out.append({"id": "session:" + s["id"], "kind": "session", "title": s.get("title") or s["id"],
                    "owner": _bot_owner(s), "status": s.get("status"), "room": s.get("room"), "detail": detail,
                    "ref": f"#/session/{s['id']}", "since": s.get("updated") or s.get("created"),
                    "ui": {"project": names.get(s.get("project"), s.get("project")),
                           "plan": {k: pl.get(k) for k in ("done", "total", "now")} if pl.get("total") else None}})
    return out


def _session_reassign(app, item, to):
    st, sid = app.store, item["id"].split(":", 1)[1]
    with app.sessions.lock:
        s = st.session(sid)
        if not s:
            raise LookupError(f"no session {sid}")
        room = st.room(s.get("room") or "")
        if not room or to["id"] not in (room.get("bots") or []):
            room = st.ensure_dm(to)
        prev = {k: s.get(k) for k in ("bot", "started_by", "room")}
        s.update(bot=to["id"], started_by=to["id"], room=room["id"])
        s["handoffs"] = list(s.get("handoffs") or []) + [{"at": now_iso(), "from": prev, "to": to["id"]}]
        st.save_session(s)
    app.bus.publish("session.updated", {"session": app.sessions.summary(s)})
    p = st.project(s.get("project") or "") or {}
    r = s.get("result") or {}
    lines = [f"SnapCode session {sid} \"{s.get('title') or sid}\" in project {p.get('name', '?')} ({s.get('project')}), "
             f"status {s.get('status')}, {int(s.get('turns') or 0)} turn(s).",
             "Its result cards now come to you here; send_to_session continues it, get_session shows where it is."]
    if s.get("goal"):
        lines.append("Original task: " + " ".join(str(s["goal"]).split())[:600])
    if r.get("summary"):
        lines.append("Last result: " + " ".join(str(r["summary"]).split())[:600])
    elif s.get("error"):
        lines.append("Last error: " + str(s["error"])[:300])
    return room["id"], "\n".join(lines), prev.get("room")


def _tasks(app) -> list[dict]:
    from .tasks import describe
    out = []
    for t in app.tasks.all():
        if t.get("status") not in ("active", "paused"):
            continue
        once = (t.get("schedule") or {}).get("kind") == "once"
        out.append({"id": "task:" + t["id"], "kind": "wakeup" if once else "task", "title": t.get("title") or t["id"],
                    "owner": t.get("bot"), "status": t.get("status"), "room": t.get("room"),
                    "detail": describe(t["schedule"]) + (f", next {t['next_run']}" if t.get("next_run") else "")
                    + (f", skill {t['skill']}" if t.get("skill") else ""),
                    "ref": "#/dashboard", "since": t.get("created"),
                    "ui": {"schedule": t["schedule"], "next_run": t.get("next_run"), "skill": t.get("skill")}})
    return out


def _task_reassign(app, item, to):
    from .tasks import describe
    st, tid = app.store, item["id"].split(":", 1)[1]
    with app.tasks.lock:
        tasks = app.tasks.all()
        t = next((x for x in tasks if x["id"] == tid), None)
        if not t:
            raise LookupError(f"no task {tid}")
        room = st.room(t.get("room") or "")
        if not room or to["id"] not in (room.get("bots") or []):
            room = st.ensure_dm(to)
        prev_room = t.get("room")
        t["handoffs"] = list(t.get("handoffs") or []) + [{"at": now_iso(), "from": t.get("bot"), "to": to["id"]}]
        t.update(bot=to["id"], room=room["id"])
        app.tasks._save_all(tasks)
    app.tasks._publish()
    lines = [f"Scheduled task {tid} \"{t.get('title')}\" ({describe(t['schedule'])}), status {t.get('status')}: its runs "
             "now come to you here. stop_task pauses, resumes or deletes it.",
             "What each run does: " + " ".join(str(t.get("prompt") or "").split())[:800]]
    return room["id"], "\n".join(lines), prev_room


def _projects(app) -> list[dict]:
    out = []
    for p in app.store.projects():
        shared = [b for b in p.get("shared_with") or []]
        out.append({"id": "project:" + p["id"], "kind": "project", "title": p["name"], "owner": p.get("bot"),
                    "status": "owner", "detail": (p.get("description") or "")[:160]
                    + (f" (shared with {', '.join(shared)})" if shared else ""),
                    "ref": f"#/project/{p['id']}", "since": p.get("created"),
                    "ui": {"description": (p.get("description") or "")[:160], "shared": shared}})
    return out


def _project_reassign(app, item, to):
    pid = item["id"].split(":", 1)[1]
    p = app.store.project(pid)
    if not p:
        raise LookupError(f"no project {pid}")
    app.set_owner(pid, to["id"], quiet=True)
    room = app.store.ensure_dm(to)
    brief = (app.read_brief(pid) or "").strip()
    open_ = [s for s in app.store.sessions(pid) if s.get("status") in OPEN_SESSION]
    lines = [f"Project {p['name']} ({pid}) is now yours: its BRIEF is in your context from your next turn."]
    if brief:
        lines.append("BRIEF (start): " + " ".join(brief.split())[:900])
    if open_:
        lines.append("Open SnapCode sessions: " + ", ".join(f"{s['id']} \"{(s.get('title') or '')[:50]}\" ({s['status']})"
                                                         for s in open_[:6]))
    return room["id"], "\n".join(lines), None


def _cards(app) -> list[dict]:
    return [{"id": "card:" + q["id"], "kind": "card", "title": q.get("question", "")[:120], "owner": q.get("bot"),
             "status": "waiting for the user", "room": q.get("room"), "detail": q.get("kind"),
             "ref": f"#/room/{q.get('room')}", "since": q.get("created"), "ui": {}}
            for q in app.store.questions() if q.get("status") == "open"]


register("session", _sessions, _session_reassign)
register("task", _tasks, _task_reassign)
register("project", _projects, _project_reassign)
register("card", _cards)            # the user answers a card; it moves with nothing


# ------------------------------------------------------------------ views

def items(app, owner: str | None = None) -> list[dict]:
    out = []
    for kind, prov in list(PROVIDERS.items()):
        try:
            got = prov["collect"](app) or []
        except Exception as e:  # noqa: BLE001 - one broken provider must not hide the rest
            app.log(f"work items {kind}: {e!r}")
            continue
        for it in got:
            it = dict(it)
            it.setdefault("kind", kind)
            it["provider"] = kind
            it["can_hand_off"] = bool(prov.get("reassign"))
            if owner is None or it.get("owner") == owner:
                out.append(it)
    return out


def replying(app, bot_id: str) -> list[dict]:
    """The replies this bot is writing right now (chat.py: active_bots and the live messages)."""
    chat, st = app.chat, app.store
    out = []
    for room_id, b in list(chat.active_bots.items()):
        if b != bot_id or room_id not in chat.cancel:
            continue
        room = st.room(room_id) or {}
        live = next((m for m in list(chat.live.values()) if m.get("room") == room_id and m.get("bot") == bot_id), None)
        row = {"room": room_id, "room_name": room.get("name"), "kind": room.get("kind")}
        if live:
            row.update(started=live.get("ts"), chars=len(live.get("text") or ""),
                       tools=[{"name": c.get("name"), "label": c.get("label"), "status": c.get("status")}
                              for c in live.get("tools") or []][-6:])
        out.append(row)
    return out


def overview(app, bot_ref: str = "") -> dict:
    st = app.store
    all_items = items(app)
    bots = st.bots()
    if bot_ref:
        b = st.bot(bot_ref) or st.bot_by_name(bot_ref)
        if not b:
            raise LookupError(f"no bot {bot_ref!r}")
        bots = [b]
    rows = []
    for b in bots:
        rows.append({"id": b["id"], "name": b["name"], "lead": bool(b.get("orchestrator")),
                     "role": b.get("role") or ("lead" if b.get("orchestrator") else ""),
                     "replying_in": [r.get("room_name") or r["room"] for r in replying(app, b["id"])],
                     "items": [i for i in all_items if i.get("owner") == b["id"]]})
    known = {b["id"] for b in st.bots()}
    return {"bots": rows, "unowned": [] if bot_ref else [i for i in all_items if i.get("owner") not in known],
            "recent_handoffs": recent_handoffs(app, 8)}


def recent_handoffs(app, n: int = 10, bot_id: str | None = None) -> list[dict]:
    rows = app.store.read_jsonl("handoffs.jsonl", 400)
    if bot_id:
        rows = [r for r in rows if bot_id in (r.get("to"), r.get("from_owner"), r.get("by_bot"))]
    return rows[-n:][::-1]


def find_item(app, ref: str) -> dict:
    ref = str(ref or "").strip()
    if not ref:
        raise ValueError("name the work item: session:s-..., task:t-..., project:p-... (team_overview lists them)")
    prefixes = {"s": "session", "t": "task", "p": "project", "q": "card"}
    if ":" not in ref and len(ref) > 2 and ref[1] == "-" and ref[0] in prefixes:
        ref = prefixes[ref[0]] + ":" + ref
    all_items = items(app)
    it = next((i for i in all_items if i["id"] == ref), None)
    if it is None and ":" not in ref:
        p = app.store.project(ref)            # a project by name or id
        it = next((i for i in all_items if p and i["id"] == "project:" + p["id"]), None)
    if it is None:
        sid = ref.split(":", 1)[-1]
        s = app.store.session(sid) if ref.startswith("session:") else None
        if s:            # a finished session can still get a new follow-up owner
            it = {"id": "session:" + s["id"], "kind": "session", "title": s.get("title") or s["id"],
                  "owner": _bot_owner(s), "status": s.get("status"), "room": s.get("room"), "provider": "session",
                  "can_hand_off": True}
    if it is None:
        raise LookupError(f"no such open work item {ref!r}; team_overview lists them")
    return it


def handoff(app, item_ref: str, to_ref: str, *, note: str = "", actor: dict | None = None,
            source_room: str | None = None, origin: str | None = None) -> dict:
    """Give a work item to another bot. actor: the bot that does it (None: the user)."""
    st = app.store
    to = st.bot(str(to_ref or "")) or st.bot_by_name(str(to_ref or ""))
    if not to:
        raise LookupError(f"no bot {to_ref!r}; list_bots shows them")
    it = find_item(app, item_ref)
    prov = PROVIDERS.get(it.get("provider") or it["kind"]) or {}
    if not prov.get("reassign"):
        raise ValueError(f"a {it['kind']} cannot be handed over" + (" (the user answers it)" if it["kind"] == "card" else ""))
    if it.get("owner") == to["id"]:
        raise ValueError(f"{it['title']} is already {to['name']}'s")
    note = " ".join(str(note or "").split())[:1200]
    if app.redactor.contains_private(note):
        note = app.redactor.clean(note)
    by_name = actor["name"] if actor else "you"
    room_id, context, old_room = prov["reassign"](app, it, to)
    who = actor["name"] if actor else app.who("you")
    prev = st.bot(it.get("owner") or "") or {}
    vars = {"who": who, "kind": "@teamwork.kind." + it["kind"], "title": it["title"][:120], "to": to["name"]}
    vars.update({k: " " + vars[k] for k in ("title",) if vars[k].startswith("@")})
    rec = {"id": new_id("h"), "at": now_iso(), "item": it["id"],
           "kind": it["kind"], "title": it["title"], "from_owner": it.get("owner"), "to": to["id"],
           "by": "user" if actor is None else actor["id"], "by_bot": actor["id"] if actor else None, "note": note,
           "room": room_id}
    st.append_jsonl("handoffs.jsonl", rec)
    # The receiving bot: woken in the chat where the work now reports, with the note and what it needs.
    intro = app.t("teamwork.handoff.received", **{**vars, "kind": app.t("teamwork.kind." + it["kind"])})
    was = f" (it was {prev['name']}'s)" if prev.get("name") else ""
    body = (intro + (f"\nNote from {who if actor else 'the user'}: {note}" if note else "") + "\n\n" + context
            + f"\n\nThis is yours now{was}: carry it on. Say in a line or two what you will do, then do it.")
    m = st.add_message(room_id, {"role": "system", "text": app.guard.clean(body), "key": "teamwork.handoff.received",
                                 "vars": vars, "handoff": it["id"], **({"note": app.guard.clean(note)} if note else {})})
    app.bus.publish("message.new", {"room": room_id, "message": m})
    app.bus.publish("room.updated", {"room": st.room(room_id)})
    # The other rooms involved see the handoff as a line.
    for rid in dict.fromkeys(x for x in (source_room, old_room) if x and x != room_id):
        r = st.room(rid)
        if not r:
            continue
        line = app.t("teamwork.handoff.sent", **{**vars, "kind": app.t("teamwork.kind." + it["kind"])})
        n = st.add_message(rid, {"role": "system", "text": app.guard.clean(line + (f"\n{note}" if note else "")),
                                 "key": "teamwork.handoff.sent", "vars": vars, "handoff": it["id"], "linked_room": room_id,
                                 **({"note": app.guard.clean(note)} if note else {})}, touch_room=False)
        app.bus.publish("message.new", {"room": rid, "message": n})
    app.act("handoff", "act.teamwork.handoff", ref=to["id"], **{k: v for k, v in vars.items() if k != "kind"})
    st.event("teamwork.handoff", actor=by_name if actor is None else actor["id"], where=it["id"],
             data={"to": to["id"], "from": it.get("owner")})
    app.bus.publish("teamwork.updated", {})
    if origin:
        if source_room:
            app.chat.dialogue.register(origin, source_room)
        app.chat.dialogue.register(origin, room_id)
    app.chat._enqueue(room_id, to["id"], origin or m["id"], 2 if origin else 1)
    return {"handed_off": True, "item": it["id"], "title": it["title"], "to": to["name"], "room": room_id,
            "note": "the bot was woken in its chat with your note and the context"}


def status(app, bot: dict, toolbox=None) -> dict:
    """What a bot is doing now and what it can use (my_status, the Now card on its screen)."""
    from .tasks import describe
    from . import tools as tools_mod
    from .archive import Scope
    st = app.store
    b = st.bot(bot["id"]) or bot
    mine = items(app, b["id"])
    sessions = []
    for it in mine:
        if it["kind"] != "session":
            continue
        s = st.session(it["id"].split(":", 1)[1]) or {}
        row = {"id": s.get("id"), "title": s.get("title"), "status": s.get("status"), "project": s.get("project")}
        if s.get("status") in ("running", "queued"):
            pr = tools_mod.progress(app, s)
            row.update({k: pr[k] for k in ("running_for_s", "idle_s", "step", "doing") if pr.get(k) is not None})
        sessions.append(row)
    tasks = [{"id": t["id"], "title": t.get("title"), "kind": "wake-up" if t["schedule"]["kind"] == "once" else "task",
              "when": describe(t["schedule"]), "next_run": t.get("next_run"), "status": t.get("status"),
              **({"skill": t["skill"]} if t.get("skill") else {}), "ui": {"schedule": t["schedule"]}}
             for t in app.tasks.for_bot(b["id"]) if t.get("status") in ("active", "paused")]
    cards = [{"id": q["id"], "question": q.get("question"), "room": q.get("room"), "since": q.get("created")}
             for q in st.questions() if q.get("status") == "open" and q.get("bot") == b["id"]]
    projects = [{"id": p["id"], "name": p["name"], "as": "owner" if p.get("bot") == b["id"] else "shared"}
                for p in st.projects() if p.get("bot") == b["id"] or b["id"] in (p.get("shared_with") or [])]
    other = [{k: it.get(k) for k in ("id", "kind", "title", "status", "detail", "ref", "ui")} for it in mine
             if it["kind"] not in ("session", "task", "wakeup", "project", "card")]
    box = toolbox or tools_mod.Toolbox(app, b)
    names = [t["function"]["name"] for t in box.schemas()]
    plugins = getattr(app, "plugin_tools", None) or {}
    from .mcp_client import servers
    mcp = [{"server": n, "label": info["label"], "tools": len(info["tools"])}
           for n, info in servers({k: v for k, v in plugins.items() if k in names}).items()]
    errors = getattr(app, "mcp_errors", {}) or {}
    cards_on = sorted(k for k in tools_mod.DEFAULT_APPROVALS
                      if tools_mod.approval_policy(app.cfg, k) != "never")
    try:
        model = app.models.spec(b.get("model"), "chat").get("label")
    except Exception:  # noqa: BLE001
        model = b.get("model")
    lib = getattr(app, "skills", None)
    scope = Scope.for_bot(app, b)
    return {
        "bot": {"id": b["id"], "name": b["name"], "lead": bool(b.get("orchestrator")), "role": b.get("role") or "",
                "model": model},
        "now": {"replying": replying(app, b["id"]), "sessions": sessions, "tasks": tasks, "waiting_cards": cards,
                "other_work": other, "handoffs": recent_handoffs(app, 5, b["id"])},
        "projects": projects,
        "access": {
            "tools": names,
            "mcp_servers": mcp,
            "mcp_errors": sorted(errors) if errors else [],
            "skills": {"library": len(lib.names()) if lib else 0, "pinned": lib.pinned(b["id"]) if lib else []},
            "recall": "everything in SnapLab's record" if scope.everything else
                      "its own records, the rooms it is in, every project, and notes shared with all bots",
            "permissions": ("Every bot in SnapLab has every tool: it may read and manage every project, start and "
                            "continue SnapCode, schedule tasks, write memory and skills, message other bots, and hand "
                            "over or reassign any work item. "
                            + ("This bot is the lead bot (full authority). " if b.get("orchestrator") else "")
                            + ("Actions that wait for the user's OK on a card: " + ", ".join(cards_on) + "."
                               if cards_on else "No action waits for the user's OK (config approvals is empty).")),
        },
    }


def lean(view):
    """A view for a bot: without the "ui" parts (raw schedules, numbers) the screens use to say it in the user's
    language; the English "detail" and "when" say the same to a model."""
    if isinstance(view, dict):
        return {k: lean(v) for k, v in view.items() if k != "ui"}
    if isinstance(view, list):
        return [lean(v) for v in view]
    return view


# ------------------------------------------------------------------ bot tools

def _fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


_S = {"type": "string"}
WORK_TOOLS = [
    _fn("team_overview", "Every bot's current status and open work: what it is replying to now, its running and "
        "waiting SnapCode sessions, scheduled tasks and wake-ups, projects it looks after, cards waiting for the user, "
        "and recent handoffs. For the lead bot's oversight; bot narrows it to one bot.", {"bot": _S}, []),
    _fn("hand_off", "Hand a work item to another bot: \"this is yours now\". item: session:s-..., task:t-..., "
        "project:p-... (team_overview lists them). The other bot becomes the owner (a session's result cards and "
        "follow-ups go to it, a task runs in its chat, a project is its), is woken with your note and the context, and "
        "the rooms involved see the handoff. The lead bot reassigns any bot's work this way.",
        {"item": _S, "to": _S, "note": {"type": "string", "description": "what the other bot needs to know"}},
        ["item", "to"]),
    _fn("my_status", "Your live status and access: the reply you are writing, your SnapCode sessions with progress, "
        "scheduled tasks and wake-ups, cards waiting for the user, handoffs, your tools, MCP servers and permissions. "
        "Use it to answer \"what are you doing?\" or \"what can you access?\" accurately.", {}, []),
]


class WorkTools:
    """The teamwork tools of tools.Toolbox (mixed in)."""

    def t_team_overview(self, bot: str = "") -> ToolResult:
        view = overview(self.app, bot)
        return ToolResult(json.dumps(lean(view), ensure_ascii=False), chip={"detail": f"{len(view['bots'])} bots"})

    def t_hand_off(self, item: str, to: str, note: str = "") -> ToolResult:
        out = handoff(self.app, item, to, note=note, actor=self.bot, source_room=(self.room or {}).get("id"),
                      origin=self.origin)
        return ToolResult(json.dumps(out, ensure_ascii=False), chip={"detail": f"{out['title'][:40]} → {out['to']}",
                                                                     "ref": f"#/room/{out['room']}"})

    def t_my_status(self) -> ToolResult:
        view = status(self.app, self.bot, toolbox=self)
        view["now"]["this_reply"] = "you are writing it now (this turn)" if self.room else None
        return ToolResult(json.dumps(lean(view), ensure_ascii=False), chip={"detail": self.bot["name"]})
