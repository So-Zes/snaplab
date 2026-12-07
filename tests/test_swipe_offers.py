"""Offers on Home are a deck to swipe: right for Do it, left for Not now, press and hold for all of it."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class SwipeDeckTest(unittest.TestCase):
    def test_home_offers_swipe_and_open_on_long_press(self):
        js = (ROOT / "web/auto.js").read_text(encoding="utf-8")
        self.assertIn("function swipeable(card, s)", js)
        self.assertIn("function details(s, card)", js)
        self.assertIn('class: "sug-deck"', js)
        self.assertIn("touch-action: pan-y", (ROOT / "web/app.css").read_text(encoding="utf-8"))
        for lang in ("ja", "en", "ru"):
            text = (ROOT / f"web/i18n/{lang}.js").read_text(encoding="utf-8")
            for key in ("suggest.swipe.hint", "suggest.count", "suggest.detail.title", "suggest.detail.request",
                        "suggest.detail.room"):
                self.assertIn(f'"{key}"', text)


if __name__ == "__main__":
    unittest.main()
