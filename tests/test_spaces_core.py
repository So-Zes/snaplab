"""Spaces (1.3): data operations, card bindings, versions and restores, templates and the app document."""
import json
import re
import unittest

from helpers import make_app, onboard

from snaplab import spaces as sp
from snaplab.dashboard import WidgetError


class DataOpsTest(unittest.TestCase):
    def test_set_merge_append_remove_inc_and_where(self):
        d = {"goal": 100, "entries": [{"id": "a", "amount": 5}], "nested": {"x": 1}}
        d = sp.apply_op(d, {"op": "append", "path": "entries", "value": {"id": "b", "amount": 7}})
        d = sp.apply_op(d, {"op": "inc", "path": "goal", "value": 50})
        d = sp.apply_op(d, {"op": "merge", "path": "nested", "value": {"y": 2, "x": None}})
        d = sp.apply_op(d, {"op": "merge", "path": "entries", "where": {"id": "a"}, "value": {"amount": 6}})
        d = sp.apply_op(d, {"op": "set", "path": "entries.-1.note", "value": "last"})
        self.assertEqual(d["goal"], 150)
        self.assertEqual(d["nested"], {"y": 2})
        self.assertEqual([e["amount"] for e in d["entries"]], [6, 7])
        self.assertEqual(d["entries"][1]["note"], "last")
        d = sp.apply_op(d, {"op": "remove", "path": "entries", "where": {"id": "a"}})
        self.assertEqual([e["id"] for e in d["entries"]], ["b"])
        d = sp.apply_op(d, {"op": "append", "path": "new.list", "value": 1})
        self.assertEqual(d["new"]["list"], [1])
        d = sp.apply_op(d, {"op": "remove", "path": "new"})
        self.assertNotIn("new", d)
        self.assertEqual(sp.apply_op(d, {"op": "set", "path": "", "value": {"fresh": True}}), {"fresh": True})

    def test_clear_errors(self):
        for bad, words in (({"op": "drop", "path": "x"}, "op must be"), ({"op": "inc", "path": "goal", "value": "a"}, "number"),
                           ({"op": "append", "path": "goal", "value": 1}, "not a list"), ({"op": "set", "path": "", "value": [1]}, "object"),
                           ({"op": "merge", "path": "entries", "where": {"id": 1}, "value": {}}, "list"), ("set", "object like")):
            with self.assertRaisesRegex(sp.SpaceError, words):
                sp.apply_op({"goal": 1, "entries": None}, bad)


class CardTest(unittest.TestCase):
    DATA = {"title": "Trip", "goal": 400, "currency": "$", "entries": [{"amount": 100, "t": "a"}, {"amount": 50.5, "t": "b"}],
            "cards": [{"col": "done", "title": "Tiles", "cost": 3}, {"col": "todo", "title": "Sink"}],
            "events": [{"title": "Old", "date": "2000-01-01", "done": False}, {"title": "Late", "date": "2999-01-02", "time": "18:00", "done": False},
                       {"title": "Early", "date": "2999-01-02", "time": "08:00", "done": False}, {"title": "Done", "date": "2999-01-01", "done": True}]}

    def test_bindings_fill_values_and_keep_numbers(self):
        self.assertEqual(sp.evaluate("sum:entries|amount", self.DATA), 150.5)
        self.assertEqual(sp.evaluate("count:cards|col=done", self.DATA), 1)
        self.assertEqual(sp.evaluate('count:cards|col="todo"', self.DATA), 1)
        self.assertEqual(sp.evaluate("pct:sum:entries|amount,goal", self.DATA), 37.6)
        self.assertEqual(sp.evaluate("pct:count:cards|col=done,count:cards", self.DATA), 50)
        self.assertEqual(sp.evaluate("max:entries|amount", self.DATA), 100)
        self.assertEqual(sp.evaluate("pct:goal,missing", self.DATA), 0)
        self.assertEqual(sp.fill("{{currency}}{{sum:entries|amount}} / {{goal}}", self.DATA), "$150.5 / 400")
        self.assertEqual(sp.fill("{{goal}}", self.DATA), 400)

    def test_cards_from_data_are_checked_like_dashboard_widgets(self):
        card = sp.check_card({"type": "progress", "title": "{{title}}", "value": "{{pct:sum:entries|amount,goal}}",
                              "note": "{{sum:entries|amount}} of {{goal}}"}, self.DATA, "Name")
        self.assertEqual((card["title"], card["value"], card["note"]), ("Trip", 37.6, "150.5 of 400"))
        items = sp.check_card({"type": "list", "items": {"from": "events", "where": {"done": False}, "from_today": "date",
                                                         "sort": "date,time", "text": "{{title}}", "meta": "{{time}}"}}, self.DATA, "Week")
        self.assertEqual(items["title"], "Week")
        self.assertEqual([i["text"] for i in items["items"]], ["Early", "Late"])
        bars = sp.check_card({"type": "bars", "items": {"from": "entries", "label": "{{t}}", "value": "amount"}}, self.DATA, "x")
        self.assertEqual([b["value"] for b in bars["items"]], [100, 50.5])
        rows = sp.check_card({"type": "table", "columns": ["Card", "Cost"], "rows": {"from": "cards", "cells": ["{{title}}", "{{cost}}"]}}, self.DATA, "x")
        self.assertEqual(rows["rows"], [["Tiles", "3"], ["Sink", ""]])
        with self.assertRaises(WidgetError):
            sp.check_card({"type": "chart", "value": 1}, self.DATA, "x")


class SpacesStoreTest(unittest.TestCase):
    def setUp(self):
        self.app, _, _ = make_app()
        self.addCleanup(self.app.archive.close)
        onboard(self.app)
        self.lead = self.app.store.bots()[0]

    def test_templates_make_working_spaces_in_the_users_language(self):
        names = set(sp.Spaces.templates())
        self.assertEqual(names, {"tracker", "planner", "board"})
        for name, tpl in sp.Spaces.templates().items():
            self.assertIn("index.html", tpl["files"])
            meta = self.app.spaces.create(name=f"My {name}", by="Marlin", bot=self.lead["id"], template=name, lang="ja")
            view = self.app.spaces.view(meta)
            self.assertIsNotNone(view["card"], name)
            self.assertNotIn("card_error", view)
            data, rev = self.app.spaces.data(meta["id"])
            self.assertEqual(data["title"], f"My {name}")
            self.assertEqual(rev, 1)
        board = next(m for m in self.app.spaces.all() if m["template"] == "board")
        self.assertEqual(self.app.spaces.data(board["id"])[0]["columns"][0]["name"], "やること")
        self.assertIn("act.spaces.created", [a.get("key") for a in self.app.store.recent_activity(10)])

    def test_versions_restore_and_data_history(self):
        s = self.app.spaces
        meta = s.create(name="Notes", by="Marlin", files={"index.html": "<p>v1</p>"}, data={"n": 1})
        sid = meta["id"]
        with self.assertRaisesRegex(sp.SpaceError, "index.html"):
            s.update(sid, by="Marlin", files={"index.html": None})
        s.update(sid, by="Marlin", files={"index.html": "<p>v2</p>", "app.js": "1"}, note="second")
        self.assertEqual(s.need(sid)["version"], 2)
        self.assertEqual(s.files(sid)["index.html"], "<p>v2</p>")
        s.update(sid, by="Marlin", name="Notes 2")                   # a rename is not a new version
        self.assertEqual(s.need(sid)["version"], 2)
        s.restore(sid, 1, by="you")
        self.assertEqual(s.need(sid)["version"], 3)
        self.assertEqual(s.files(sid), {"index.html": "<p>v1</p>"})
        self.assertEqual([v["version"] for v in s.versions(sid)], [3, 2, 1])
        s.write_data(sid, by="Marlin", ops=[{"op": "inc", "path": "n"}], snapshot=True, reason="bot")
        s.write_data(sid, by="you", ops=[{"op": "inc", "path": "n"}])          # the user's own edits are not copied aside
        self.assertEqual(s.data(sid)[0]["n"], 3)
        revs = [h["rev"] for h in s.data_history(sid)]
        s.restore_data(sid, min(revs), by="you")
        self.assertEqual(s.data(sid)[0]["n"], 1)
        with self.assertRaisesRegex(LookupError, "conflict"):
            s.write_data(sid, by="you", set_={"n": 9}, base_rev=1)
        s.write_data(sid, by="you", set_={"n": 9}, base_rev=s.data(sid)[1])
        self.assertEqual(s.data(sid)[0], {"n": 9})
        # SnapLab's own notes come with a language key for the Versions sheet; a bot's note does not (review 2026-12-01)
        versions = {v["version"]: v for v in s.versions(sid)}
        self.assertEqual((versions[3]["note_key"], versions[3]["note_vars"]), ("spaces.note.restored", {"n": "1"}))
        self.assertNotIn("note_key", versions[2])                            # "second", written by the bot
        self.assertEqual(versions[1]["note_key"], "spaces.note.created")
        reasons = {h.get("reason_key") for h in s.data_history(sid)}
        self.assertIn("spaces.reason.restore", reasons)
        self.assertEqual(sp.Spaces.note_key("before version 2"), ("spaces.reason.version", {"n": "2"}))
        self.assertEqual(sp.Spaces.note_key("before Marlin changed it"), ("spaces.reason.bot", {"name": "Marlin"}))
        self.assertEqual(sp.Spaces.note_key("created from the tracker template"), ("spaces.note.template", {"template": "tracker"}))
        from snaplab import i18n
        i18n.languages()
        for lang in ("en", "ja", "ru"):
            for key in ("spaces.note.created", "spaces.note.template", "spaces.note.restored", "spaces.reason.version",
                        "spaces.reason.change", "spaces.reason.restore", "spaces.reason.bot"):
                self.assertIn(key, i18n._cache["strings"][lang], f"{lang} {key}")

    def test_pins_delete_and_context(self):
        s = self.app.spaces
        meta = s.create(name="Plan", by="Marlin", bot=self.lead["id"], template="planner", pins=["home"])
        self.assertEqual(s.view(meta)["pins"], {"home": True, "dashboard": False})
        s.set_pins(meta["id"], dashboard=True)
        self.assertTrue(s.view(s.need(meta["id"]))["pins"]["dashboard"])
        line = s.context_lines(self.lead)
        self.assertIn(meta["id"], line)
        self.assertIn("pinned to home and dashboard", line)
        messages, _ = self.app.chat.context.build(self.app.store.dm_room(self.lead["id"]), self.lead, "en")
        self.assertIn(meta["id"], messages[-1]["content"])             # bots see their spaces in the latest message
        s.delete(meta["id"], by="you")
        self.assertIsNone(s.get(meta["id"]))
        self.assertEqual(len(list((self.app.store.path("spaces", ".deleted")).iterdir())), 1)
        self.assertEqual(s.context_lines(self.lead), "")


class FrameTest(unittest.TestCase):
    def test_one_document_with_inline_files_and_the_space_object(self):
        files = {"index.html": '<!doctype html><html><head><link rel="stylesheet" href="style.css"></head><body>'
                               '<img src="logo.svg"><script src="./app.js"></script><script src="https://cdn.example/x.js"></script></body></html>',
                 "style.css": "body{color:red}</style><script>alert(1)</script>", "app.js": "var a = '</script>';", "logo.svg": "<svg/>"}
        html = sp.assemble(files, "<!--head-->")
        self.assertIn("<head><!--head-->", html)
        self.assertIn("<style>body{color:red}<\\/style>", html)
        self.assertIn("var a = '<\\/script>';</script>", html)
        self.assertIn('src="data:image/svg+xml;charset=utf-8;base64,', html)
        self.assertIn('src="https://cdn.example/x.js"', html)            # left alone; the policy blocks it
        self.assertTrue(sp.assemble({"index.html": "<p>hi</p>"}, "H").startswith("<!doctype html><html><head>H</head><body>"))

    def test_policy_isolates_the_app(self):
        csp = sp.frame_csp()
        for part in ("sandbox allow-scripts", "connect-src 'none'", "default-src 'none'", "form-action 'none'", "frame-ancestors 'self'"):
            self.assertIn(part, csp)
        self.assertNotIn("allow-same-origin", csp)
        self.assertNotIn("allow-top-navigation", csp)
        self.assertIn("connect-src https:", sp.frame_csp(web=True))
        self.assertNotIn("allow-same-origin", sp.frame_csp(web=True))

    def test_frame_html_carries_data_safely(self):
        app, _, _ = make_app()
        self.addCleanup(app.archive.close)
        meta = app.spaces.create(name="X", by="you", template="tracker", data={"title": "</script><b>", "entries": [], "goal": 1})
        html = app.spaces.frame_html(meta["id"], theme="dark", lang="ja")
        boot = re.search(r"window.__snaplabSpace=(.*?);\n", html).group(1)
        self.assertNotIn("</script>", boot)
        self.assertEqual(json.loads(boot)["data"]["title"], "</script><b>")
        self.assertEqual(json.loads(boot)["theme"], "dark")
        self.assertIn("window.space = space;", html)
        self.assertNotIn('src="app.js"', html)


if __name__ == "__main__":
    unittest.main()
