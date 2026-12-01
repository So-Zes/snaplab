"""Goals and triggers as work items (teamwork.py): the lead bot's team_overview lists them, hand_off and the Team work
screen can give them to another bot. Registered when the app starts (app.py), after Goals and Triggers exist.

A goal's check-in (the scheduled task goals.set_checkin made for it) goes with the goal when it is handed over."""
from __future__ import annotations

from .store import now_iso
from . import teamwork


def _goals(app) -> list[dict]:
    out = []
    for g in app.goals.all():
        if g.get("status") not in ("active", "paused"):
            continue
        steps = g.get("steps") or []
        done = sum(1 for s in steps if s.get("done"))
        detail = f"{done}/{len(steps)} steps" if steps else "no steps yet"
        if g.get("due"):
            detail += f", due {g['due']}"
        out.append({"id": "goal:" + g["id"], "kind": "goal", "title": g.get("title") or g["id"], "owner": g.get("bot"),
                    "status": g.get("status"), "detail": detail, "ref": "#/goal/" + g["id"], "since": g.get("created"),
                    "ui": {"steps_done": done, "steps_total": len(steps), "due": g.get("due")}})
    return out


def _move_checkin(app, g: dict, to: dict) -> dict | None:
    """The goal's check-in task goes with the goal: the same task, now run by the new owner in a chat it is in (the
    way teamwork._task_reassign moves a task). Returns the moved task, or None when the goal has none."""
    tid = g.get("checkin_task")
    if not tid:
        return None
    st = app.store
    with app.tasks.lock:
        tasks = app.tasks.all()
        t = next((x for x in tasks if x["id"] == tid), None)
        if not t:
            return None
        if t.get("bot") == to["id"]:
            return t
        room = st.room(t.get("room") or "")
        if not room or to["id"] not in (room.get("bots") or []):
            room = st.ensure_dm(to)
        t["handoffs"] = list(t.get("handoffs") or []) + [{"at": now_iso(), "from": t.get("bot"), "to": to["id"],
                                                          "with": "goal:" + g["id"]}]
        t.update(bot=to["id"], room=room["id"])
        app.tasks._save_all(tasks)
    app.tasks._publish()
    return t


def _goal_reassign(app, item, to):
    st, gid = app.store, item["id"].split(":", 1)[1]
    with st.lock:
        goals = app.goals.all()
        g = next((x for x in goals if x["id"] == gid), None)
        if not g:
            raise LookupError(f"no goal {gid}")
        g["handoffs"] = list(g.get("handoffs") or []) + [{"at": now_iso(), "from": g.get("bot"), "to": to["id"]}]
        g["bot"] = to["id"]
        app.goals._save_all(goals)
    task = _move_checkin(app, g, to)
    app.goals._publish()
    room = st.ensure_dm(to)
    open_steps = [s.get("text") for s in g.get("steps") or [] if not s.get("done")][:6]
    lines = [f"Goal {gid} \"{g.get('title')}\" is yours now (status {g.get('status')}"
             + (f", due {g['due']}" if g.get("due") else "") + "). update_goal keeps its plan and progress current."]
    if g.get("description"):
        lines.append("What it is about: " + " ".join(str(g["description"]).split())[:600])
    if open_steps:
        lines.append("Open steps: " + "; ".join(open_steps))
    if task:
        from .tasks import describe
        lines.append(f"Its check-in moved with it: scheduled task {task['id']} \"{task.get('title')}\" "
                     f"({describe(task['schedule'])}, status {task.get('status')}) now runs as yours"
                     + (" in this chat." if task.get("room") == room["id"] else " in the chat it runs in.")
                     + " stop_task pauses or deletes it; update_goal with checkin changes its rhythm.")
    return room["id"], "\n".join(lines), None


def _triggers(app) -> list[dict]:
    out = []
    for t in app.triggers.all():
        if t.get("status") not in ("active", "paused"):
            continue
        kind = (t.get("source") or {}).get("kind", "")
        out.append({"id": "trigger:" + t["id"], "kind": "trigger", "title": t.get("title") or t["id"],
                    "owner": t.get("bot"), "status": t.get("status"), "room": t.get("room"),
                    "detail": f"{kind} trigger", "ref": "#/dashboard", "since": t.get("created"),
                    "ui": {"source": kind}})
    return out


def _trigger_reassign(app, item, to):
    st, tid = app.store, item["id"].split(":", 1)[1]
    with app.triggers.lock:
        items = app.triggers.all()
        t = next((x for x in items if x["id"] == tid), None)
        if not t:
            raise LookupError(f"no trigger {tid}")
        room = st.room(t.get("room") or "")
        if not room or to["id"] not in (room.get("bots") or []):
            room = st.ensure_dm(to)
        prev_room = t.get("room")
        t["handoffs"] = list(t.get("handoffs") or []) + [{"at": now_iso(), "from": t.get("bot"), "to": to["id"]}]
        t.update(bot=to["id"], room=room["id"])
        app.triggers._save_all(items)
    app.triggers._publish()
    lines = [f"Trigger {tid} \"{t.get('title')}\" ({(t.get('source') or {}).get('kind', '')}) now wakes you here. "
             "update_trigger pauses, changes or deletes it.",
             "What to do when it fires: " + " ".join(str(t.get("prompt") or "").split())[:800]]
    return room["id"], "\n".join(lines), prev_room


def install(app) -> None:
    if getattr(app, "goals", None) is not None:
        teamwork.register("goal", _goals, _goal_reassign)
    if getattr(app, "triggers", None) is not None:
        teamwork.register("trigger", _triggers, _trigger_reassign)
