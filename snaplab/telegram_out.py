"""Telegram channel, outgoing side: what happens in a connected room goes to its Telegram chats.

The bus (bus.py) is read by one thread that only queues work, so a slow or unreachable Telegram never holds up the
phones' event stream; a second thread sends. Each reply is sent once it is finished ("typing…" shows while it is
written), cut to Telegram's 4096 characters and formatted as Telegram HTML (plain text when Telegram refuses the
formatting). Files bots deliver follow as photos or documents. Question and approval cards come with buttons, sent
after the reply of the turn that asked; when a card is answered anywhere, every copy of it shows the answer.

What was sent is kept in data/telegram_out.json, so a restart neither repeats a message nor forgets one: at start
(and after the bus dropped this reader) the last messages of every connected room are looked at again. Network
trouble is waited out (the wait doubles up to retry_max_s) without giving up; Telegram's "retry after" is obeyed.
Messages typed in the app are not echoed unless the user turns on `mirror`.
"""
from __future__ import annotations

import collections
import queue
import re
import threading
import time

from .telegram_api import TelegramError
from .telegram_format import escape, split

OUT = "telegram_out.json"
SEND_MAX = 50 * 1024 * 1024           # Telegram's limit for a file a bot sends
PHOTO_MAX = 10 * 1024 * 1024          # ...and for a photo
CATCH_UP = 30                         # messages of each connected room looked at again after a restart


class Inactive(Exception):
    """Telegram was switched off or its token removed: the job is dropped."""


class Outbound:
    def __init__(self, tg):
        self.tg = tg
        self.app = tg.app
        self.jobs: collections.deque = collections.deque()
        self.cv = threading.Condition()
        self.deferred: dict[str, list[str]] = {}     # room -> cards waiting for the end of the turn that asked
        self.next_at: dict[str, float] = {}
        self.typed_at = 0.0
        self.lock = threading.RLock()
        self.running = False

    # ------------------------------------------------------------ records

    def record(self) -> dict:
        rec = self.app.store.read_json(OUT, {})
        rec = rec if isinstance(rec, dict) else {}
        rec.setdefault("sent", {})
        rec.setdefault("cards", {})
        return rec

    def save(self, rec: dict) -> None:
        if len(rec["sent"]) > 3000:
            rec["sent"] = dict(list(rec["sent"].items())[-2000:])
        if len(rec["cards"]) > 400:
            rec["cards"] = dict(list(rec["cards"].items())[-300:])
        self.app.store.write_json(OUT, rec)

    def card_for(self, chat_id, message_id) -> str | None:
        """The card a Telegram message shows (a reply to it answers the card)."""
        if message_id is None:
            return None
        for qid, copies in self.record()["cards"].items():
            if any(str(c[0]) == str(chat_id) and c[1] == message_id for c in copies):
                return qid
        return None

    # ------------------------------------------------------------ threads

    def start(self) -> None:
        with self.lock:
            if self.running:
                return
            self.running = True
        threading.Thread(target=self.intake, daemon=True, name="telegram-bus").start()
        threading.Thread(target=self.run, daemon=True, name="telegram-out").start()

    def stop(self) -> None:
        with self.cv:
            self.cv.notify_all()

    def put(self, job: tuple) -> None:
        with self.cv:
            self.jobs.append(job)
            self.cv.notify()

    def intake(self) -> None:
        """Read the bus and queue jobs; never sends (a dropped reader comes back and looks again)."""
        while not self.tg.stop_ev.is_set():
            q = self.app.bus.subscribe()
            try:
                self.catch_up()
                while not self.tg.stop_ev.is_set():
                    try:
                        ev = q.get(timeout=1)
                    except queue.Empty:
                        continue
                    if ev.get("type") == "_closed":
                        break
                    self.on_event(ev)
            except Exception as e:  # noqa: BLE001 - keep reading
                self.app.log(f"telegram: event reader: {type(e).__name__}: {e}")
                self.tg.stop_ev.wait(1)
            finally:
                self.app.bus.unsubscribe(q)

    def on_event(self, ev: dict) -> None:
        kind = ev.get("type")
        if kind in ("message.new", "message.done") and isinstance(ev.get("message"), dict):
            self.put(("message", ev.get("room"), ev["message"]))
        elif kind == "message.start":
            self.put(("typing", ev.get("room")))
        elif kind == "question.new":
            self.put(("card", (ev.get("question") or {}).get("id")))
        elif kind == "question.updated":
            self.put(("card_state", (ev.get("question") or {}).get("id")))

    def catch_up(self) -> None:
        st = self.tg.state()
        if not st.get("enabled"):
            return
        rooms = {info.get("room") for info in st["chats"].values() if info.get("room")}
        for rid in rooms:
            for m in self.app.store.messages(rid, CATCH_UP):
                self.put(("message", rid, m))
        for q in self.app.store.questions():
            if q.get("status") == "open" and q.get("room") in rooms:
                self.put(("card", q["id"]))

    def note(self, kind: str, title: str, body: str, url: str) -> None:
        self.put(("note", kind, title, body, url))

    def refresh(self, qid: str) -> None:
        """Show a card's current state in Telegram (queued: only the sending thread talks to Telegram)."""
        self.put(("card_state", qid))

    def run(self) -> None:
        while not self.tg.stop_ev.is_set():
            with self.cv:
                if not self.jobs:
                    self.cv.wait(0.5)
                job = self.jobs.popleft() if self.jobs else None
            try:
                if job:
                    self.do(job)
                self.tick()
            except Inactive:
                pass
            except Exception as e:  # noqa: BLE001 - one broken job must not stop the channel
                self.app.log(f"telegram: sending failed: {type(e).__name__}: {e}")

    def do(self, job: tuple) -> None:
        kind = job[0]
        if kind == "message":
            self.message(job[1], job[2])
        elif kind == "typing":
            self.typing(job[1])
        elif kind == "card":
            self.card(job[1])
        elif kind == "card_state":
            self.refresh_card(job[1])
        elif kind == "note":
            self.send_note(*job[1:])

    def tick(self) -> None:
        """Cards whose turn ended, and "typing…" in chats whose room has a reply being written."""
        for rid in list(self.deferred):
            if not self.app.chat.busy(rid):
                self.flush(rid)
        if time.time() - self.typed_at >= float(self.tg.cfg["typing_every_s"]):
            self.typed_at = time.time()
            busy = {rid for rid in {i.get("room") for i in self.tg.state()["chats"].values()} if rid and self.app.chat.busy(rid)}
            for rid in busy:
                self.typing(rid)

    # ------------------------------------------------------------ calling Telegram

    def call(self, method: str, params: dict, files: dict | None = None, timeout: float = 120):
        """One request, waiting out network trouble and Telegram's "retry after" without giving up. A refusal (a bad
        request, a chat that blocked the bot) is raised to the caller."""
        delay = float(self.tg.cfg["retry_min_s"])
        troubled = False
        while True:
            if self.tg.stop_ev.is_set():
                raise Inactive()
            api = self.tg.client()
            if api is None:
                raise Inactive()
            try:
                out = api.call(method, params, files=files, timeout=timeout)
                if troubled:
                    self.tg.set_status("ok")
                return out
            except TelegramError as e:
                if e.retry_after:
                    self.tg.stop_ev.wait(float(e.retry_after))
                    continue
                if e.network or e.code >= 500 or e.code == 0:
                    troubled = True
                    self.tg.set_status("offline", e.description, retry_s=delay)
                    self.tg.stop_ev.wait(delay)
                    delay = min(float(self.tg.cfg["retry_max_s"]), delay * 2)
                    continue
                raise

    def pace(self, chat_id) -> None:
        """About one message a second to a chat (a group: one every few seconds), as Telegram asks."""
        group = str(chat_id).startswith("-")
        wait = self.next_at.get(str(chat_id), 0) - time.time()
        if wait > 0:
            self.tg.stop_ev.wait(wait)
        self.next_at[str(chat_id)] = time.time() + float(self.tg.cfg["group_spacing_s" if group else "spacing_s"])

    def send_text(self, chat_id, html: str, plain: str, reply_to=None, keyboard=None) -> int | None:
        self.pace(chat_id)
        html, plain = self.app.guard.clean(html), self.app.guard.clean(plain)      # no API key ever leaves
        params = {"chat_id": int(chat_id), "text": html, "parse_mode": "HTML"}
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if keyboard:
            params["reply_markup"] = {"inline_keyboard": keyboard}
        try:
            r = self.call("sendMessage", params)
        except TelegramError as e:
            if not e.parse_error:
                raise
            params.pop("parse_mode")                     # Telegram could not read the formatting: send it plain
            params["text"] = plain
            r = self.call("sendMessage", params)
        return (r or {}).get("message_id")

    def typing(self, room_id) -> None:
        if not room_id or not self.tg.active():
            return
        for chat_id, _ in self.tg.chats_for(room_id):
            api = self.tg.client()
            if api is None:
                return
            try:
                api.call("sendChatAction", {"chat_id": int(chat_id), "action": "typing"}, timeout=20)
            except TelegramError:
                pass                                     # only a hint; the reply itself is what matters

    # ------------------------------------------------------------ messages

    @staticmethod
    def older(ts, since) -> bool:
        """True when ts is from before since (a message of the same second still counts as new)."""
        import datetime as dt
        try:
            return dt.datetime.fromisoformat(str(ts)) < dt.datetime.fromisoformat(str(since))
        except (TypeError, ValueError):
            return False

    def wanted(self, m: dict, chat_id: str, info: dict, mirror: bool) -> bool:
        """Whether a message of the room goes to this chat."""
        if info.get("since") and self.older(m.get("ts"), info["since"]):
            return False
        role, status = m.get("role"), m.get("status")
        if role == "bot":
            if m.get("retried") or m.get("welcome") or status not in ("done", "error"):
                return False
            return status == "error" or bool((m.get("text") or "").strip() or m.get("attachments"))
        if role == "system":
            return bool((m.get("result") and m.get("session")) or (m.get("work_notice") and m.get("session")))
        if role == "user":
            here = m.get("source") == "telegram" and str((m.get("tg") or {}).get("chat")) == str(chat_id)
            return not here and mirror
        return False

    def message(self, room_id: str, m: dict) -> None:
        if not room_id or not isinstance(m, dict) or not m.get("id"):
            return
        st = self.tg.state()
        if not st.get("enabled"):
            return
        room = self.app.store.room(room_id)
        chats = [(cid, info) for cid, info in st["chats"].items() if info.get("room") == room_id]
        if room and chats and m.get("status") != "streaming":
            for chat_id, info in chats:
                key = f"{chat_id}:{m['id']}"
                if key in self.record()["sent"] or not self.wanted(m, chat_id, info, bool(st.get("mirror"))):
                    continue
                try:
                    ids = self.deliver(chat_id, m, room)
                except TelegramError as e:
                    self.app.log(f"telegram: a message to a chat was refused: {e.code} {e.description}")
                    ids = []
                rec = self.record()
                rec["sent"][key] = ids
                self.save(rec)
        if m.get("role") == "bot" and m.get("status") != "streaming":
            self.flush(room_id)

    def text_of(self, m: dict, room: dict) -> tuple[str, str]:
        """(text, head) of a message for Telegram; head (HTML) names the speaker where that is needed."""
        role = m.get("role")
        if role == "bot":
            b = self.app.store.bot(m.get("bot") or "") or {"name": "Bot"}
            head = f"<b>{escape(b['name'])}</b>" if room.get("kind") == "group" or m.get("bot_conversation") else ""
            if m.get("status") == "error":
                reason = self.app.t("err.code." + (m.get("error_code") or "internal"))
                return self.app.t("telegram.reply.failed", bot=b["name"], reason=reason), ""
            return m.get("text") or "", head
        if role == "system":
            if m.get("result") and m.get("result_notification"):
                return "", ""                            # the bot that started the work reports it in its reply
            text = (m.get("text") or "").strip()
            if m.get("work_notice"):                     # "... started SnapCode ...": one quiet line
                return "", "<i>" + escape(text.split("\n")[0]) + "</i>"
            return text, ""
        if m.get("source") == "telegram":                # written in another Telegram chat of this room
            who = (m.get("tg") or {}).get("name") or self.app.t("telegram.badge")
            return m.get("text") or "", f"<i>{escape(who)}</i>"
        return m.get("text") or "", f"<i>{escape(self.app.t('telegram.from_app'))}</i>"

    def reply_target(self, chat_id, m: dict, room: dict):
        """In a group, a reply points at the Telegram message it answers."""
        if room.get("kind") != "group" or not m.get("origin"):
            return None
        for x in reversed(self.app.store.messages(room["id"], 60)):
            if x.get("id") == m["origin"]:
                tg = x.get("tg") or {}
                return tg.get("message") if str(tg.get("chat")) == str(chat_id) else None
        return None

    def deliver(self, chat_id, m: dict, room: dict) -> list:
        text, head = self.text_of(m, room)
        ids = []
        reply_to = self.reply_target(chat_id, m, room)
        if text.strip() or head:
            for html, plain in split(text, head=head):
                ids.append(self.send_text(chat_id, html, plain, reply_to))
                reply_to = None
        for a in m.get("attachments") or []:
            if isinstance(a, dict) and a.get("id"):
                ids.append(self.send_file(chat_id, a))
        return ids

    def file_bytes(self, meta: dict) -> bytes | None:
        """The file's content after SnapLab's own checks (a delivered file is read as the app serves it)."""
        from . import uploads
        if meta.get("from") == "user":
            path = uploads.content_path(self.app, meta["id"])
            if not path.is_file() or path.stat().st_size > SEND_MAX:
                return None
            raw = path.read_bytes()
            if any(s.encode(enc) in raw for s in self.app.guard.secrets() for enc in ("utf-8", "utf-16-le")):
                return None                              # a file holding a secret SnapLab keeps stays in the app
            return raw
        out = self.app.attachments.response_stream(meta["id"], "download")
        if out is None:
            return None
        stream, size, _mime, _headers = out
        with stream:
            return stream.read() if size <= SEND_MAX else None

    def send_file(self, chat_id, meta: dict) -> int | None:
        name = str(meta.get("name") or "file")
        data = self.file_bytes(meta)
        if not data:
            return self.send_text(chat_id, escape(self.app.t("telegram.reply.file_in_app", name=name)),
                                  self.app.t("telegram.reply.file_in_app", name=name))
        caption = self.app.guard.clean(str(meta.get("caption") or ""))[:1000] or None
        self.pace(chat_id)
        if meta.get("kind") == "image" and len(data) <= PHOTO_MAX:
            try:
                r = self.call("sendPhoto", {"chat_id": int(chat_id), "caption": caption},
                              files={"photo": (name, data, meta.get("mime") or "image/jpeg")}, timeout=300)
                return (r or {}).get("message_id")
            except TelegramError:
                pass                                     # too large in pixels, an odd format: send it as a file
        r = self.call("sendDocument", {"chat_id": int(chat_id), "caption": caption},
                      files={"document": (name, data, (meta.get("mime") or "application/octet-stream").split(";")[0])},
                      timeout=600)
        return (r or {}).get("message_id")

    def send_note(self, kind: str, title: str, body: str, url: str) -> None:
        """A notification (push.py) to each linked person's private chat, unless that chat already shows its room."""
        st = self.tg.state()
        if not (st.get("notify") and st.get("enabled")):
            return
        m = re.match(r"^/#/room/([a-z]{1,2}-[0-9a-f]{8})", url or "")
        title, body = self.app.guard.clean(title or ""), self.app.guard.clean(body or "")
        for uid in st["links"]:
            info = st["chats"].get(uid)
            if not info or info.get("kind") != "private" or (m and info.get("room") == m.group(1)):
                continue
            try:
                self.send_text(uid, f"🔔 <b>{escape(title)}</b>\n{escape(body)}", f"🔔 {title}\n{body}")
            except TelegramError as e:
                self.app.log(f"telegram: a notification was refused: {e.code} {e.description}")

    # ------------------------------------------------------------ cards

    def flush(self, room_id: str) -> None:
        for qid in self.deferred.pop(room_id, []):
            self.card(qid)

    def card(self, qid: str) -> None:
        q = self.app.store.question(qid or "")
        if not q or q.get("status") != "open":
            return
        st = self.tg.state()
        if not st.get("enabled"):
            return
        chats = [cid for cid, info in st["chats"].items() if info.get("room") == q.get("room")]
        if not chats:
            return
        with self.cv:                                    # the reply that asked is still to be sent
            reply_waits = bool(q.get("message_id")) and any(
                j[0] == "message" and (j[2] or {}).get("id") == q["message_id"] for j in list(self.jobs))
        if self.app.chat.busy(q["room"]) or reply_waits:  # after the reply of the turn that asked
            waiting = self.deferred.setdefault(q["room"], [])
            if qid not in waiting:
                waiting.append(qid)
            return
        sent = self.record()["cards"].get(qid) or []
        for chat_id in chats:
            if any(str(c[0]) == str(chat_id) for c in sent):
                continue
            html, plain, keyboard = self.card_view(q)
            try:
                mid = self.send_text(chat_id, html, plain, keyboard=keyboard)
            except TelegramError as e:
                self.app.log(f"telegram: a card was refused: {e.code} {e.description}")
                continue
            rec = self.record()
            rec["cards"].setdefault(qid, []).append([chat_id, mid, "open"])
            self.save(rec)

    def field(self, v) -> str:
        """A card field value: "@key|name=value" is a text of the language files (as on the phone)."""
        v = str(v or "")
        if v.startswith("@") and "|" in v:
            key, *pairs = v[1:].split("|")
            values = dict(p.split("=", 1) for p in pairs if "=" in p)
            return self.app.t(key, **values)
        return v

    def card_view(self, q: dict, closed: str = "") -> tuple[str, str, list | None]:
        t = self.app.t
        b = (self.app.store.bot(q.get("bot") or "") or {}).get("name") or "Bot"
        lines: list[str] = []
        prop = q.get("prop") or {}
        if q.get("kind") == "approval":
            title = t(prop["key"], **(prop.get("vars") or {})) if prop.get("key") else q.get("question") or ""
            lines.append("🛡 <b>" + escape(title) + "</b>")
            for k, v in prop.get("fields") or []:
                lines.append(f"<b>{escape(t(k))}</b>: {escape(self.field(v)[:600])}")
            if prop.get("why"):
                lines.append("<i>" + escape(t("prop.why." + prop["why"], **(prop.get("why_vars") or {}))) + "</i>")
        else:
            lines.append("❓ <b>" + escape(t("push.asks", bot=b)) + "</b>")
            lines.append(escape(q.get("question") or ""))
        if q.get("detail"):
            lines.append("<blockquote>" + escape(str(q["detail"])[:1500]) + "</blockquote>")
        keyboard = None
        if closed:
            lines.append(closed)
        else:
            if q.get("kind") == "approval":
                keyboard = [[{"text": t("q.decline"), "callback_data": f"q:{q['id']}:d"},
                             {"text": t("q.approve"), "callback_data": f"q:{q['id']}:a"}]]
            else:
                keyboard = [[{"text": str(o)[:60], "callback_data": f"q:{q['id']}:{i}"}] for i, o in enumerate(q.get("options") or [])]
                lines.append("<i>" + escape(t("telegram.card.reply")) + "</i>")
            keyboard.append([{"text": t("q.dismiss"), "callback_data": f"q:{q['id']}:x"}])
        html = "\n\n".join(lines)
        if len(html) > 3900:
            html = html[:3800].rsplit("\n", 1)[0]
            html = re.sub(r"<(?!/?(?:b|i)>)[^>]*$", "", html)
            html = escape(re.sub(r"<[^>]+>", "", html))
        return html, re.sub(r"<[^>]+>", "", html).replace("&lt;", "<").replace("&gt;", ">").replace("&amp;", "&"), keyboard

    def closed_line(self, q: dict) -> str:
        t = self.app.t
        status, answer = q.get("status"), q.get("answer") or ""
        if status == "dismissed":
            return "✕ " + escape(t("q.dismissed"))
        if status == "cancelled":
            return "✕ " + escape(t("q.cancelled"))
        if q.get("kind") == "approval":
            from .chat import is_approval
            return ("✓ " + escape(t("q.approved"))) if is_approval(answer) else ("✕ " + escape(t("q.declined")))
        return "✓ " + escape(t("q.answered")) + ": <b>" + escape(answer[:300]) + "</b>"

    def refresh_card(self, qid: str) -> None:
        """A card was answered, closed or cancelled (here, in the app or in another chat): every copy shows it."""
        q = self.app.store.question(qid or "")
        if not q:
            return
        if q.get("status") == "open":
            return self.card(qid)
        rec = self.record()
        copies = rec["cards"].get(qid) or []
        changed = False
        for c in copies:
            if len(c) > 2 and c[2] == "closed" or not c[1]:
                continue
            html, plain, _ = self.card_view(q, self.closed_line(q))
            try:
                self.pace(c[0])
                self.call("editMessageText", {"chat_id": int(c[0]), "message_id": c[1], "text": html, "parse_mode": "HTML",
                                              "reply_markup": {"inline_keyboard": []}})
            except TelegramError as e:
                if "not modified" not in e.description.lower():
                    self.app.log(f"telegram: a card could not be updated: {e.code} {e.description}")
            c[2:] = ["closed"]
            changed = True
        if changed:
            rec = {**self.record(), "cards": {**self.record()["cards"], qid: copies}}
            self.save(rec)
        for rid in list(self.deferred):
            if qid in self.deferred[rid]:
                self.deferred[rid].remove(qid)
