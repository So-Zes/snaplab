"""Telegram channel: the bots of this SnapLab reachable from Telegram, without exposing the PC to the internet.

- Settings > Telegram (`view`, `action`; GET/POST /api/telegram): the bot token from @BotFather is checked with getMe
  and kept in the OS credential store (credentials.py), never shown again; the bot's @username, on/off, linked people,
  connected chats and two options: `mirror` (messages typed in the app also go to Telegram) and `notify`
  (SnapLab's notifications also go to Telegram).
- telegram_in.py: long polling (getUpdates) from this PC, pairing, commands, messages and files into rooms.
- telegram_out.py: replies, files, typing and question cards back to Telegram.
- Only linked Telegram users reach SnapLab. SnapLab has one user, so a linked person acts as the owner: they see the
  rooms they switch to and their messages count as the owner's.

State: data/telegram.json (on/off, the bot's name, the update offset, links, chats, options). Polling starts with
the other background work (server.py), so a restart or an update hold (deploy.py) never reads updates early; the
offset is saved after each update and posts carry the update's id, so nothing is lost or posted twice.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import secrets
import threading
import time
from pathlib import Path

from . import credentials
from .i18n import CodedError
from .store import now_iso
from .telegram_api import API, TOKEN_RE, TelegramAPI, TelegramError

STATE = "telegram.json"
DEFAULTS = {
    "api_base": API,            # a Bot API server on this PC can be named here (tests use a fake one)
    "poll_timeout_s": 25,       # how long one getUpdates waits on Telegram's side for new messages
    "retry_min_s": 1.0,         # network trouble: wait this long first, then twice as long each time...
    "retry_max_s": 60.0,        # ...up to this, and keep trying
    "typing_every_s": 4.0,      # "typing…" lasts five seconds in Telegram
    "spacing_s": 1.0,           # between two messages to one chat (Telegram asks for about one per second)
    "group_spacing_s": 3.0,     # and in groups (about twenty a minute)
    "pair_minutes": 15,         # how long a link code works
}
_UNSET = object()


def context_note(recent: list[dict]) -> str:
    """A line for the bot when the newest message from the user came from Telegram (context.py)."""
    last = next((m for m in reversed(recent or []) if m.get("role") == "user"), None)
    if not last or last.get("source") != "telegram":
        return ""
    return ("[SnapLab note] The user is writing from Telegram on their phone: keep the reply short and easy to read "
            "there (short paragraphs or lists, no wide tables). Files you deliver reach Telegram too.")


def history_text(m: dict, text: str) -> str:
    """A message from Telegram names its sender when more than one person is linked (context.py)."""
    name = (m.get("tg") or {}).get("name") if m.get("source") == "telegram" else None
    return f"[{name}, on Telegram] {text}" if name and text else text


def person(user: dict) -> str:
    name = " ".join(x for x in (user.get("first_name"), user.get("last_name")) if x).strip()
    return (name or user.get("username") or str(user.get("id") or "?"))[:64]


class Telegram:
    def __init__(self, app):
        self.app = app
        self.cfg = {**DEFAULTS, **(app.cfg.get("telegram") or {})}
        self.lock = threading.RLock()
        self.stop_ev = threading.Event()
        self.wake = threading.Event()             # set when the token or the switch changes: polling reacts at once
        self.started = False
        self.status = {"state": "off", "error": None, "retry_s": None, "since": now_iso()}
        self._token = _UNSET
        self._pair: dict | None = None            # the current link code (only in memory; its hash is saved)
        from .telegram_in import Inbound
        from .telegram_out import Outbound
        self.inbound = Inbound(self)
        self.outbound = Outbound(self)
        hooks = getattr(app.push, "also", None)
        if isinstance(hooks, list):
            hooks.append(self.on_push)

    # ------------------------------------------------------------ state

    def state(self) -> dict:
        st = self.app.store.read_json(STATE, {})
        st = st if isinstance(st, dict) else {}
        for k, v in (("enabled", False), ("offset", 0), ("links", {}), ("chats", {}), ("mirror", False), ("notify", False)):
            st.setdefault(k, v)
        return st

    @contextlib.contextmanager
    def edit(self):
        with self.lock:
            st = self.state()
            yield st
            self.app.store.write_json(STATE, st)

    def set_status(self, state: str, error: str | None = None, retry_s: float | None = None) -> None:
        if (self.status.get("state"), self.status.get("error")) != (state, error):
            self.status = {"state": state, "error": error, "retry_s": retry_s, "since": now_iso()}
        else:
            self.status["retry_s"] = retry_s

    # ------------------------------------------------------------ the token

    def target(self) -> str:
        """The credential name: one per data folder, so a second SnapLab on this PC keeps its own bot."""
        base = hashlib.sha256(str(Path(self.app.cfg["data_dir"]).resolve()).encode()).hexdigest()[:12]
        return f"SNAPLAB_TELEGRAM_{base}_TOKEN"

    def token(self) -> str | None:
        with self.lock:
            if self._token is _UNSET:
                try:
                    value = credentials.read_credential(self.target())
                except Exception:  # noqa: BLE001 - an unavailable store means no token
                    value = None
                self._token = value or None
                if value:
                    self.app.guard.add(value)
            return self._token

    def client(self, token: str | None = None) -> TelegramAPI | None:
        """The API client while Telegram is switched on and has a token (or for the token being checked)."""
        token = token or (self.token() if self.state().get("enabled") else None)
        return TelegramAPI(token, self.cfg["api_base"]) if token else None

    def active(self) -> bool:
        return bool(self.state().get("enabled") and self.token())

    # ------------------------------------------------------------ running

    def start(self) -> None:
        """Start polling and sending (server.py, with the other background work, after an update hold)."""
        with self.lock:
            if self.started or self.stop_ev.is_set():
                return                                   # once stopped (the server is going down) it stays stopped
            self.started = True
        self.token()                                     # the exit guard knows the token from the start
        threading.Thread(target=self.inbound.loop, daemon=True, name="telegram-in").start()
        self.outbound.start()

    def stop(self) -> None:
        self.stop_ev.set()
        self.wake.set()
        self.outbound.stop()

    def wait(self, seconds: float) -> None:
        """Sleep that ends early when stopped or when the settings change."""
        if self.wake.wait(max(0.0, seconds)):
            self.wake.clear()

    # ------------------------------------------------------------ people and chats

    def linked(self, user_id) -> dict | None:
        return self.state()["links"].get(str(user_id)) if user_id is not None else None

    def default_room(self) -> dict | None:
        lead = self.app.store.orchestrator()
        if lead:
            return self.app.store.ensure_dm(lead)
        rooms = self.app.store.rooms()
        return rooms[0] if rooms else None

    def chat(self, chat_id) -> dict | None:
        return self.state()["chats"].get(str(chat_id))

    def chat_room(self, chat_id) -> dict | None:
        info = self.chat(chat_id)
        return self.app.store.room(info["room"]) if info and info.get("room") else None

    def map_chat(self, chat_id, room_id: str, *, kind: str, title: str = "", user=None) -> dict:
        if not self.app.store.room(room_id):
            raise LookupError("no such room")
        with self.edit() as st:
            info = st["chats"].get(str(chat_id)) or {"since": now_iso()}
            info.update(room=room_id, kind=kind, title=(title or info.get("title") or "")[:80])
            if user is not None:
                info["user"] = user
            st["chats"][str(chat_id)] = info
        return info

    def forget_chat(self, chat_id) -> None:
        with self.edit() as st:
            st["chats"].pop(str(chat_id), None)

    def move_chat(self, old, new) -> None:
        """A group became a supergroup: Telegram gives it a new id."""
        with self.edit() as st:
            info = st["chats"].pop(str(old), None)
            if info:
                st["chats"][str(new)] = info

    def chats_for(self, room_id: str) -> list[tuple[str, dict]]:
        return [(cid, info) for cid, info in self.state()["chats"].items() if info.get("room") == room_id]

    def link(self, user: dict, chat_id) -> dict:
        room = self.default_room()
        with self.edit() as st:
            st["links"][str(user["id"])] = {"name": person(user), "username": (user.get("username") or "")[:64],
                                            "linked": now_iso()}
            if room:
                info = st["chats"].get(str(chat_id)) or {"since": now_iso()}
                info.update(room=room["id"], kind="private", title=person(user), user=user["id"])
                st["chats"][str(chat_id)] = info
            st.pop("pair", None)
        self._pair = None
        self.app.act("device", "telegram.act.linked", ref="telegram", name=person(user))
        self.app.store.event("telegram.link", actor="user", where="telegram", data={"user": user["id"]})
        return room

    def unlink(self, user_id) -> bool:
        with self.edit() as st:
            gone = st["links"].pop(str(user_id), None)
            st["chats"].pop(str(user_id), None)          # the private chat with that person (same id)
        if gone:
            self.app.store.event("telegram.unlink", actor="user", where="telegram", data={"user": user_id})
        return bool(gone)

    # ------------------------------------------------------------ link codes

    def new_code(self) -> dict:
        code = secrets.token_urlsafe(9)                  # 12 characters, all allowed in a t.me start link
        until = time.time() + float(self.cfg["pair_minutes"]) * 60
        with self.edit() as st:
            st["pair"] = {"hash": hashlib.sha256(code.encode()).hexdigest(),
                          "expires": dt.datetime.fromtimestamp(until).astimezone().isoformat(timespec="seconds")}
        self._pair = {"code": code, "until": until}
        return self._pair

    def redeem(self, code: str) -> bool:
        pair = self.state().get("pair") or {}
        try:
            fresh = dt.datetime.fromisoformat(pair.get("expires") or "") > dt.datetime.now().astimezone()
        except ValueError:
            fresh = False
        given = hashlib.sha256(str(code or "").strip().encode()).hexdigest()
        return bool(fresh and pair.get("hash") and secrets.compare_digest(given, pair["hash"]))

    # ------------------------------------------------------------ notifications (push.py)

    def on_push(self, kind: str, title: str, body: str, url: str = "/") -> None:
        st = self.state()
        if st.get("notify") and st.get("enabled") and st["links"]:
            self.outbound.note(kind, title, body, url)

    # ------------------------------------------------------------ Settings > Telegram

    def view(self) -> dict:
        st = self.state()
        has_token = bool(self.token())
        rooms = {r["id"]: r for r in self.app.store.rooms()}
        pair = None
        if self._pair and self._pair["until"] > time.time() and (st.get("bot") or {}).get("username"):
            from .phone import qr_svg
            link = f"https://t.me/{st['bot']['username']}?start={self._pair['code']}"
            pair = {"code": self._pair["code"], "link": link, "qr": qr_svg(link),
                    "expires": dt.datetime.fromtimestamp(self._pair["until"]).astimezone().isoformat(timespec="seconds")}
        state = self.status["state"] if (has_token and st.get("enabled")) else "off"
        if has_token and st.get("enabled") and not self.started:
            state = "starting"
        return {"telegram": {
            "configured": has_token, "enabled": bool(st.get("enabled")), "bot": st.get("bot"),
            "status": {**self.status, "state": state},
            "links": [{"id": uid, **info} for uid, info in st["links"].items()],
            "chats": [{"id": cid, "kind": info.get("kind"), "title": info.get("title") or "", "room": info.get("room"),
                       "room_name": (rooms.get(info.get("room")) or {}).get("name") or ""}
                      for cid, info in st["chats"].items()],
            "mirror": bool(st.get("mirror")), "notify": bool(st.get("notify")), "pairing": pair}}

    def action(self, body: dict) -> dict:
        action = str(body.get("action") or "")
        if action == "token":
            self.save_token(str(body.get("token") or ""))
        elif action == "remove":
            self.remove_token()
        elif action == "enable":
            self.set_enabled(body.get("enabled") is True)
        elif action == "pair":
            if not self.token() or not (self.state().get("bot") or {}).get("username"):
                raise CodedError("telegram.no_bot", "Connect a Telegram bot first.")
            self.new_code()
        elif action == "unlink":
            self.unlink(str(body.get("user") or ""))
        elif action == "options":
            with self.edit() as st:
                for k in ("mirror", "notify"):
                    if isinstance(body.get(k), bool):
                        st[k] = body[k]
        elif action == "room":
            chat_id = str(body.get("chat") or "")
            info = self.chat(chat_id)
            if not info:
                raise LookupError("no such chat")
            self.map_chat(chat_id, str(body.get("room") or ""), kind=info.get("kind") or "private")
        elif action == "forget":
            self.forget_chat(str(body.get("chat") or ""))
        else:
            raise ValueError("unknown action")
        return self.view()

    @staticmethod
    def find_tokens(text: str) -> list[str]:
        """The token in what was pasted, the token alone or BotFather's whole message, as the candidates to try. A
        text field drops line breaks, so the token can run into the next word ("...AbCKeep your token"): then the first
        35 characters after the colon (the length of Telegram's tokens) are tried as well."""
        import re
        text = str(text or "").strip()
        m = re.search(r"(?<!\d)(\d{3,20}):([A-Za-z0-9_-]{30,80})(?![A-Za-z0-9_-])", text)
        if not m:
            m = re.search(r"(?<!\d)(\d{3,20}):([A-Za-z0-9_-]{35})", text)
        if not m:
            return [text]
        out = [f"{m.group(1)}:{m.group(2)}"]
        if len(m.group(2)) > 35:
            out.append(f"{m.group(1)}:{m.group(2)[:35]}")
        return out

    def save_token(self, token: str) -> None:
        import re
        tokens = [x for x in self.find_tokens(token) if re.fullmatch(TOKEN_RE, x)]
        if not tokens:
            raise CodedError("telegram.token_format", "Paste the whole token from @BotFather (numbers, a colon, then letters).")
        me = None
        for token in tokens:
            self.app.guard.add(token)
            try:
                me = TelegramAPI(token, self.cfg["api_base"]).call("getMe", timeout=30)
            except TelegramError as e:
                if e.network:
                    raise CodedError("telegram.unreachable", "SnapLab could not reach Telegram. Check the internet connection "
                                     "and try again.") from None
                me = None
                continue
            if isinstance(me, dict) and me.get("is_bot"):
                break
            me = None
        if not me:
            raise CodedError("telegram.token_refused", "Telegram did not accept this token. Copy it again from @BotFather.")
        credentials.write_credential(self.target(), token)
        with self.lock:
            self._token = token
        self.inbound._menu = False                       # the command menu is set again for this bot
        bot = {"id": me.get("id"), "username": me.get("username") or "", "name": me.get("first_name") or ""}
        with self.edit() as st:
            if (st.get("bot") or {}).get("id") != bot["id"]:
                st["offset"] = 0                         # another bot: its updates are counted from the start
                st["chats"] = {k: v for k, v in st["chats"].items() if v.get("kind") == "private"}
            st["bot"] = bot
            st["enabled"] = True
            self._fresh(st)
        self.set_status("starting")
        self.wake.set()
        self.app.act("device", "telegram.act.connected", ref="telegram", name="@" + bot["username"])

    def remove_token(self) -> None:
        try:
            credentials.delete_credential(self.target())
        except Exception:  # noqa: BLE001 - nothing saved
            pass
        with self.lock:
            self._token = None
            self._pair = None
        with self.edit() as st:
            st["enabled"] = False
            st.pop("bot", None)
            st.pop("pair", None)
        self.set_status("off")
        self.wake.set()

    def set_enabled(self, on: bool) -> None:
        if on and not self.token():
            raise CodedError("telegram.no_bot", "Connect a Telegram bot first.")
        with self.edit() as st:
            if on and not st.get("enabled"):
                self._fresh(st)
            st["enabled"] = on
        self.set_status("starting" if on else "off")
        self.wake.set()

    @staticmethod
    def _fresh(st: dict) -> None:
        """Switched on again: what happened while Telegram was off stays in the app (it is not sent all at once)."""
        now = now_iso()
        for info in st["chats"].values():
            info["since"] = now
