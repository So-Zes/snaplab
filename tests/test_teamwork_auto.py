"""Goals and triggers as work items (teamwork_auto.py): team_overview lists them and hand_off gives them to another bot."""
import json
import unittest

from helpers import make_app, onboard, wait_until  # noqa: F401  (helpers sets sys.path)

from snaplab.tools import Toolbox


def call(box, tool, **args):
    return box(tool, args, "c1")


class GoalAndTriggerWorkItemsTest(unittest.TestCase):
    def setUp(self):
        self.app, self.llm, _ = make_app(lambda m, t, e: {"content": "Noted."})
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]
        self.wi = self.app.create_bot(name="Wi", role="research")
        self.box = Toolbox(self.app, self.lead, room=self.app.store.dm_room(self.lead["id"]), lang="en")
        self.goal = self.app.goals.create(title="Run a half marathon", bot_id=self.lead["id"],
                                          steps=[{"text": "Run 5 km"}, {"text": "Run 10 km"}])
        self.trigger = self.app.triggers.create(bot_id=self.lead["id"], title="Deploy hook", prompt="Check the deploy",
                                                source={"kind": "webhook"})

    def tearDown(self):
        # let the replies these create finish before the data folder goes
        wait_until(lambda: not any(m.get("status") == "streaming" for r in self.app.store.rooms()
                                   for m in self.app.store.messages(r["id"])), 10)

    def test_the_overview_lists_goals_and_triggers(self):
        view = json.loads(call(self.box, "team_overview").content)
        lead = next(b for b in view["bots"] if b["id"] == self.lead["id"])
        kinds = {i["kind"]: i for i in lead["items"]}
        self.assertEqual(kinds["goal"]["id"], "goal:" + self.goal["id"])
        self.assertIn("0/2 steps", kinds["goal"]["detail"])
        self.assertTrue(kinds["goal"]["can_hand_off"])
        self.assertEqual(kinds["trigger"]["id"], "trigger:" + self.trigger["id"])
        self.assertTrue(kinds["trigger"]["can_hand_off"])

    def test_goals_and_triggers_can_be_handed_off(self):
        out = json.loads(call(self.box, "hand_off", item="goal:" + self.goal["id"], to="Wi", note="Coach this one.").content)
        self.assertTrue(out["handed_off"])
        self.assertEqual(self.app.goals.get(self.goal["id"])["bot"], self.wi["id"])
        out = json.loads(call(self.box, "hand_off", item="trigger:" + self.trigger["id"], to="Wi").content)
        self.assertTrue(out["handed_off"])
        t = self.app.triggers.get(self.trigger["id"])
        self.assertEqual(t["bot"], self.wi["id"])
        self.assertIn(self.wi["id"], self.app.store.room(t["room"])["bots"])

    def test_a_goal_takes_its_check_in_along(self):
        """Review 2026-12-01: the goal moved, its check-in task stayed with the old bot and its chat."""
        g = self.app.goals.set_checkin(self.goal["id"], {"kind": "daily", "time": "19:00"})
        tid = g["checkin_task"]
        self.assertEqual(self.app.tasks.get(tid)["bot"], self.lead["id"])
        call(self.box, "hand_off", item="goal:" + self.goal["id"], to="Wi", note="Coach this one.")
        task = self.app.tasks.get(tid)                      # the same task, not a new one
        self.assertEqual(task["bot"], self.wi["id"])
        self.assertIn(self.wi["id"], self.app.store.room(task["room"])["bots"])
        self.assertEqual(task["handoffs"][-1]["with"], "goal:" + self.goal["id"])
        self.assertEqual(self.app.goals.get(self.goal["id"])["checkin_task"], tid)
        room = self.app.store.dm_room(self.wi["id"])
        note = [m for m in self.app.store.messages(room["id"]) if m.get("key") == "teamwork.handoff.received"][-1]
        self.assertIn(tid, note["text"])                    # the new owner hears that the check-in is its now
        view = json.loads(call(self.box, "team_overview").content)
        wi = next(b for b in view["bots"] if b["id"] == self.wi["id"])
        self.assertIn("task:" + tid, [i["id"] for i in wi["items"]])
        lead = next(b for b in view["bots"] if b["id"] == self.lead["id"])
        self.assertNotIn("task:" + tid, [i["id"] for i in lead["items"]])

    def test_every_kind_has_a_name_in_every_language(self):
        """Review 2026-12-01: teamwork.kind.goal and teamwork.kind.trigger showed as raw keys."""
        from snaplab import i18n, teamwork
        kinds = set(teamwork.PROVIDERS) | {"wakeup"}
        self.assertTrue({"goal", "trigger"} <= kinds)
        i18n.languages()                                    # loads the language files
        for lang in ("en", "ja", "ru"):
            for kind in kinds:
                key = "teamwork.kind." + kind
                self.assertIn(key, i18n._cache["strings"][lang], f"{lang}: {key}")
        # the handoff line names the kind in words
        call(self.box, "hand_off", item="trigger:" + self.trigger["id"], to="Wi")
        room = self.app.store.dm_room(self.wi["id"])
        note = [m for m in self.app.store.messages(room["id"]) if m.get("key") == "teamwork.handoff.received"][-1]
        self.assertNotIn("teamwork.kind", note["text"])

    def test_a_reply_to_the_user_after_a_handoff_is_not_a_bot_conversation(self):
        """Review 2026-12-01: the lead handed work to Sora, the user wrote to Sora at once, and Sora's reply (the turn the
        handoff woke, which answered both) was labelled "Bot conversation"."""
        from unittest.mock import patch
        from snaplab import teamwork
        lead_room = self.app.store.dm_room(self.lead["id"])
        room = self.app.store.ensure_dm(self.wi)
        with patch.object(self.app.chat, "_enqueue"):        # the turns run below, in the order the review saw
            teamwork.handoff(self.app, "goal:" + self.goal["id"], "Wi", note="Coach this one.", actor=self.lead,
                             source_room=lead_room["id"], origin="o-handoff")
            self.app.chat.post(room["id"], "What should I keep in mind for Kenji?")
        saved = self.app.chat.run_turn(room["id"], self.wi["id"], 2, origin="o-handoff")
        self.assertEqual(saved["status"], "done")
        self.assertFalse(saved.get("bot_conversation"))
        # the handoff's own wake-up (no message from the user since) is the bot talking to the user too
        with patch.object(self.app.chat, "_enqueue"):
            teamwork.handoff(self.app, "trigger:" + self.trigger["id"], "Wi", actor=self.lead,
                             source_room=lead_room["id"], origin="o-handoff-2")
        saved = self.app.chat.run_turn(room["id"], self.wi["id"], 2, origin="o-handoff-2")
        self.assertFalse(saved.get("bot_conversation"))

    def test_a_reply_to_another_bot_is_still_a_bot_conversation(self):
        from unittest.mock import patch
        group = self.app.create_group("Team", [self.lead["id"], self.wi["id"]])
        with patch.object(self.app.chat, "_enqueue"):
            self.app.chat.post(group["id"], "Plan the trip together.")
        first = self.app.chat.run_turn(group["id"], self.lead["id"], 1)
        self.assertFalse(first.get("bot_conversation"))
        second = self.app.chat.run_turn(group["id"], self.wi["id"], 2, origin=first["origin"])
        self.assertTrue(second.get("bot_conversation"))
        with patch.object(self.app.chat, "_enqueue"):
            out = self.app.chat.message_bot(self.lead, [self.wi["id"]], "Can you check the hotel?",
                                            source_room=self.app.store.dm_room(self.lead["id"])["id"])
        third = self.app.chat.run_turn(out["room"], self.wi["id"], 2, origin=self.app.store.messages(out["room"])[-1]["origin"])
        self.assertTrue(third.get("bot_conversation"))

    def test_work_items_carry_raw_values_for_the_screen_but_not_for_bots(self):
        self.app.goals.set_checkin(self.goal["id"], {"kind": "daily", "time": "19:00"})
        from snaplab import teamwork
        items = {i["kind"]: i for i in teamwork.items(self.app, self.lead["id"])}
        self.assertEqual(items["task"]["ui"]["schedule"]["kind"], "daily")
        self.assertEqual(items["goal"]["ui"]["steps_total"], 2)
        self.assertEqual(items["trigger"]["ui"]["source"], "webhook")
        text = call(self.box, "team_overview").content + call(self.box, "my_status").content
        self.assertNotIn('"ui"', text)


if __name__ == "__main__":
    unittest.main()
