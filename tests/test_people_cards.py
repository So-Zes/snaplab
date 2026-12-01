"""People cards (SnapLab 1.3, people.py): cards with facts, dates and contact details, source-backed facts (facts.py),
what bots are told when a person is named, merging duplicates and "forget" (hidden from bots and recall, never
deleted)."""
import json
import unittest

from helpers import make_app, onboard  # noqa: F401  (helpers sets sys.path)

from snaplab import teamwork_api
from snaplab.archive import Scope
from snaplab.tools import Toolbox


def call(box, tool, **args):
    return box(tool, args, "c1")


class PeopleTest(unittest.TestCase):
    def setUp(self):
        self.app, self.llm, _ = make_app()
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]
        self.room = self.app.store.dm_room(self.lead["id"])
        self.box = Toolbox(self.app, self.lead, room=self.room, lang="en")
        self.ppl = self.app.people

    def say(self, text):
        return self.app.store.add_message(self.room["id"], {"role": "user", "text": text})

    def test_a_bot_saves_a_person_from_the_conversation(self):
        self.say("My sister Ana is vegetarian and allergic to peanuts. Her birthday is 1990-05-02, email ana@example.com.")
        out = json.loads(call(self.box, "save_person", person="Ana", relationship="sister", aliases=["Annie"],
                              facts=[{"field": "diet", "value": "vegetarian"}, {"field": "allergy", "value": "peanuts"},
                                     {"field": "email", "value": "ana@example.com"}],
                              dates=[{"label": "birthday", "date": "1990/5/2"}]).content)
        self.assertTrue(out["new"])
        p = self.ppl.get(out["person"])
        self.assertEqual(p["relationship"], "sister")
        self.assertEqual(p["aliases"], ["Annie"])
        self.assertEqual({f["field"]: f["kind"] for f in p["facts"]},
                         {"diet": "preference", "allergy": "preference", "email": "contact"})
        self.assertEqual(p["dates"][0]["date"], "1990-05-02")
        # each fact is also a source-backed fact (facts.py) that cites the user's message
        rec = self.app.archive.get(p["facts"][0]["source"], Scope(everything=True))
        self.assertTrue(rec["meta"]["fact"])
        self.assertEqual(rec["meta"]["entity"], p["id"])
        self.assertEqual(rec["meta"]["status"], "unverified")
        src = self.app.archive.get(rec["meta"]["sources"][-1]["id"], Scope(everything=True))
        self.assertEqual(src["meta"]["role"], "user")
        # a field that exists is replaced; the old value is kept on the entry
        call(self.box, "save_person", person="Annie", facts=[{"field": "Diet", "value": "vegan"}])
        p = self.ppl.get(p["id"])
        diet = next(f for f in p["facts"] if f["field"].lower() == "diet")
        self.assertEqual((diet["value"], diet["previous"]), ("vegan", "vegetarian"))
        self.assertEqual(len([f for f in p["facts"] if f["field"].lower() == "diet"]), 1)

    def test_the_user_edits_a_card_and_its_facts_are_verified(self):
        out = teamwork_api.post(self.app, "/api/people", {"action": "create", "name": "Ken", "relationship": "colleague",
                                                          "facts": [{"field": "coffee", "value": "black"}]})
        p = out["person"]
        rec = self.app.archive.get(p["facts"][0]["source"], Scope(everything=True))
        self.assertEqual(rec["meta"]["status"], "verified")
        teamwork_api.post(self.app, "/api/people", {"action": "update", "id": p["id"], "remove_facts": [p["facts"][0]["id"]],
                                                    "notes": "Prefers mornings."})
        p = self.ppl.get(p["id"])
        self.assertEqual(p["facts"], [])
        self.assertEqual(p["notes"], "Prefers mornings.")
        with self.assertRaises(ValueError):
            teamwork_api.post(self.app, "/api/people", {"action": "create", "name": "ken"})   # already there

    def test_the_card_shows_bot_facts_and_recent_conversations(self):
        p = self.ppl.create("Mika", relationship="friend")
        m = self.say("Mika loves orchids and lives in Kyoto.")
        src = self.app.archive.index.latest(f"msg:{m['id']}")
        self.app.facts.add(bot=self.lead, entity="Mika", field="flowers", text="Mika loves orchids", sources=[src["id"]])
        status, view = teamwork_api.get(self.app, f"/api/people/{p['id']}", {})
        self.assertEqual(status, 200)
        card = view["person"]
        self.assertEqual([f["field"] for f in card["known_facts"]], ["flowers"])
        self.assertEqual(card["interactions"][0]["id"], src["id"])
        self.assertIn("orchids", card["interactions"][0]["snippet"])
        found = json.loads(call(self.box, "find_person", person="mika").content)
        self.assertEqual(found["id"], p["id"])
        self.assertIn("Mika", call(self.box, "find_person", query="friend").content)

    def test_a_named_person_comes_into_the_context_without_contact_details(self):
        p = self.ppl.create("Ana", relationship="sister", aliases=["アナ"])
        self.ppl.update(p["id"], facts=[{"field": "diet", "value": "vegetarian"}, {"field": "phone", "value": "555-0100"}],
                        dates=[{"label": "birthday", "date": "05-02"}])
        self.say("What should I cook when Ana visits on Saturday?")
        messages, report = self.app.chat.context.build(self.room, self.lead, "en")
        last = messages[-1]["content"]
        self.assertIn("# People in the latest message", last)
        self.assertIn("Ana (" + p["id"] + "): aka アナ; sister; diet: vegetarian; birthday: 05-02", last)
        self.assertNotIn("555-0100", last)
        self.say("アナが来るので献立を考えて")
        self.assertIn("# People in the latest message", self.app.chat.context.build(self.room, self.lead, "ja")[0][-1]["content"])
        self.say("I ate a banana")                       # a name inside another word is not a mention
        self.assertNotIn("# People in", self.app.chat.context.build(self.room, self.lead, "en")[0][-1]["content"])

    def test_forget_hides_from_bots_and_recall_but_deletes_nothing(self):
        self.say("Ana is vegetarian.")
        out = json.loads(call(self.box, "save_person", person="Ana", facts=[{"field": "diet", "value": "vegetarian"}]).content)
        pid = out["person"]
        hits = self.app.archive.search("Ana vegetarian", Scope(everything=True), kinds=["memory"], mode="current")
        self.assertTrue(any((h.get("meta") or {}).get("person") == pid for h in hits))
        call(self.box, "save_person", person="Ana", forget=True)
        self.assertTrue(self.ppl.get(pid)["hidden"])
        hits = self.app.archive.search("Ana vegetarian", Scope(everything=True), kinds=["memory"], mode="all")
        self.assertFalse([h for h in hits if {(h.get("meta") or {}).get("person"), (h.get("meta") or {}).get("entity")} & {pid}])
        self.say("Ana is coming over")
        self.assertNotIn("# People in", self.app.chat.context.build(self.room, self.lead, "en")[0][-1]["content"])
        self.assertIn("No card", call(self.box, "find_person", person="Ana").content)
        # the originals are still in the archive files
        raw = [r for f in self.app.store.path("archive").glob("*/*.jsonl") for r in self.app.store.read_jsonl(f)
               if (r.get("meta") or {}).get("person") == pid and "vegetarian" in r.get("text", "")]
        self.assertTrue(raw)
        teamwork_api.post(self.app, "/api/people", {"action": "hide", "id": pid, "hidden": False})
        self.assertIn("vegetarian", call(self.box, "find_person", person="Ana").content)

    def test_merge_duplicates(self):
        a = self.ppl.create("Robert", relationship="uncle")
        b = self.ppl.create("Bob")
        self.ppl.update(a["id"], facts=[{"field": "drink", "value": "tea"}])
        self.ppl.update(b["id"], facts=[{"field": "drink", "value": "coffee"}, {"field": "hobby", "value": "golf"}],
                        dates=[{"label": "birthday", "date": "03-04"}], notes="Lives nearby.")
        out = json.loads(call(self.box, "merge_people", keep="Robert", other="Bob").content)
        keep = self.ppl.get(out["kept"])
        self.assertEqual(keep["aliases"], ["Bob"])
        self.assertEqual({f["field"]: f["value"] for f in keep["facts"]}, {"drink": "tea", "hobby": "golf"})
        self.assertEqual(keep["dates"][0]["label"], "birthday")
        self.assertIn("Lives nearby.", keep["notes"])
        self.assertEqual(self.ppl.get(b["id"])["merged_into"], a["id"])        # kept, not deleted
        self.assertEqual(self.ppl.resolve(b["id"])["id"], a["id"])
        self.assertEqual(self.ppl.resolve("bob")["id"], a["id"])
        self.assertEqual([p["id"] for p in self.ppl.all()], [a["id"]])
        teamwork_api.post(self.app, "/api/people", {"action": "unmerge", "id": b["id"]})
        self.assertIsNone(self.ppl.get(b["id"])["merged_into"])


if __name__ == "__main__":
    unittest.main()
