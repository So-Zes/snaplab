"""1.3 proactive suggestions: the frequency dial, looking only when the model is idle, cards, "Do it" and "Not now"."""
import datetime as dt
import json
import unittest

from helpers import make_app, onboard, wait_until

from snaplab import suggestions as sg


class SuggestionsTest(unittest.TestCase):
    def setUp(self):
        self.offer = {"suggest": True, "title": "Plan the training week", "text": "Want me to plan your training week?",
                      "request": "Please plan my training week."}
        self.looks = []

        def responder(messages, tools, effort):
            if "Now and then you may offer" in messages[0]["content"]:
                self.looks.append(messages[1]["content"])
                return {"content": json.dumps(self.offer)}
            return {"content": "On it."}
        self.app, self.llm, _ = make_app(responder)
        onboard(self.app)
        self.s = self.app.suggestions
        self.lead = self.app.store.orchestrator()
        self.room = self.app.store.dm_room(self.lead["id"])
        for text in ("I want to run a half marathon.", "I run three times a week."):
            self.app.store.add_message(self.room["id"], {"role": "user", "text": text})
            self.app.store.add_message(self.room["id"], {"role": "bot", "bot": self.lead["id"], "text": "Good.", "status": "done"})

    def age(self, hours):
        d = self.s.data()
        d["bots"].setdefault(self.lead["id"], {})["last_look"] = (dt.datetime.now().astimezone() - dt.timedelta(hours=hours)).isoformat()
        self.s._save(d)

    def test_the_dial(self):
        self.assertEqual(self.s.global_dial(), "fewer", "fewer by default")
        self.s.set_dial("normal")
        self.assertEqual(self.s.global_dial(), "normal")
        self.s.set_dial("off", bot_id=self.lead["id"])
        self.assertEqual(self.s.dial(self.app.store.bot(self.lead["id"])), "off")
        self.s.set_dial("default", bot_id=self.lead["id"])
        self.assertEqual(self.s.dial(self.app.store.bot(self.lead["id"])), "normal")
        with self.assertRaises(ValueError):
            self.s.set_dial("always")

    def test_never_more_often_than_the_dial(self):
        self.assertEqual(self.s.due(), [], "the first look comes one wait after a bot is first seen")
        self.age(23)
        self.assertEqual(self.s.due(), [], "fewer: once a day")
        self.age(25)
        self.assertEqual([b["id"] for b in self.s.due()], [self.lead["id"]])
        self.s.set_dial("more")
        self.age(4)
        self.assertEqual(len(self.s.due()), 1)
        self.s.set_dial("off")
        self.age(400)
        self.assertEqual(self.s.due(), [])

    def test_a_look_makes_one_card_and_no_second_while_it_is_open(self):
        card = self.s.look(self.lead)
        self.assertEqual(card["status"], "open")
        self.assertIn("I run three times a week.", self.looks[0])
        note = [m for m in self.app.store.messages(self.room["id"]) if m.get("suggestion") == card["id"]][0]
        self.assertTrue(note["work_notice"], "the card is not new input for the bot")
        self.assertEqual(note["key"], "suggest.note")
        self.assertEqual(self.app.store.room(self.room["id"])["last_text"], "Want me to plan your training week?")
        self.age(100)
        self.assertEqual(self.s.due(), [], "no new offer while one is open")
        self.offer = {"suggest": False}
        self.assertIsNone(self.s.look(self.lead))

    def test_do_it_sends_the_go_ahead(self):
        card = self.s.look(self.lead)
        out = self.s.decide(card["id"], True)
        self.assertEqual(out["status"], "accepted")
        msgs = self.app.store.messages(self.room["id"])
        go = [m for m in msgs if m.get("suggestion") == card["id"] and m.get("role") == "user"][0]
        self.assertEqual(go["text"], "Please plan my training week.")
        self.assertEqual(go["answer_to"], "Want me to plan your training week?")
        self.assertTrue(wait_until(lambda: self.app.store.messages(self.room["id"])[-1].get("text") == "On it."))
        with self.assertRaises(ValueError):
            self.s.decide(card["id"], False)

    def test_not_now_teaches_the_bot_and_waits_longer(self):
        card = self.s.look(self.lead)
        self.s.decide(card["id"], False)
        self.assertEqual(self.s.data()["bots"][self.lead["id"]]["declined_in_row"], 1)
        self.age(30)
        self.assertEqual(self.s.due(), [], "after a no, the next look waits twice as long")
        self.age(49)
        self.assertEqual(len(self.s.due()), 1)
        self.s.look(self.lead)
        self.assertIn("Offers the user declined", self.looks[-1])
        self.assertIn("Plan the training week", self.looks[-1])

    def test_only_when_the_model_is_idle(self):
        self.app.chat.cancel["r-busy"] = object()
        self.assertFalse(self.s.idle(), "a reply is being written")
        self.app.chat.cancel.pop("r-busy")
        room = self.app.store.room(self.room["id"])
        room.update(last_role="user", last_ts=dt.datetime.now().astimezone().isoformat())
        self.app.store.save_room(room)
        self.assertFalse(self.s.idle(), "someone wrote a moment ago")
        room.update(last_ts=(dt.datetime.now().astimezone() - dt.timedelta(minutes=30)).isoformat())
        self.app.store.save_room(room)
        self.assertTrue(self.s.idle())

    def test_a_quiet_chat_gives_nothing_to_go_on(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "x"})
        onboard(app)
        lead = app.store.orchestrator()
        d = app.suggestions.data()
        d["bots"][lead["id"]] = {"last_look": "2020-01-01T00:00:00+00:00"}
        app.suggestions._save(d)
        self.assertEqual(app.suggestions.due(), [], "a bot with almost no conversation is not asked")

    def test_defaults(self):
        self.assertEqual(sg.DEFAULT_DIAL, "fewer")
        self.assertEqual(sg.HOURS, {"fewer": 24.0, "normal": 8.0, "more": 3.0})


if __name__ == "__main__":
    unittest.main()
