"""1.3 "notify only when something changed": a cheap check first, one small model call only when it sees a difference."""
import json
import unittest

from helpers import make_app, onboard, wait_until

from snaplab.changes import fingerprint
from snaplab.tools import Toolbox


class FingerprintTest(unittest.TestCase):
    def test_dates_times_case_and_spacing_do_not_count(self):
        a = "As of 2026-12-01 08:00 the kettle costs 1200 yen."
        b = "as of 2026-12-02 09:30, the kettle costs 1200 yen"
        self.assertEqual(fingerprint(a), fingerprint(b))
        self.assertNotEqual(fingerprint(a), fingerprint("As of 2026-12-01 08:00 the kettle costs 990 yen."))
        self.assertEqual(fingerprint("12月1日 8時00分 現在 1200円"), fingerprint("12月2日 9時30分 現在 1200円"))


class GateTest(unittest.TestCase):
    def setUp(self):
        self.reply = "Kettle: 1200 yen"
        self.judge = '{"changed": true, "what": "The price fell"}'
        self.judged = []

        def responder(messages, tools, effort):
            if "You compare two results" in messages[0]["content"]:
                self.judged.append(messages[1]["content"])
                return {"content": self.judge}
            return {"content": self.reply}
        self.app, self.llm, _ = make_app(responder)
        onboard(self.app)
        self.app.triggers.start(loop=False)
        self.lead = self.app.store.orchestrator()
        self.room = self.app.store.dm_room(self.lead["id"])
        self.pushes = []
        self.app.push.notify = lambda kind, title, body, **kw: self.pushes.append((kind, title, body))
        self.task = self.app.tasks.create(bot_id=self.lead["id"], title="Kettle price", prompt="Check the kettle price.",
                                          schedule={"kind": "daily", "time": "08:00"}, only_changes=True)

    def run_once(self):
        before = len(self.app.store.messages(self.room["id"], 500))
        note = self.app.tasks.run(self.task["id"])
        self.assertTrue(wait_until(lambda: any(m.get("role") == "bot" and m.get("status") in ("done", "silent", "error")
                                               for m in self.app.store.messages(self.room["id"], 500)[before:])))
        msgs = self.app.store.messages(self.room["id"], 500)
        return note, [m for m in msgs[before:] if m.get("role") == "bot"][-1]

    def test_only_meaningful_changes_show_and_notify(self):
        note, first = self.run_once()
        self.assertTrue(note["quiet"], "the run's note stays hidden")
        self.assertEqual(first["status"], "done")
        self.assertFalse(first.get("quiet"))
        self.assertTrue(first["change"].get("first"), "the first result is shown")
        self.assertEqual(len(self.pushes), 1)
        self.assertEqual(self.judged, [], "nothing to compare with yet")
        # the same result again (another day, other wording of the time): hidden, no model call, no push
        self.reply = "kettle: 1200 yen  "
        preview = self.app.store.room(self.room["id"]).get("last_text")
        _, same = self.run_once()
        self.assertEqual(self.app.store.room(self.room["id"]).get("last_text"), preview, "a hidden run leaves the chat list alone")
        self.assertEqual(same["status"], "silent")
        self.assertTrue(same["unchanged"])
        self.assertEqual(self.judged, [], "the cheap check saw no difference")
        self.assertEqual(len(self.pushes), 1)
        # a different text that does not matter: one small model call says no
        self.reply = "The kettle still costs 1200 yen today."
        self.judge = '{"changed": false, "what": ""}'
        _, wording = self.run_once()
        self.assertEqual(wording["status"], "silent")
        self.assertEqual(len(self.judged), 1)
        self.assertIn("Previous result:\nKettle: 1200 yen", self.judged[0], "compared with the result the user last saw")
        # a real change: shown, marked with what changed, notified
        self.reply = "Kettle: 990 yen"
        self.judge = '{"changed": true, "what": "The price fell to 990 yen"}'
        _, changed = self.run_once()
        self.assertEqual(changed["status"], "done")
        self.assertEqual(changed["change"]["what"], "The price fell to 990 yen")
        self.assertEqual(self.pushes[-1][0], "changes")
        self.assertIn("The price fell to 990 yen", self.pushes[-1][2])
        state = self.app.changes.state(f"task:{self.task['id']}")
        self.assertEqual(state["baseline"], "Kettle: 990 yen")
        self.assertEqual(state["hidden"], 2)

    def test_the_reply_is_not_streamed_while_the_check_decides(self):
        seen = []
        self.app.bus.subscribe()
        orig = self.app.bus.publish

        def spy(kind, data):
            seen.append((kind, data))
            return orig(kind, data)
        self.app.bus.publish = spy
        self.run_once()
        self.assertFalse([d for k, d in seen if k == "message.delta" and d.get("text")], "no text is streamed to the phone")
        starts = [d["message"] for k, d in seen if k == "message.start"]
        self.assertTrue(starts and starts[0].get("quiet"))

    def test_a_failed_check_shows_the_result(self):
        self.run_once()
        self.reply = "Kettle: 800 yen"
        self.judge = "not json at all, maybe"
        _, m = self.run_once()
        self.assertEqual(m["status"], "done", "in doubt, the user is told")

    def test_switching_the_option(self):
        self.app.tasks.set_options(self.task["id"], only_changes=False)
        self.assertNotIn("only_changes", self.app.tasks.get(self.task["id"]))
        note, m = self.run_once()
        self.assertFalse(note.get("quiet"))
        self.assertNotIn("change", m)
        self.assertEqual(self.pushes, [], "an ordinary task run notifies only when the bot needs the user")
        with self.assertRaises(ValueError):
            self.app.tasks.set_options(self.task["id"], colour="red")
        once = self.app.tasks.create(bot_id=self.lead["id"], title="w", prompt="p", schedule={"kind": "once", "in_minutes": 5},
                                     only_changes=True)
        self.assertNotIn("only_changes", once, "a one-time wake-up has nothing to compare with")

    def test_schedule_task_tool_takes_the_option(self):
        box = Toolbox(self.app, self.lead, room=self.room, lang="en")
        out = json.loads(box("schedule_task", {"title": "Rates", "prompt": "Check the rates.", "kind": "every", "every_minutes": 60,
                                               "only_changes": True}, "c1").content)
        self.assertTrue(out["only_changes"])
        self.assertTrue(self.app.tasks.get(out["task_id"])["only_changes"])
        rows = json.loads(box("list_tasks", {}, "c2").content)
        self.assertTrue(any(r.get("only_changes") for r in rows))


class TriggerNotifyTest(unittest.TestCase):
    def test_a_trigger_report_notifies_unless_switched_off(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "The page changed: new price."})
        onboard(app)
        app.triggers.start(loop=False)
        pushes = []
        app.push.notify = lambda kind, title, body, **kw: pushes.append((kind, title, body))
        lead = app.store.orchestrator()
        room = app.store.dm_room(lead["id"])
        t = app.triggers.create(bot_id=lead["id"], title="Kettle page", prompt="Tell me", source={"kind": "webhook"})
        replies = lambda: [m for m in app.store.messages(room["id"]) if m.get("role") == "bot" and m.get("origin")
                           and m.get("status") == "done"]  # noqa: E731 - the welcome message has no origin
        app.triggers.hook(t["hook"], b"price 990", {"Content-Type": "text/plain"})
        self.assertTrue(wait_until(lambda: len(replies()) >= 1))
        reply = replies()[-1]
        self.assertEqual(reply["change"]["kind"], "trigger")
        self.assertEqual(pushes[-1][0], "changes")
        self.assertIn("Kettle page", pushes[-1][1])
        app.store.update_settings(notify_changes=False)
        app.triggers.hook(t["hook"], b"price 980", {"Content-Type": "text/plain"})
        self.assertTrue(wait_until(lambda: len(replies()) >= 2))
        self.assertEqual(len(pushes), 1, "the switch in Settings stops these notifications")

    def test_a_silent_answer_notifies_nobody(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "[SILENT]"})
        onboard(app)
        app.triggers.start(loop=False)
        pushes = []
        app.push.notify = lambda *a, **kw: pushes.append(a)
        lead = app.store.orchestrator()
        room = app.store.dm_room(lead["id"])
        t = app.triggers.create(bot_id=lead["id"], title="Quiet", prompt="Only if important", source={"kind": "webhook"})
        app.triggers.hook(t["hook"], b"noise", {})
        self.assertTrue(wait_until(lambda: any(m.get("role") == "bot" and m.get("status") == "silent" for m in app.store.messages(room["id"]))))
        self.assertEqual(pushes, [])


if __name__ == "__main__":
    unittest.main()
