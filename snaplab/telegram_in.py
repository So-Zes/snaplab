"""Telegram channel, incoming side: long polling, linking, commands, and messages and files posted into rooms.

getUpdates is asked from this PC and waits on Telegram's side until something arrives, so no webhook or open port
is needed. The offset is saved after each update. A network problem (also while a file downloads) leaves the
update unconfirmed: it comes again after a wait that doubles up to `retry_max_s`, and polling never gives up. A
message already posted (its update id is on the room's message) is not posted twice.

Only linked Telegram users reach SnapLab. A stranger in a private chat gets one short reply (at most every ten
minutes) and nothing else; in a group, strangers' messages are ignored.
"""
from __future__ import annotations

import datetime as dt
import io
import re
import time

from .telegram import person
from .telegram_api import TelegramError
from .telegram_format import escape

UPDATES = ["message", "callback_query", "my_chat_member"]
COMMAND = re.compile(r"^/([A-Za-z0-9_]{1,32})(?:@([A-Za-z0-9_]{3,64}))?(?:\s+(.*))?$", re.S)
COMMANDS = ("start", "help", "rooms", "room", "bots", "bot", "new", "stop", "retry", "unlink")
MENU = ("rooms", "room", "bots", "new", "stop", "retry", "help", "unlink")       # the order of the menu and of /help
DOWNLOAD_MAX = 20 * 1024 * 1024        # Telegram's own limit for files a bot downloads
TOLD_EVERY_S = 600                     # a stranger is told at most this often


class Retry(Exception):
    """A network problem while handling an update: leave it unconfirmed and ask again later."""


class Inbound:
    def __init__(self, tg):
        self.tg = tg
        self.app = tg.app
        self._told: dict[str, float] = {}
        self._menu = False

    def t(self, key: str, **v) -> str:
        return self.app.t(key, **v)

    # ------------------------------------------------------------ polling

    def loop(self) -> None:
        delay = 0.0
        while not self.tg.stop_ev.is_set():
            api = self.tg.client()
            if api is None:
                self.tg.set_status("off")
                self.tg.wait(5)
                continue
            if delay:
                self.tg.wait(delay)
                if self.tg.stop_ev.is_set():
                    return
            poll = max(0, int(self.tg.cfg["poll_timeout_s"]))
            try:
                updates = api.call("getUpdates", {"offset": self.tg.state().get("offset") or None, "timeout": poll,
                                                  "allowed_updates": UPDATES}, timeout=poll + 20)
            except TelegramError as e:
                delay = self.failed(api, e, delay)
                continue
            if self.tg.stop_ev.is_set():
                return                               # not handled, not confirmed: the next start gets them
            self.tg.set_status("ok")
            delay = 0.0
            if not self._menu:
                self.set_commands(api)
            try:
                for u in updates or []:
                    if self.tg.stop_ev.is_set():
                        return
                    self.process(u, api)
            except Retry as e:
                delay = self.backoff(delay, str(e))

    def backoff(self, delay: float, why: str) -> float:
        delay = min(float(self.tg.cfg["retry_max_s"]), max(float(self.tg.cfg["retry_min_s"]), delay * 2))
        self.tg.set_status("offline", why[:200], retry_s=delay)
        return delay

    def failed(self, api, e: TelegramError, delay: float) -> float:
        cfg = self.tg.cfg
        if e.retry_after:
            self.tg.set_status("ok")
            return float(e.retry_after)
        if e.code in (401, 404):                         # the token was revoked in @BotFather
            self.tg.set_status("token", e.description, retry_s=300)
            return 300.0
        if e.code == 409:
            if "webhook" in e.description.lower():       # set by another tool: polling needs it gone
                try:
                    api.call("deleteWebhook", {"drop_pending_updates": False})
                    return float(cfg["retry_min_s"])
                except TelegramError:
                    pass
            self.tg.set_status("conflict", e.description, retry_s=10)
            return 10.0
        if e.network or e.code >= 500 or e.code == 0:
            return self.backoff(delay, e.description)
        self.tg.set_status("error", e.description, retry_s=30)
        return 30.0

    def process(self, u: dict, api) -> None:
        uid = u.get("update_id")
        if not isinstance(uid, int):
            return
        offset = int(self.tg.state().get("offset") or 0)
        if offset and uid < offset:
            return                                       # already handled (sent again by Telegram)
        try:
            self.handle(u, api)
        except Retry:
            raise                                        # not confirmed: it comes again
        except TelegramError as e:
            if e.network or e.code >= 500:
                raise Retry(e.description) from None
            self.app.log(f"telegram: update {uid} not handled: {e.code} {e.description}")
        except Exception as e:  # noqa: BLE001 - one broken update must not stop the channel
            self.app.log(f"telegram: update {uid} failed: {type(e).__name__}: {e}")
        with self.tg.edit() as st:
            st["offset"] = max(int(st.get("offset") or 0), uid + 1)

    # ------------------------------------------------------------ one update

    def handle(self, u: dict, api) -> None:
        if u.get("callback_query"):
            return self.callback(u["callback_query"], api)
        if u.get("my_chat_member"):
            return self.membership(u["my_chat_member"])
        msg = u.get("message")
        if not isinstance(msg, dict):
            return
        chat, user = msg.get("chat") or {}, msg.get("from") or {}
        if user.get("is_bot") or chat.get("type") not in ("private", "group", "supergroup") or "id" not in chat:
            return
        if msg.get("migrate_to_chat_id"):
            self.tg.move_chat(chat["id"], msg["migrate_to_chat_id"])
            return
        private = chat["type"] == "private"
        text = msg.get("text") or msg.get("caption") or ""
        cmd, arg = self.command_of(text)
        if cmd == "start" and arg and private:
            return self.pair(msg, arg.strip(), api)
        if not self.tg.linked(user.get("id")):
            if private or cmd in ("start", "help"):
                self.refuse(chat, user, api)
            return
        if cmd == "":
            return                                       # a command for another bot in the group
        if cmd in COMMANDS:
            return self.command(cmd, arg, msg, api)
        reply = msg.get("reply_to_message") or {}
        qid = self.tg.outbound.card_for(chat["id"], reply.get("message_id")) if reply else None
        if qid and text.strip():
            return self.answer_card(qid, text.strip(), chat, api)
        room = self.room_for(chat, api)
        if room:
            self.post(u, msg, room, api)

    def command_of(self, text: str) -> tuple[str | None, str]:
        """(command, argument); command "" for one addressed to another bot, None for ordinary text."""
        m = COMMAND.match((text or "").strip())
        if not m:
            return None, ""
        me = ((self.tg.state().get("bot") or {}).get("username") or "").lower()
        if m.group(2) and m.group(2).lower() != me:
            return "", ""
        cmd = m.group(1).lower()
        return (cmd if cmd in COMMANDS else None), (m.group(3) or "")

    def send(self, api, chat_id, html: str, keyboard=None, plain: str | None = None):
        """A reply to a command (outside the outgoing queue: it is an answer to what the user just did). What the
        command did stays done when the reply cannot be sent: it is not run again for a lost reply."""
        html = self.app.guard.clean(html)
        params = {"chat_id": chat_id, "text": html, "parse_mode": "HTML", "link_preview_options": {"is_disabled": True}}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        try:
            try:
                return api.call("sendMessage", params)
            except TelegramError as e:
                if not e.parse_error:
                    raise
                params.pop("parse_mode")
                params["text"] = plain or re.sub(r"<[^>]+>", "", html)
                return api.call("sendMessage", params)
        except TelegramError as e:
            self.app.log(f"telegram: a reply to chat {chat_id} was not sent: {e.code} {e.description}")
            return None

    def refuse(self, chat, user, api) -> None:
        key = str(user.get("id"))
        if time.time() - self._told.get(key, 0) < TOLD_EVERY_S:
            return
        self._told[key] = time.time()
        self.send(api, chat["id"], escape(self.t("telegram.reply.not_linked")))

    def pair(self, msg, code: str, api) -> None:
        user, chat = msg.get("from") or {}, msg["chat"]
        if self.tg.redeem(code):
            room = self.tg.link(user, chat["id"])
            self.send(api, chat["id"], escape(self.t("telegram.reply.linked", room=(room or {}).get("name") or "SnapLab"))
                      + "\n\n" + self.help_html())
        elif self.tg.linked(user.get("id")):
            self.send(api, chat["id"], escape(self.t("telegram.reply.already")))
        else:
            self.send(api, chat["id"], escape(self.t("telegram.reply.bad_code")))

    def membership(self, m: dict) -> None:
        me = (self.tg.state().get("bot") or {}).get("id")
        new = m.get("new_chat_member") or {}
        if (new.get("user") or {}).get("id") == me and new.get("status") in ("left", "kicked"):
            self.tg.forget_chat((m.get("chat") or {}).get("id"))

    # ------------------------------------------------------------ rooms

    def room_name(self, room: dict) -> str:
        return room.get("name") or room["id"]

    def room_for(self, chat: dict, api) -> dict | None:
        """The room this chat talks to. A private chat starts with the lead bot's own chat; a group that has none yet
        gets a new SnapLab group with every bot (the user can change it with /room or in Settings)."""
        room = self.tg.chat_room(chat["id"])
        if room:
            return room
        if chat["type"] == "private":
            room = self.tg.default_room()
            if room:
                self.tg.map_chat(chat["id"], room["id"], kind="private", title=person(chat))
            return room
        bots = [b["id"] for b in self.app.store.bots()]
        if not bots:
            return None
        room = self.app.create_group(chat.get("title") or "Telegram", bots)
        self.tg.map_chat(chat["id"], room["id"], kind="group", title=chat.get("title") or "")
        self.send(api, chat["id"], escape(self.t("telegram.reply.group_new", room=self.room_name(room))))
        return room

    def find_room(self, arg: str) -> dict | None:
        rooms = self.app.store.rooms()
        a = " ".join((arg or "").split()).lower().lstrip("@")
        if not a:
            return None
        if a.isdigit() and 1 <= int(a) <= len(rooms):
            return rooms[int(a) - 1]
        for test in (lambda n: n == a, lambda n: n.startswith(a), lambda n: a in n):
            hit = next((r for r in rooms if test((r.get("name") or "").lower())), None)
            if hit:
                return hit
        return None

    def switch(self, chat: dict, room: dict) -> None:
        kind = "private" if chat.get("type") == "private" else "group"
        self.tg.map_chat(chat["id"], room["id"], kind=kind, title=chat.get("title") or person(chat))

    def rooms_keyboard(self, current: str | None) -> list:
        out = []
        for r in self.app.store.rooms():
            mark = "✓ " if r["id"] == current else ""
            icon = "👥 " if r.get("kind") == "group" else ""
            out.append([{"text": (mark + icon + self.room_name(r))[:60], "callback_data": "room:" + r["id"]}])
        return out

    def help_html(self) -> str:
        return "\n".join([escape(self.t("telegram.help.intro"))] +
                         [f"/{c} — " + escape(self.t("telegram.cmd." + c)) for c in MENU])

    def set_commands(self, api) -> None:
        """The command menu Telegram shows next to the message field, in the app's language (once per start)."""
        try:
            api.call("setMyCommands", {"commands": [{"command": c, "description": self.t("telegram.cmd." + c)[:256]}
                                                    for c in MENU]})
            self._menu = True
        except TelegramError as e:
            if e.network:
                return
            self._menu = True                            # not worth retrying: commands also work without the menu

    # ------------------------------------------------------------ commands

    def command(self, cmd: str, arg: str, msg: dict, api) -> None:
        chat = msg["chat"]
        room = self.tg.chat_room(chat["id"])
        if cmd in ("start", "help"):
            room = room or self.room_for(chat, api)
            head = escape(self.t("telegram.reply.here", room=self.room_name(room))) + "\n\n" if room else ""
            self.send(api, chat["id"], head + self.help_html())
        elif cmd == "rooms" or (cmd == "room" and not arg.strip()):
            self.send(api, chat["id"], escape(self.t("telegram.reply.pick_room")), self.rooms_keyboard(room and room["id"]))
        elif cmd == "room":
            found = self.find_room(arg)
            if not found:
                self.send(api, chat["id"], escape(self.t("telegram.reply.no_room", name=arg.strip()[:60])),
                          self.rooms_keyboard(room and room["id"]))
                return
            self.switch(chat, found)
            self.send(api, chat["id"], escape(self.t("telegram.reply.switched", room=self.room_name(found))))
        elif cmd == "bots" or (cmd == "bot" and not arg.strip()):
            keyboard = []
            for b in self.app.store.bots():
                dm = self.app.store.ensure_dm(b)
                label = b["name"] + (f" — {b['role']}" if b.get("role") else "")
                keyboard.append([{"text": label[:60], "callback_data": "room:" + dm["id"]}])
            self.send(api, chat["id"], escape(self.t("telegram.reply.pick_bot")), keyboard)
        elif cmd == "bot":
            name = arg.strip().lstrip("@").lower()
            b = next((x for x in self.app.store.bots() if x["name"].lower() == name), None) or \
                next((x for x in self.app.store.bots() if x["name"].lower().startswith(name)), None)
            if not b:
                self.send(api, chat["id"], escape(self.t("telegram.reply.no_bot", name=arg.strip()[:40])))
                return
            dm = self.app.store.ensure_dm(b)
            self.switch(chat, dm)
            self.send(api, chat["id"], escape(self.t("telegram.reply.switched", room=self.room_name(dm))))
        elif cmd == "new":
            room = room or self.room_for(chat, api)
            if room:
                self.app.start_fresh(room["id"], by="you")
                self.send(api, chat["id"], escape(self.t("telegram.reply.fresh")))
        elif cmd == "stop":
            if room:
                self.app.chat.stop(room["id"])
            self.send(api, chat["id"], escape(self.t("telegram.reply.stopped")))
        elif cmd == "retry":
            failed = None
            if room:
                failed = next((m for m in reversed(self.app.store.messages(room["id"], 40)) if m.get("role") == "bot"
                               and m.get("status") in ("error", "stopped") and not m.get("retried")), None)
            if not failed:
                self.send(api, chat["id"], escape(self.t("telegram.reply.nothing_to_retry")))
                return
            try:
                self.app.chat.retry(room["id"], failed["id"])
            except (LookupError, ValueError) as e:
                self.send(api, chat["id"], escape(str(e)))
        elif cmd == "unlink":
            self.tg.unlink(msg["from"]["id"])
            self.send(api, chat["id"], escape(self.t("telegram.reply.unlinked")))

    def callback(self, cq: dict, api) -> None:
        user, data = cq.get("from") or {}, str(cq.get("data") or "")
        message = cq.get("message") or {}
        chat = message.get("chat") or {}

        def answer(text: str = "") -> None:            # the small note over the button; only a courtesy
            try:
                api.call("answerCallbackQuery", {"callback_query_id": cq.get("id"), "text": text[:190] or None})
            except TelegramError:
                pass
        if not self.tg.linked(user.get("id")):
            return answer(self.t("telegram.reply.not_linked"))
        if data.startswith("room:") and chat.get("id") is not None:
            room = self.app.store.room(data[5:])
            if not room:
                return answer(self.t("telegram.reply.no_room", name=""))
            self.switch(chat, room)
            answer(self.t("telegram.reply.switched", room=self.room_name(room)))
            try:
                api.call("editMessageText", {"chat_id": chat["id"], "message_id": message.get("message_id"),
                                             "text": self.t("telegram.reply.switched", room=self.room_name(room)),
                                             "reply_markup": {"inline_keyboard": []}})
            except TelegramError:
                pass                                     # the room changed; the old list just keeps its buttons
            return
        m = re.fullmatch(r"q:([a-z]{1,2}-[0-9a-f]{8}):(a|d|x|\d{1,2})", data)
        if not m:
            return answer()
        qid, choice = m.group(1), m.group(2)
        q = self.app.store.question(qid)
        if not q or q.get("status") != "open":
            self.tg.outbound.refresh(qid)
            return answer(self.t("telegram.reply.card_closed"))
        try:
            if choice == "x":
                self.app.chat.dismiss([qid])
                return answer(self.t("q.dismissed"))
            if choice in ("a", "d"):
                text = "Approve" if choice == "a" else "Decline"
            else:
                options = q.get("options") or []
                if int(choice) >= len(options):
                    return answer()
                text = options[int(choice)]
            self.app.chat.answer(qid, text)
        except LookupError:
            self.tg.outbound.refresh(qid)
            return answer(self.t("telegram.reply.card_closed"))
        answer(self.t("q.approved") if choice == "a" else self.t("q.declined") if choice == "d"
               else self.t("telegram.reply.answered"))

    def answer_card(self, qid: str, text: str, chat: dict, api) -> None:
        try:
            self.app.chat.answer(qid, text)
        except LookupError:
            self.tg.outbound.refresh(qid)
            self.send(api, chat["id"], escape(self.t("telegram.reply.card_closed")))

    # ------------------------------------------------------------ messages and files

    def posted(self, room_id: str, chat_id, update_id: int) -> bool:
        return any((m.get("tg") or {}).get("update") == update_id and str((m.get("tg") or {}).get("chat")) == str(chat_id)
                   for m in self.app.store.messages(room_id, 60))

    def post(self, u: dict, msg: dict, room: dict, api) -> None:
        chat = msg["chat"]
        if self.posted(room["id"], chat["id"], u["update_id"]):
            return
        text = msg.get("text") or msg.get("caption") or ""
        me = ((self.tg.state().get("bot") or {}).get("username") or "")
        if me:
            text = re.sub(r"(?<![\w@])@" + re.escape(me) + r"\b", "", text, flags=re.I)
        text = text.strip()
        extra_lines = []
        if msg.get("location"):
            loc = msg["location"]
            extra_lines.append(f"📍 {loc.get('latitude')}, {loc.get('longitude')}")
        if msg.get("contact"):
            c = msg["contact"]
            extra_lines.append("👤 " + " ".join(x for x in (c.get("first_name"), c.get("last_name"), c.get("phone_number")) if x))
        if msg.get("sticker") and not text:
            extra_lines.append(msg["sticker"].get("emoji") or "🙂")
        text = "\n".join([x for x in [text, *extra_lines] if x])
        files = self.files(msg, room, api)
        if not text and not files:
            return
        tg = {"chat": chat["id"], "message": msg.get("message_id"), "update": u["update_id"]}
        if len(self.tg.state()["links"]) > 1:            # more than one person: the bots are told who wrote
            tg["name"] = person(msg.get("from") or {})
        try:
            self.app.chat.post(room["id"], text, extra={"source": "telegram", "tg": tg}, files=files or None)
        except (LookupError, ValueError) as e:
            self.app.log(f"telegram: message not posted: {e}")

    def files(self, msg: dict, room: dict, api) -> list[str]:
        """Photos, documents, voice notes, audio and video become uploads of the room (uploads.py)."""
        from . import uploads
        stamp = dt.datetime.fromtimestamp(int(msg.get("date") or time.time())).strftime("%Y%m%d-%H%M%S")
        found = []
        if msg.get("photo"):
            best = max(msg["photo"], key=lambda p: (p.get("file_size") or 0, p.get("width") or 0))
            found.append((best, f"photo-{stamp}.jpg", "image/jpeg"))
        for key, default, mime in (("document", f"file-{stamp}", ""), ("voice", f"voice-{stamp}.ogg", "audio/ogg"),
                                   ("audio", f"audio-{stamp}.mp3", "audio/mpeg"), ("video", f"video-{stamp}.mp4", "video/mp4"),
                                   ("video_note", f"video-note-{stamp}.mp4", "video/mp4"),
                                   ("animation", f"animation-{stamp}.mp4", "video/mp4")):
            f = msg.get(key)
            if isinstance(f, dict) and not (key == "document" and msg.get("animation")):
                found.append((f, f.get("file_name") or default, f.get("mime_type") or mime))
        out = []
        for f, name, mime in found:
            if (f.get("file_size") or 0) > DOWNLOAD_MAX:
                self.send(api, msg["chat"]["id"], escape(self.t("telegram.reply.too_big", name=name)))
                continue
            try:
                info = api.call("getFile", {"file_id": f.get("file_id")})
                if not info or not info.get("file_path"):
                    raise TelegramError(400, "no file path")
                data = api.download(info["file_path"])
            except TelegramError as e:
                if e.network or e.code >= 500:
                    raise Retry(e.description) from None
                self.send(api, msg["chat"]["id"], escape(self.t("telegram.reply.too_big", name=name)))
                continue
            if not data:
                continue
            meta = uploads.receive(self.app, room["id"], name, mime, io.BytesIO(data), len(data))
            out.append(meta["id"])
        return out
