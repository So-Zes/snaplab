"""12/11: a reply with only thinking (no text, no tool call) is not passed on as an answer. It becomes an error that
Codex retries; checked with the real Codex CLI 0.162.1 against a fake server (response.failed -> "Reconnecting...")."""
import io
import json
import time
import unittest

from snaplab.proxy import Emitter, EmptyReply, stream_back, to_chat


def sse(chunks):
    return io.BytesIO(b"".join(("data: " + json.dumps(c) + "\n\n").encode() for c in chunks) + b"data: [DONE]\n\n")


def think(text):
    return {"choices": [{"delta": {"reasoning_content": text}}]}


def end(reason):
    return {"choices": [{"delta": {}, "finish_reason": reason}]}


BODY = {"model": "m", "input": [{"role": "user", "content": "Build it."}],
        "tools": [{"type": "function", "name": "shell", "parameters": {"type": "object"}}]}


class EmptyReplyTest(unittest.TestCase):
    def run_stream(self, chunks):
        _, tool_map, _ = to_chat(BODY)
        out = io.BytesIO()
        stats = stream_back(Emitter(out), sse(chunks), "m", tool_map, time.perf_counter())
        return stats, out.getvalue().decode()

    def test_thinking_then_stop_is_retried(self):
        with self.assertRaises(EmptyReply) as caught:
            self.run_stream([think("plan " * 50), end("stop")])
        self.assertIn("no text and no tool call", str(caught.exception))

    def test_thinking_until_the_reply_limit_is_retried(self):
        with self.assertRaises(EmptyReply) as caught:
            self.run_stream([think("plan " * 50), end("length")])
        self.assertIn("reply limit while thinking", str(caught.exception))

    def test_whitespace_only_is_retried(self):
        with self.assertRaises(EmptyReply):
            self.run_stream([think("x"), {"choices": [{"delta": {"content": "\n\n "}}]}, end("stop")])

    def test_text_is_an_answer(self):
        stats, text = self.run_stream([think("x"), {"choices": [{"delta": {"content": "Done."}}]}, end("stop")])
        self.assertEqual(stats["status"], "completed")
        self.assertIn("response.completed", text)

    def test_a_tool_call_is_an_answer(self):
        call = {"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1",
                                                       "function": {"name": "shell", "arguments": "{}"}}]}}]}
        stats, _ = self.run_stream([think("x"), call, end("tool_calls")])
        self.assertEqual(stats["tool_calls"], 1)

    def test_text_cut_at_the_limit_stays_incomplete(self):
        stats, _ = self.run_stream([{"choices": [{"delta": {"content": "Long answer"}}]}, end("length")])
        self.assertEqual(stats["status"], "incomplete")


if __name__ == "__main__":
    unittest.main()
