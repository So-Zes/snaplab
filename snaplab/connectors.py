"""Connectors: Settings > Connectors, the in-chat Connect card, and mail and calendar accounts.

Three kinds of connection, all kept in <data>/connectors.json (secrets only in the OS credential store):

- "mcp": an official remote MCP server signed in with OAuth (connector_catalog.py lists them, mcp_oauth.py signs
  in). Connected servers join the MCP servers (mcp_admin.merged adds mcp_entries), so their tools reach chat bots
  and SnapCode at once through app.reload_mcp(only=name), without a restart.
- "mail": IMAP and SMTP with an app password (mail_client.py).
- "calendar": CalDAV with an app password, or a private iCal address for reading (caldav_client.py).

Sign-in (start -> the service's page -> finish): the redirect address is this PC's loopback address when the request
came from the PC (http://127.0.0.1:<port>/connectors/callback) and the tailnet's https address when it came from a
phone through `tailscale serve` (https://<pc>.<tailnet>.ts.net:<port>/connectors/callback). The callback needs no
device cookie: the one-time `state` (with PKCE) proves the sign-in was started here, and a phone's browser may not
carry the app's cookie. When a service only accepts this PC's address and the user is on the phone, the user can
paste the address the browser ended on ("finish" with url).

The Connect card: a bot calls request_connection (connector_tools.py); the card in the chat runs the same sign-in,
and when it finishes the bot is woken in that chat with "connected" and its new tools, so it can carry on.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import threading
import time
import urllib.parse
import weakref
from pathlib import Path

from . import connector_catalog as catalog
from . import mcp_oauth
from .store import now_iso

FILE = "connectors.json"
CALLBACK_PATH = "/connectors/callback"
FLOW_KEEP_S = 24 * 3600            # an unfinished sign-in is forgotten after a day
_LOCK = threading.RLock()
_BEARERS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()
_FLOWS: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


class NeedsClient(ValueError):
    """The service accepts only clients registered with it: the user pastes a client ID first."""
    error_code = "connectors_needs_client"


# ------------------------------------------------------------------ the file

def read(app) -> dict:
    data = app.store.read_json(FILE, {})
    data = data if isinstance(data, dict) else {}
    for key in ("mcp", "accounts", "clients", "registrations", "seen"):
        if not isinstance(data.get(key), dict):
            data[key] = {}
    return data


def write(app, data: dict) -> None:
    app.store.write_json(FILE, data)


def target(app, *parts: str) -> str:
    """A credential store name for this data folder (two SnapLab installations on one PC never share one)."""
    base = hashlib.sha256(str(Path(app.cfg["data_dir"]).resolve()).encode()).hexdigest()[:12]
    return ("SNAPLAB_CONN_" + base + "_" + "_".join(re.sub(r"[^A-Za-z0-9]+", "", p) for p in parts))[:180]


def settings(app) -> dict:
    return app.cfg.get("connectors") or {}


def publish(app) -> None:
    app.bus.publish("connectors.updated", {})


# ------------------------------------------------------------------ MCP connections as MCP servers

def bearer(app, name: str) -> mcp_oauth.Bearer:
    per_app = _BEARERS.setdefault(app, {})
    if name not in per_app:
        rec = read(app)["mcp"].get(name) or {}
        per_app[name] = mcp_oauth.Bearer(name, lambda: read(app)["mcp"].get(name),
                                         on_status=lambda status, reason, **kw: set_status(app, name, status, reason, **kw),
                                         guard=app.guard, label=rec.get("label") or name)
    return per_app[name]


def mcp_entries(app) -> dict:
    """The connected services as MCP server settings (mcp_admin.merged adds them; Settings wins a name clash)."""
    out = {}
    for name, rec in read(app)["mcp"].items():
        if not isinstance(rec, dict) or not rec.get("url"):
            continue
        conf = {"url": rec["url"], "label": rec.get("label") or name, "chat": rec.get("chat", True) is not False,
                "about": rec.get("about") or "", "connector": rec.get("service") or name}
        if rec.get("token_target"):
            conf["auth_provider"] = bearer(app, name)
        out[name] = conf
    return out


def set_status(app, name: str, status: str, reason: str = "", scope: str = "") -> None:
    changed = False
    with _LOCK:
        data = read(app)
        rec = data["mcp"].get(name)
        if not rec:
            return
        if rec.get("status") != status:
            changed = True
        rec.update(status=status, reason=str(reason or "")[:200], checked=now_iso())
        if scope:
            rec["step_up_scope"] = mcp_oauth.union_scope(rec.get("step_up_scope") or "", scope)
        write(app, data)
    if changed:
        app.log(f"connector {name}: {status}" + (f" ({reason})" if reason else ""))
        if status == "needs_signin":
            try:
                app.act("connector", "connectors.act.signin", ref=name, service=rec.get("label") or name)
            except Exception:  # noqa: BLE001 - an activity line must never break a tool call
                pass
        publish(app)


def free_name(app, wanted: str) -> str:
    from . import mcp_admin
    base = re.sub(r"[^a-z0-9]", "", str(wanted or "").lower())
    base = re.sub(r"^[0-9]+", "", base)[:14] or "service"
    if len(base) < 2:
        base += "mcp"
    taken = set((app.cfg.get("mcp_servers") or {})) | set(mcp_admin.read(app)) | set(read(app)["mcp"])
    name, n = base, 2
    while name in taken:
        name, n = f"{base[:14]}{n}", n + 1
    return name


# ------------------------------------------------------------------ which service

def entry_for(app, service: str = "", url: str = "", label: str = "") -> dict:
    """A catalog entry, an existing connection's service, or "another service" at an address."""
    found = catalog.get(service) if service else None
    if found:
        return found
    rec = read(app)["mcp"].get(str(service or ""))
    if rec:
        return catalog.BY_ID.get(rec.get("service")) or {"id": rec.get("service") or service, "name": rec.get("label") or service,
                                                         "url": rec["url"], "auth": "dynamic", "about": rec.get("about") or ""}
    address = url or (service if str(service).startswith(("http://", "https://")) else "")
    if not address:
        raise LookupError(f"no such service {service!r}; use a name from the Connectors list or the server's https:// address")
    u = urllib.parse.urlsplit(address)
    if u.scheme not in ("https", "http") or not u.netloc:
        raise ValueError("enter the server's full https:// address")
    if u.scheme == "http" and (u.hostname or "") not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("use the server's https:// address (sign-in needs https)")
    host = (u.hostname or "service").lower()
    parts = [p for p in host.split(".") if p not in ("www", "mcp", "api", "com", "net", "org", "io", "app", "dev", "ai", "co")
             and not p.isdigit()]
    ident = re.sub(r"^[0-9]+", "", re.sub(r"[^a-z0-9]", "", parts[0] if parts else ""))[:14] or "custom"
    return {"id": ident, "name": (label or (parts[0] if parts else host)).strip()[:40], "url": address, "auth": "dynamic",
            "about": "", "custom": True}


def connection_for(app, entry: dict) -> tuple[str | None, dict | None]:
    for name, rec in read(app)["mcp"].items():
        if rec.get("service") == entry["id"] and (not entry.get("custom") or rec.get("url") == entry["url"]):
            return name, rec
    return None, None


# ------------------------------------------------------------------ redirect addresses

def redirect_uri(app, via_phone: bool = False) -> str | None:
    base = settings(app).get("redirect_base")
    if not base:
        if via_phone:
            base = app.phone.url()
        elif app.cfg.get("local_mode") or not app.public_url:
            base = f"http://127.0.0.1:{app.cfg.get('listen_port', 18445)}"
        else:
            base = app.public_url
    return (base.rstrip("/") + CALLBACK_PATH) if base else None


def redirects(app) -> dict:
    out = {"pc": redirect_uri(app, False)}
    try:
        if app.phone.enabled and app.phone.url():
            out["phone"] = redirect_uri(app, True)
    except Exception:  # noqa: BLE001 - phone access may not be set up
        pass
    return out


# ------------------------------------------------------------------ clients

def _client_key(entry: dict) -> str:
    return entry.get("provider") or entry["id"]


def save_client(app, service: str, client_id: str, client_secret: str = "", entry: dict | None = None) -> dict:
    """A client ID (and secret) the user registered with a service (Google, GitHub, Slack, ...)."""
    entry = entry or entry_for(app, service)
    client_id = str(client_id or "").strip()
    if not client_id or len(client_id) > 500 or any(c.isspace() for c in client_id):
        raise ValueError("paste the client ID from the service's developer console")
    key = _client_key(entry)
    with _LOCK:
        data = read(app)
        old = data["clients"].get(key) or {}
        rec = {"client_id": client_id, "saved": now_iso()}
        if client_secret:
            rec["secret_target"] = target(app, "client", key)
            mcp_oauth.save_secret(rec["secret_target"], str(client_secret).strip())
            app.guard.add(str(client_secret).strip())
        elif old.get("secret_target"):
            mcp_oauth.save_secret(old["secret_target"], None)
        data["clients"][key] = rec
        write(app, data)
    publish(app)
    return rec


def _auth_method(meta: dict, has_secret: bool) -> str:
    if not has_secret:
        return "none"
    methods = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
    for m in ("client_secret_basic", "client_secret_post"):
        if m in methods:
            return m
    return "client_secret_basic"


def _client(app, data: dict, entry: dict, meta: dict, redirect: str, scope: str) -> dict:
    user = data["clients"].get(_client_key(entry))
    if user:
        secret = mcp_oauth.load_secret(user["secret_target"]) if user.get("secret_target") else None
        if secret:
            app.guard.add(secret)
        return {"client_id": user["client_id"], "client_secret": secret, "auth_method": _auth_method(meta, bool(secret)),
                "how": "user", "secret_target": user.get("secret_target")}
    if entry.get("auth") == "client":
        raise NeedsClient(f"{entry['name']} only accepts sign-in apps registered with it. Create one (docs/connectors.md) "
                          "and paste its client ID and secret, then press Connect again.")
    issuer = meta.get("issuer") or meta.get("authorization_endpoint")
    key = f"{issuer}|{redirect}"
    reg = data["registrations"].get(key)
    if reg:
        secret = mcp_oauth.load_secret(reg["secret_target"]) if reg.get("secret_target") else None
        if secret:
            app.guard.add(secret)
        return {**reg, "client_secret": secret}
    try:
        reg = mcp_oauth.register(meta, [redirect], scope=scope, client_metadata_url=settings(app).get("client_metadata_url"),
                                 software_version=getattr(app, "version", ""), native=redirect.startswith("http://"))
    except mcp_oauth.OAuthError as e:
        if str(e) == "needs_client":
            raise NeedsClient(f"{entry['name']} does not let apps register themselves. Create a sign-in app with the "
                              "service (docs/connectors.md) and paste its client ID, then press Connect again.") from None
        raise
    secret = reg.pop("client_secret", None)
    if secret:
        reg["secret_target"] = target(app, "reg", hashlib.sha256(key.encode()).hexdigest()[:16])
        mcp_oauth.save_secret(reg["secret_target"], secret)
        app.guard.add(secret)
    reg["issuer"], reg["registered"] = issuer, now_iso()
    with _LOCK:
        fresh = read(app)
        fresh["registrations"][key] = reg
        write(app, fresh)
    return {**reg, "client_secret": secret}


# ------------------------------------------------------------------ sign-in

def _flows(app) -> dict:
    flows = _FLOWS.setdefault(app, {})
    for state in [s for s, f in flows.items() if time.time() - f["created"] > FLOW_KEEP_S]:
        flows.pop(state, None)
    return flows


def start(app, service: str = "", *, via_phone: bool = False, url: str = "", label: str = "", client_id: str = "",
          client_secret: str = "", room: str = "", card: str = "", bot: str = "", chat: bool = True) -> dict:
    """Begin connecting a service. {"url": the sign-in page to open, "state", "name"} or {"done": True, ...} when the
    server needs no sign-in."""
    entry = entry_for(app, service, url, label)
    if client_id:
        save_client(app, entry["id"], client_id, client_secret, entry=entry)
    name, rec = connection_for(app, entry)
    name = name or free_name(app, entry["id"])
    redirect = redirect_uri(app, via_phone)
    if not redirect:
        raise ValueError("SnapLab does not know its phone address yet; finish Settings > Phone access, or connect on the PC")
    if entry.get("auth") == "metadata" and not settings(app).get("client_metadata_url"):
        raise NeedsClient(f"{entry['name']} accepts only apps that publish a client metadata document on the Internet. "
                          "See docs/connectors.md (connectors.client_metadata_url).")
    try:
        disc = mcp_oauth.discover(entry["url"], static=entry.get("oauth"))
    except mcp_oauth.OAuthError as e:
        raise ValueError(f"{entry['name']}: {e}") from None
    if disc["open"]:
        _save_connection(app, name, entry, tokens=None, auth=None, chat=chat)
        result = _after_connect(app, name, {"room": room, "card": card, "bot": bot, "label": entry["name"]})
        return {"done": True, **result}
    meta = disc["as"]
    scope = mcp_oauth.union_scope(disc["scope"], (rec or {}).get("scope") or "", (rec or {}).get("step_up_scope") or "")
    client = _client(app, read(app), entry, meta, redirect, scope)
    verifier, challenge = mcp_oauth.pkce_pair()
    state = secrets.token_urlsafe(32)
    _flows(app)[state] = {"created": time.time(), "name": name, "entry": entry, "meta": meta, "client": client,
                          "verifier": verifier, "redirect_uri": redirect, "resource": disc["resource"], "scope": scope,
                          "room": room, "card": card, "bot": bot, "chat": chat}
    link = mcp_oauth.authorize_url(meta, client["client_id"], redirect, state=state, challenge=challenge, scope=scope,
                                   resource=disc["resource"], extra=(entry.get("oauth") or {}).get("extra"))
    if card and room:
        _update_card(app, room, card, state="signing_in")
    return {"url": link, "state": state, "name": name, "redirect_uri": redirect, "service": entry["id"]}


def finish(app, params: dict) -> dict:
    """The service sent the user back with ?code=...&state=... (or ?error=...)."""
    state = str(params.get("state") or "")
    flow = _flows(app).pop(state, None) if state else None
    if not flow:
        raise ValueError("This sign-in is unknown or was already used. Press Connect again.")
    label = flow["entry"]["name"]
    if params.get("error"):
        why = str(params.get("error_description") or params.get("error"))[:200]
        if flow.get("card") and flow.get("room"):
            _update_card(app, flow["room"], flow["card"], state="failed", error=why)
        raise ValueError(f"{label} did not connect: {why}")
    code = str(params.get("code") or "")
    if not code:
        raise ValueError("The address has no sign-in code. Paste the whole address the browser ended on.")
    try:
        mcp_oauth.check_issuer(flow["meta"], params)
        tokens = mcp_oauth.exchange(flow["meta"], flow["client"], code=code, verifier=flow["verifier"],
                                    redirect_uri=flow["redirect_uri"], resource=flow["resource"])
    except mcp_oauth.OAuthError as e:
        if flow.get("card") and flow.get("room"):
            _update_card(app, flow["room"], flow["card"], state="failed", error=str(e))
        raise ValueError(f"{label} did not connect: {e}") from None
    for key in ("access_token", "refresh_token", "id_token"):
        if tokens.get(key):
            app.guard.add(str(tokens[key]))
    meta, client = flow["meta"], flow["client"]
    auth = {"issuer": meta.get("issuer") or "", "authorization_endpoint": meta["authorization_endpoint"],
            "token_endpoint": meta["token_endpoint"], "client_id": client["client_id"],
            "auth_method": client.get("auth_method") or "none", "resource": flow["resource"],
            "redirect_uri": flow["redirect_uri"], "how": client.get("how") or ""}
    if client.get("secret_target"):
        auth["client_secret_target"] = client["secret_target"]
    _save_connection(app, flow["name"], flow["entry"], tokens=tokens, auth=auth, scope=flow["scope"], chat=flow.get("chat", True))
    return _after_connect(app, flow["name"], {**flow, "label": label})


def finish_pasted(app, text: str) -> dict:
    """The address the browser ended on, pasted by the user (a phone that cannot reach this PC's loopback address)."""
    raw = str(text or "").strip()
    query = urllib.parse.urlsplit(raw).query if "://" in raw or raw.startswith("/") else raw.lstrip("?")
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query).items() if v}
    if not params.get("state"):
        raise ValueError("Paste the whole address the browser ended on (it contains code= and state=).")
    return finish(app, params)


def _save_connection(app, name: str, entry: dict, *, tokens: dict | None, auth: dict | None, scope: str = "",
                     chat: bool = True) -> None:
    with _LOCK:
        data = read(app)
        old = data["mcp"].get(name) or {}
        rec = {"service": entry["id"], "label": entry["name"], "url": entry["url"], "about": entry.get("about") or "",
               "chat": old.get("chat", chat), "status": "connected", "reason": "", "connected_at": now_iso(),
               "custom": bool(entry.get("custom")), "scope": scope}
        if tokens:
            rec["token_target"] = target(app, "mcp", name, "tokens")
            mcp_oauth.save_tokens(rec["token_target"], tokens)
            rec["account"] = mcp_oauth.account_of(tokens)
            rec["refresh"] = bool(tokens.get("refresh_token"))
        if auth:
            rec["auth"] = auth
        data["mcp"][name] = rec
        write(app, data)
    b = _BEARERS.get(app, {}).get(name)
    if b:
        b.reset()


def _after_connect(app, name: str, flow: dict) -> dict:
    from . import mcp_admin
    app.reload_mcp(only=name, start_timeout_s=60)
    tools = mcp_admin.tool_names(app, name)
    error = (getattr(app, "mcp_errors", {}) or {}).get(name)
    rec = read(app)["mcp"].get(name) or {}
    app.log(f"connector {name} connected ({len(tools)} tools)")
    try:
        app.act("connector", "connectors.act.connected", ref=name, service=rec.get("label") or name)
    except Exception:  # noqa: BLE001
        pass
    if flow.get("room") and flow.get("card"):
        _update_card(app, flow["room"], flow["card"], state="connected", account=rec.get("account") or "", name=name)
    if flow.get("room") and flow.get("bot"):
        _wake(app, flow, name, rec, tools, error)
    publish(app)
    return {"name": name, "label": rec.get("label") or name, "account": rec.get("account") or "", "tools": tools,
            "error": error}


def disconnect(app, name: str) -> None:
    from . import mcp_client
    with _LOCK:
        data = read(app)
        rec = data["mcp"].pop(name, None)
        if rec is None:
            raise LookupError("no such connection")
        if rec.get("token_target"):
            mcp_oauth.save_tokens(rec["token_target"], None)
        write(app, data)
    _BEARERS.get(app, {}).pop(name, None)
    app.reload_mcp(only=name)
    mcp_client.forget_cached(app.cfg, name)
    app.log(f"connector {name} disconnected")
    publish(app)


def update(app, name: str, *, chat=None) -> None:
    with _LOCK:
        data = read(app)
        rec = data["mcp"].get(name)
        if not rec:
            raise LookupError("no such connection")
        if chat is not None:
            rec["chat"] = bool(chat)
        write(app, data)
    app.reload_mcp(only=name)
    publish(app)


# ------------------------------------------------------------------ the Connect card in a chat

def _find_message(app, room: str, mid: str) -> dict | None:
    return next((m for m in app.store.messages(room, 0) if m.get("id") == mid), None)


def _update_card(app, room: str, mid: str, **changes) -> None:
    with _LOCK:
        m = _find_message(app, room, mid)
        if not m or not isinstance(m.get("connector_card"), dict):
            return
        m["connector_card"] = {**m["connector_card"], **changes}
        app.store.add_message(room, m, touch_room=False)
    app.bus.publish("message.new", {"room": room, "message": m})


def request_card(app, room: dict, bot: dict, service: str, reason: str = "") -> tuple[dict, dict]:
    """Post a Connect card in the chat. (the message, the catalog entry)."""
    entry = entry_for(app, service)
    reason = " ".join(str(reason or "").split())[:300]
    data = read(app)
    needs_client = entry.get("auth") == "client" and _client_key(entry) not in data["clients"]
    card = {"service": entry["id"], "label": entry["name"], "reason": reason, "bot": bot["id"], "state": "open",
            "auth": entry.get("auth") or "dynamic", "needs_client": needs_client, "token_ok": bool(entry.get("token_ok"))}
    if entry.get("custom"):
        card["url"] = entry["url"]
    text = (f"[Connection request] {bot.get('name') or 'A bot'} asked the user to connect {entry['name']}"
            + (f" ({reason})" if reason else "") + ". A Connect card is shown here; SnapLab says so in this chat when "
            "the sign-in is done.")
    msg = app.store.add_message(room["id"], {"role": "system", "key": "connectors.card.asked",
                                             "vars": {"bot": bot.get("name") or "", "service": entry["name"]},
                                             "text": text, "connector_card": card})
    app.bus.publish("message.new", {"room": room["id"], "message": msg})
    app.bus.publish("room.updated", {"room": app.store.room(room["id"])})
    return msg, entry


def _wake(app, flow: dict, name: str, rec: dict, tools: list[str], error: str | None) -> None:
    room_id, bot_id = flow["room"], flow["bot"]
    room = app.store.room(room_id)
    if not room or bot_id not in (room.get("bots") or []) or not app.store.bot(bot_id):
        return
    card = (_find_message(app, room_id, flow.get("card") or "") or {}).get("connector_card") or {}
    label = rec.get("label") or name
    shown = ", ".join(tools[:40]) + (f" and {len(tools) - 40} more" if len(tools) > 40 else "")
    text = (f"[SnapLab] connected: {label} is connected now" + (f" (account {rec['account']})" if rec.get("account") else "")
            + ". " + (f"Its tools: {shown}." if tools else f"Its tools are not listed yet ({error or 'no tools'}); "
                      "mcp_server with action reload lists them again.")
            + (f" You asked for it because: {card.get('reason')}." if card.get("reason") else "")
            + " Carry on with that task now; the tools are in your list from this turn on (call_mcp_tool also calls them).")
    m = app.store.add_message(room_id, {"role": "system", "key": "connectors.card.done",
                                        "vars": {"service": label, "account": rec.get("account") or ""},
                                        "text": text, "connector_done": name})
    app.bus.publish("message.new", {"room": room_id, "message": m})
    app.bus.publish("room.updated", {"room": app.store.room(room_id)})
    app.chat._enqueue(room_id, bot_id, m["id"], 1)


# ------------------------------------------------------------------ what bots are told

def prompt_block(app) -> str:
    """A few lines for the bot's instructions: what can be connected and what needs the user again."""
    data = read(app)
    connected = {rec.get("service") for rec in data["mcp"].values()}
    again = [f"{n} ({r.get('label')})" for n, r in data["mcp"].items() if r.get("status") == "needs_signin"]
    open_ = [e["id"] for e in catalog.CATALOG if e["id"] not in connected]
    lines = ["# Connectors",
             "To use a service that is not connected yet, call request_connection(service, reason): it shows the user a "
             "Connect card in this chat, and SnapLab wakes you here with \"connected\" and the new tools when they have "
             "signed in. Not connected yet: " + ", ".join(open_) + ". Any other MCP server's https address works too. "
             "To build a tool that does not exist, have SnapCode write an MCP server and register it with mcp_server."]
    if again:
        lines.append("Waiting for the user to sign in again: " + ", ".join(again) + " (request_connection shows the card).")
    accounts = [a for a in data["accounts"].values() if isinstance(a, dict)]
    mail = [a.get("label") or a.get("address") for a in accounts if a.get("kind") == "mail"]
    cal = [a.get("label") for a in accounts if a.get("kind") == "calendar"]
    if mail:
        lines.append("Mail accounts (mail_search, mail_read, mail_send): " + ", ".join(str(x) for x in mail) + ".")
    if cal:
        lines.append("Calendars (calendar_events, calendar_save_event, calendar_delete_event): " + ", ".join(str(x) for x in cal) + ".")
    if not mail and not cal:
        lines.append("Mail and calendar accounts are added by the user in Settings > Connectors.")
    return "\n".join(lines)


# ------------------------------------------------------------------ mail and calendar accounts

def accounts(app, kind: str | None = None) -> list[dict]:
    return [a for a in read(app)["accounts"].values() if isinstance(a, dict) and (kind is None or a.get("kind") == kind)]


def account(app, kind: str, ident: str = "") -> dict:
    found = accounts(app, kind)
    if not found:
        raise LookupError(f"no {kind} account is set up; the user adds one in Settings > Connectors")
    if not ident:
        return found[0]
    key = str(ident).strip().lower()
    for a in found:
        if key in (a["id"].lower(), str(a.get("label") or "").lower(), str(a.get("address") or "").lower()):
            return a
    raise LookupError(f"no {kind} account {ident!r}; there are: " + ", ".join(a.get("label") or a["id"] for a in found))


def secret_of(app, acc: dict) -> str:
    value = mcp_oauth.load_secret(acc["secret_target"]) if acc.get("secret_target") else None
    if value:
        app.guard.add(value)
    return value or ""


def mailbox(app, acc: dict):
    from .mail_client import Mailbox
    return Mailbox(acc, secret_of(app, acc))


def calendar_client(app, acc: dict):
    from .caldav_client import CalDAV
    return CalDAV(acc["url"], acc.get("username") or "", secret_of(app, acc))


def save_account(app, body: dict) -> dict:
    """Add or change a mail or calendar account after testing it. The password goes to the credential store."""
    kind = str(body.get("kind") or "")
    ident = str(body.get("id") or "")
    with _LOCK:
        existing = read(app)["accounts"].get(ident) if ident else None
    password = str(body.get("password") or "")
    if existing and not password:
        password = secret_of(app, existing)
    if kind == "mail":
        from .mail_client import PRESETS, MailError, Mailbox, check_conf
        preset = PRESETS.get(str(body.get("preset") or "other"), PRESETS["other"])
        merged = {**{k: v for k, v in preset.items() if k not in ("label", "help")},
                  **{k: v for k, v in body.items() if v not in (None, "") and k not in ("password", "kind", "id", "label")}}
        try:
            conf = check_conf(merged)
            if not password:
                raise MailError("enter the app password")
            result = Mailbox(conf, password).check()
        except MailError as e:
            raise ValueError(str(e)) from None
        rec = {"kind": "mail", "preset": str(body.get("preset") or "other"), **conf,
               "label": str(body.get("label") or conf["address"]).strip()[:60], "checked": now_iso(),
               "inbox": result.get("inbox")}
    elif kind == "calendar":
        from .caldav_client import CalDAV, CalendarError, fetch_ics, parse_events
        ctype = "ics" if str(body.get("type") or "") == "ics" or str(body.get("preset") or "") == "ics" else "caldav"
        url = str(body.get("url") or (existing or {}).get("url") or "").strip()
        try:
            if ctype == "ics":
                if not url and existing and existing.get("secret_target"):
                    url = secret_of(app, existing)
                count = len(parse_events(fetch_ics(url)))
                rec = {"kind": "calendar", "type": "ics", "label": str(body.get("label") or "Calendar").strip()[:60],
                       "events": count, "checked": now_iso(), "read_only": True}
                password = url              # the private address is the secret
            else:
                client = CalDAV(url, str(body.get("username") or "").strip(), password)
                cals = client.calendars()
                rec = {"kind": "calendar", "type": "caldav", "url": url, "username": str(body.get("username") or "").strip(),
                       "label": str(body.get("label") or (cals[0]["name"] if cals else "Calendar")).strip()[:60],
                       "calendars": cals, "default": body.get("default") or next((c["id"] for c in cals if not c.get("read_only")), cals[0]["id"]),
                       "checked": now_iso(), "preset": str(body.get("preset") or "other")}
        except CalendarError as e:
            raise ValueError(str(e)) from None
    else:
        raise ValueError("kind must be mail or calendar")
    with _LOCK:
        data = read(app)
        if not ident or ident not in data["accounts"]:
            n = 1
            while f"{kind}{n}" in data["accounts"]:
                n += 1
            ident = f"{kind}{n}"
        rec["id"] = ident
        rec["secret_target"] = target(app, "acct", ident)
        if password:
            mcp_oauth.save_secret(rec["secret_target"], password)
            app.guard.add(password)
        data["accounts"][ident] = rec
        write(app, data)
    _refresh_tools(app)
    publish(app)
    return {k: v for k, v in rec.items() if k != "secret_target"}


def remove_account(app, ident: str) -> None:
    with _LOCK:
        data = read(app)
        rec = data["accounts"].pop(ident, None)
        if rec is None:
            raise LookupError("no such account")
        if rec.get("secret_target"):
            mcp_oauth.save_secret(rec["secret_target"], None)
        data["seen"] = {k: v for k, v in data["seen"].items() if not k.startswith(ident + "|")}
        write(app, data)
    _refresh_tools(app)
    publish(app)


def _refresh_tools(app) -> None:
    try:
        from . import connector_tools
        connector_tools.install(app)
    except Exception as e:  # noqa: BLE001 - the tools come back at the next start
        app.log(f"connector tools: {e!r}")


# ------------------------------------------------------------------ task templates

TEMPLATES = [
    {"id": "mail_morning", "needs": "mail", "schedule": {"kind": "daily", "time": "07:30"},
     "prompt": "Morning mail summary. Use mail_search for the mail that arrived since this time yesterday and mail_read "
               "for anything that looks important. Tell the user in a few short lines: first what needs an answer or an "
               "action today, then the rest in one line each. Newsletters and ads only when they matter."},
    {"id": "mail_important", "needs": "mail", "schedule": {"kind": "every", "every_minutes": 30},
     "prompt": "Look at new mail: mail_search with new_only true. If something important arrived (a person waiting for "
               "an answer, a deadline, money, travel, security, family), tell the user in one or two short lines each. "
               "If nothing matters, reply exactly [SILENT]."},
    {"id": "calendar_tomorrow", "needs": "calendar", "schedule": {"kind": "daily", "time": "20:00"},
     "prompt": "Tomorrow's schedule: use calendar_events for tomorrow and tell the user what is on, in time order, with "
               "places and anything to prepare or leave early for. If tomorrow is free, say so in one line."},
]


def template_view(app) -> list[dict]:
    have = {a.get("kind") for a in accounts(app)}
    mcp = {rec.get("service") for rec in read(app)["mcp"].values()}
    if mcp & {"gmail", "workiq"}:
        have.add("mail")
    if mcp & {"gcalendar", "workiq"}:
        have.add("calendar")
    tasks = app.tasks.all() if getattr(app, "tasks", None) else []
    added = {t.get("template") for t in tasks if t.get("template")}
    return [{"id": t["id"], "needs": t["needs"], "available": t["needs"] in have, "added": t["id"] in added,
             "schedule": t["schedule"]} for t in TEMPLATES]


def add_template(app, ident: str, bot_id: str = "") -> dict:
    tpl = next((t for t in TEMPLATES if t["id"] == ident), None)
    if not tpl:
        raise LookupError("no such template")
    bots = app.store.bots()
    bot = app.store.bot(bot_id) if bot_id else next((b for b in bots if b.get("orchestrator")), bots[0] if bots else None)
    if not bot:
        raise ValueError("add a bot first")
    lang = app.store.settings().get("lang") or "en"
    from . import i18n
    title = i18n.text(lang, f"connectors.tpl.{ident}")
    task = app.tasks.create(bot_id=bot["id"], title=title, prompt=tpl["prompt"], schedule=dict(tpl["schedule"]), by="you")
    with app.tasks.lock:
        tasks = app.tasks.all()
        for t in tasks:
            if t["id"] == task["id"]:
                t["template"] = ident
        app.tasks._save_all(tasks)
    publish(app)
    return task


# ------------------------------------------------------------------ the Settings view

def view(app, via_phone: bool = False) -> dict:
    from . import mcp_admin
    data = read(app)
    by_service = {rec.get("service"): (name, rec) for name, rec in data["mcp"].items()}
    errors = getattr(app, "mcp_errors", {}) or {}

    def conn(name, rec):
        return {"name": name, "service": rec.get("service"), "label": rec.get("label") or name, "url": rec.get("url"),
                "status": rec.get("status") or "connected", "reason": rec.get("reason") or "",
                "account": rec.get("account") or "", "connected_at": rec.get("connected_at"),
                "chat": rec.get("chat", True) is not False, "tools": mcp_admin.tool_names(app, name),
                "error": errors.get(name), "custom": bool(rec.get("custom")), "refresh": bool(rec.get("refresh", True))}

    items = []
    for e in catalog.CATALOG:
        name, rec = by_service.get(e["id"], (None, None))
        items.append({"id": e["id"], "name": e["name"], "category": e["category"], "about": e.get("about") or "",
                      "auth": e["auth"], "note": e.get("note") or "", "docs": e.get("docs") or "",
                      "verified": e.get("verified") or "docs", "token_ok": bool(e.get("token_ok")),
                      "client_saved": _client_key(e) in data["clients"], "provider": e.get("provider") or "",
                      "connection": conn(name, rec) if rec else None})
    custom = [conn(n, r) for n, r in data["mcp"].items() if r.get("custom")]
    from .caldav_client import PRESETS as CAL
    from .mail_client import PRESETS as MAIL
    return {"catalog": items, "custom": custom, "checked": catalog.CHECKED,
            "accounts": [{k: v for k, v in a.items() if k != "secret_target"} for a in accounts(app)],
            "mail_presets": MAIL, "calendar_presets": CAL, "redirects": redirects(app), "via_phone": via_phone,
            "templates": template_view(app), "categories": list(catalog.CATEGORIES)}


# ------------------------------------------------------------------ HTTP (server.py hands these over)

def api_post(app, body: dict, *, via_phone: bool = False) -> dict:
    action = str(body.get("action") or "")
    s = lambda k: str(body.get(k) or "")  # noqa: E731
    out: dict = {}
    if action == "connect":
        # pc_redirect: a phone signs in with this PC's loopback address (for services that refuse the tailnet address);
        # the browser then cannot open the last page, and the user pastes its address ("finish").
        out = start(app, s("service"), via_phone=via_phone and not body.get("pc_redirect"), url=s("url"), label=s("label"),
                    client_id=s("client_id"),
                    client_secret=s("client_secret"), room=s("room"), card=s("card"), bot=_card_bot(app, s("room"), s("card")),
                    chat=body.get("chat") is not False)
    elif action == "finish":
        out = finish_pasted(app, s("url"))
    elif action == "disconnect":
        disconnect(app, s("name"))
    elif action == "update":
        update(app, s("name"), chat=body.get("chat"))
    elif action == "client":
        save_client(app, s("service"), s("client_id"), s("client_secret"))
    elif action == "retest":
        app.reload_mcp(only=s("name"), start_timeout_s=60)
    elif action == "account":
        out = {"account": save_account(app, body)}
    elif action == "account_remove":
        remove_account(app, s("id"))
    elif action == "template":
        task = add_template(app, s("id"), s("bot"))
        out = {"task": task["id"]}
    elif action == "dismiss_card":
        _update_card(app, s("room"), s("card"), state="dismissed")
    else:
        raise ValueError("unknown action")
    return {**out, "connectors": view(app, via_phone)}


def _card_bot(app, room: str, card: str) -> str:
    if not room or not card:
        return ""
    m = _find_message(app, room, card)
    return str(((m or {}).get("connector_card") or {}).get("bot") or "")


def callback(app, query: str) -> tuple[bool, str]:
    """The page the service sends the browser back to. (ok, the line to show)."""
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query or "").items() if v}
    try:
        result = finish(app, params)
    except (ValueError, LookupError) as e:
        return False, str(e)
    return True, result.get("label") or ""
