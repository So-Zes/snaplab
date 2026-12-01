"""Goals (1.3): something the user (or a bot) wants to reach, with an action plan the owner bot keeps up to date.

- A goal has a title, an optional description and due date, an owner bot, an optional project, steps (each with an
  optional date) and a status: active, paused, done or dropped. Progress is the share of steps done unless the bot
  sets it itself.
- When the user creates a goal, its bot is told in its own chat and drafts the plan (update_goal with steps) and a
  check-in rhythm. A check-in is a scheduled task of that bot (tasks.py) linked to the goal; it asks the bot to look at
  the goal, update it and tell the user the next step.
- Goals are linked to their project and to the tasks and triggers that serve them; the Goals screen shows them.
- Each bot sees its own active goals in a few lines of its context (context_block); list_goals shows all of them.
- Home shows the next steps of all active goals, the ones with the nearest dates first.

data/goals.json holds the goals (store.py conventions: one JSON file, written atomically under the store lock).
"""
from __future__ import annotations

import datetime as dt
import re

from .store import new_id, now_iso

STATUSES = ("active", "paused", "done", "dropped")
KEEP_UPDATES = 200


def clean_date(value) -> str | None:
    v = str(value or "").strip()
    if not v:
        return None
    m = re.match(r"^(\d{4})-(\d{1,2})-(\d{1,2})", v)
    if not m:
        raise ValueError("dates are YYYY-MM-DD, for example 2027-03-15")
    try:
        return dt.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        raise ValueError(f"{v} is not a real date") from None


def clean_steps(steps, old: list | None = None) -> list[dict]:
    if steps is None:
        return list(old or [])
    if not isinstance(steps, list):
        raise ValueError("steps is a list of {text, due (optional YYYY-MM-DD), done (optional)}")
    before = {s.get("text"): s for s in old or []}
    out = []
    for i, s in enumerate(steps):
        if isinstance(s, str):
            s = {"text": s}
        if not isinstance(s, dict):
            raise ValueError("each step is {text, due, done}")
        text = " ".join(str(s.get("text") or "").split())[:300]
        if not text:
            continue
        prev = before.get(text) or {}
        done = bool(s["done"]) if "done" in s else bool(prev.get("done"))
        out.append({"id": prev.get("id") or new_id("s"), "text": text, "due": clean_date(s.get("due")) if s.get("due") else
                    (prev.get("due") if "due" not in s else None), "done": done,
                    "done_at": (prev.get("done_at") or now_iso()) if done else None})
    return out


class Goals:
    def __init__(self, app):
        self.app = app

    # ------------------------------------------------------------ data

    def all(self) -> list[dict]:
        return self.app.store.read_json("goals.json", [])

    def get(self, gid: str) -> dict | None:
        return next((g for g in self.all() if g["id"] == gid), None)

    def _save_all(self, goals: list[dict]) -> None:
        self.app.store.write_json("goals.json", goals)

    def _publish(self) -> None:
        self.app.bus.publish("goals.updated", {"goals": [self.view(g) for g in self.all()]})

    @staticmethod
    def progress(g: dict) -> int:
        if g.get("progress") is not None:
            return max(0, min(100, int(g["progress"])))
        steps = g.get("steps") or []
        if not steps:
            return 100 if g.get("status") == "done" else 0
        return round(100 * sum(1 for s in steps if s.get("done")) / len(steps))

    @staticmethod
    def next_step(g: dict) -> dict | None:
        """The first step of the plan that is not done (the plan is in order)."""
        for i, s in enumerate(g.get("steps") or []):
            if not s.get("done"):
                return {"index": i + 1, **s}
        return None

    def view(self, g: dict) -> dict:
        st = self.app.store
        b = st.bot(g.get("bot") or "") or {}
        p = st.project(g.get("project") or "") if g.get("project") else None
        tasks = [t for t in self.app.tasks.all() if t["id"] in (g.get("tasks") or []) or t["id"] == g.get("checkin_task")
                 or t.get("goal") == g["id"]]
        trig = getattr(self.app, "triggers", None)
        triggers = [t for t in (trig.all() if trig else []) if t["id"] in (g.get("triggers") or []) or t.get("goal") == g["id"]]
        steps = g.get("steps") or []
        today = dt.date.today().isoformat()
        from .tasks import describe
        return {**g, "bot_name": b.get("name"), "project_name": p["name"] if p else None, "progress_pct": self.progress(g),
                "steps_done": sum(1 for s in steps if s.get("done")), "steps_total": len(steps), "next": self.next_step(g),
                "overdue": bool(g.get("due") and g["due"] < today and g.get("status") == "active"),
                "checkin_when": describe(g["checkin"]) if g.get("checkin") else None,
                "linked_tasks": [{"id": t["id"], "title": t["title"], "status": t.get("status"), "when": describe(t["schedule"]),
                                  "next_run": t.get("next_run")} for t in tasks],
                "linked_triggers": [{"id": t["id"], "title": t["title"], "status": t.get("status")} for t in triggers]}

    def for_bot(self, bot_id: str) -> list[dict]:
        return [g for g in self.all() if g.get("bot") == bot_id]

    # ------------------------------------------------------------ changes

    def create(self, *, title: str, bot_id: str | None = None, description: str = "", due=None, project: str | None = None,
               steps=None, checkin: dict | None = None, by: str = "you", ask_plan: bool | None = None) -> dict:
        st = self.app.store
        title = " ".join((title or "").split())[:120]
        if not title:
            raise ValueError("a goal needs a title")
        b = st.bot(bot_id or "") or st.bot_by_name(bot_id or "") if bot_id else st.orchestrator()
        if not b:
            raise LookupError("no such bot")
        p = st.project(project) if project else None
        if project and not p:
            raise LookupError("no such project")
        g = {"id": new_id("g"), "title": title, "description": (description or "").strip()[:4000], "bot": b["id"],
             "project": p["id"] if p else None, "due": clean_date(due), "status": "active", "steps": clean_steps(steps),
             "progress": None, "checkin": None, "checkin_task": None, "tasks": [], "triggers": [], "updates": [],
             "created": now_iso(), "created_by": by, "updated": now_iso()}
        with st.lock:
            goals = self.all()
            goals.append(g)
            self._save_all(goals)
        if checkin:
            g = self.set_checkin(g["id"], checkin, by=by)
        self.app.act("goal", "goal.act.added", ref=g["id"], bot=b["name"], title=title)
        st.event("goal.create", actor=by, where=b["id"], data={"goal": g["id"]})
        if ask_plan is None:
            ask_plan = by in ("you", "user") and not g["steps"]
        if ask_plan:
            self._ask_plan(g, b)
        self._publish()
        return g

    def _ask_plan(self, g: dict, b: dict) -> None:
        st, app = self.app.store, self.app
        room = st.ensure_dm(b)
        due = f" (due {g['due']})" if g.get("due") else ""
        proj = st.project(g["project"]) if g.get("project") else None
        text = (f"[New goal from the user] {g['id']} \"{g['title']}\"{due}"
                + (f" for the project {proj['name']} ({proj['id']})" if proj else "") + "."
                + (f"\nWhat the user wrote: {g['description']}" if g.get("description") else "")
                + "\nDraft an action plan now: call update_goal with this goal_id and steps (short, concrete steps, with "
                  "due dates where they help), and propose a check-in rhythm with checkin (for example weekly on Monday "
                  "at 09:00). Link tasks or triggers that serve the goal with link. Then tell the user the plan and the "
                  "first step in a few lines.")
        m = st.add_message(room["id"], {"role": "system", "text": app.guard.clean(text), "goal": g["id"],
                                        "key": "goal.note.new", "vars": {"title": g["title"]}})
        app.bus.publish("message.new", {"room": room["id"], "message": m})
        app.bus.publish("room.updated", {"room": st.room(room["id"])})
        app.chat._enqueue(room["id"], b["id"], m["id"], 1)

    def update(self, gid: str, fields: dict, by: str = "you") -> dict:
        st = self.app.store
        note = " ".join(str(fields.get("note") or "").split())[:1000]
        with st.lock:
            goals = self.all()
            g = next((x for x in goals if x["id"] == gid), None)
            if not g:
                raise LookupError("no such goal")
            before = g.get("status")
            if "title" in fields and str(fields["title"] or "").strip():
                g["title"] = " ".join(str(fields["title"]).split())[:120]
            if "description" in fields:
                g["description"] = str(fields["description"] or "").strip()[:4000]
            if "due" in fields:
                g["due"] = clean_date(fields["due"])
            if "status" in fields and fields["status"]:
                s = str(fields["status"]).lower()
                if s not in STATUSES:
                    raise ValueError("status is active, paused, done or dropped")
                g["status"] = s
            if "progress" in fields:
                v = fields["progress"]
                if v in (None, "", "auto"):
                    g["progress"] = None
                else:
                    try:
                        g["progress"] = max(0, min(100, int(float(v))))
                    except (TypeError, ValueError):
                        raise ValueError("progress is a number from 0 to 100, or auto") from None
            if "steps" in fields and fields["steps"] is not None:
                g["steps"] = clean_steps(fields["steps"], g.get("steps"))
            for n in fields.get("done_steps") or []:
                self._tick(g, n, True)
            for n in fields.get("undone_steps") or []:
                self._tick(g, n, False)
            if fields.get("add_steps"):
                g["steps"] = (g.get("steps") or []) + clean_steps(fields["add_steps"])
            if "bot" in fields and fields["bot"]:
                b = st.bot(str(fields["bot"])) or st.bot_by_name(str(fields["bot"]))
                if not b:
                    raise LookupError("no such bot")
                g["bot"] = b["id"]
            if "project" in fields:
                p = st.project(str(fields["project"] or "")) if fields["project"] else None
                if fields["project"] and not p:
                    raise LookupError("no such project")
                g["project"] = p["id"] if p else None
            for ref in fields.get("link") or []:
                ref = str(ref)
                if ref.startswith("tr-") and ref not in g.setdefault("triggers", []):
                    g["triggers"].append(ref)
                elif ref.startswith("t-") and ref not in g.setdefault("tasks", []):
                    g["tasks"].append(ref)
            for ref in fields.get("unlink") or []:
                g["triggers"] = [x for x in g.get("triggers") or [] if x != ref]
                g["tasks"] = [x for x in g.get("tasks") or [] if x != ref]
            if note:
                g["updates"] = ((g.get("updates") or []) + [{"at": now_iso(), "by": by, "text": self.app.guard.clean(note)}])[-KEEP_UPDATES:]
            g["updated"] = now_iso()
            self._save_all(goals)
        if "checkin" in fields:
            g = self.set_checkin(gid, fields["checkin"], by=by)
        elif fields.get("bot") and g.get("checkin") and g["bot"] != (self.app.tasks.get(g.get("checkin_task") or "") or {}).get("bot"):
            g = self.set_checkin(gid, g["checkin"], by=by)        # the check-in moves to the new owner
        if g.get("status") != before and g.get("status") == "done":
            b = st.bot(g["bot"]) or {"name": "Bot"}
            self.app.act("goal", "goal.act.done", ref=gid, bot=b["name"], title=g["title"])
        if g.get("status") != before and g.get("status") in ("done", "dropped", "paused") and g.get("checkin_task"):
            try:
                self.app.tasks.change(g["checkin_task"], "pause")
            except (LookupError, ValueError):
                pass
        if g.get("status") != before and g.get("status") == "active" and before in ("paused", "done", "dropped") and g.get("checkin_task"):
            try:
                self.app.tasks.change(g["checkin_task"], "resume")
            except (LookupError, ValueError):
                pass
        st.event("goal.update", actor=by, where=g["bot"], data={"goal": gid, "fields": sorted(fields)})
        self._publish()
        return g

    @staticmethod
    def _tick(g: dict, n, done: bool) -> None:
        steps = g.get("steps") or []
        idx = None
        if isinstance(n, int) or (isinstance(n, str) and n.isdigit()):
            idx = int(n) - 1
        else:
            idx = next((i for i, s in enumerate(steps) if s.get("id") == n), None)
        if idx is None or not 0 <= idx < len(steps):
            raise ValueError(f"no step {n}; steps are numbered from 1")
        steps[idx]["done"] = done
        steps[idx]["done_at"] = now_iso() if done else None

    def tick(self, gid: str, index: int, done: bool, by: str = "you") -> dict:
        return self.update(gid, {"done_steps" if done else "undone_steps": [int(index)]}, by=by)

    def set_checkin(self, gid: str, schedule, by: str = "you") -> dict:
        """A check-in rhythm for the goal: a scheduled task of its bot (replaced when it changes; none removes it)."""
        from .tasks import clean_schedule
        g = self.get(gid)
        if not g:
            raise LookupError("no such goal")
        old = g.get("checkin_task")
        if old and self.app.tasks.get(old):
            self.app.tasks.change(old, "delete")
        tid, sch = None, None
        if schedule:
            sch = clean_schedule(schedule)
            if sch["kind"] == "once":
                raise ValueError("a check-in repeats: kind daily, weekly or every")
            prompt = (f"Check in on the goal {gid} \"{g['title']}\": look at its steps and what happened since the last "
                      "check-in, update it with update_goal (mark steps done, add or change steps, set the status or "
                      "progress, add a short note), and tell the user the next step in one or two lines.")
            # the title is the user's to read: in the language SnapLab is set to (the prompt stays English for the bot)
            t = self.app.tasks.create(bot_id=g["bot"], title=self.app.t("goal.checkin.title", title=g["title"])[:80],
                                      prompt=prompt, schedule=sch, by=by)
            self.app.tasks.set_options(t["id"], goal=gid)
            tid = t["id"]
        with self.app.store.lock:
            goals = self.all()
            cur = next((x for x in goals if x["id"] == gid), None)
            if cur:
                cur.update(checkin=sch, checkin_task=tid, updated=now_iso())
                self._save_all(goals)
                g = cur
        self._publish()
        return g

    def delete(self, gid: str, by: str = "you") -> None:
        g = self.get(gid)
        if not g:
            raise LookupError("no such goal")
        if g.get("checkin_task") and self.app.tasks.get(g["checkin_task"]):
            self.app.tasks.change(g["checkin_task"], "delete")
        with self.app.store.lock:
            self._save_all([x for x in self.all() if x["id"] != gid])
        self.app.store.event("goal.delete", actor=by, where=g.get("bot") or "", data={"goal": gid, "title": g["title"]})
        self._publish()

    def bot_view(self, g: dict) -> dict:
        v = self.view(g)
        return {"id": g["id"], "title": g["title"], "status": g["status"], "bot": v["bot_name"], "due": g.get("due"),
                "project": v["project_name"], "progress": v["progress_pct"], "description": g.get("description") or "",
                "steps": [{"n": i + 1, "text": s["text"], "due": s.get("due"), "done": s.get("done")}
                          for i, s in enumerate(g.get("steps") or [])],
                "checkin": v["checkin_when"], "linked_tasks": [t["id"] for t in v["linked_tasks"]],
                "linked_triggers": [t["id"] for t in v["linked_triggers"]],
                "recent_notes": [u["text"] for u in (g.get("updates") or [])[-3:]]}

    # ------------------------------------------------------------ for the bot's context and Home

    def context_block(self, bot: dict) -> str:
        mine = [g for g in self.for_bot(bot["id"]) if g.get("status") in ("active", "paused")]
        if not mine:
            return ""
        lines = ["# Your goals (keep them current with update_goal; list_goals shows every goal)"]
        for g in mine[:12]:
            steps = g.get("steps") or []
            nxt = self.next_step(g)
            bits = [f"{self.progress(g)}%", f"{sum(1 for s in steps if s.get('done'))}/{len(steps)} steps"]
            if g.get("due"):
                bits.append(f"due {g['due']}")
            if g.get("status") == "paused":
                bits.append("paused")
            if g.get("checkin"):
                from .tasks import describe
                bits.append(f"check-in {describe(g['checkin'])}")
            line = f"- {g['id']} \"{g['title'][:80]}\": " + ", ".join(bits)
            if nxt:
                line += f"; next: {nxt['index']}. {nxt['text'][:100]}" + (f" (due {nxt['due']})" if nxt.get("due") else "")
            elif not steps:
                line += "; no plan yet (add steps with update_goal)"
            lines.append(line)
        return "\n".join(lines)

    def next_steps(self, limit: int = 8) -> list[dict]:
        out = []
        for g in self.all():
            if g.get("status") != "active":
                continue
            nxt = self.next_step(g)
            if nxt:
                out.append({"goal": g["id"], "title": g["title"], "bot": g.get("bot"), "step": nxt,
                            "progress_pct": self.progress(g)})
        out.sort(key=lambda x: (x["step"].get("due") or "9999-99-99", x["title"]))
        return out[:limit]
