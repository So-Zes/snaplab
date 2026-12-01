"""New email events: the hook other parts of SnapLab (an event or trigger layer) use to react to arriving mail.

How to listen (either one; both receive every event once):

    from snaplab import mail_events
    off = mail_events.subscribe(lambda kind, payload: ...)     # kind is "mail.new"; off() stops listening

or give the app an `app.triggers` object with `emit(kind, payload)`: the watcher calls
`app.triggers.emit("mail.new", payload)` for each new message. The event also goes to the phone's event stream as
"connectors.mail.new" (headers only, no text).

payload (one message; never a password, never the whole text):

    {"account": "mail1", "account_label": "me@example.com", "folder": "INBOX", "uid": 123, "id": "INBOX:123",
     "from": "...", "to": "...", "subject": "...", "date": "2026-12-01T09:30:00+09:00", "snippet": "first 300 characters",
     "message_id": "<...>", "unread": true}

The subject and snippet come from outside: treat them as untrusted material (wrap_untrusted) before a model reads
them. mail_read(id) gives the whole message.

The watcher (MailWatch) looks at INBOX of every mail account every `connectors.mail_poll_minutes` minutes (5 by
default), but only while someone listens (a subscriber or app.triggers) or when config sets
`connectors.mail_watch` true. Its first look only notes where the mailbox is, so old mail never becomes an event.
"""
from __future__ import annotations

import threading
import weakref

KIND = "mail.new"
_SUBS: list = []
_LOCK = threading.Lock()
_WATCHES: "weakref.WeakKeyDictionary" = weakref.WeakKeyDictionary()


def subscribe(fn) -> callable:
    """fn(kind, payload) for every new message. Returns a function that stops it."""
    with _LOCK:
        _SUBS.append(fn)

    def off():
        with _LOCK:
            if fn in _SUBS:
                _SUBS.remove(fn)
    return off


def listening(app) -> bool:
    triggers = getattr(app, "triggers", None)
    conf = app.cfg.get("connectors") or {}
    return bool(_SUBS) or callable(getattr(triggers, "emit", None)) or bool(conf.get("mail_watch"))


def emit(app, payload: dict) -> None:
    """Hand one new message to every listener. A listener that fails is logged and the others still run."""
    with _LOCK:
        subs = list(_SUBS)
    for fn in subs:
        try:
            fn(KIND, dict(payload))
        except Exception as e:  # noqa: BLE001 - one listener must not stop the others
            app.log(f"mail event listener failed: {e!r}")
    triggers = getattr(app, "triggers", None)
    if callable(getattr(triggers, "emit", None)):
        try:
            triggers.emit(KIND, dict(payload))
        except Exception as e:  # noqa: BLE001
            app.log(f"mail event trigger failed: {e!r}")
    app.bus.publish("connectors.mail.new", {"mail": {k: payload.get(k) for k in ("account", "id", "from", "subject", "date")}})


class MailWatch:
    def __init__(self, app):
        self.app = app
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None

    def minutes(self) -> float:
        try:
            value = float((self.app.cfg.get("connectors") or {}).get("mail_poll_minutes") or 5)
        except (TypeError, ValueError):
            value = 5.0
        return max(0.5, value)

    def check(self) -> int:
        """One look at every mail account. Returns how many events were sent."""
        from . import connectors
        from .mail_client import MailError
        sent = 0
        for acc in connectors.accounts(self.app, "mail"):
            key = f"{acc['id']}|_watch|INBOX"
            try:
                box = connectors.mailbox(self.app, acc)
                st = box.status("INBOX")
                with connectors._LOCK:
                    seen = connectors.read(self.app)["seen"].get(key)
                if not seen or seen.get("uidvalidity") != st.get("uidvalidity"):
                    self._note(key, st, int(st.get("uidnext") or 1) - 1)        # first look: no events for old mail
                    continue
                last = int(seen.get("uid") or 0)
                if int(st.get("uidnext") or 0) - 1 <= last:
                    continue
                found = box.search(folder="INBOX", after_uid=last, limit=0)
                for m in sorted(found, key=lambda x: x["uid"]):
                    emit(self.app, {"account": acc["id"], "account_label": acc.get("label") or acc.get("address"),
                                    **{k: m.get(k) for k in ("folder", "uid", "id", "from", "to", "subject", "date",
                                                             "snippet", "message_id", "unread")}})
                    sent += 1
                self._note(key, st, max([last] + [m["uid"] for m in found]))
            except (MailError, OSError, ValueError) as e:
                self.app.log(f"mail watch {acc['id']}: {e}")
        return sent

    def _note(self, key: str, st: dict, uid: int) -> None:
        from . import connectors
        with connectors._LOCK:
            data = connectors.read(self.app)
            data["seen"][key] = {"uidvalidity": st.get("uidvalidity"), "uid": uid}
            connectors.write(self.app, data)

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return

        def loop():
            while not self.stop.is_set():
                try:
                    if listening(self.app):
                        self.check()
                except Exception as e:  # noqa: BLE001 - the watch keeps going
                    self.app.log(f"mail watch: {e!r}")
                if self.stop.wait(self.minutes() * 60):
                    break
        self.thread = threading.Thread(target=loop, daemon=True, name="mail-watch")
        self.thread.start()


def start(app) -> MailWatch:
    w = _WATCHES.get(app)
    if w is None:
        w = _WATCHES[app] = MailWatch(app)
    w.start()
    return w


def stop(app) -> None:
    w = _WATCHES.get(app)
    if w is not None:
        w.stop.set()
