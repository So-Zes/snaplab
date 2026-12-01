"""Checklist items on the board (2026-12-01): bots give list items done, the user ticks them."""
import tempfile
import unittest

from helpers import make_app
from snaplab import dashboard as dashmod


class ChecklistTest(unittest.TestCase):
    def test_done_is_kept_and_checked(self):
        w = dashmod.apply([], "upsert", [{"id": "pack", "type": "list", "title": "Pack",
                                          "items": [{"text": "Wallet", "done": False}, "Note"]}], None)
        items = w[0]["items"]
        self.assertIs(items[0]["done"], False)
        self.assertNotIn("done", items[1])
        with self.assertRaises(dashmod.WidgetError):
            dashmod.apply([], "upsert", [{"id": "x", "type": "list", "items": [{"text": "a", "done": "yes"}]}], None)

    def test_toggle(self):
        w = dashmod.apply([], "upsert", [{"id": "pack", "type": "list", "items": [{"text": "Wallet", "done": False}, "Note"]}], None)
        out = dashmod.toggle(w, "pack", 0, True)
        self.assertIs(out[0]["items"][0]["done"], True)
        self.assertIs(w[0]["items"][0]["done"], False, "the input is not changed")
        for wid, i in (("pack", 1), ("pack", 5), ("missing", 0)):
            with self.assertRaises(dashmod.WidgetError):
                dashmod.toggle(w, wid, i, True)

    def test_app_tick_saves_and_publishes(self):
        with tempfile.TemporaryDirectory() as tmp:
            app, _, _ = make_app(tmp=tmp)
            try:
                app.update_dashboard("upsert", [{"id": "pack", "type": "list", "items": [{"text": "Wallet", "done": False}]}], None, by="Bot")
                d = app.tick_dashboard("pack", 0, True)
                self.assertIs(d["widgets"][0]["items"][0]["done"], True)
                self.assertIs(app.store.dashboard()["widgets"][0]["items"][0]["done"], True)
            finally:
                app.archive.close()


if __name__ == "__main__":
    unittest.main()
