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

    def test_a_slow_touch_drag_is_not_a_long_press(self):
        # 1.3.6: the half-second hold only arms the card; lifting opens the details, moving sideways drags it.
        # (Checked with real touch input in a phone-emulated browser; the source is checked here.)
        js = (ROOT / "web/auto.js").read_text(encoding="utf-8")
        body = js[js.index("function swipeable(card, s)"):js.index("function details(s, card)")]
        hold = next(line for line in body.splitlines() if "const hold = " in line)
        self.assertNotIn("details(", hold, "the hold itself does not open the details")
        self.assertIn('card.classList.add("held")', hold)
        self.assertIn('held ? Math.abs(mx) > 4', body)
        self.assertIn('if (held && e.type === "pointerup")', body)
        self.assertIn('kind === "mouse"', body, "a touch's contextmenu is not a second way to open")
        css = (ROOT / "web/app.css").read_text(encoding="utf-8")
        self.assertIn(".sug-deck > .sug-card.dragging { transition: none; }", css)
        self.assertIn(".sug-card.held", css)


if __name__ == "__main__":
    unittest.main()
