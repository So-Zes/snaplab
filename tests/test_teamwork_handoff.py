"""Teamwork (SnapLab 1.3, teamwork.py): the lead bot's overview of every bot's open work, handing work items to another
bot (woken with the note and context, recorded in the rooms involved), work items added by other features, and
"what are you doing / what can you access?" (my_status, the Now card)."""
import json
import unittest

from helpers import make_app, onboard, wait_until  # noqa: F401  (helpers sets sys.path)

from snaplab import teamwork, teamwork_api
from snaplab.store import now_iso
from snaplab.tools import Toolbox


def call(box, tool, **args):
    return box(tool, args, "c1")


class TeamworkTest(unittest.TestCase):
    def setUp(self):
        self.app, self.llm, _ = make_app(lambda m, t, e: {"content": "Got it, I will take it from here."})
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]
        self.wi = self.app.create_bot(name="Wi", role="research")
        self.lead_dm = self.app.store.dm_room(self.lead["id"])
        self.wi_dm = self.app.store.ensure_dm(self.wi)
        self.box = Toolbox(self.app, self.lead, room=self.lead_dm, lang="en")
        self.project = self.app.create_project(name="Website", bot=self.lead["id"])
        self.session = self.app.store.save_session({
            "id": "s-0000aaaa", "project": self.project["id"], "harness": "pi", "title": "Fix the login page",
            "status": "review", "created": now_iso(), "updated": now_iso(), "started_by": self.lead["id"],
            "room": self.lead_dm["id"], "bot": self.lead["id"], "turns": 1, "tokens": {"input": 0, "output": 0},
            "goal": "Fix the login page so it works on phones", "result": {"summary": "Login works; tests pass."}})
        self.task = self.app.tasks.create(bot_id=self.lead["id"], title="Morning news", prompt="Collect the news",
                                          schedule={"kind": "daily", "time": "08:00"})

    def received(self, room_id):
        return [m for m in self.app.store.messages(room_id) if m.get("key") == "teamwork.handoff.received"]

    def test_overview_lists_every_bots_open_work(self):
        q = self.app.chat.create_question(self.lead_dm, self.lead, question="Which colour?")
        view = json.loads(call(self.box, "team_overview").content)
        lead = next(b for b in view["bots"] if b["id"] == self.lead["id"])
        self.assertTrue(lead["lead"])
        kinds = {i["kind"]: i for i in lead["items"]}
        self.assertEqual(set(kinds), {"session", "task", "project", "card"})
        self.assertEqual(kinds["session"]["id"], "session:s-0000aaaa")
        self.assertTrue(kinds["session"]["can_hand_off"])
        self.assertFalse(kinds["card"]["can_hand_off"])
        self.assertEqual(kinds["card"]["id"], "card:" + q["id"])
        wi = next(b for b in view["bots"] if b["id"] == self.wi["id"])
        self.assertEqual(wi["items"], [])
        self.assertEqual(json.loads(call(self.box, "team_overview", bot="Wi").content)["bots"][0]["name"], "Wi")

    def test_the_lead_hands_a_session_to_a_teammate(self):
        out = json.loads(call(self.box, "hand_off", item="s-0000aaaa", to="Wi",
                              note="Please finish the phone layout and report to the user.").content)
        self.assertTrue(out["handed_off"])
        s = self.app.store.session("s-0000aaaa")
        self.assertEqual((s["bot"], s["started_by"], s["room"]), (self.wi["id"], self.wi["id"], self.wi_dm["id"]))
        self.assertEqual(s["handoffs"][0]["from"]["bot"], self.lead["id"])
        got = self.received(self.wi_dm["id"])
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["vars"]["to"], "Wi")
        self.assertEqual(got[0]["note"], "Please finish the phone layout and report to the user.")
        self.assertIn("Last result: Login works; tests pass.", got[0]["text"])
        self.assertIn("This is yours now (it was Marlin's)", got[0]["text"])
        sent = [m for m in self.app.store.messages(self.lead_dm["id"]) if m.get("key") == "teamwork.handoff.sent"]
        self.assertEqual(len(sent), 1)
        self.assertEqual(sent[0]["linked_room"], self.wi_dm["id"])
        log = self.app.store.read_jsonl("handoffs.jsonl")
        self.assertEqual((log[-1]["item"], log[-1]["to"], log[-1]["by_bot"]), ("session:s-0000aaaa", self.wi["id"], self.lead["id"]))
        # the receiving bot is woken with the note and the context
        self.assertTrue(wait_until(lambda: any(m.get("role") == "bot" and m.get("bot") == self.wi["id"] and m.get("status") == "done"
                                               for m in self.app.store.messages(self.wi_dm["id"])), 10))
        seen = [c for c in self.llm.calls if any("handed the SnapCode" in str(x.get("content")) for x in c["messages"])]
        self.assertTrue(seen)
        self.assertIn("Please finish the phone layout", json.dumps(seen[0]["messages"], ensure_ascii=False))
        # the session's result cards now go to the new owner
        self.assertIn("session:s-0000aaaa", [i["id"] for i in teamwork.items(self.app, self.wi["id"])])

    def test_tasks_and_projects_change_hands(self):
        call(self.box, "hand_off", item="task:" + self.task["id"], to=self.wi["id"])
        t = self.app.tasks.get(self.task["id"])
        self.assertEqual((t["bot"], t["room"]), (self.wi["id"], self.wi_dm["id"]))
        call(self.box, "hand_off", item=self.project["name"], to="Wi", note="Yours now")
        self.assertEqual(self.app.store.project(self.project["id"])["bot"], self.wi["id"])
        texts = [m["text"] for m in self.received(self.wi_dm["id"])]
        self.assertTrue(any("Scheduled task" in x and "Collect the news" in x for x in texts))
        self.assertTrue(any("Project Website" in x for x in texts))

    def test_what_cannot_be_handed_over(self):
        q = self.app.chat.create_question(self.lead_dm, self.lead, question="Which colour?")
        self.assertIn("cannot be handed over", call(self.box, "hand_off", item="card:" + q["id"], to="Wi").content)
        self.assertIn("already", call(self.box, "hand_off", item="s-0000aaaa", to="Marlin").content)
        self.assertIn("no bot", call(self.box, "hand_off", item="s-0000aaaa", to="Nobody").content)
        self.assertIn("no such open work item", call(self.box, "hand_off", item="t-ffffffff", to="Wi").content)

    def test_any_bot_hands_over_its_own_work_and_the_user_reassigns_anything(self):
        wbox = Toolbox(self.app, self.wi, room=self.wi_dm, lang="en")
        call(self.box, "hand_off", item="task:" + self.task["id"], to="Wi")
        out = json.loads(call(wbox, "hand_off", item="task:" + self.task["id"], to="Marlin", note="Back to you").content)
        self.assertEqual(out["to"], "Marlin")
        teamwork_api.post(self.app, "/api/teamwork/handoff", {"item": "session:s-0000aaaa", "to": self.wi["id"], "note": "From you"})
        rec = self.app.store.read_jsonl("handoffs.jsonl")[-1]
        self.assertEqual((rec["by"], rec["by_bot"]), ("user", None))
        self.assertEqual(self.received(self.wi_dm["id"])[-1]["vars"]["who"], "@srv.you")

    def test_another_feature_adds_its_work_items(self):
        goals = {"g-1": {"owner": self.lead["id"], "title": "Run a 10K"}}

        def collect(app):
            return [{"id": "goal:" + k, "title": v["title"], "owner": v["owner"], "status": "active"} for k, v in goals.items()]

        def reassign(app, item, to):
            goals[item["id"].split(":", 1)[1]]["owner"] = to["id"]
            return app.store.ensure_dm(to)["id"], "Goal: " + item["title"], None
        teamwork.register("goal", collect, reassign)
        self.addCleanup(teamwork.PROVIDERS.pop, "goal", None)
        self.assertIn("goal:g-1", [i["id"] for i in teamwork.items(self.app, self.lead["id"])])
        call(self.box, "hand_off", item="goal:g-1", to="Wi")
        self.assertEqual(goals["g-1"]["owner"], self.wi["id"])
        now = json.loads(call(Toolbox(self.app, self.wi, room=self.wi_dm), "my_status").content)
        self.assertEqual(now["now"]["other_work"][0]["title"], "Run a 10K")

    def test_my_status_and_the_now_card(self):
        self.app.chat.create_question(self.lead_dm, self.lead, question="Which colour?")
        self.app.skills.save("weekly-report", description="Weekly report.", body="Steps.")
        self.app.skills.pin(self.lead["id"], "weekly-report")
        view = json.loads(call(self.box, "my_status").content)
        self.assertEqual(view["bot"]["name"], "Marlin")
        self.assertTrue(view["bot"]["lead"])
        self.assertEqual([s["id"] for s in view["now"]["sessions"]], ["s-0000aaaa"])
        self.assertEqual(view["now"]["tasks"][0]["title"], "Morning news")
        self.assertEqual(view["now"]["waiting_cards"][0]["question"], "Which colour?")
        self.assertEqual(view["now"]["this_reply"], "you are writing it now (this turn)")
        self.assertEqual(view["projects"], [{"id": self.project["id"], "name": "Website", "as": "owner"}])
        acc = view["access"]
        for name in ("hand_off", "team_overview", "save_skill", "find_person", "start_session", "my_status"):
            self.assertIn(name, acc["tools"])
        self.assertIn("Every bot in SnapLab has every tool", acc["permissions"])
        self.assertIn("lead bot (full authority)", acc["permissions"])
        self.assertIn("No action waits for the user's OK", acc["permissions"])
        self.assertEqual(acc["skills"], {"library": 1, "pinned": ["weekly-report"]})
        status, out = teamwork_api.get(self.app, f"/api/teamwork/now/{self.wi['id']}", {})
        self.assertEqual(status, 200)
        self.assertEqual(out["now"]["now"]["sessions"], [])
        self.assertIn("its own records", out["now"]["access"]["recall"])
        status, out = teamwork_api.get(self.app, "/api/teamwork", {})
        self.assertEqual(len(out["bots"]), 2)

    def test_a_reply_being_written_shows_as_now(self):
        import threading
        self.app.chat.cancel[self.wi_dm["id"]] = threading.Event()
        self.app.chat.active_bots[self.wi_dm["id"]] = self.wi["id"]
        self.app.chat.live["m-00000001"] = {"id": "m-00000001", "room": self.wi_dm["id"], "bot": self.wi["id"],
                                            "text": "Working", "tools": [{"name": "web_search", "status": "running"}]}
        try:
            rows = teamwork.replying(self.app, self.wi["id"])
            self.assertEqual(rows[0]["room"], self.wi_dm["id"])
            self.assertEqual(rows[0]["tools"][0]["name"], "web_search")
            self.assertEqual(teamwork.overview(self.app)["bots"][1]["replying_in"], ["Wi"])
        finally:
            self.app.chat.cancel.pop(self.wi_dm["id"], None)
            self.app.chat.active_bots.pop(self.wi_dm["id"], None)
            self.app.chat.live.pop("m-00000001", None)


if __name__ == "__main__":
    unittest.main()
