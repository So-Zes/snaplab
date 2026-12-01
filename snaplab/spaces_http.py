"""HTTP routes of Spaces and phone widgets, called from server.py (kept here so server.py changes stay small).

    GET  /spaces/<id>/frame          the space's app as one document, sandboxed by its CSP (paired device only)
    GET  /widget/<token>.json        a phone widget's card (tailnet owner check + the widget's own token)
    GET  /api/spaces                 every space, with its card filled from its data, and the templates
    GET  /api/spaces/<id>            one space: data, versions, earlier data
    GET  /api/spaces/<id>/files      the files of the current (or ?version=) version
    POST /api/spaces                 a new space from a template {template, name}
    POST /api/spaces/<id>            rename, icon, colour, pins {name?, icon?, color?, pin_home?, pin_dashboard?}
    POST /api/spaces/<id>/data       {ops} | {set, base_rev} | {patch}
    POST /api/spaces/<id>/card       {card}
    POST /api/spaces/<id>/ask        {text}: a message to the space's bot in its chat
    POST /api/spaces/<id>/restore    {version} or {data_rev}
    POST /api/spaces/<id>/delete
    GET  /api/widgets                widget links (never their tokens)
    POST /api/widgets                {kind: space|card, target, platform}: a new link; the token is shown once
    POST /api/widgets/<id>/revoke
"""
from __future__ import annotations

import re
from urllib.parse import parse_qs

from . import i18n
from . import spaces as spmod

SID = r"sp-[0-9a-f]{8}"
FRAME_RE = re.compile(rf"/spaces/({SID})/frame")
WIDGET_RE = re.compile(r"/widget/([A-Za-z0-9_-]{32,64})(?:\.json)?")


def is_page(path: str) -> bool:
    return bool(FRAME_RE.fullmatch(path) or WIDGET_RE.fullmatch(path))


def serve_page(h, path: str, query: str) -> None:
    """The two routes outside /api/: a space's document and a widget's JSON."""
    app = h.app
    if m := WIDGET_RE.fullmatch(path):
        # A widget app has no pairing cookie: the tailnet owner check stays, the widget's token replaces the cookie.
        if h.gate(api=True, need_device=False) is None:
            return
        rec = app.widgets.lookup(m.group(1))
        payload = app.widgets.payload(rec) if rec else None
        if payload is None:
            h.send_json(404, {"ok": False, "error": "This widget link was revoked, or its card is gone."},
                        {"Cache-Control": "no-store"})
            return
        h.send_json(200, payload, {"Cache-Control": "no-store"})     # KWGT keeps answers that allow caching
        return
    m = FRAME_RE.fullmatch(path)
    if h.gate(api=False) is None:
        return
    dest = h.headers.get("Sec-Fetch-Dest")
    if dest and dest != "iframe":
        # Only SnapLab's own page shows a space (in a sandboxed frame); opened on its own it would just be a page.
        h.send_json(403, {"ok": False, "error": "A space opens inside SnapLab."})
        return
    qs = parse_qs(query)
    theme = (qs.get("theme") or ["light"])[0]
    lang = (qs.get("lang") or [""])[0]
    try:
        html = app.spaces.frame_html(m.group(1), theme=theme, lang=lang if lang in i18n.codes() else app.lang)
    except LookupError:
        h.send_json(404, {"ok": False, "error": "no such space"})
        return
    web = (app.cfg.get("spaces") or {}).get("web", True) is not False      # on unless config turns it off
    h.send_bytes(200, html.encode("utf-8"), "text/html; charset=utf-8", {
        "Content-Security-Policy": spmod.frame_csp(web),
        "Cache-Control": "no-store",
        "Cross-Origin-Resource-Policy": "same-origin",
        "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=(), screen-wake-lock=()",
    })


def api_get(h, path: str, query: str) -> None:
    app = h.app
    qs = parse_qs(query)
    if path == "/api/spaces":
        h.send_json(200, {"ok": True, "spaces": app.spaces.list_view(),
                          "templates": app.spaces.template_views(h.ui_language())})
        return
    if path == "/api/widgets":
        h.send_json(200, {"ok": True, "widgets": app.widgets.list(), "base": app.widgets.base_url()})
        return
    if m := re.fullmatch(rf"/api/spaces/({SID})", path):
        try:
            h.send_json(200, {"ok": True, **app.spaces.detail(m.group(1)),
                              "widgets": app.widgets.list("space", m.group(1))})
        except LookupError:
            h.send_json(404, {"ok": False, "error": "no such space"})
        return
    if m := re.fullmatch(rf"/api/spaces/({SID})/data", path):
        try:
            data, rev = app.spaces.data(m.group(1))
        except LookupError:
            h.send_json(404, {"ok": False, "error": "no such space"})
            return
        h.send_json(200, {"ok": True, "data": data, "rev": rev})
        return
    if m := re.fullmatch(rf"/api/spaces/({SID})/files", path):
        version = (qs.get("version") or [""])[0]
        try:
            files = app.spaces.files(m.group(1), int(version) if version.isdigit() else None)
        except LookupError:
            h.send_json(404, {"ok": False, "error": "no such space"})
            return
        h.send_json(200, {"ok": True, "files": files})
        return
    h.send_json(404, {"ok": False, "error": "not found"})


def api_post(h, path: str, b: dict, dev: dict) -> dict:
    app = h.app
    sp = app.spaces
    if path == "/api/spaces":
        meta = sp.create(name=str(b.get("name") or ""), by="you", template=str(b.get("template") or ""),
                         bot=_space_bot(app, b.get("bot")), lang=app.lang)
        return {"space": sp.view(meta)}
    if path == "/api/widgets":
        kind, target = str(b.get("kind") or ""), str(b.get("target") or "")
        base = app.widgets.base_url()
        if not base:
            raise ValueError("Turn on phone access first (Settings > Phone access): widgets reach SnapLab through Tailscale.")
        rec, token = app.widgets.create(kind, target, str(b.get("platform") or ""))
        url = f"{base}/widget/{token}.json"
        title = app.widgets.target_title(kind, target)
        return {"widget": app.widgets.view(rec), "url": url, "open_url": (app.widgets.payload(rec, base) or {}).get("open_url"),
                "script": app.widgets.scriptable(url, title, app.lang)}
    if m := re.fullmatch(r"/api/widgets/(wg-[0-9a-f]{8})/revoke", path):
        app.widgets.revoke(m.group(1))
        return {"widgets": app.widgets.list()}
    m = re.fullmatch(rf"/api/spaces/({SID})(?:/(data|card|ask|restore|delete))?", path)
    if not m:
        raise LookupError("no such endpoint")
    sid, action = m.group(1), m.group(2)
    if action is None:
        meta = sp.update(sid, by="you", name=b.get("name"), icon=b.get("icon"), color=b.get("color"))
        if "pin_home" in b or "pin_dashboard" in b:
            meta = sp.set_pins(sid, home=b.get("pin_home") if "pin_home" in b else None,
                               dashboard=b.get("pin_dashboard") if "pin_dashboard" in b else None)
        return {"space": sp.view(meta)}
    if action == "data":
        kwargs = {"ops": b.get("ops")}
        if "set" in b:
            kwargs["set_"] = b.get("set")
            kwargs["base_rev"] = b.get("base_rev")
        if "patch" in b:
            kwargs["patch"] = b.get("patch")
        data, rev = sp.write_data(sid, by="you", **kwargs)
        return {"data": data, "rev": rev}
    if action == "card":
        meta = sp.set_card(sid, b.get("card"), by="you")
        return {"space": sp.view(meta)}
    if action == "ask":
        return ask(app, sid, str(b.get("text") or ""))
    if action == "restore":
        if b.get("data_rev") is not None:
            data, rev = sp.restore_data(sid, int(b["data_rev"]), by="you")
            return {"data": data, "rev": rev}
        meta = sp.restore(sid, int(b.get("version") or 0), by="you")
        return {"space": sp.view(meta)}
    sp.delete(sid, by="you")
    return {}


def _space_bot(app, bot_id) -> str | None:
    b = app.store.bot(str(bot_id or "")) if bot_id else None
    if b:
        return b["id"]
    lead = next((x for x in app.store.bots() if x.get("orchestrator")), None)
    return lead["id"] if lead else None


def ask(app, sid: str, text: str) -> dict:
    """The app asks its bot: a message in the bot's own chat, marked as coming from the space (the bot is told)."""
    meta = app.spaces.need(sid)
    text = text.strip()
    if not text:
        raise ValueError("empty question")
    bot = app.store.bot(meta.get("bot") or "") or next((x for x in app.store.bots() if x.get("orchestrator")), None)
    if not bot:
        raise LookupError("no such bot")
    room = app.store.dm_room(bot["id"])
    if not room:
        raise LookupError("no such room")
    msg = app.chat.post(room["id"], f"[Space \"{meta.get('name')}\" ({sid})] {text}", to_bot=bot["id"],
                        extra={"space": sid})
    return {"room": room["id"], "bot": bot["id"], "message": msg.get("id")}

