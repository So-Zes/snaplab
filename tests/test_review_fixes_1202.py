"""Fixes from the second hands-on review of 1.3.0 (2026-12-02)."""
import re
import unittest
from pathlib import Path

import helpers  # noqa: F401  (sets sys.path)

from snaplab.people import _plain

ROOT = Path(__file__).resolve().parent.parent


class ReviewFixes1202Test(unittest.TestCase):
    def test_people_snippets_read_tables_as_text(self):
        text = "| 区分 | 持ち物 |\n|---|---|\n| 服 | 上着 |\nケンちゃんと行く"
        self.assertEqual(_plain(text), "区分 · 持ち物 · 服 · 上着 · ケンちゃんと行く")
        self.assertEqual(_plain("no table here"), "no table here")

    def test_the_phone_browser_bar_hides_buttons_only_while_typing_an_address(self):
        css = (ROOT / "web" / "app.css").read_text(encoding="utf-8")
        self.assertNotIn(".bp-bar:focus-within > :not(.bp-url)", css)    # a tapped button got focus and vanished
        self.assertIn(".bp-bar:has(.bp-url:focus) > :not(.bp-url)", css)

    def test_searxng_errors_and_the_updates_jump_have_words_in_every_language(self):
        js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
        self.assertIn('jump("set-updates", "updates.title")', js)
        for lang in ("en", "ja", "ru"):
            strings = (ROOT / "web" / "i18n" / f"{lang}.js").read_text(encoding="utf-8")
            for key in ("settings.search.searxng.error.plain", "settings.search.searxng.error.more", "updates.title"):
                self.assertRegex(strings, rf'"{re.escape(key)}":', f"{lang}: {key}")


if __name__ == "__main__":
    unittest.main()
