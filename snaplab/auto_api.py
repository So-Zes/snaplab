"""HTTP routes for things that happen by themselves (1.3): triggers, goals, suggestions and their settings.

server.py hands GET and POST requests under /api/triggers, /api/goals, /api/suggestions, /api/auto and
/api/tasks/<id>/options to get() and post() (paired devices, the app's own origin, like every other route), and
POST /hook/<token> to webhook(). A webhook needs no paired device and no X-SnapLab header, because other programs call
it; the tailnet-owner check (or, in local mode, a request on this PC itself) still applies, and the secret address
is the trigger's key.
"""
from __future__ import annotations

import re

ID = r"[a-z]{1,2}-[0-9a-f]{8}"
GITHUB_TOKEN = "GITHUB_TOKEN"


def view(app) -> dict:
    """What the phone gets at start-up (bootstrap "auto")."""
    st = app.store.settings()
    return {"triggers": [app.triggers.view(t) for t in app.triggers.all()], "trigger_kinds": app.triggers.kinds(),
            "goals": [app.goals.view(g) for g in app.goals.all()], "next_steps": app.goals.next_steps(),
            "suggestions": app.suggestions.recent(), "suggest_dial": app.suggestions.global_dial(),
            "notify_changes": st.get("notify_changes", True) is not False, "github_token": _token_set(),
            "tools": [{"name": n, "server": (getattr(p, "mcp", None) or {}).get("server")}
                      for n, p in sorted((getattr(app, "plugin_tools", None) or {}).items())]}


def _token_set() -> bool:
    import os
    from .credentials import read_credential
    try:
        return bool(os.environ.get(GITHUB_TOKEN) or read_credential(GITHUB_TOKEN))
    except OSError:
        return False


def get(app, path: str, query: dict) -> dict | None:
    if path == "/api/triggers":
        return {"triggers": [app.triggers.view(t) for t in app.triggers.all()], "kinds": app.triggers.kinds()}
    if m := re.fullmatch(rf"/api/triggers/({ID})/events", path):
        if not app.triggers.get(m.group(1)):
            raise LookupError("no such trigger")
        return {"events": list(reversed(app.triggers.events(m.group(1), 40)))}
    if path == "/api/goals":
        return {"goals": [app.goals.view(g) for g in app.goals.all()], "next_steps": app.goals.next_steps()}
    if m := re.fullmatch(rf"/api/goals/({ID})", path):
        g = app.goals.get(m.group(1))
        if not g:
            raise LookupError("no such goal")
        return {"goal": app.goals.view(g)}
    if path == "/api/suggestions":
        return {"suggestions": app.suggestions.recent(), "dial": app.suggestions.global_dial()}
    if path == "/api/auto":
        return view(app)
    return None


def _source(b: dict) -> dict:
    src = b.get("source")
    if isinstance(src, dict):
        return src
    return {"kind": b.get("kind"), **(b.get("settings") or {})}


def post(app, path: str, b: dict, via_phone: bool = False) -> dict | None:
    s = lambda k, d="": str(b.get(k) if b.get(k) is not None else d)  # noqa: E731
    # ------------------------------------------------ triggers
    if path == "/api/triggers":
        if s("action", "create") != "create":
            raise ValueError("unknown action")
        bot_id = s("bot") or ((app.store.orchestrator() or {}).get("id") or "")
        t = app.triggers.create(bot_id=bot_id, title=s("title"), prompt=s("prompt"), source=_source(b),
                                every_minutes=b.get("every_minutes"), only_changes=b.get("only_changes") is True,
                                by="you", room_id=s("room") or None, goal=s("goal") or None)
        if t.get("goal") and app.goals.get(t["goal"]):
            app.goals.update(t["goal"], {"link": [t["id"]]})
        return {"trigger": app.triggers.view(t)}
    if m := re.fullmatch(rf"/api/triggers/({ID})", path):
        tid, action = m.group(1), s("action")
        if action == "update":
            fields = {k: b[k] for k in ("title", "prompt", "every_minutes", "only_changes", "room", "goal") if k in b}
            if b.get("source") is not None or b.get("settings") is not None:
                fields["source"] = _source(b)
            return {"trigger": app.triggers.view(app.triggers.update(tid, fields))}
        t = app.triggers.change(tid, action)
        return {"trigger": app.triggers.view(t) if t else None}
    # ------------------------------------------------ goals
    if path == "/api/goals":
        if s("action", "create") != "create":
            raise ValueError("unknown action")
        g = app.goals.create(title=s("title"), bot_id=s("bot") or None, description=s("description"),
                             due=s("due") or None, project=s("project") or None, steps=b.get("steps"),
                             checkin=b.get("checkin") or None, by="you")
        return {"goal": app.goals.view(g)}
    if m := re.fullmatch(rf"/api/goals/({ID})", path):
        gid, action = m.group(1), s("action", "update")
        if action == "delete":
            app.goals.delete(gid)
            return {"goal": None}
        if action == "step":
            try:
                index = int(b.get("index"))
            except (TypeError, ValueError):
                raise ValueError("index must be a number") from None
            return {"goal": app.goals.view(app.goals.tick(gid, index, b.get("done") is True))}
        if action == "ask":                       # the user asks the owner bot to look at the goal now
            g = app.goals.get(gid)
            if not g:
                raise LookupError("no such goal")
            room = app.store.ensure_dm(app.store.bot(g["bot"]) or {"id": g["bot"], "name": ""})
            text = s("text") or app.t("goal.ask.text", title=g["title"])
            msg = app.chat.post(room["id"], text, to_bot=g["bot"], extra={"goal": gid})
            return {"room": room["id"], "message": msg}
        if action != "update":
            raise ValueError("unknown action")
        fields = {k: b[k] for k in ("title", "description", "due", "status", "progress", "steps", "bot", "project",
                                    "note", "checkin", "link", "unlink") if k in b}
        return {"goal": app.goals.view(app.goals.update(gid, fields))}
    # ------------------------------------------------ suggestions
    if path == "/api/suggestions":
        action = s("action")
        if action in ("accept", "dismiss"):
            return {"suggestion": app.suggestions.decide(s("id"), action == "accept"),
                    "suggestions": app.suggestions.recent()}
        if action == "dial":
            return app.suggestions.set_dial(s("dial"), bot_id=s("bot") or None)
        if action == "look":                      # "Suggest something now" (a test of the dial; one model call)
            bot = app.store.bot(s("bot"))
            if not bot:
                raise LookupError("no such bot")
            return {"suggestion": app.suggestions.look(bot)}
        raise ValueError("unknown action")
    # ------------------------------------------------ task options and settings
    if m := re.fullmatch(rf"/api/tasks/({ID})/options", path):
        fields = {k: b[k] for k in ("only_changes",) if k in b}
        t = app.tasks.set_options(m.group(1), **fields)
        return {"task": app.tasks.view(t)}
    if path == "/api/auto/settings":
        changes = {}
        if "notify_changes" in b:
            changes["notify_changes"] = b.get("notify_changes") is True
        if changes:
            st = app.store.update_settings(**changes)
            app.bus.publish("settings.updated", {"settings": st})
        if "github_token" in b:
            if via_phone:
                raise ValueError("enter the GitHub token on the PC")
            from . import credentials
            token = str(b.get("github_token") or "").strip()
            if not token:
                credentials.delete_credential(GITHUB_TOKEN)
            else:
                if len(token) > 400 or any(c.isspace() for c in token):
                    raise ValueError("paste the token")
                app.guard.add(token)
                credentials.write_credential(GITHUB_TOKEN, token)
        return view(app)
    return None


def webhook(handler, path: str) -> None:
    """POST /hook/<token>: wake the trigger whose secret address this is."""
    app = handler.app
    token = path[len("/hook/"):]
    handler.close_connection = True          # an early answer leaves the body unread
    if handler.gate(api=True, need_device=False) is None:
        return
    if not app.triggers.by_hook(token):
        handler.send_json(404, {"ok": False, "error": "no such hook"})
        return
    raw = handler.read_body()
    if raw is None:
        handler.send_json(413, {"ok": False, "error": "too large"})
        return
    try:
        out = app.triggers.hook(token, raw, dict(handler.headers.items()))
    except LookupError:
        handler.send_json(404, {"ok": False, "error": "no such hook"})
        return
    handler.send_json(200, {"ok": True, **out})
