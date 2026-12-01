"""Phone home-screen widgets: a space's card or a dashboard card, read by a widget app on the phone.

iPhone and Android cannot show a web app's own widgets (see docs/widgets.md), so a widget app on the phone
(Scriptable on iPhone, KWGT or HTTP Shortcuts on Android) reads one small JSON document and draws it:

    GET /widget/<token>.json      through `tailscale serve`: the tailnet owner check still applies; the token
                                  replaces the pairing cookie, which a widget app does not have

Each widget link has its own random token (only its SHA-256 is kept, in data/widgets.json), shows one card and
nothing else, cannot change anything and can be revoked in the app. A tap on the widget opens the space (or the
dashboard) in SnapLab.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import re
import secrets
import threading
from pathlib import Path

from .store import new_id, now_iso

TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{32,64}$")
KINDS = ("space", "card")
SCRIPT = Path(__file__).resolve().parent / "spaces_assets" / "scriptable.js"
TOUCH_EVERY_S = 60          # last-used time is written at most once a minute per widget


def digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Widgets:
    def __init__(self, app):
        self.app = app
        self.store = app.store
        self.lock = threading.RLock()
        self._touched: dict = {}

    def _all(self) -> list[dict]:
        return list(self.store.read_json("widgets.json", {}).get("widgets") or [])

    def _save(self, widgets: list[dict]) -> None:
        self.store.write_json("widgets.json", {"widgets": widgets})

    @staticmethod
    def view(rec: dict) -> dict:
        return {k: rec.get(k) for k in ("id", "kind", "target", "label", "created", "last_used", "uses", "platform")}

    def list(self, kind: str | None = None, target: str | None = None) -> list[dict]:
        return [self.view(w) for w in self._all() if (kind is None or w.get("kind") == kind) and (target is None or w.get("target") == target)]

    def target_title(self, kind: str, target: str) -> str:
        if kind == "space":
            meta = self.app.spaces.get(target)
            if not meta:
                raise LookupError("no such space")
            return meta.get("name") or target
        w = next((w for w in self.store.dashboard().get("widgets") or [] if w.get("id") == target), None)
        if not w:
            raise LookupError("no such card")
        return w.get("title") or target

    def create(self, kind: str, target: str, platform: str = "", label: str = "") -> tuple[dict, str]:
        if kind not in KINDS:
            raise ValueError("kind must be space or card")
        title = self.target_title(kind, target)
        token = secrets.token_urlsafe(32)
        rec = {"id": new_id("wg"), "kind": kind, "target": target, "label": (label or title)[:60],
               "platform": platform if platform in ("iphone", "android", "other") else "", "digest": digest(token),
               "created": now_iso(), "last_used": None, "uses": 0}
        with self.lock:
            widgets = self._all()
            widgets.append(rec)
            self._save(widgets)
        self.app.act("widgets", "act.widgets.created", ref=rec["id"], name=title)
        self.store.event("widgets.create", actor="you", where=rec["id"], data={"kind": kind, "target": target})
        return rec, token

    def revoke(self, wid: str) -> bool:
        with self.lock:
            widgets = self._all()
            keep = [w for w in widgets if w.get("id") != wid]
            if len(keep) == len(widgets):
                raise LookupError("no such widget link")
            self._save(keep)
        self.store.event("widgets.revoke", actor="you", where=wid, data={})
        return True

    def revoke_target(self, kind: str, target: str) -> int:
        with self.lock:
            widgets = self._all()
            keep = [w for w in widgets if not (w.get("kind") == kind and w.get("target") == target)]
            if len(keep) != len(widgets):
                self._save(keep)
        return len(widgets) - len(keep)

    def lookup(self, token: str) -> dict | None:
        if not isinstance(token, str) or not TOKEN_RE.match(token):
            return None
        d = digest(token)
        rec = next((w for w in self._all() if secrets.compare_digest(w.get("digest") or "", d)), None)
        if rec:
            self._touch(rec["id"])
        return rec

    def _touch(self, wid: str) -> None:
        now = dt.datetime.now().timestamp()
        if now - self._touched.get(wid, 0) < TOUCH_EVERY_S:
            return
        self._touched[wid] = now
        with self.lock:
            widgets = self._all()
            for w in widgets:
                if w.get("id") == wid:
                    w["last_used"] = now_iso()
                    w["uses"] = int(w.get("uses") or 0) + 1
            self._save(widgets)

    # -------------------------------------------------- what a widget shows

    def base_url(self) -> str | None:
        """The address a phone reaches SnapLab at: the tailnet HTTPS address when phone access is on."""
        phone = getattr(self.app, "phone", None)
        if phone is not None and phone.enabled:
            url = phone.url()
            if url:
                return url
        return self.app.public_url or None

    def payload(self, rec: dict, base: str | None = None) -> dict | None:
        """The small document the widget app reads. None when its space or card is gone."""
        base = (base or self.base_url() or "").rstrip("/")
        if rec["kind"] == "space":
            meta = self.app.spaces.get(rec["target"])
            if not meta:
                return None
            view = self.app.spaces.view(meta)
            card = view.get("card") or {"type": "note", "title": meta.get("name") or "", "text": meta.get("description") or ""}
            out = {"v": 1, "kind": "space", "title": meta.get("name") or "", "icon": meta.get("icon") or "",
                   "color": meta.get("color") or "#2F6FED", "updated": meta.get("updated"),
                   "open_url": f"{base}/#/space/{meta['id']}" if base else ""}
        else:
            d = self.store.dashboard()
            card = next((w for w in d.get("widgets") or [] if w.get("id") == rec["target"]), None)
            if not card:
                return None
            out = {"v": 1, "kind": "card", "title": card.get("title") or "", "icon": "", "color": "#E0182D",
                   "updated": d.get("updated"), "open_url": f"{base}/#/dashboard" if base else ""}
        card = {k: v for k, v in card.items() if k not in ("id", "size")}
        out["card"] = card
        out["flat"] = flat(card, out["title"], out.get("updated"))
        guard = getattr(self.app, "guard", None)
        if guard:
            import json
            out = json.loads(guard.clean(json.dumps(out, ensure_ascii=False)))
        return out

    def scriptable(self, url: str, title: str, lang: str = "en") -> str:
        text = SCRIPT.read_text(encoding="utf-8")
        import json
        return (text.replace("__SNAPLAB_WIDGET_URL__", json.dumps(url)[1:-1])
                .replace("__SNAPLAB_WIDGET_TITLE__", json.dumps(title, ensure_ascii=False)[1:-1])
                .replace("__SNAPLAB_LANG__", lang if lang in ("en", "ja", "ru") else "en"))


def flat(card: dict, title: str, updated: str | None) -> dict:
    """The card as a few plain fields, for widget apps that read one value per text box (KWGT: .flat.value)."""
    t = card.get("type")
    value, note, percent, lines = "", card.get("note") or "", None, []
    if t == "stat":
        value = f"{card.get('value', '')}{(' ' + card['unit']) if card.get('unit') else ''}"
    elif t == "progress":
        percent = card.get("value") or 0
        value = f"{percent}%"
    elif t == "list":
        items = card.get("items") or []
        lines = [("✓ " if it.get("done") else ("○ " if "done" in it else "• ")) + it.get("text", "")
                 + (f"  {it['meta']}" if it.get("meta") else "") for it in items]
        open_items = [it for it in items if not it.get("done")]
        value = str(len(open_items)) if any("done" in it for it in items) else str(len(items))
    elif t == "note":
        value = (card.get("text") or "").split("\n")[0]
        lines = (card.get("text") or "").split("\n")
    elif t == "table":
        lines = [" · ".join(r) for r in card.get("rows") or []]
        value = str(len(card.get("rows") or []))
    elif t == "bars":
        lines = [f"{b.get('label')}: {b.get('value')}{(' ' + card['unit']) if card.get('unit') else ''}" for b in card.get("items") or []]
        value = str(sum(b.get("value") or 0 for b in card.get("items") or []))
    hm = ""
    if updated:
        try:
            hm = dt.datetime.fromisoformat(updated).strftime("%H:%M")
        except ValueError:
            hm = ""
    return {"title": card.get("title") or title, "value": value, "note": note, "percent": percent,
            "lines": "\n".join(lines), "updated_hm": hm}
