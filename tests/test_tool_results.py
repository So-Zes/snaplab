"""Tool results are sized to the model's context window, not to a fixed number of characters."""
import re
import unittest
from types import SimpleNamespace

from helpers import make_app, onboard

from snaplab.agent import ToolResult, fit_tool_result, run_loop
from snaplab.llm import Reply

POSTS = "".join(f"### @user{i}\n> post number {i} about models and chips\n- ID: {10**18 + i}\n\n" for i in range(1400))


class Model:
    """Answers with one tool call, then a final text; records what it was sent."""

    def __init__(self, window):
        self.api_cfg = {"context_limit": window}
        self.seen = []

    def stream_chat(self, messages, tools=None, **kw):
        self.seen.append([dict(m) for m in messages])
        if len(self.seen) == 1:
            return Reply(tool_calls=[{"id": "c1", "name": "xw_get_new_posts", "arguments": "{}"}])
        return Reply(content="done")


class ToolResultSizeTest(unittest.TestCase):
    def test_big_result_passes_whole_when_the_window_has_room(self):
        self.assertGreater(len(POSTS), 60000)
        llm = Model(131072)
        run_loop(llm, [{"role": "user", "content": "news"}], [], lambda *a: ToolResult(POSTS),
                 effort="low", max_steps=4, max_tokens=4096, source="session")
        tool_msg = [m for m in llm.seen[1] if m["role"] == "tool"][0]
        self.assertEqual(tool_msg["content"], POSTS)

    def test_what_does_not_fit_points_to_the_archived_rest(self):
        app, _, _ = make_app()
        bot = onboard(app)["bot"]
        session = {"id": "s-0000000d", "bot": bot["id"], "project": "p-1", "harness": "bot", "status": "running"}
        from snaplab.tools import Toolbox
        box = Toolbox(app, bot, session=session)
        res = ToolResult(POSTS)
        box._archive_call("xw_get_new_posts", {}, res, {"status": "ok", "label": ""})
        self.assertTrue(res.record)
        shown = fit_tool_result(res, [{"role": "user", "content": "news"}], [], SimpleNamespace(api_cfg={"context_limit": 16000}), 2048)
        keep = len(shown.split("\n\n[SnapLab:")[0])
        self.assertTrue(POSTS.startswith(shown[:keep]))
        self.assertGreater(keep, 10000)
        m = re.search(r'recall\(record="([^"]+)", from_char=(\d+)\)', shown)
        self.assertEqual(m.group(1), res.record)
        rest = box.t_recall(record=res.record, from_char=int(m.group(2)), max_chars=200000).content
        self.assertIn(POSTS[keep:keep + 500], rest)
        self.assertIn(POSTS[-200:], rest)                 # a large max_chars reads the remainder in one call

    def test_unknown_window_keeps_the_old_clip(self):
        shown = fit_tool_result(ToolResult(POSTS), [], [], SimpleNamespace(), 4096)
        self.assertLess(len(shown), 15000)


RESULTS = "Search results from tavily for: news\n" + "\n".join(
    f"{i}. Story number {i}\n   https://example.com/news/{i}/" + "a" * 90 + f"\n   Snippet {i} about the story."
    for i in range(1, 61))


class SafeCutTest(unittest.TestCase):
    """A result is cut between items, never inside a URL (2026-12-02: a URL with a marker in its middle was copied
    into read_page), and the note says what is left out and where it continues."""

    def test_search_results_are_cut_between_items(self):
        res = ToolResult(RESULTS, record="r-00000001", record_offset=0)
        shown = fit_tool_result(res, [{"role": "user", "content": "news"}], [], SimpleNamespace(api_cfg={"context_limit": 4000}), 512)
        kept = shown.split("\n\n[SnapLab:")[0]
        self.assertLess(len(kept), len(RESULTS))
        self.assertTrue(RESULTS.startswith(kept))
        for line in kept.splitlines():
            if "https://" in line:
                self.assertRegex(line, r"https://example\.com/news/\d+/a{90}$")
        self.assertRegex(kept.splitlines()[-1], r"^   Snippet \d+ about the story\.$")   # a whole item at the end
        self.assertIn("left out here", shown)
        self.assertIn('recall(record="r-00000001", from_char=' + str(len(kept)) + ")", shown)

    def test_clip_keeps_urls_whole(self):
        from snaplab.agent import clip
        text = " ".join(f"https://example.org/{i}/" + "b" * 40 for i in range(200))
        out = clip(text, 1000)
        self.assertLess(len(out), 1200)
        self.assertIn("characters cut", out)
        for piece in re.findall(r"https://\S+", out):
            self.assertRegex(piece, r"^https://example\.org/\d+/b{40}$")

    def test_labels_are_shortened_at_the_end_and_records_say_so(self):
        from snaplab import prompts
        from snaplab.tools import label_for
        url = "https://reuters.com/business/anthropic-adopt-waiting-period-before-training-next-models-2026-11-30/"
        label = label_for("read_page", {"url": url})
        self.assertNotIn("characters cut", label)
        self.assertTrue(label.endswith("…") and url.startswith(label[:-1]), label)
        record = prompts.turn_record({"tools": [{"name": "read_page", "label": label}]})
        self.assertIn("shortened", record)
        self.assertNotIn("shortened", prompts.turn_record({"tools": [{"name": "web_search", "label": "AI news"}]}))

    def test_bridge_results_are_cut_at_an_item_with_a_pointer(self):
        from snaplab.agent import BRIDGE_RESULT_CHARS, fit_bridge_result
        big = POSTS * 2
        shown = fit_bridge_result(ToolResult(big, record="r-00000002"))
        kept = shown.split("\n\n[SnapLab:")[0]
        self.assertLessEqual(len(kept), BRIDGE_RESULT_CHARS)
        self.assertTrue(big.startswith(kept))
        self.assertRegex(kept, r"- ID: \d+$")                       # cut before a blank line: a whole post
        self.assertIn('recall(record="r-00000002", from_char=' + str(len(kept)) + ")", shown)
        self.assertEqual(fit_bridge_result(ToolResult("short")), "short")

    def test_read_page_texts_say_what_was_and_was_not_read(self):
        from snaplab.tools import Toolbox
        from snaplab.websearch import SearchError
        app, _, _ = make_app()
        self.addCleanup(app.archive.close)
        info = onboard(app)
        box = Toolbox(app, app.store.bot(info["bot"]["id"]), room=info["room"])

        def refused(url):
            raise SearchError("http", "the page answered HTTP 401")
        app.read_page = refused
        res = box("read_page", {"url": "https://example.com/x"}, "c1")
        self.assertTrue(res.content.startswith("Error (http): the page answered HTTP 401"), res.content)
        self.assertIn("was not read", res.content)
        long = " ".join(f"word{i}" for i in range(6000))
        app.read_page = lambda url: {"url": url, "title": "Long", "text": long[:12000], "truncated": True,
                                     "full_text": long, "content_type": "text/html"}
        res = box("read_page", {"url": "https://example.com/long"}, "c2")
        m = re.search(r"\(cut to the size limit: the first (\d+) of (\d+) characters are below; the whole page is record "
                      r"([^,]+), and recall\(record=\"\3\", from_char=\1\) reads on\)", res.content)
        self.assertTrue(m, res.content)
        keep = int(m.group(1))
        self.assertEqual(int(m.group(2)), len(long))
        self.assertTrue(long[:keep].endswith(tuple("0123456789")) and long[keep] == " ")   # between words
        self.assertIn(long[keep + 1:keep + 40], box.t_recall(record=m.group(3), from_char=keep).content)


if __name__ == "__main__":
    unittest.main()
