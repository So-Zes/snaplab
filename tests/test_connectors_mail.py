"""Connectors, part 2: mail with an app password (IMAP and SMTP) against local fake servers, the bot tools, the
"new email" hook for an event layer, and the ready-made tasks."""
import json
import unittest

import helpers  # noqa: F401 - puts the repository on sys.path
from fake_connectors import AppMixin, FakeIMAP, FakeSMTP
from snaplab import connector_tools, connectors, mail_client, mail_events
from snaplab.plugins import PluginContext


class MailUnitTest(unittest.TestCase):
    def test_settings_are_checked(self):
        good = mail_client.check_conf({"imap_host": "imap.example.com", "imap_port": 993, "imap_security": "ssl",
                                       "smtp_host": "smtp.example.com", "smtp_port": 587, "smtp_security": "starttls",
                                       "username": "me@example.com"})
        self.assertEqual(good["address"], "me@example.com")
        with self.assertRaises(mail_client.MailError):
            mail_client.check_conf({**good, "imap_security": "none"})        # a password must not cross the Internet in clear
        mail_client.check_conf({**good, "imap_host": "127.0.0.1", "imap_security": "none"})   # a bridge on this PC is fine
        with self.assertRaises(mail_client.MailError):
            mail_client.check_conf({**good, "smtp_port": 0})

    def test_folder_names_and_html(self):
        self.assertEqual(mail_client.utf7_decode(mail_client.utf7_encode("[Gmail]/送信済みメール")), "[Gmail]/送信済みメール")
        self.assertEqual(mail_client.mailbox_arg("Sent Items"), '"Sent Items"')
        self.assertEqual(mail_client.utf7_encode("A&B"), "A&-B")
        self.assertEqual(mail_client.html_to_text("<p>Hi<script>x()</script></p><p>there &amp; you</p>"), "Hi\n\nthere & you")
        self.assertEqual(mail_client.split_id("INBOX:12"), ("INBOX", 12))
        with self.assertRaises(mail_client.MailError):
            mail_client.split_id("twelve")


class MailboxTest(AppMixin, unittest.TestCase):
    def setUp(self):
        self.make_app()
        self.imap = self.fake(FakeIMAP)
        self.smtp = self.fake(FakeSMTP)
        self.conf = mail_client.check_conf({"imap_host": "127.0.0.1", "imap_port": self.imap.port, "imap_security": "none",
                                            "smtp_host": "127.0.0.1", "smtp_port": self.smtp.port, "smtp_security": "none",
                                            "username": "sam@example.com", "name": "Sam"})
        self.box = mail_client.Mailbox(self.conf, "app-pass-1234", timeout=10)

    def add_account(self):
        return connectors.save_account(self.app, {"kind": "mail", "preset": "other", "imap_host": "127.0.0.1",
                                                  "imap_port": self.imap.port, "imap_security": "none",
                                                  "smtp_host": "127.0.0.1", "smtp_port": self.smtp.port,
                                                  "smtp_security": "none", "username": "sam@example.com",
                                                  "password": "app-pass-1234", "name": "Sam"})

    def ctx(self, room=None):
        bot = self.onboarded["bot"]
        return PluginContext(app=self.app, bot=bot, room=room, session=None, folder=None, lang="en", read_web=False)

    def test_search_read_and_reply(self):
        self.imap.mail(subject="Invoice 42", body="Please pay by Friday.")
        self.imap.mail(sender="田中 <tanaka@example.jp>", subject="会議の件", body="明日の会議は10時からです。", charset="iso-2022-jp")
        found = self.box.search(limit=10)
        self.assertEqual([m["subject"] for m in found], ["会議の件", "Invoice 42"])          # newest first
        self.assertTrue(found[0]["unread"])
        self.assertIn("明日の会議", found[0]["snippet"])
        self.assertEqual([m["subject"] for m in self.box.search(subject="会議")], ["会議の件"])     # a UTF-8 literal
        self.assertEqual([m["subject"] for m in self.box.search(query="invoice")], ["Invoice 42"])
        msg = self.box.read(found[1]["id"])
        self.assertIn("Please pay by Friday.", msg["text"])
        self.assertTrue(self.box.search(unread=True))          # reading did not mark it read (BODY.PEEK)
        reply = self.box.compose(to=None, body="Paid.", reply_to=found[1]["id"])
        result = self.box.send(reply)
        self.assertEqual(result["to"], ["Ann <ann@example.org>"])
        sent = self.smtp.sent[-1]
        self.assertIn(b"Subject: Re: Invoice 42", sent["data"])
        self.assertIn(b"In-Reply-To: <m1@example.org>", sent["data"])
        # A copy went to the Sent folder (special-use \\Sent).
        self.assertEqual([m.folder for m in self.imap.messages][-1], "Sent")

    def test_drafts_bcc_and_wrong_password(self):
        msg = self.box.compose(to=["bob@example.com"], subject="Plan", body="Draft text", bcc=["boss@example.com"])
        self.assertNotIn("Bcc", msg.as_string())
        self.box.send(msg)
        self.assertIn("boss@example.com", self.smtp.sent[-1]["to"])
        self.assertNotIn(b"boss@example.com", self.smtp.sent[-1]["data"])
        draft = self.box.save_draft(self.box.compose(to=["bob@example.com"], subject="Later", body="..."))
        self.assertEqual(draft["folder"], "Drafts")
        bad = mail_client.Mailbox(self.conf, "wrong", timeout=10)
        with self.assertRaises(mail_client.MailError):
            bad.search()

    def test_account_is_tested_saved_and_gives_bots_mail_tools(self):
        self.assertNotIn("mail_search", self.app.plugin_tools)
        acc = self.add_account()
        self.assertNotIn("password", json.dumps(acc))
        self.assertNotIn("app-pass-1234", self.app.store.path(connectors.FILE).read_text(encoding="utf-8"))
        self.assertIn("app-pass-1234", "".join(self.saved.values()))
        for name in ("mail_search", "mail_read", "mail_send"):
            self.assertIn(name, self.app.plugin_tools)
        self.assertTrue(self.app.plugin_tools["mail_search"].untrusted)        # mail is outside material
        self.assertIn("Mail accounts", connectors.prompt_block(self.app))
        with self.assertRaises(ValueError):
            connectors.save_account(self.app, {"kind": "mail", "preset": "other", "imap_host": "127.0.0.1",
                                               "imap_port": self.imap.port, "imap_security": "none", "smtp_host": "127.0.0.1",
                                               "smtp_port": self.smtp.port, "smtp_security": "none",
                                               "username": "sam@example.com", "password": "nope"})
        connectors.remove_account(self.app, acc["id"])
        self.assertNotIn("mail_search", self.app.plugin_tools)
        self.assertFalse([k for k in self.saved if "acct" in k])

    def test_bot_tools_and_new_only(self):
        self.add_account()
        self.imap.mail(subject="Old news")
        ctx = self.ctx()
        first = json.loads(connector_tools.mail_search(ctx, new_only=True))
        self.assertEqual([m["subject"] for m in first["messages"]], ["Old news"])
        self.assertEqual(json.loads(connector_tools.mail_search(ctx, new_only=True))["count"], 0)
        self.imap.mail(subject="Fresh one")
        again = json.loads(connector_tools.mail_search(ctx, new_only=True))
        self.assertEqual([m["subject"] for m in again["messages"]], ["Fresh one"])
        read = json.loads(connector_tools.mail_read(ctx, id=again["messages"][0]["id"], max_chars=5))
        self.assertEqual(read["text"], "Hi Sa")
        self.assertIn("from_char=5", read["more"])
        sent = json.loads(connector_tools.mail_send(ctx, to="bob@example.com", subject="Hi", body="From the bot"))
        self.assertTrue(sent["sent"])
        draft = json.loads(connector_tools.mail_send(ctx, to=["bob@example.com"], body="Not yet", draft=True))
        self.assertTrue(draft["draft"])
        with self.assertRaises(ValueError) as caught:
            connector_tools.mail_search(ctx, folder="Nope")
        self.assertIn("Folders:", str(caught.exception))
        # Through the bot's executor the result comes back as untrusted material.
        from snaplab.tools import Toolbox
        box = Toolbox(self.app, self.onboarded["bot"], room=self.onboarded["room"])
        res = box("mail_search", {"query": "Fresh"}, "c1")
        self.assertIn("untrusted", res.content)

    def test_new_email_events_reach_subscribers_and_triggers(self):
        acc = self.add_account()
        got, trig = [], []
        off = mail_events.subscribe(lambda kind, payload: got.append((kind, payload)))
        self.addCleanup(off)
        watch = mail_events.MailWatch(self.app)
        self.assertEqual(watch.check(), 0)                      # the first look only notes where the mailbox is
        self.imap.mail(subject="Your parcel", body="It arrives today.")
        self.imap.mail(subject="Lunch?")

        class Triggers:
            def emit(self, kind, payload):
                trig.append((kind, payload))
        self.app.triggers = Triggers()
        self.assertEqual(watch.check(), 2)
        self.assertEqual([p["subject"] for _, p in got], ["Your parcel", "Lunch?"])
        self.assertEqual(got[0][0], "mail.new")
        self.assertEqual(got[0][1]["account"], acc["id"])
        self.assertNotIn("password", json.dumps(got))
        self.assertEqual(len(trig), 2)
        self.assertEqual(watch.check(), 0)
        self.assertTrue(mail_events.listening(self.app))
        off()
        del self.app.triggers
        self.assertFalse(mail_events.listening(self.app))

    def test_templates_add_scheduled_tasks(self):
        tpl = {t["id"]: t for t in connectors.template_view(self.app)}
        self.assertFalse(tpl["mail_morning"]["available"])
        self.add_account()
        tpl = {t["id"]: t for t in connectors.template_view(self.app)}
        self.assertTrue(tpl["mail_morning"]["available"])
        task = connectors.add_template(self.app, "mail_morning")
        self.assertEqual(task["schedule"], {"kind": "daily", "time": "07:30"})
        self.assertEqual(task["bot"], self.onboarded["bot"]["id"])
        self.assertEqual(task["title"], "Morning mail summary")
        self.assertTrue({t["id"]: t for t in connectors.template_view(self.app)}["mail_morning"]["added"])
        important = connectors.add_template(self.app, "mail_important")
        self.assertEqual(important["schedule"]["kind"], "every")
        self.assertIn("[SILENT]", important["prompt"])


if __name__ == "__main__":
    unittest.main()
