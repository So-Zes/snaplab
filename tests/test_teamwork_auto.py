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


if __name__ == "__main__":
    unittest.main()
