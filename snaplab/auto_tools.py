"""Bot tools for things that happen by themselves (1.3): triggers and goals.

tools.py adds SCHEMAS to every chat bot's tools and hands these names to run(); each handler gets the Toolbox of the
turn (its bot, room and approval helpers). Like every other action they run without a card unless config
"approvals" names them.
"""
from __future__ import annotations

import json

from .agent import ToolResult, clip

S = {"type": "string"}
OBJ = {"type": "object"}
SCHEDULE_HELP = ("an object like schedule_task's: {kind: daily|weekly|every, time: HH:MM, days: [mon..sun], "
                 "every_minutes: number}")


def fn(name: str, desc: str, props: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": desc,
            "parameters": {"type": "object", "properties": props, "required": required}}}


def _kinds_help() -> str:
    from .triggers import SOURCES
    return "; ".join(s.help for s in SOURCES.values() if s.help)


def schemas() -> list[dict]:
    from . import trigger_sources  # noqa: F401 - the built-in kinds are registered before the help is written
    return [
        fn("create_trigger", "Wake yourself when something happens, with the event's details in the wake-up: "
           "kind web (a page's text changed), rss (a new feed item), webhook (another program calls a secret address), "
           "files (files changed in a project), mcp (an MCP tool's result changed) or github (a new issue, pull request, "
           "push or release), and any other kind list_triggers shows. Settings per kind: " + _kinds_help() + ". "
           "Wake-ups arrive in your own chat (where=\"here\" uses this chat). only_changes (web, mcp): a small check "
           "first asks whether the change matters and wakes you only then.",
           {"title": S, "prompt": {"type": "string", "description": "what to do when it fires, as an instruction to yourself"},
            "kind": S, "settings": {"type": "object", "description": "the kind's settings, for example {\"url\": \"https://...\"}"},
            "every_minutes": {"type": "number", "description": "for polled kinds: minutes between checks, any number above 0"},
            "only_changes": {"type": "boolean"}, "where": {"type": "string", "enum": ["own", "here"]},
            "goal": {"type": "string", "description": "optional goal id this trigger serves"}},
           ["title", "prompt", "kind"]),
        fn("list_triggers", "List the triggers of every bot (what each watches, when it last fired, its last error) "
           "and the kinds of trigger there are.", {}, []),
        fn("update_trigger", "Change a trigger (title, prompt, settings, every_minutes, only_changes) or act on it: "
           "pause, resume, check (look now) or delete.",
           {"trigger_id": S, "action": {"type": "string", "enum": ["update", "pause", "resume", "check", "delete"]},
            "title": S, "prompt": S, "settings": OBJ, "every_minutes": {"type": "number"}, "only_changes": {"type": "boolean"}},
           ["trigger_id", "action"]),
        fn("create_goal", "Make a goal the user (or you) wants to reach, with an action plan: steps (each with an "
           "optional due date) and a check-in rhythm, which becomes a scheduled task of the goal's bot. The goal is "
           "yours unless bot names another bot.",
           {"title": S, "description": S, "due": {"type": "string", "description": "YYYY-MM-DD"},
            "project": S, "bot": S,
            "steps": {"type": "array", "items": {"type": "object", "properties": {"text": S, "due": S}, "required": ["text"]}},
            "checkin": {"type": "object", "description": "the check-in rhythm, " + SCHEDULE_HELP}},
           ["title"]),
        fn("update_goal", "Update a goal: replace its plan (steps), mark steps done by number (done_steps), add steps, "
           "set status (active, paused, done, dropped), progress (0-100, or auto = share of steps done), due date, "
           "check-in rhythm (checkin; {} removes it), add a short progress note (note), or link task and trigger ids "
           "that serve it (link).",
           {"goal_id": S, "title": S, "description": S, "due": S,
            "status": {"type": "string", "enum": ["active", "paused", "done", "dropped"]},
            "progress": {"type": "string", "description": "0-100, or auto (the share of steps done)"},
            "steps": {"type": "array", "items": {"type": "object", "properties": {"text": S, "due": S, "done": {"type": "boolean"}},
                                                  "required": ["text"]}},
            "done_steps": {"type": "array", "items": {"type": "integer"}},
            "add_steps": {"type": "array", "items": {"type": "object", "properties": {"text": S, "due": S}, "required": ["text"]}},
            "note": S, "checkin": {"type": "object", "description": SCHEDULE_HELP + "; {} removes it"},
            "link": {"type": "array", "items": S}},
           ["goal_id"]),
        fn("list_goals", "List every goal with its plan, progress, owner and links.", {}, []),
    ]


NAMES = {"create_trigger", "list_triggers", "update_trigger", "create_goal", "update_goal", "list_goals"}


def run(box, name: str, args: dict) -> ToolResult:
    return HANDLERS[name](box, **args)


def _private(box, text: str) -> str:
    red = box.app.redactor
    return red.clean(text) if text and red.contains_private(text) else text


def create_trigger(box, title: str, prompt: str, kind: str, settings: dict | None = None, every_minutes=None,
                   only_changes: bool = False, where: str = "own", goal: str | None = None) -> ToolResult:
    app = box.app
    source = {"kind": kind, **(settings if isinstance(settings, dict) else {})}
    room = box.room["id"] if where == "here" and box.room else None
    ask = box._propose({"type": "create_trigger", "bot": box.bot["id"], "title": title, "prompt": prompt, "source": source,
                        "every_minutes": every_minutes, "only_changes": bool(only_changes), "room": room, "goal": goal},
                       "trigger.prop.create",
                       [["prop.f.title", title], ["prop.f.instruction", prompt]], detail=prompt)
    if ask:
        return ask
    t = app.triggers.create(bot_id=box.bot["id"], title=title, prompt=_private(box, prompt), source=source,
                            every_minutes=every_minutes, only_changes=bool(only_changes), by=box.bot["name"],
                            room_id=room, goal=goal)
    if goal and getattr(app, "goals", None) and app.goals.get(goal):
        app.goals.update(goal, {"link": [t["id"]]}, by=box.bot["name"])
    out = {"created": True, "trigger_id": t["id"], "what": app.triggers.describe(t), "status": t["status"]}
    if t.get("hook"):
        out["webhook"] = "SnapLab made a secret address; the user copies it from the trigger (Dashboard > Tasks and triggers)"
    return ToolResult(json.dumps(out, ensure_ascii=False), chip={"detail": clip(t["title"], 80)})


def list_triggers(box) -> ToolResult:
    app = box.app
    rows = [app.triggers.bot_view(t) for t in app.triggers.all()]
    kinds = [{"kind": k["kind"], "settings": k["help"]} for k in app.triggers.kinds()]
    return ToolResult(json.dumps({"triggers": rows, "kinds": kinds}, ensure_ascii=False),
                      chip={"detail": f"{len(rows)} triggers"})


def update_trigger(box, trigger_id: str, action: str, title: str | None = None, prompt: str | None = None,
                   settings: dict | None = None, every_minutes=None, only_changes: bool | None = None) -> ToolResult:
    app = box.app
    t = app.triggers.get(trigger_id)
    if not t:
        raise LookupError(f"no trigger {trigger_id!r}; use list_triggers")
    if action == "update":
        fields = {}
        if title is not None:
            fields["title"] = title
        if prompt is not None:
            fields["prompt"] = _private(box, prompt)
        if settings is not None:
            fields["source"] = {"kind": t["source"]["kind"], **settings}
        if every_minutes is not None:
            fields["every_minutes"] = every_minutes
        if only_changes is not None:
            fields["only_changes"] = only_changes
        t = app.triggers.update(trigger_id, fields, by=box.bot["name"])
        return ToolResult(json.dumps({"updated": True, **app.triggers.bot_view(t)}, ensure_ascii=False),
                          chip={"detail": clip(t["title"], 80)})
    app.triggers.change(trigger_id, action, by=box.bot["name"])
    return ToolResult(json.dumps({"trigger_id": trigger_id, "done": action}), chip={"detail": f"{t['title']} · {action}"})


def create_goal(box, title: str, description: str = "", due: str | None = None, project: str | None = None,
                bot: str | None = None, steps: list | None = None, checkin: dict | None = None) -> ToolResult:
    app = box.app
    g = app.goals.create(title=title, bot_id=bot or box.bot["id"], description=_private(box, description or ""), due=due,
                         project=project or None, steps=steps, checkin=checkin, by=box.bot["name"], ask_plan=False)
    return ToolResult(json.dumps({"created": True, **app.goals.bot_view(g)}, ensure_ascii=False),
                      chip={"detail": clip(g["title"], 80), "ref": f"#/goal/{g['id']}"})


def update_goal(box, goal_id: str, **fields) -> ToolResult:
    app = box.app
    if not app.goals.get(goal_id):
        raise LookupError(f"no goal {goal_id!r}; use list_goals")
    if fields.get("note"):
        fields["note"] = _private(box, fields["note"])
    g = app.goals.update(goal_id, fields, by=box.bot["name"])
    return ToolResult(json.dumps({"updated": True, **app.goals.bot_view(g)}, ensure_ascii=False),
                      chip={"detail": clip(g["title"], 80), "ref": f"#/goal/{goal_id}"})


def list_goals(box) -> ToolResult:
    rows = [box.app.goals.bot_view(g) for g in box.app.goals.all()]
    return ToolResult(json.dumps(rows, ensure_ascii=False) if rows else "No goals yet.", chip={"detail": f"{len(rows)} goals"})


HANDLERS = {"create_trigger": create_trigger, "list_triggers": list_triggers, "update_trigger": update_trigger,
            "create_goal": create_goal, "update_goal": update_goal, "list_goals": list_goals}


def approved(app, a: dict) -> tuple[str, dict]:
    """A create_trigger proposal the user approved on a card (only when config "approvals" asks for one)."""
    b = app.store.bot(a.get("bot") or "") or {}
    t = app.triggers.create(bot_id=a["bot"], title=a.get("title", ""), prompt=a.get("prompt", ""), source=a.get("source") or {},
                            every_minutes=a.get("every_minutes"), only_changes=bool(a.get("only_changes")),
                            by=b.get("name") or "bot", room_id=a.get("room"), goal=a.get("goal"))
    return "trigger.note.added", {"title": t["title"]}
