"""1.3 goals: a plan the owner bot drafts and keeps current, check-ins as scheduled tasks, the bot's context and Home."""
import json
import unittest

from helpers import make_app, onboard, wait_until

from snaplab.goals import clean_date, clean_steps
from snaplab.tools import Toolbox


class GoalsTest(unittest.TestCase):
    def setUp(self):
        self.app, self.llm, _ = make_app(lambda m, t, e: {"content": "Here is the plan."})
        onboard(self.app)
        self.lead = self.app.store.orchestrator()
        self.room = self.app.store.dm_room(self.lead["id"])

    def test_a_goal_from_the_user_asks_its_bot_for_a_plan(self):
        g = self.app.goals.create(title="Run a half marathon in March", description="I run 5 km now.", due="2027-03-15", by="you")
        self.assertEqual(g["bot"], self.lead["id"], "the lead bot takes it unless another is chosen")
        notes = [m for m in self.app.store.messages(self.room["id"]) if m.get("goal") == g["id"]]
        self.assertEqual(len(notes), 1)
        self.assertEqual(notes[0]["key"], "goal.note.new")
        self.assertIn("update_goal", notes[0]["text"])
        self.assertIn("I run 5 km now.", notes[0]["text"])
        self.assertTrue(wait_until(lambda: self.app.store.messages(self.room["id"])[-1].get("role") == "bot"
                                   and self.app.store.messages(self.room["id"])[-1].get("status") == "done"))
        v = self.app.goals.view(g)
        self.assertEqual((v["progress_pct"], v["steps_total"], v["next"]), (0, 0, None))
        acts = [a for a in self.app.store.recent_activity(10) if a.get("key") == "goal.act.added"]
        self.assertTrue(acts)

    def test_plan_progress_status_and_check_in(self):
        g = self.app.goals.create(title="Ship the app", by=self.lead["name"], ask_plan=False,
                                  steps=[{"text": "Write the store listing", "due": "2026-12-10"}, "Record a video", {"text": "Submit"}])
        self.assertEqual([s["text"] for s in g["steps"]], ["Write the store listing", "Record a video", "Submit"])
        g = self.app.goals.update(g["id"], {"done_steps": [1], "note": "Listing drafted"}, by=self.lead["name"])
        v = self.app.goals.view(g)
        self.assertEqual(v["progress_pct"], 33)
        self.assertEqual(v["next"]["text"], "Record a video")
        self.assertEqual(v["next"]["index"], 2)
        self.assertEqual(g["updates"][-1]["text"], "Listing drafted")
        # replacing the plan keeps what was done for steps with the same text
        g = self.app.goals.update(g["id"], {"steps": [{"text": "Write the store listing"}, {"text": "Beta test"}, {"text": "Submit"}]})
        self.assertTrue(g["steps"][0]["done"])
        self.assertFalse(g["steps"][1]["done"])
        g = self.app.goals.update(g["id"], {"progress": "80"})
        self.assertEqual(self.app.goals.view(g)["progress_pct"], 80)
        g = self.app.goals.update(g["id"], {"progress": "auto"})
        self.assertEqual(self.app.goals.view(g)["progress_pct"], 33)
        # a check-in is a task of the goal's bot, linked to the goal
        g = self.app.goals.update(g["id"], {"checkin": {"kind": "weekly", "time": "09:00", "days": ["mon"]}})
        task = self.app.tasks.get(g["checkin_task"])
        self.assertEqual(task["bot"], self.lead["id"])
        self.assertEqual(task["goal"], g["id"])
        self.assertIn(g["id"], task["prompt"])
        self.assertEqual(self.app.goals.view(g)["linked_tasks"][0]["id"], task["id"])
        g = self.app.goals.update(g["id"], {"status": "paused"})
        self.assertEqual(self.app.tasks.get(task["id"])["status"], "paused", "a paused goal pauses its check-in")
        g = self.app.goals.update(g["id"], {"status": "active"})
        self.assertEqual(self.app.tasks.get(task["id"])["status"], "active")
        g = self.app.goals.update(g["id"], {"checkin": {"kind": "daily", "time": "20:00"}})
        self.assertIsNone(self.app.tasks.get(task["id"]), "a new rhythm replaces the old task")
        new_task = g["checkin_task"]
        g = self.app.goals.update(g["id"], {"checkin": {}})
        self.assertIsNone(g["checkin"])
        self.assertIsNone(self.app.tasks.get(new_task))
        g = self.app.goals.update(g["id"], {"status": "done"})
        self.assertTrue(any(a.get("key") == "goal.act.done" for a in self.app.store.recent_activity(10)))
        with self.assertRaises(ValueError):
            self.app.goals.update(g["id"], {"status": "finished"})
        with self.assertRaises(ValueError):
            self.app.goals.update(g["id"], {"done_steps": [9]})
        with self.assertRaises(ValueError):
            self.app.goals.update(g["id"], {"checkin": {"kind": "once", "in_minutes": 5}})

    def test_the_bot_sees_its_goals_and_home_sees_next_steps(self):
        other = self.app.create_bot(name="Coral", role="coach")
        a = self.app.goals.create(title="Half marathon", bot_id=other["id"], ask_plan=False, due="2027-03-15",
                                  steps=[{"text": "Run 10 km", "due": "2026-12-20"}])
        b = self.app.goals.create(title="Ship the app", ask_plan=False, steps=[{"text": "Submit", "due": "2026-12-05"}])
        self.app.goals.create(title="Learn piano", ask_plan=False)
        _, report = self.app.chat.context.build(self.app.store.dm_room(other["id"]), other, "en")
        state = next(s["text"] for s in report["sections"] if s["name"] == "state")
        self.assertIn(a["id"], state)
        self.assertIn("next: 1. Run 10 km (due 2026-12-20)", state)
        self.assertNotIn("Ship the app", state, "a bot sees its own goals")
        lead_state = next(s["text"] for s in self.app.chat.context.build(self.room, self.lead, "en")[1]["sections"] if s["name"] == "state")
        self.assertIn("no plan yet", lead_state)
        steps = self.app.goals.next_steps()
        self.assertEqual([x["goal"] for x in steps], [b["id"], a["id"]], "the nearest date first")

    def test_links_and_delete(self):
        g = self.app.goals.create(title="Kettle", ask_plan=False)
        t = self.app.triggers.create(bot_id=self.lead["id"], title="Price", prompt="p", source={"kind": "webhook"}, goal=g["id"])
        v = self.app.goals.view(g)
        self.assertEqual([x["id"] for x in v["linked_triggers"]], [t["id"]])
        task = self.app.tasks.create(bot_id=self.lead["id"], title="Daily", prompt="p", schedule={"kind": "daily", "time": "08:00"})
        g = self.app.goals.update(g["id"], {"link": [task["id"]], "checkin": {"kind": "every", "every_minutes": 120}})
        self.assertIn(task["id"], [x["id"] for x in self.app.goals.view(g)["linked_tasks"]])
        checkin = g["checkin_task"]
        self.app.goals.delete(g["id"])
        self.assertIsNone(self.app.goals.get(g["id"]))
        self.assertIsNone(self.app.tasks.get(checkin))
        self.assertIsNotNone(self.app.tasks.get(task["id"]), "linked tasks of their own stay")

    def test_bot_tools(self):
        box = Toolbox(self.app, self.lead, room=self.room, lang="en")
        out = json.loads(box("create_goal", {"title": "Read 12 books", "due": "2027-12-31", "steps": [{"text": "Pick the first book"}],
                                             "checkin": {"kind": "weekly", "time": "19:00", "days": ["sun"]}}, "c1").content)
        gid = out["id"]
        self.assertEqual(out["steps"][0]["n"], 1)
        self.assertEqual(out["checkin"], "on Sun at 19:00")
        out = json.loads(box("update_goal", {"goal_id": gid, "done_steps": [1], "add_steps": [{"text": "Read it", "due": "2027-01-20"}],
                                             "note": "Picked Dune"}, "c2").content)
        self.assertEqual(out["progress"], 50)
        self.assertEqual(out["recent_notes"], ["Picked Dune"])
        rows = json.loads(box("list_goals", {}, "c3").content)
        self.assertEqual(rows[0]["id"], gid)
        self.assertIn("no goal", box("update_goal", {"goal_id": "g-00000000"}, "c4").content)
        self.assertIn("dates are YYYY-MM-DD", box("create_goal", {"title": "x", "due": "soon"}, "c5").content)

    def test_deleting_a_bot_hands_its_goals_to_the_lead(self):
        other = self.app.create_bot(name="Coral", role="coach")
        g = self.app.goals.create(title="Swim", bot_id=other["id"], ask_plan=False, checkin={"kind": "daily", "time": "07:00"})
        self.assertEqual(self.app.tasks.get(g["checkin_task"])["bot"], other["id"])
        self.app.delete_bot(other["id"], confirmed=True)
        g = self.app.goals.get(g["id"])
        self.assertEqual(g["bot"], self.lead["id"])
        self.assertEqual(self.app.tasks.get(g["checkin_task"])["bot"], self.lead["id"], "the check-in moves with the goal")

    def test_helpers(self):
        self.assertEqual(clean_date("2027-3-5"), "2027-03-05")
        self.assertIsNone(clean_date(""))
        with self.assertRaises(ValueError):
            clean_date("2027-02-30")
        self.assertEqual(clean_steps(["  a  b ", "", {"text": "c", "done": True}])[0]["text"], "a b")
        self.assertEqual(len(clean_steps(["a", "", {"text": "c"}])), 2)


if __name__ == "__main__":
    unittest.main()
