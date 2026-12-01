"""The Telegram channel (telegram.py, telegram_in.py, telegram_out.py) against a fake Telegram Bot API server: the
token, linking, routing, commands, groups, long replies, formatting fallback, cards, files, notifications, the
offset across a restart, network trouble, and the line bots get. No real Telegram, no model calls."""
import io
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fake_telegram import TOKEN, FakeTelegram
from helpers import make_app, onboard, wait_until

from snaplab import server

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00"
       b"\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa75\x81\x84\x00\x00\x00\x00IEND\xaeB`\x82")


class Channel(unittest.TestCase):
    """One SnapLab with a fake Telegram; replies come from a scripted model."""
    reply = "Hello from the bot."

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fake = FakeTelegram()
        self.addCleanup(self.fake.close)
        self.saved = {}
        for name, fake in (("write_credential", lambda target, value: self.saved.__setitem__(target, value)),
                           ("read_credential", lambda target: self.saved.get(target)),
                           ("delete_credential", lambda target: self.saved.pop(target, None))):
            p = patch(f"snaplab.credentials.{name}", side_effect=fake)
            p.start()
            self.addCleanup(p.stop)
        self.responder = lambda m, t, e: {"content": self.reply}
        self.app = self.new_app()
        self.lead = onboard(self.app)["bot"]

    def new_app(self):
        app, self.llm, self.pushed = make_app(lambda m, t, e: self.responder(m, t, e), tmp=self.tmp.name, telegram={
            "api_base": self.fake.base, "poll_timeout_s": 1, "retry_min_s": 0.05, "retry_max_s": 0.2,
            "spacing_s": 0, "group_spacing_s": 0, "typing_every_s": 0.2})
        self.addCleanup(app.archive.close)
        self.addCleanup(self.quiet, app)                 # runs first: no reply is still writing files at the end
        return app

    @staticmethod
    def quiet(app):
        app.telegram.stop()
        for room in app.store.rooms():
            app.chat.stop(room["id"])
        wait_until(lambda: not any(app.chat.busy(r["id"]) for r in app.store.rooms())
                   and all(q.empty() for q in list(app.chat.queues.values())), timeout=10)
        time.sleep(0.1)

    @property
    def tg(self):
        return self.app.telegram

    def connect(self, user_id=111, name="Sam"):
        self.tg.action({"action": "token", "token": TOKEN})
        self.tg.start()
        code = self.tg.action({"action": "pair"})["telegram"]["pairing"]["code"]
        self.fake.message(f"/start {code}", user_id=user_id, first_name=name)
        self.assertTrue(self.fake.wait(lambda: self.tg.linked(user_id)), "the user was not linked")
        self.assertTrue(self.fake.wait(lambda: self.fake.texts(user_id)), "no welcome")

    def lead_room(self):
        return self.app.store.dm_room(self.lead["id"])

    def from_telegram(self, room_id):
        return [m for m in self.app.store.messages(room_id) if m.get("source") == "telegram"]


class TokenTest(Channel):
    def test_token_is_checked_saved_and_never_shown(self):
        with self.assertRaises(ValueError):
            self.tg.action({"action": "token", "token": "not a token"})
        with self.assertRaises(ValueError):                     # the fake answers 401 to any other token
            self.tg.action({"action": "token", "token": "123456789:AAOtherTokenThatTelegramDoesNotKnow_xx"})
        self.assertEqual(self.saved, {})
        view = self.tg.action({"action": "token", "token": TOKEN})["telegram"]
        self.assertTrue(view["configured"])
        self.assertTrue(view["enabled"])
        self.assertEqual(view["bot"]["username"], "snaplab_test_bot")
        self.assertEqual(list(self.saved.values()), [TOKEN])
        self.assertTrue(list(self.saved)[0].startswith("SNAPLAB_TELEGRAM_"))
        self.assertNotIn(TOKEN, json.dumps(view))
        self.assertNotIn(TOKEN, self.app.store.path("telegram.json").read_text(encoding="utf-8"))
        self.app.log(f"a line that mentions {TOKEN}")
        self.assertNotIn(TOKEN, self.app.log_path.read_text(encoding="utf-8"))
        view = self.tg.action({"action": "remove"})["telegram"]
        self.assertFalse(view["configured"])
        self.assertEqual(self.saved, {})

    def test_the_whole_botfather_message_can_be_pasted(self):
        """2026-12-01 (simple setup): the user may paste BotFather's whole answer; the token is found in it."""
        message = ("Done! Congratulations on your new bot. You will find it at t.me/snaplab_test_bot.\n\n"
                   f"Use this token to access the HTTP API:\n{TOKEN}\nKeep your token secure and store it safely.")
        view = self.tg.action({"action": "token", "token": message})["telegram"]
        self.assertEqual(view["bot"]["username"], "snaplab_test_bot")
        self.assertEqual(list(self.saved.values()), [TOKEN])
        from snaplab.telegram import Telegram
        tok = "123456789:AAH" + "x" * 32                       # Telegram's tokens: 35 characters after the colon
        self.assertEqual(Telegram.find_tokens(f"HTTP API:{tok}Keep your token secure")[-1], tok,
                         "a field without line breaks: the token's own length is tried too")

    def test_nothing_is_read_from_telegram_before_the_background_work_starts(self):
        self.tg.action({"action": "token", "token": TOKEN})
        self.fake.message("hello")
        time.sleep(0.3)
        self.assertEqual(self.fake.method_calls("getUpdates"), [])      # e.g. during an update hold (deploy.py)
        self.tg.start()
        self.assertTrue(self.fake.wait(lambda: self.fake.method_calls("getUpdates")))

    def test_settings_routes(self):
        self.tg.action({"action": "token", "token": TOKEN})
        token, _ = self.app.auth.new_pairing("test")
        self.app.public_url = "http://test.local"
        status, raw, headers = request(self.app, "POST", "/api/pair", json.dumps({"token": token}).encode(), cookie=None)
        cookie = headers["Set-Cookie"].split(";")[0]
        status, raw, _ = request(self.app, "GET", "/api/telegram", cookie=cookie)
        self.assertEqual(status, 200)
        self.assertNotIn(TOKEN.encode(), raw)
        self.assertEqual(json.loads(raw)["telegram"]["bot"]["username"], "snaplab_test_bot")
        status, raw, _ = request(self.app, "POST", "/api/telegram", json.dumps({"action": "options", "mirror": True}).encode(), cookie=cookie)
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["telegram"]["mirror"])


def request(app, method, path, body=b"", *, cookie):
    h = {"Host": "test.local", "Connection": "close", "Tailscale-User-Login": "owner@example.com",
         "Content-Type": "application/json", "X-SnapLab": "1", "Content-Length": str(len(body))}
    if cookie:
        h["Cookie"] = cookie
    raw_request = (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in h.items()) + "\r\n").encode() + body

    class Connection:
        output = bytearray()

        def makefile(self, *args):
            return io.BytesIO(raw_request)

        def sendall(self, raw):
            self.output.extend(raw)
    connection = Connection()
    connection.output = bytearray()
    type("TestHandler", (server.Handler,), {"app": app})(connection, ("127.0.0.1", 12345), None)
    head, raw = bytes(connection.output).split(b"\r\n\r\n", 1)
    lines = head.decode().split("\r\n")
    return int(lines[0].split()[1]), raw, dict(line.split(": ", 1) for line in lines[1:])


class LinkTest(Channel):
    def test_pairing_links_the_user_and_strangers_get_one_polite_reply(self):
        self.tg.action({"action": "token", "token": TOKEN})
        self.tg.start()
        self.fake.message("hi there", user_id=222, first_name="Stranger")
        self.fake.message("hello?", user_id=222, first_name="Stranger")
        self.fake.message("/start wrong-code", user_id=222, first_name="Stranger")
        self.assertTrue(self.fake.wait(lambda: len(self.fake.texts(222)) >= 2))
        time.sleep(0.3)
        texts = self.fake.texts(222)
        self.assertEqual(len(texts), 2, texts)                 # one polite reply, then the bad-code answer
        self.assertIn("private SnapLab", texts[0])
        self.assertIn("not valid", texts[1])
        self.assertEqual(self.from_telegram(self.lead_room()["id"]), [])
        self.assertFalse(self.tg.linked(222))
        view = self.tg.action({"action": "pair"})["telegram"]
        pair = view["pairing"]
        self.assertEqual(pair["link"], f"https://t.me/snaplab_test_bot?start={pair['code']}")
        self.assertIn("<svg", pair["qr"])
        self.fake.message(f"/start {pair['code']}", user_id=111, first_name="Sam")
        self.assertTrue(self.fake.wait(lambda: self.tg.linked(111)))
        self.assertTrue(self.fake.wait(lambda: self.fake.texts(111)))
        self.assertIn("Linked", self.fake.texts(111)[0])
        self.assertEqual(self.tg.chat(111)["room"], self.lead_room()["id"])
        # the code worked once
        self.fake.message(f"/start {pair['code']}", user_id=333, first_name="Other")
        self.assertTrue(self.fake.wait(lambda: self.fake.texts(333)))
        self.assertFalse(self.tg.linked(333))
        # unlinking in Settings: the person is refused again
        self.tg.action({"action": "unlink", "user": "111"})
        self.assertFalse(self.tg.linked(111))
        self.fake.message("still here?", user_id=111)
        self.assertTrue(self.fake.wait(lambda: any("private SnapLab" in t for t in self.fake.texts(111))))
        self.assertEqual(self.from_telegram(self.lead_room()["id"]), [])


class RoutingTest(Channel):
    def test_messages_go_to_the_room_and_replies_come_back(self):
        self.connect()
        before = len(self.fake.texts(111))
        self.fake.message("Hello bots")
        self.assertTrue(self.fake.wait(lambda: len(self.fake.texts(111)) > before))
        mine = self.from_telegram(self.lead_room()["id"])
        self.assertEqual([m["text"] for m in mine], ["Hello bots"])
        self.assertEqual(mine[0]["tg"]["chat"], 111)
        reply = self.fake.to(111)[-1]
        self.assertEqual(reply["text"], "Hello from the bot.")
        self.assertEqual(reply["parse_mode"], "HTML")
        self.assertTrue(self.fake.wait(lambda: self.fake.actions))
        self.assertEqual(self.fake.actions[0]["action"], "typing")
        menu = self.fake.method_calls("setMyCommands")
        self.assertEqual([c["command"] for c in menu[0]["commands"]], ["rooms", "room", "bots", "new", "stop", "retry", "help", "unlink"])
        # a secret SnapLab keeps never reaches Telegram, even when a reply contains it
        self.app.guard.add("sk-test-secret-value-1234567")
        self.reply = "The key is sk-test-secret-value-1234567, keep it."
        self.fake.message("What is the key?")
        self.assertTrue(self.fake.wait(lambda: any("keep it." in t for t in self.fake.texts(111))))
        self.assertFalse(any("sk-test-secret-value-1234567" in json.dumps(p) for _, p in self.fake.calls))
        # a message typed in the app is not echoed...
        count = len(self.fake.to(111))
        self.responder = lambda m, t, e: {"content": "[SILENT]"} if False else {"content": "Second reply."}
        self.app.chat.post(self.lead_room()["id"], "typed in the app")
        self.assertTrue(self.fake.wait(lambda: any("Second reply." in t for t in self.fake.texts(111))))
        self.assertFalse(any("typed in the app" in t for t in self.fake.texts(111)))
        # ...unless mirroring is on
        self.tg.action({"action": "options", "mirror": True})
        self.app.chat.post(self.lead_room()["id"], "mirrored line")
        self.assertTrue(self.fake.wait(lambda: any("mirrored line" in t for t in self.fake.texts(111))))
        echoed = next(t for t in self.fake.texts(111) if "mirrored line" in t)
        self.assertIn("SnapLab app", echoed)
        self.assertGreater(len(self.fake.to(111)), count)

    def test_the_bot_is_told_the_user_writes_from_telegram(self):
        self.connect()
        self.fake.message("What is new?")
        self.assertTrue(self.fake.wait(lambda: len(self.llm.calls) >= 1))
        last = self.llm.calls[-1]["messages"][-1]["content"]
        self.assertIn("writing from Telegram", last if isinstance(last, str) else json.dumps(last))
        # a second linked person: the bots are told who wrote
        code = self.tg.new_code()["code"]
        self.fake.message(f"/start {code}", user_id=444, first_name="Rita")
        self.assertTrue(self.fake.wait(lambda: self.tg.linked(444)))
        calls = len(self.llm.calls)
        self.fake.message("Hi, Rita here", user_id=444, first_name="Rita")
        self.assertTrue(self.fake.wait(lambda: len(self.llm.calls) > calls))
        text = json.dumps(self.llm.calls[-1]["messages"], ensure_ascii=False)
        self.assertIn("[Rita, on Telegram] Hi, Rita here", text)
        # both people's chats show the room's replies
        self.assertTrue(self.fake.wait(lambda: self.fake.texts(444) and self.fake.texts(444)[-1] == "Hello from the bot."))
        # with mirroring, what one person wrote reaches the other's chat under their name (and not their own chat)
        self.tg.action({"action": "options", "mirror": True})
        self.fake.message("Second from Rita", user_id=444, first_name="Rita")
        self.assertTrue(self.fake.wait(lambda: "<i>Rita</i>\nSecond from Rita" in self.fake.texts(111)))
        time.sleep(0.3)
        self.assertFalse(any("Second from Rita" in t for t in self.fake.texts(444)))

    def test_commands_switch_rooms_and_bots(self):
        wren = self.app.create_bot(name="Wren", role="research")
        self.connect()
        self.fake.message("/bots")
        self.assertTrue(self.fake.wait(lambda: any(s.get("reply_markup") for s in self.fake.to(111))))
        keyboard = next(s for s in self.fake.to(111) if s.get("reply_markup"))["reply_markup"]["inline_keyboard"]
        self.assertEqual([row[0]["text"].split(" ")[0] for row in keyboard], ["Marlin", "Wren"])
        wren_room = self.app.store.dm_room(wren["id"])
        self.fake.press("room:" + wren_room["id"], message={"message_id": 77, "chat": {"id": 111, "type": "private"}})
        self.assertTrue(self.fake.wait(lambda: self.tg.chat(111)["room"] == wren_room["id"]))
        self.assertTrue(self.fake.wait(lambda: self.fake.answers))
        self.fake.message("For Wren")
        self.assertTrue(self.fake.wait(lambda: self.from_telegram(wren_room["id"])))
        self.fake.message("/room marl")
        self.assertTrue(self.fake.wait(lambda: self.tg.chat(111)["room"] == self.lead_room()["id"]))
        self.fake.message("/new")
        self.assertTrue(self.fake.wait(lambda: (self.app.store.room(self.lead_room()["id"]) or {}).get("fresh_start")))
        self.fake.message("/help")
        self.assertTrue(self.fake.wait(lambda: any("/rooms" in t for t in self.fake.texts(111))))
        self.fake.message("/room nowhere")
        self.assertTrue(self.fake.wait(lambda: any("nowhere" in t for t in self.fake.texts(111))))

    def test_a_group_gets_a_group_room_and_named_replies(self):
        self.app.create_bot(name="Wren")
        self.connect()
        answered = []

        def responder(m, t, e):                          # the first reply speaks, the rest of the group stays quiet
            answered.append(1)
            return {"content": "Group answer." if len(answered) == 1 else "[SILENT]"}
        self.responder = responder
        self.fake.message("ignored: not linked", user_id=555, chat_id=-1001, chat_type="supergroup", title="Team")
        time.sleep(0.3)
        self.assertIsNone(self.tg.chat(-1001))
        self.fake.message("@snaplab_test_bot @Marlin what do you think?", user_id=111, chat_id=-1001,
                          chat_type="supergroup", title="Team")
        self.assertTrue(self.fake.wait(lambda: self.tg.chat(-1001)))
        room = self.app.store.room(self.tg.chat(-1001)["room"])
        self.assertEqual(room["kind"], "group")
        self.assertEqual(room["name"], "Team")
        self.assertEqual(len(room["bots"]), 2)
        self.assertTrue(self.fake.wait(lambda: self.from_telegram(room["id"])))
        self.assertEqual(self.from_telegram(room["id"])[0]["text"], "@Marlin what do you think?")
        self.assertTrue(self.fake.wait(lambda: any(t.startswith("<b>Marlin</b>\nGroup answer.") for t in self.fake.texts(-1001))))
        replies = [s for s in self.fake.to(-1001) if s["text"].startswith("<b>")]
        self.assertTrue(all(s.get("reply_parameters") for s in replies[:1]))     # a reply to the message it answers


class DeliveryTest(Channel):
    def test_long_replies_are_split_and_bad_formatting_falls_back_to_plain(self):
        self.reply = ("A long line of the reply with **bold** text. " * 40 + "\n\n") * 6
        self.connect()
        before = len(self.fake.texts(111))
        self.fake.message("Write a lot")
        self.assertTrue(self.fake.wait(lambda: len(self.fake.texts(111)) >= before + 3))
        time.sleep(0.3)
        parts = self.fake.texts(111)[before:]
        self.assertGreaterEqual(len(parts), 3)
        self.assertTrue(all(len(p.encode("utf-16-le")) // 2 <= 4096 for p in parts))
        self.assertIn("<b>bold</b>", parts[0])
        # Telegram refuses the formatting: the same text goes plain
        self.fake.reject_html = True
        self.reply = "Plain **please**"
        self.fake.message("Again")
        self.assertTrue(self.fake.wait(lambda: any(s.get("text") == "Plain please" for s in self.fake.to(111))))
        sent = next(s for s in self.fake.to(111) if s.get("text") == "Plain please")
        self.assertNotIn("parse_mode", sent)

    def test_cards_have_buttons_and_answers_reach_snaplab(self):
        self.connect()
        room = self.lead_room()
        q = self.app.chat.create_question(room, self.lead, question="Which colour?", options=["Red", "Blue"])
        self.assertTrue(self.fake.wait(lambda: any(s.get("reply_markup") and "Which colour?" in s["text"] for s in self.fake.to(111))))
        card = next(s for s in self.fake.to(111) if "Which colour?" in s["text"])
        buttons = [b for row in card["reply_markup"]["inline_keyboard"] for b in row]
        self.assertEqual([b["text"] for b in buttons[:2]], ["Red", "Blue"])
        self.fake.press(buttons[1]["callback_data"], message={"message_id": card["message_id"], "chat": {"id": 111, "type": "private"}})
        self.assertTrue(self.fake.wait(lambda: (self.app.store.question(q["id"]) or {}).get("status") == "answered"))
        self.assertEqual(self.app.store.question(q["id"])["answer"], "Blue")
        self.assertTrue(self.fake.wait(lambda: any(e["message_id"] == card["message_id"] for e in self.fake.edits)))
        edit = next(e for e in self.fake.edits if e["message_id"] == card["message_id"])
        self.assertIn("Blue", edit["text"])
        self.assertEqual(edit["reply_markup"], {"inline_keyboard": []})
        # an approval answered in the app: the Telegram copy shows it
        ok = self.app.chat.create_question(room, self.lead, question="Contact a bot?", kind="approval",
                                           action={"type": "message_bot", "bot": self.lead["id"], "to": self.lead["id"], "text": "hi"})
        self.assertTrue(self.fake.wait(lambda: any(f"q:{ok['id']}:a" in json.dumps(s.get("reply_markup")) for s in self.fake.to(111))))
        approval = next(s for s in self.fake.to(111) if f"q:{ok['id']}:a" in json.dumps(s.get("reply_markup")))
        self.app.chat.answer(ok["id"], "Decline")
        self.assertTrue(self.fake.wait(lambda: any(e["message_id"] == approval["message_id"] for e in self.fake.edits)))
        self.assertIn("Declined", next(e for e in self.fake.edits if e["message_id"] == approval["message_id"])["text"])
        # a free answer: a reply to the card message
        free = self.app.chat.create_question(room, self.lead, question="Anything else?")
        self.assertTrue(self.fake.wait(lambda: any("Anything else?" in s["text"] for s in self.fake.to(111))))
        msg = next(s for s in self.fake.to(111) if "Anything else?" in s["text"])
        self.fake.message("Yes, one thing", reply_to_message={"message_id": msg["message_id"], "chat": {"id": 111}})
        self.assertTrue(self.fake.wait(lambda: (self.app.store.question(free["id"]) or {}).get("answer") == "Yes, one thing"))
        # a stranger's button press does nothing
        other = self.app.chat.create_question(room, self.lead, question="Last one?", options=["A"])
        self.fake.press(f"q:{other['id']}:0", user_id=999)
        self.assertTrue(self.fake.wait(lambda: any("private SnapLab" in (a.get("text") or "") for a in self.fake.answers)))
        self.assertEqual(self.app.store.question(other["id"])["status"], "open")

    def test_a_card_asked_during_a_reply_comes_after_that_reply(self):
        def responder(m, t, e):
            return {"content": "I asked you on a card.",
                    "tool_calls": [{"name": "ask_user", "arguments": {"question": "Go ahead?", "options": ["Yes", "No"]}}]}
        self.responder = responder
        self.connect()
        self.fake.message("Plan it")
        self.assertTrue(self.fake.wait(lambda: any("Go ahead?" in t for t in self.fake.texts(111))))
        texts = self.fake.texts(111)
        reply = next(i for i, t in enumerate(texts) if "I asked you on a card." in t)
        card = next(i for i, t in enumerate(texts) if "Go ahead?" in t)
        self.assertLess(reply, card)

    def test_files_go_both_ways(self):
        self.connect()
        self.fake.add_file("ph1", PNG, "photos/file_1.jpg")
        self.fake.add_file("doc1", b"col1,col2\n1,2\n", "documents/file_2.csv")
        self.fake.message("", photo=[{"file_id": "ph1", "file_unique_id": "u1", "width": 1, "height": 1, "file_size": len(PNG)}],
                          caption="Look at this")
        self.fake.message("", document={"file_id": "doc1", "file_unique_id": "u2", "file_name": "data.csv", "mime_type": "text/csv",
                                        "file_size": 14})
        self.fake.message("", voice={"file_id": "missing", "file_unique_id": "u3", "duration": 2, "file_size": 30 * 1024 * 1024})
        self.assertTrue(self.fake.wait(lambda: len([m for m in self.from_telegram(self.lead_room()["id"]) if m.get("attachments")]) >= 2))
        posted = [m for m in self.from_telegram(self.lead_room()["id"]) if m.get("attachments")]
        self.assertEqual(posted[0]["text"], "Look at this")
        self.assertEqual(posted[0]["attachments"][0]["kind"], "image")
        self.assertEqual(posted[1]["attachments"][0]["name"], "data.csv")
        self.assertTrue(self.fake.wait(lambda: any("20 MB" in t for t in self.fake.texts(111))))
        # a picture a bot delivers goes to Telegram as a photo
        folder = Path(self.tmp.name) / "made"
        folder.mkdir()
        (folder / "chart.png").write_bytes(PNG)
        self.app.attachments.publish_generated(folder / "chart.png", "chart.png", self.lead_room(), self.lead)
        self.assertTrue(self.fake.wait(lambda: any(s["method"] == "sendPhoto" for s in self.fake.to(111))))
        photo = next(s for s in self.fake.to(111) if s["method"] == "sendPhoto")
        self.assertEqual(photo["file"]["data"], PNG)
        self.assertEqual(photo["file"]["name"], "chart.png")

    def test_notifications_can_go_to_telegram(self):
        self.connect()
        self.app.push.notify("review", "SnapLab", "Work is ready", url="/#/session/s-12345678")
        time.sleep(0.4)
        self.assertFalse(any("Work is ready" in t for t in self.fake.texts(111)))     # off by default
        self.tg.action({"action": "options", "notify": True})
        self.app.push.notify("review", "SnapLab", "Work is ready", url="/#/session/s-12345678")
        self.assertTrue(self.fake.wait(lambda: any("Work is ready" in t for t in self.fake.texts(111))))
        # a notice about the room this chat already shows is not repeated
        self.app.push.notify("needs_you", "Marlin", "About this room", url="/#/room/" + self.lead_room()["id"])
        time.sleep(0.4)
        self.assertFalse(any("About this room" in t for t in self.fake.texts(111)))


class RobustTest(Channel):
    def test_the_offset_survives_a_restart_without_repeats_or_losses(self):
        self.connect()
        for text in ("one", "two"):
            self.fake.message(text)
        self.assertTrue(self.fake.wait(lambda: len(self.from_telegram(self.lead_room()["id"])) == 2))
        offset = self.tg.state()["offset"]
        self.assertGreater(offset, 0)
        self.tg.stop()
        time.sleep(1.3)                                   # the last long poll ends
        third = self.fake.message("three, sent while SnapLab was restarting")
        # Telegram sends an update again that SnapLab handled but could not confirm (a crash before the offset was saved)
        handled = next(m for m in self.app.store.messages(self.lead_room()["id"]) if m.get("text") == "two")
        self.fake.push_again({"update_id": handled["tg"]["update"], "message": {
            "message_id": handled["tg"]["message"], "date": int(time.time()), "chat": {"id": 111, "type": "private"},
            "from": self.fake.user(111), "text": "two"}})
        with self.tg.edit() as st:
            st["offset"] = handled["tg"]["update"]
        self.app = self.new_app()
        self.app.telegram.start()
        self.assertTrue(self.fake.wait(lambda: any(m.get("tg", {}).get("update") == third for m in self.from_telegram(self.lead_room()["id"]))))
        time.sleep(0.3)
        texts = [m["text"] for m in self.from_telegram(self.lead_room()["id"])]
        self.assertEqual(texts, ["one", "two", "three, sent while SnapLab was restarting"])
        self.assertGreater(self.app.telegram.state()["offset"], third)

    def test_replies_written_during_a_restart_are_sent_once(self):
        self.connect()
        self.fake.message("first")
        self.assertTrue(self.fake.wait(lambda: "Hello from the bot." in self.fake.texts(111)))
        self.tg.stop()
        time.sleep(1.3)
        sent = len(self.fake.texts(111))
        # a reply finished while the channel was not running (for example right after a restart)
        self.app.store.add_message(self.lead_room()["id"], {"role": "bot", "bot": self.lead["id"], "status": "done",
                                                            "text": "Finished while you were away."})
        self.app = self.new_app()
        self.app.telegram.start()
        self.assertTrue(self.fake.wait(lambda: "Finished while you were away." in self.fake.texts(111)))
        time.sleep(0.5)
        self.assertEqual(self.fake.texts(111)[sent:], ["Finished while you were away."])

    def test_network_errors_back_off_and_recover(self):
        self.connect()
        self.fake.fail["getUpdates"] = ["drop", (502, "Bad Gateway"), "drop"]
        self.fake.fail["sendMessage"] = ["drop", (500, "Internal Server Error"), ("retry", 0.2)]
        seen = []
        stop = threading.Event()

        def watch():
            while not stop.is_set():
                seen.append(self.tg.view()["telegram"]["status"]["state"])
                time.sleep(0.02)
        threading.Thread(target=watch, daemon=True).start()
        self.addCleanup(stop.set)
        self.fake.message("are you there?")
        self.assertTrue(self.fake.wait(lambda: self.fake.texts(111).count("Hello from the bot.") == 1, timeout=15))
        stop.set()
        self.assertIn("offline", seen)
        self.assertEqual([m["text"] for m in self.from_telegram(self.lead_room()["id"])], ["are you there?"])
        time.sleep(0.3)
        self.assertEqual(self.fake.texts(111).count("Hello from the bot."), 1)
        self.assertEqual(self.tg.view()["telegram"]["status"]["state"], "ok")

    def test_a_webhook_left_by_another_tool_is_removed(self):
        self.fake.webhook = True
        self.connect()
        self.assertTrue(self.fake.method_calls("deleteWebhook"))

    def test_switching_off_stops_reading(self):
        self.connect()
        self.tg.action({"action": "enable", "enabled": False})
        time.sleep(1.3)
        calls = len(self.fake.method_calls("getUpdates"))
        self.fake.message("while off")
        time.sleep(0.6)
        self.assertEqual(len(self.fake.method_calls("getUpdates")), calls)
        self.assertEqual(self.from_telegram(self.lead_room()["id"]), [])
        self.tg.action({"action": "enable", "enabled": True})
        self.assertTrue(self.fake.wait(lambda: self.from_telegram(self.lead_room()["id"])))


if __name__ == "__main__":
    unittest.main()
