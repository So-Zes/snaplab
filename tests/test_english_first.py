"""1.3.1 (2026-12-02): SnapLab starts in English whatever the browser's language; a language the user picked is kept.
The browser side is in tests/round17_ui.mjs (snapBrowserLang); this is the server's pages (ui_language)."""
import unittest
from types import SimpleNamespace

from snaplab import server


def handler(headers: dict, chosen=None):
    store = SimpleNamespace(settings=lambda: {"lang": chosen})
    return SimpleNamespace(headers=headers, app=SimpleNamespace(store=store))


class ServerPagesLanguageTest(unittest.TestCase):
    def lang(self, headers, chosen=None):
        return server.Handler.ui_language(handler(headers, chosen))

    def test_the_browser_language_does_not_decide(self):
        self.assertEqual(self.lang({"Accept-Language": "ja-JP,ja;q=0.9"}), "en")
        self.assertEqual(self.lang({"Accept-Language": "ru"}), "en")
        self.assertEqual(self.lang({}), "en")

    def test_a_language_that_was_picked_is_kept(self):
        self.assertEqual(self.lang({"Accept-Language": "en", "X-SnapLab-Language": "ja"}), "ja")
        self.assertEqual(self.lang({"Cookie": "snaplab_lang=ru"}), "ru")
        self.assertEqual(self.lang({"Accept-Language": "en"}, chosen="ja"), "ja", "the one in Settings")
        self.assertEqual(self.lang({}, chosen="xx"), "en", "an unknown code is not used")

    def test_a_broken_store_still_gives_a_page(self):
        def broken():
            raise OSError("disk")
        h = SimpleNamespace(headers={}, app=SimpleNamespace(store=SimpleNamespace(settings=broken)))
        self.assertEqual(server.Handler.ui_language(h), "en")


if __name__ == "__main__":
    unittest.main()
