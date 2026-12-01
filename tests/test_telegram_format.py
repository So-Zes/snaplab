"""The Telegram channel's message formatting (telegram_format.py): SnapLab Markdown as Telegram HTML, split to fit."""
import re
import unittest

import helpers  # noqa: F401 - puts the repository on the path

from snaplab import telegram_format as tf


class FormatTest(unittest.TestCase):
    def test_marks_become_telegram_html_and_text_is_escaped(self):
        html = tf.to_html("# Plan\n\nHello **world**, *soon* and ~~old~~ `a<b>` [site](https://example.org/?a=1&b=2)\n"
                          "- one\n- two\n1. first\n\n> quoted <x>")
        self.assertIn("<b>Plan</b>", html)
        self.assertIn("<b>world</b>", html)
        self.assertIn("<i>soon</i>", html)
        self.assertIn("<s>old</s>", html)
        self.assertIn("<code>a&lt;b&gt;</code>", html)
        self.assertIn('<a href="https://example.org/?a=1&amp;b=2">site</a>', html)
        self.assertIn("• one\n• two\n1. first", html)
        self.assertIn("<blockquote>quoted &lt;x&gt;</blockquote>", html)

    def test_nothing_the_text_says_becomes_markup(self):
        html = tf.to_html('<script>alert(1)</script> & <b onclick="x">no</b> [x](javascript:alert(1))')
        self.assertNotIn("<script>", html)
        self.assertNotIn("<b onclick", html)
        self.assertNotIn('href="javascript', html)
        self.assertIn("&lt;script&gt;", html)
        # only these tags can appear
        self.assertEqual(set(re.findall(r"</?([a-z]+)", tf.to_html("**a** *b* `c` [d](https://e.f) ~~g~~\n```py\nh\n```"))),
                         {"b", "i", "code", "a", "s", "pre"})

    def test_snake_case_and_lone_stars_stay_as_they_are(self):
        self.assertEqual(tf.inline("my_file_name.py and 2 * 3 * 4"), "my_file_name.py and 2 * 3 * 4")
        self.assertEqual(tf.inline("**bold** stays"), "<b>bold</b> stays")

    def test_code_blocks_keep_their_language_and_tables_stay_monospaced(self):
        html = tf.to_html("```python\nif a < b:\n    pass\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |")
        self.assertIn('<pre><code class="language-python">if a &lt; b:\n    pass</code></pre>', html)
        self.assertIn("<pre>| a | b |\n|---|---|\n| 1 | 2 |</pre>", html)

    def test_long_text_is_split_within_telegram_limits(self):
        for text in ("word " * 3000, "x" * 10000, ("A paragraph of text. " * 40 + "\n\n") * 20, "日本語の文章です😀" * 800):
            pieces = tf.split(text)
            self.assertGreater(len(pieces), 1)
            for html, plain in pieces:
                self.assertLessEqual(tf.units(html), tf.LIMIT)
                self.assertLessEqual(tf.units(plain), tf.LIMIT)
        # nothing is lost
        joined = "".join(p for _, p in tf.split("word " * 3000)).replace(" ", "")
        self.assertEqual(joined, "word" * 3000)

    def test_a_long_code_block_continues_as_its_own_block(self):
        pieces = tf.split("Here:\n\n```\n" + "line <tag>\n" * 1500 + "```")
        self.assertGreater(len(pieces), 2)
        for html, _ in pieces[1:]:
            self.assertTrue(html.startswith("<pre>") and html.endswith("</pre>"), html[:40])
            self.assertLessEqual(tf.units(html), tf.LIMIT)

    def test_a_head_starts_the_first_piece(self):
        self.assertEqual(tf.split("Hi", head="<b>Marlin</b>"), [("<b>Marlin</b>\nHi", "Marlin\nHi")])
        first = tf.split("y " * 5000, head="<b>Marlin</b>")
        self.assertTrue(first[0][0].startswith("<b>Marlin</b>\n"))
        self.assertFalse(first[1][0].startswith("<b>Marlin</b>"))

    def test_plain_text_has_no_marks(self):
        self.assertEqual(tf.to_plain("# Title\n\n**Bold** `code` [site](https://e.org)\n- item"),
                         "Title\n\nBold code site (https://e.org)\n• item")


if __name__ == "__main__":
    unittest.main()
