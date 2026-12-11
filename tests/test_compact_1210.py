"""1.3.6 (2026-12-10): Codex compacts while a whole reply still fits in the window, and the reply log keeps recording
after the endpoint renamed the model to snapscribe-v1.2 (in a test, 5 of 18 runs at 131K died with a reply cut off at
the window's edge)."""
import tempfile
import tomllib
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from helpers import make_app
from snaplab.harnesses import remote
from snaplab.harnesses.adapters import REPLY_TOKENS, compact_limit
from snaplab.qwen_log import QwenLog


class CompactLimitTest(unittest.TestCase):
    def test_a_whole_reply_fits_after_the_limit(self):
        for ctx in (131072, 245760, 272000):
            limit = compact_limit(ctx)
            self.assertLessEqual(limit + REPLY_TOKENS + ctx // 20, ctx)
        self.assertEqual(compact_limit(131072), 91751)
        self.assertEqual(compact_limit(245760), 200704)

    def test_small_windows_keep_half(self):
        self.assertEqual(compact_limit(32768), 16384)


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, _, _ = make_app(tmp=self.tmp.name)
        self.addCleanup(self.app.archive.close)

    def test_remote_codex_compacts_early(self):
        parsed = tomllib.loads(remote.config_text(self.app, None, 34000))
        self.assertEqual(parsed["model_auto_compact_token_limit"], compact_limit(parsed["model_context_window"]))

    def test_local_codex_compacts_early(self):
        from snaplab.harnesses import codex
        with patch.object(codex, "base_instructions", return_value=None):
            parsed = tomllib.loads(codex.config_text(self.app, workspace=Path(self.tmp.name), git_dir=None,
                                                     sid="s-00000001"))
        self.assertEqual(parsed["model_auto_compact_token_limit"], compact_limit(parsed["model_context_window"]))


class ReplyLogTest(unittest.TestCase):
    def test_a_model_named_without_qwen_is_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            guard = SimpleNamespace(clean=lambda s: s)
            log = QwenLog.from_config({"data_dir": tmp, "qwen_log": {"enabled": True, "keep_days": 30}}, guard)
            reply = SimpleNamespace(reasoning="", content="hi", tool_calls=[], input_tokens=1, output_tokens=1,
                                    finished=True, reasoning_tokens=None, finish_reason="stop")
            log.write("Bot", "c1", "snapscribe-v1.2", reply)
            files = list((Path(tmp) / "qwen_log").glob("*.jsonl"))
            self.assertTrue(files)
            self.assertIn("snapscribe-v1.2", files[0].read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
