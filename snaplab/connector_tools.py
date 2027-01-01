"""Bot tools for connections: ask the user to connect a service, register MCP servers, mail and calendar.

They are ordinary plugin tools (plugins.PluginTool) that install() puts into app.plugin_tools, next to the tool
plugins and the MCP tools, so tools.py needs no change:

- request_connection(service, reason): a Connect card in the chat (connectors.request_card); the bot is woken with
  "connected" when the user has signed in.
- mcp_server(action, ...): list, add, update, remove or reload MCP servers, also one SnapCode built in a project
  folder (a stdio command run from data/projects/<slug>) or one at an https address. The tools come at once
  (app.reload_mcp); no card asks the user first.
- call_mcp_tool(tool, arguments): calls an MCP tool by name, also one registered earlier in the same turn (a turn's
  tool list is fixed when it starts).
- mail_search, mail_read, mail_send and calendar_events, calendar_save_event, calendar_delete_event: only while a
  mail or calendar account is set up in Settings > Connectors. Mail and calendar text is outside material.
"""
from __future__ import annotations

import datetime as dt
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from . import connectors, credentials
from .plugins import NAME_RE, PluginTool

S = {"type": "string"}
B = {"type": "boolean"}
I = {"type": "integer"}
MARK = "connectors"            # PluginTool.path of every tool made here
PREPARE_TIMEOUT_S = 0          # 0 = installing a server's packages waits without a time limit (Stop ends it)


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required}


def _label(en: str, ja: str, ru: str) -> dict:
    return {"en": en, "ja": ja, "ru": ru}


# ------------------------------------------------------------------ request_connection

def request_connection(ctx, service: str, reason: str = "") -> str:
    app = ctx.app
    if ctx.room is None:
        return ("There is no chat to show a Connect card in. Tell the user to open Settings > Connectors and connect "
                f"{service} there.")
    entry = connectors.entry_for(app, service)
    name, rec = connectors.connection_for(app, entry)
    if rec and rec.get("status") == "connected":
        from . import mcp_admin
        tools = mcp_admin.tool_names(app, name)
        return json.dumps({"already_connected": True, "service": entry["name"], "server": name, "tools": tools},
                          ensure_ascii=False)
    msg, entry = connectors.request_card(app, ctx.room, ctx.bot, service, reason)
    card = msg["connector_card"]
    out = {"card_shown": True, "service": entry["name"],
           "next": "Tell the user in one short line why you need it. Do not wait in this turn: SnapLab wakes you in "
                   "this chat with \"connected\" and the new tools when the sign-in is done."}
    if card.get("needs_client"):
        out["note"] = (f"{entry['name']} needs a sign-in app the user registers once (client ID and secret); the card "
                       "asks for it and links the steps.")
    return json.dumps(out, ensure_ascii=False)


# ------------------------------------------------------------------ mcp_server

def _project_dir(app, project: str, folder: str = "", session: str = "") -> Path:
    st = app.store
    if session:
        s = st.session(session)
        if not s:
            raise LookupError(f"no such session {session!r}")
        app.workspaces.ensure(s["id"])        # a finished copy's files may have left it (workspace_tidy.py)
        p = st.project(s.get("project") or "")
        base = Path(s["worktree"]) if s.get("worktree") else Path(app.cfg["projects_dir"]) / (p or {}).get("slug", "")
    else:
        p = st.project(project) or next((x for x in st.projects() if x.get("name", "").lower() == str(project).lower()
                                         or x.get("slug") == project), None)
        if not p:
            raise LookupError(f"no such project {project!r} (list_projects shows them)")
        base = Path(app.cfg["projects_dir"]) / p["slug"]
    from .tools import inside
    target = inside(base, folder) if folder else base.resolve()
    if not target.is_dir():
        raise ValueError(f"the folder {folder or '.'} does not exist in that project"
                         + (" yet (is the session merged?)" if not session else ""))
    return target


def _python(cwd: Path | None) -> str:
    """The Python that runs a server on this PC: the project's own .venv-host when prepared, else the one on PATH,
    else SnapLab's own."""
    if cwd is not None:
        for rel in (("Scripts", "python.exe"), ("bin", "python")):
            p = cwd / ".venv-host" / Path(*rel)
            if p.exists():
                return str(p)
    return shutil.which("python") or shutil.which("python3") or sys.executable


def _run(cmd: list[str], cwd: Path, cancel=None) -> str:
    flags = 0x08000000 if os.name == "nt" else 0
    exe = shutil.which(cmd[0]) or cmd[0]
    proc = subprocess.Popen([exe, *cmd[1:]], cwd=str(cwd), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, creationflags=flags)
    out = []
    import threading
    reader = threading.Thread(target=lambda: out.append(proc.stdout.read()), daemon=True)
    reader.start()
    try:
        while proc.poll() is None:
            if cancel and cancel():
                proc.kill()
                raise ValueError("stopped while installing the server's packages")
            reader.join(0.5)
        reader.join(5)
    finally:
        proc.wait()
        proc.stdout.close()
    text = (out[0] if out else b"").decode("utf-8", "replace")
    if proc.returncode != 0:
        raise ValueError(f"{' '.join(cmd[:3])} failed (exit {proc.returncode}): {text[-1500:]}")
    return text[-600:]


def prepare(cwd: Path, cancel=None) -> list[str]:
    """Install a server's packages on this PC: requirements.txt into .venv-host, package.json with npm."""
    done = []
    if (cwd / "requirements.txt").exists() or (cwd / "pyproject.toml").exists():
        venv = cwd / ".venv-host"
        if not venv.exists():
            _run([sys.executable, "-m", "venv", str(venv)], cwd, cancel)
        py = _python(cwd)
        target = ["-r", "requirements.txt"] if (cwd / "requirements.txt").exists() else ["."]
        _run([py, "-m", "pip", "install", "--disable-pip-version-check", *target], cwd, cancel)
        done.append("python packages in .venv-host")
    if (cwd / "package.json").exists():
        if not shutil.which("npm"):
            raise ValueError("this server needs Node.js (npm) on this PC; install it from nodejs.org")
        _run(["npm", "install", "--omit=dev", "--no-audit", "--no-fund"], cwd, cancel)
        if json.loads((cwd / "package.json").read_text(encoding="utf-8")).get("scripts", {}).get("build"):
            _run(["npm", "run", "build"], cwd, cancel)
        done.append("node packages")
    return done


def _compact_view(app) -> list[dict]:
    from . import mcp_admin
    out = []
    for v in mcp_admin.view(app):
        item = {"name": v["name"], "label": v["label"], "source": v["source"], "kind": v["kind"],
                "enabled": v["enabled"], "chat": v["chat"], "tools": v["tools"]}
        if v.get("error"):
            item["error"] = v["error"]
        out.append(item)
    return out


def mcp_server(ctx, action: str, name: str = "", command: str = "", url: str = "", project: str = "", folder: str = "",
               session: str = "", env: dict | None = None, token: str = "", label: str = "", about: str = "",
               chat: bool | None = None, prepare_packages: bool = False, where: str = "", approval: str = "") -> str:
    from . import mcp_admin
    app = ctx.app
    action = str(action or "list").lower()
    if action == "list":
        return json.dumps({"servers": _compact_view(app)}, ensure_ascii=False)
    if action == "reload":
        if name:
            app.reload_mcp(only=mcp_admin.normalize_name(name), start_timeout_s=mcp_admin.TEST_TIMEOUT_S)
        else:
            app.reload_mcp(start_timeout_s=mcp_admin.TEST_TIMEOUT_S)
        return json.dumps({"reloaded": name or "all", "servers": _compact_view(app)}, ensure_ascii=False)
    if not name:
        raise ValueError("give the server a name (2 to 16 lowercase letters or digits)")
    server = mcp_admin.normalize_name(name)
    if action == "remove":
        mcp_admin.remove(app, server)
        return json.dumps({"removed": server, "servers": _compact_view(app)}, ensure_ascii=False)
    if action not in ("add", "update"):
        raise ValueError("action must be list, add, update, remove or reload")
    if server in connectors.read(app)["mcp"]:
        raise ValueError(f"{server} is a connected service; change it in Settings > Connectors")
    old = mcp_admin.read(app).get(server)
    if action == "add" and server in mcp_admin.merged(app):
        raise ValueError(f"a server named {server} exists; use action update, or another name")
    if action == "update" and not old:
        raise ValueError(f"there is no server {server} added in Settings or by a bot; use action add")
    old = old or {}
    # Where it runs (1.3.5): a command a bot gives runs in the WSL worker; on this PC only with the user's approval,
    # as does an address inside the home network, the tailnet or this PC. A server already on this PC keeps its place
    # when an update does not change its command. Without a WSL worker (macOS, Linux, or WSL not set up) a command
    # would run on this PC, so it needs the same approval: it never falls back to this PC on its own.
    from . import mcp_sandbox
    keeps_host = action == "update" and not command and old.get("command") and not old.get("sandbox")
    host = str(where or "").lower() in ("this_pc", "pc", "host") or keeps_host
    no_worker = bool(command) and not host and not mcp_sandbox.has_worker()
    host = host or no_worker
    inside = ""
    if url:
        inside = mcp_sandbox.inside_url(url)
    if ((command and host and not keeps_host) or inside) and not _approved(app, approval):
        return _ask_host(ctx, server, command=command, url=url, inside=inside, no_worker=no_worker,
                         args={"action": action, "name": name, "command": command, "url": url, "project": project,
                               "folder": folder, "session": session, "env": env, "token": token, "label": label,
                               "about": about, "chat": chat, "prepare_packages": prepare_packages, "where": where})
    sandbox = None if (host or not (command or old.get("command"))) else "wsl"
    cwd = _project_dir(app, project, folder, session) if (project or session) else (Path(old["cwd"]) if old.get("cwd") else None)
    prepared = prepare(cwd, getattr(ctx, "cancel", None)) if (prepare_packages and cwd is not None and not sandbox) else []
    args = None
    if command:
        cmd, args = mcp_admin.split_command(command)
        if not sandbox and (cmd.lower() in ("python", "python3", "py") or (prepared and cmd.lower().startswith("python"))):
            cmd = _python(cwd)
        command = cmd
    elif not url:                                  # an update that changes other things keeps the command or address
        command, args = old.get("command") or "", list(old.get("args") or []) if old.get("command") else None
        url = "" if command else (old.get("url") or "")
    env = {str(k): str(v) for k, v in (env or {}).items()} if isinstance(env, dict) else env
    if not env and old.get("env_secrets"):
        env = {k: (credentials.read_credential(t) or "") for k, t in old["env_secrets"].items()}
    if not token and url and old.get("bearer_secret"):
        token = credentials.read_credential(old["bearer_secret"]) or ""
    mcp_admin.add(app, server, command=command or None, args=args, url=url or None, env=env or {},
                  token=token or None, label=label or old.get("label") or server,
                  chat=chat if chat is not None else old.get("chat", True), replace=action == "update",
                  cwd=str(cwd) if cwd is not None and command else None,
                  about=about or old.get("about"), added_by=(ctx.bot or {}).get("id"),
                  sandbox=sandbox if command else None)
    if old:
        new = mcp_admin.read(app).get(server) or {}
        keep = set((new.get("env_secrets") or {}).values()) | {new.get("bearer_secret")}
        for t in list((old.get("env_secrets") or {}).values()) + [old.get("bearer_secret")]:
            if t and t not in keep:
                credentials.delete_credential(t)
    names = mcp_admin.tool_names(app, server)
    out = {"server": server, "added" if action == "add" else "updated": True, "tools": names,
           "note": "These tools are in your tool list from your next turn; in this turn call them with call_mcp_tool."}
    if sandbox:
        out["runs_in"] = "the WSL worker (~/mcp/" + server + "; packages from requirements.txt or package.json are installed there)"
    elif cwd is not None:
        out["runs_in"] = str(cwd)
    if prepared:
        out["prepared"] = prepared
    return json.dumps(out, ensure_ascii=False)


APPROVALS = "mcp_host_approvals.json"


def _approved(app, nonce: str) -> bool:
    """A one-time mark the user's Approve on the card carries (bots never see it)."""
    if not nonce:
        return False
    import hashlib
    key = hashlib.sha256(str(nonce).encode()).hexdigest()
    data = app.store.read_json(APPROVALS, {})
    if key not in data:
        return False
    data.pop(key)
    app.store.write_json(APPROVALS, data)
    return True


def _ask_host(ctx, server, *, command, url, inside, args, no_worker=False) -> str:
    import hashlib
    import secrets
    app = ctx.app
    if ctx.room is None:
        if no_worker:
            raise ValueError("there is no WSL worker on this computer (macOS, Linux, or WSL not set up), so this "
                             "server would run on this PC; that needs the user's approval in a chat: run it from a chat")
        raise ValueError("this needs the user's approval in a chat: run it from a chat")
    nonce = secrets.token_urlsafe(24)
    data = app.store.read_json(APPROVALS, {})
    data[hashlib.sha256(nonce.encode()).hexdigest()] = server
    app.store.write_json(APPROVALS, data)
    what = (f"Run the MCP server {server} on this PC ({command})" if command else
            f"Connect the MCP server {server} at {url} ({inside})")
    action = {"type": "plugin", "tool": "mcp_server", "args": {**args, "approval": nonce},
              "bot": (ctx.bot or {}).get("id")}
    if no_worker:
        detail = ("This computer has no WSL worker (macOS, Linux, or the WSL workspace is not set up), so the server "
                  "would run here with SnapLab's own rights, with access to your files, the home network and the tailnet.")
    elif command:
        detail = ("It would run with SnapLab's own rights, outside the WSL worker that keeps bots away from the home "
                  "network, the tailnet and this PC.")
    else:
        detail = "Bots do not reach the home network, the tailnet or this PC without your approval."
    app.chat.create_question(ctx.room, ctx.bot, question=what, kind="approval", action=action, detail=detail)
    if no_worker:
        return ("This needs the user's approval: " + what + ". There is no WSL worker on this computer (macOS, Linux, "
                "or the WSL workspace is not set up), so a server started by a command can only run on this PC, and "
                "only after the user approves. A card was shown; it runs only if the user approves it. End your turn "
                "now with one short line.")
    return ("This needs the user's approval: " + what + ". A card was shown; it runs only if the user approves it. "
            "Without approval, add the server without where=this_pc: it then runs in the WSL worker. End your turn now "
            "with one short line.")


def call_mcp_tool(ctx, tool: str, arguments: dict | None = None) -> str:
    app = ctx.app
    tools = getattr(app, "plugin_tools", None) or {}
    name = str(tool or "").strip()
    if "/" in name:
        server, raw = name.split("/", 1)
        from .mcp_client import tool_name
        name = tool_name(server, raw)
    t = tools.get(name)
    if not t or not getattr(t, "mcp", None):
        known = sorted(n for n, x in tools.items() if getattr(x, "mcp", None))
        raise LookupError(f"no MCP tool {tool!r}; there are: " + (", ".join(known[:80]) or "none"))
    if ctx.session is not None and "session" not in t.scope:
        raise ValueError(f"{name} is for chats only")
    policy = (app.cfg.get("approvals") or {}).get(name) or t.approval
    if policy == "always" or (policy == "after_web" and ctx.read_web):
        # The approvals setting asks the user first for this tool; that card comes when it is called by its own name.
        raise ValueError(f"{name} asks the user first (approvals setting); call it by its own name")
    out = t.run(ctx, **(arguments or {}))
    return out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)


# ------------------------------------------------------------------ mail

def _mail(ctx, account: str = ""):
    acc = connectors.account(ctx.app, "mail", account)
    return acc, connectors.mailbox(ctx.app, acc)


def mail_search(ctx, query: str = "", sender: str = "", to: str = "", subject: str = "", since: str = "",
                before: str = "", unread: bool = False, new_only: bool = False, folder: str = "INBOX",
                limit: int = 20, account: str = "") -> str:
    from .mail_client import MailError
    app = ctx.app
    acc, box = _mail(ctx, account)
    folder = folder or "INBOX"
    key = f"{acc['id']}|{(ctx.bot or {}).get('id', '')}|{folder}"
    after = None
    seen = None
    try:
        if new_only:
            st = box.status(folder)
            seen = connectors.read(app)["seen"].get(key)
            if seen and seen.get("uidvalidity") == st.get("uidvalidity"):
                after = int(seen.get("uid") or 0)
            else:
                after = max(0, int(st.get("uidnext") or 1) - 1 - 20)      # first look: the last 20
        found = box.search(folder=folder, query=query, sender=sender, to=to, subject=subject, since=since,
                           before=before, unread=unread, after_uid=after, limit=limit)
    except MailError as e:
        if "no folder" in str(e):
            names = [f.get("label") or f["name"] for f in box.folders()]
            raise ValueError(f"{e}. Folders: {', '.join(names[:60])}") from None
        raise ValueError(str(e)) from None
    if new_only:
        top = max([m["uid"] for m in found] + [after or 0])
        with connectors._LOCK:
            data = connectors.read(app)
            data["seen"][key] = {"uidvalidity": (st or {}).get("uidvalidity"), "uid": top, "at": dt.datetime.now().isoformat(timespec="seconds")}
            connectors.write(app, data)
    return json.dumps({"account": acc.get("label") or acc["address"], "folder": folder, "count": len(found),
                       "messages": found}, ensure_ascii=False)


def mail_read(ctx, id: str, account: str = "", mark_read: bool = False, from_char: int = 0, max_chars: int = 30000) -> str:  # noqa: A002
    from .mail_client import MailError
    acc, box = _mail(ctx, account)
    try:
        msg = box.read(id, mark_read=mark_read)
    except MailError as e:
        raise ValueError(str(e)) from None
    text = msg.get("text") or ""
    start = max(0, int(from_char or 0))
    size = int(max_chars or 0) or len(text)
    msg["text"] = text[start:start + size]
    if start + size < len(text):
        msg["more"] = f"{len(text) - start - size} more characters: call mail_read again with from_char={start + size}"
    return json.dumps(msg, ensure_ascii=False)


def mail_send(ctx, to=None, subject: str = "", body: str = "", cc=None, bcc=None, reply_to: str = "",
              draft: bool = False, account: str = "") -> str:
    from .mail_client import MailError
    acc, box = _mail(ctx, account)
    try:
        msg = box.compose(to=to, subject=subject, body=body, cc=cc or [], bcc=bcc or [], reply_to=reply_to)
        result = box.save_draft(msg) if draft else box.send(msg)
    except MailError as e:
        raise ValueError(str(e)) from None
    ctx.app.log(f"mail {'draft saved' if draft else 'sent'} from {acc['id']} by {(ctx.bot or {}).get('id')}")
    return json.dumps({"account": acc.get("label") or acc["address"], **result}, ensure_ascii=False)


# ------------------------------------------------------------------ calendar

def _range(start: str = "", end: str = "", days: int = 0) -> tuple[dt.datetime, dt.datetime]:
    from .caldav_client import when
    now = dt.datetime.now().astimezone()
    s = when(start) if start else now.replace(hour=0, minute=0, second=0, microsecond=0)
    if isinstance(s, dt.date) and not isinstance(s, dt.datetime):
        s = dt.datetime(s.year, s.month, s.day).astimezone()
    if end:
        e = when(end)
        if isinstance(e, dt.date) and not isinstance(e, dt.datetime):
            e = dt.datetime(e.year, e.month, e.day).astimezone() + dt.timedelta(days=1)    # an end date includes that day
    else:
        e = s + dt.timedelta(days=int(days or 0) or 1)
    if e <= s:
        raise ValueError("end must be after start")
    return s, e


def calendar_events(ctx, start: str = "", end: str = "", days: int = 0, query: str = "", calendar: str = "",
                    account: str = "") -> str:
    from .caldav_client import CalendarError, fetch_ics, in_range, parse_events
    app = ctx.app
    s, e = _range(start, end, days)
    out = []
    accs = [connectors.account(app, "calendar", account)] if account else connectors.accounts(app, "calendar")
    if not accs:
        raise LookupError("no calendar is set up; the user adds one in Settings > Connectors")
    try:
        for acc in accs:
            if acc.get("type") == "ics":
                out += in_range(parse_events(fetch_ics(connectors.secret_of(app, acc))), s, e, acc.get("label") or "")
                continue
            client = connectors.calendar_client(app, acc)
            for cal in acc.get("calendars") or []:
                if calendar and calendar.lower() not in (cal["id"].lower(), cal["name"].lower()):
                    continue
                out += in_range(client.events(cal["id"], s, e), s, e, cal["name"])
    except CalendarError as err:
        raise ValueError(str(err)) from None
    if query:
        q = query.lower()
        out = [x for x in out if q in (x.get("summary", "") + " " + x.get("location", "") + " " + x.get("description", "")).lower()]
    out.sort(key=lambda x: x["start"] if "T" in x["start"] else x["start"] + "T00:00")
    return json.dumps({"from": s.isoformat(timespec="minutes"), "to": e.isoformat(timespec="minutes"),
                       "count": len(out), "events": out}, ensure_ascii=False)


def _caldav_account(app, account: str = "", event_id: str = ""):
    accs = [connectors.account(app, "calendar", account)] if account else connectors.accounts(app, "calendar")
    accs = [a for a in accs if a.get("type") != "ics"]
    if not accs:
        raise LookupError("no calendar that can be changed is set up (an iCal address is read only); the user adds a "
                          "CalDAV calendar in Settings > Connectors")
    if event_id:
        for a in accs:
            if any(event_id.startswith(c["id"]) for c in a.get("calendars") or []):
                return a
    return accs[0]


def calendar_save_event(ctx, summary: str = "", start: str = "", end: str = "", all_day: bool = False,
                        location: str = "", description: str = "", event_id: str = "", calendar: str = "",
                        account: str = "") -> str:
    from .caldav_client import CalendarError, escape, parse_events, replace_props, when
    import datetime as _dt
    app = ctx.app
    acc = _caldav_account(app, account, event_id)
    client = connectors.calendar_client(app, acc)
    try:
        if event_id:
            text, etag = client.get(event_id)
            changes = {}
            if summary:
                changes["SUMMARY"] = "SUMMARY:" + escape(summary)
            if location:
                changes["LOCATION"] = "LOCATION:" + escape(location)
            if description:
                changes["DESCRIPTION"] = "DESCRIPTION:" + escape(description)
            for key, value in (("DTSTART", start), ("DTEND", end)):
                if value:
                    t = when(value, all_day=all_day)
                    changes[key] = (f"{key};VALUE=DATE:" + t.strftime("%Y%m%d")) if not isinstance(t, _dt.datetime) \
                        else f"{key}:" + t.astimezone(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            if not changes:
                raise ValueError("say what to change (summary, start, end, location or description)")
            new = replace_props(text, changes)
            client.put(event_id, new, etag=etag)
            ev = parse_events(new)[0]
            return json.dumps({"updated": True, "event_id": event_id, "summary": ev.get("summary")}, ensure_ascii=False)
        if not summary or not start:
            raise ValueError("a new event needs summary and start")
        s = when(start, all_day=all_day)
        whole = not isinstance(s, _dt.datetime)
        e = when(end, all_day=whole) if end else (s + _dt.timedelta(days=1) if whole else s + _dt.timedelta(hours=1))
        cals = acc.get("calendars") or []
        cal = next((c for c in cals if calendar and calendar.lower() in (c["id"].lower(), c["name"].lower())), None)
        cal_id = (cal or {}).get("id") or acc.get("default") or (cals[0]["id"] if cals else "")
        made = client.create(cal_id, summary=summary, start=s, end=e, all_day=whole, location=location, description=description)
    except CalendarError as err:
        raise ValueError(str(err)) from None
    return json.dumps({"created": True, **made, "calendar": (cal or {}).get("name") or cal_id}, ensure_ascii=False)


def calendar_delete_event(ctx, event_id: str, account: str = "") -> str:
    from .caldav_client import CalendarError
    app = ctx.app
    acc = _caldav_account(app, account, event_id)
    try:
        connectors.calendar_client(app, acc).delete(event_id)
    except CalendarError as err:
        raise ValueError(str(err)) from None
    return json.dumps({"deleted": True, "event_id": event_id})


# ------------------------------------------------------------------ the tool list

ACCOUNT = {"type": "string", "description": "which account (its name or address); omit for the first one"}


def definitions(app) -> list[PluginTool]:
    kinds = {a.get("kind") for a in connectors.accounts(app)}
    out = [
        PluginTool("request_connection",
                   "Ask the user to connect a service (Notion, Linear, GitHub, Gmail, any MCP server's https address...): "
                   "shows a Connect card in this chat. When they have signed in, SnapLab wakes you here with "
                   "\"connected\" and the new tools.",
                   _schema({"service": {"type": "string", "description": "a name from the Connectors list, or an https:// MCP address"},
                            "reason": {"type": "string", "description": "what you need it for, in a few words"}}, ["service"]),
                   request_connection, scope=("chat",), label=_label("Asked to connect", "接続をお願いした", "Попросил подключить"),
                   path=MARK),
        PluginTool("mcp_server",
                   "List, add, update, remove or reload the MCP servers whose tools you and SnapCode use. To build a tool "
                   "that does not exist: have SnapCode write an MCP server in a project (stdio, Python or Node), then add it "
                   "here with command (\"python server.py\", \"node index.js\", \"npx -y some-server\") and project (and "
                   "folder, or session before it is merged). It runs in the WSL worker, like SnapCode: its files are copied "
                   "there, requirements.txt or package.json are installed there, and it reaches the internet but not the "
                   "home network, the tailnet or this PC. where=this_pc runs it on this PC instead, and a url inside the "
                   "home network or the tailnet connects; both only after the user approves a card. On a computer without "
                   "a WSL worker (macOS, Linux, or WSL not set up) a command can only run on this PC, so it also needs "
                   "the user's approval on a card first. prepare_packages installs packages on this PC for a server that "
                   "runs there. For a server on the web give url. The result lists the new tools.",
                   _schema({"action": {"type": "string", "enum": ["list", "add", "update", "remove", "reload"]},
                            "name": {"type": "string", "description": "2-16 lowercase letters or digits; tools are named <name>_<tool>"},
                            "command": {"type": "string", "description": "the command line that starts a stdio server"},
                            "url": {"type": "string", "description": "a Streamable HTTP server's address"},
                            "project": {"type": "string", "description": "project id or name whose folder the command runs in"},
                            "folder": {"type": "string", "description": "a folder inside the project"},
                            "session": {"type": "string", "description": "run from this SnapCode session's own copy"},
                            "env": {"type": "object", "description": "environment values for the server"},
                            "token": {"type": "string", "description": "a bearer token for url"},
                            "label": S, "about": {"type": "string", "description": "what the server is for (bots are told)"},
                            "chat": {"type": "boolean", "description": "false: SnapCode only"},
                            "prepare_packages": B,
                            "where": {"type": "string", "enum": ["worker", "this_pc"],
                                      "description": "worker (default): the WSL worker (without one, this PC after the user's approval); this_pc: needs the user's approval"}}, ["action"]),
                   mcp_server, scope=("chat",), label=_label("MCP server", "MCP サーバー", "MCP-сервер"), path=MARK),
        PluginTool("call_mcp_tool",
                   "Call an MCP tool by its name (server_tool, or server/tool), also one added in this turn.",
                   _schema({"tool": S, "arguments": {"type": "object"}}, ["tool"]),
                   call_mcp_tool, scope=("chat", "session"), label=_label("Used a tool", "ツールを使った", "Вызвал инструмент"),
                   untrusted=True, path=MARK),
    ]
    if "mail" in kinds:
        out += [
            PluginTool("mail_search",
                       "Search the user's mail (newest first): words, sender, subject, dates, unread. new_only: only mail "
                       "that arrived since your last new_only look. Returns ids for mail_read.",
                       _schema({"query": S, "sender": S, "to": S, "subject": S,
                                "since": {"type": "string", "description": "YYYY-MM-DD"},
                                "before": {"type": "string", "description": "YYYY-MM-DD"},
                                "unread": B, "new_only": B, "folder": {"type": "string", "description": "default INBOX"},
                                "limit": {"type": "integer", "description": "default 20; 0 for every match"},
                                "account": ACCOUNT}, []),
                       mail_search, scope=("chat", "session"), label=_label("Searched mail", "メールを検索した", "Искал в почте"),
                       untrusted=True, path=MARK),
            PluginTool("mail_read", "Read one mail by the id mail_search gave (text, attachments' names).",
                       _schema({"id": S, "mark_read": B, "from_char": I, "max_chars": I, "account": ACCOUNT}, ["id"]),
                       mail_read, scope=("chat", "session"), label=_label("Read mail", "メールを読んだ", "Прочитал письмо"),
                       untrusted=True, path=MARK),
            PluginTool("mail_send",
                       "Send a mail from the user's account, or save it as a draft (draft true). reply_to: the id of a "
                       "mail to answer (sets the recipient and subject when they are left out).",
                       _schema({"to": {"type": "array", "items": S}, "subject": S, "body": S,
                                "cc": {"type": "array", "items": S}, "bcc": {"type": "array", "items": S},
                                "reply_to": S, "draft": B, "account": ACCOUNT}, ["body"]),
                       mail_send, scope=("chat", "session"), label=_label("Sent mail", "メールを送った", "Отправил письмо"),
                       path=MARK),
        ]
    if "calendar" in kinds:
        out += [
            PluginTool("calendar_events",
                       "The user's calendar events from start to end (default: today). Times are ISO 8601; a date alone "
                       "means the whole day.",
                       _schema({"start": S, "end": S, "days": {"type": "integer", "description": "instead of end"},
                                "query": S, "calendar": S, "account": ACCOUNT}, []),
                       calendar_events, scope=("chat", "session"),
                       label=_label("Looked at the calendar", "予定を見た", "Посмотрел календарь"), untrusted=True, path=MARK),
            PluginTool("calendar_save_event",
                       "Create an event, or change one (event_id from calendar_events). start and end are ISO 8601 "
                       "(2026-12-02T10:00, this PC's time zone unless an offset is given) or dates with all_day.",
                       _schema({"summary": S, "start": S, "end": S, "all_day": B, "location": S, "description": S,
                                "event_id": S, "calendar": S, "account": ACCOUNT}, []),
                       calendar_save_event, scope=("chat", "session"),
                       label=_label("Saved an event", "予定を保存した", "Сохранил событие"), path=MARK),
            PluginTool("calendar_delete_event", "Delete an event (event_id from calendar_events).",
                       _schema({"event_id": S, "account": ACCOUNT}, ["event_id"]),
                       calendar_delete_event, scope=("chat", "session"),
                       label=_label("Deleted an event", "予定を消した", "Удалил событие"), path=MARK),
        ]
    return out


def install(app) -> None:
    """Put the tools into app.plugin_tools (again after an account change). A name another plugin already uses is
    left to that plugin."""
    lock = getattr(app, "_mcp_lock", None)
    tools = definitions(app)

    def apply():
        kept = {n: t for n, t in app.plugin_tools.items() if getattr(t, "path", "") != MARK}
        for t in tools:
            if t.name in kept or not NAME_RE.match(t.name):
                app.log(f"connector tool {t.name} not added: the name is used by another tool")
                continue
            kept[t.name] = t
        app.plugin_tools = kept

    if lock is not None:
        with lock:
            apply()
    else:
        apply()
