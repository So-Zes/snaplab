"""2026-12-07 fixes (ported from So's SnapLab): a linked file no longer stops a job, the reply budget no longer
overflows the context, a result card is the reporting bot's business only, and the WSL workspace's version counts
only what runs in WSL."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from helpers import make_app, onboard, wait_until
from snaplab import proxy
from snaplab.harnesses import remote, remote_worker


class LinkedFilesTest(unittest.TestCase):
    def test_hard_link_and_symlink_stay_on_the_worker(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "a.txt").write_text("a")
            (root / "b.txt").write_text("b")
            os.link(root / "b.txt", root / "c.txt")       # a second hard link: both names stay on the worker
            try:
                os.symlink(root / "a.txt", root / "ln.txt")
                made_link = True
            except OSError:
                made_link = False                         # Windows without the symlink privilege
            linked = []
            names = remote_worker.inventory(root, linked)
            self.assertEqual(names, ["a.txt"])
            self.assertIn("b.txt", linked)
            self.assertIn("c.txt", linked)
            if made_link:
                self.assertIn("ln.txt", linked)
            linked2 = []
            digests, _ = remote_worker.manifest(root, {}, linked2)
            self.assertEqual(list(digests), ["a.txt"])
            self.assertTrue(remote_worker.through_link("c.txt", linked2))


class FailureReasonTest(unittest.TestCase):
    def test_context_overflow_is_not_called_a_server_problem(self):
        class P:
            last_error = "model server answered 400: maximum context length exceeded"
        reason = remote.failure_reason(0, True, P(), False)
        self.assertIn("context window", reason)
        self.assertNotIn("server problem", reason)


class ReplyBudgetTest(unittest.TestCase):
    REFUSAL = ("Requested token count exceeds the model's maximum context length of 131072 tokens. You requested a "
               "total of 134341 tokens: 114341 tokens from the input messages and 20000 tokens for the completion.")

    def test_margin_is_proportional(self):
        class T: pass
        t = T()
        chat = {"messages": [{"role": "user", "content": "x" * 400}]}
        room = proxy._reply_room(t, chat, {"context_limit": 131072})
        self.assertLessEqual(room, 131072 - t._estimate - 131072 // 20)

    def test_refusal_with_room_is_retried_with_the_real_count(self):
        class T: pass
        t = T()
        t._estimate = 110000
        self.assertTrue(proxy._learn_from_refusal(t, self.REFUSAL, {"context_limit": 131072}))
        self.assertGreater(t._est_ratio, 1.03)
        chat = {"messages": [{"role": "user", "content": "x"}]}
        # The same request again: the real count is used, so the reply fits.
        from snaplab.provider_protocol import estimate_input
        t._known_input = (estimate_input(chat), 114341)
        room = proxy._reply_room(t, chat, {"context_limit": 131072})
        self.assertLessEqual(114341 + room, 131072)

    def test_retries_stop_after_three(self):
        class T: pass
        t = T()
        t._estimate = 110000
        results = [proxy._learn_from_refusal(t, self.REFUSAL, {"context_limit": 131072}) for _ in range(4)]
        self.assertEqual(results, [True, True, True, False])

    def test_real_overflow_is_not_retried(self):
        class T: pass
        t = T()
        t._estimate = 120000
        text = self.REFUSAL.replace("114341 tokens from", "131000 tokens from")
        self.assertFalse(proxy._learn_from_refusal(t, text, {"context_limit": 131072}))

    def test_usage_calibrates(self):
        class T: pass
        t = T()
        t._estimate = 1000
        proxy._learn_from_usage(t, 1200)
        self.assertAlmostEqual(t._est_ratio, 1.2)
        proxy._learn_from_usage(t, 900)
        self.assertEqual(t._est_ratio, 1.0)


class ChainTest(unittest.TestCase):
    def make(self, responder):
        app, llm, _ = make_app(responder, recall={"rerank": False})
        lead = onboard(app)["bot"]
        peer = app.create_bot(name="Builder", role="build apps")
        group = app.create_group("Team", [lead["id"], peer["id"]])
        return app, llm, lead, peer, group

    def drain(self, app):
        self.assertTrue(wait_until(lambda: not app.chat.cancel and
                                   all(q.unfinished_tasks == 0 for q in app.chat.queues.values()), 8))

    def test_result_card_wakes_only_the_reporter(self):
        app, llm, lead, peer, group = self.make(lambda *_: {"content": "The session finished; files are ready."})
        card = app.store.add_message(group["id"], {"role": "system", "text": "Session s-1 finished"})
        app.chat._enqueue(group["id"], lead["id"], card["id"], 1)
        self.drain(app)
        bots = [m for m in app.store.messages(group["id"]) if m.get("role") == "bot"]
        self.assertEqual([m["bot"] for m in bots], [lead["id"]])

    def test_result_card_reporter_can_call_a_teammate(self):
        n = {"calls": 0}

        def respond(*_):
            n["calls"] += 1
            return {"content": "@Builder please check the files" if n["calls"] == 1 else "Checked."}
        app, llm, lead, peer, group = self.make(respond)
        card = app.store.add_message(group["id"], {"role": "system", "text": "Session s-1 finished"})
        app.chat._enqueue(group["id"], lead["id"], card["id"], 1)
        self.drain(app)
        bots = [m["bot"] for m in app.store.messages(group["id"]) if m.get("role") == "bot"]
        self.assertEqual(bots[:2], [lead["id"], peer["id"]])


class WslVersionTest(unittest.TestCase):
    def test_linux_only_part_does_not_count(self):
        from snaplab.harnesses import wsl
        raw = (wsl.ROOT / "tools/setup_worker.sh").read_bytes()
        self.assertIn(b'"--wsl"', raw)
        self.assertGreater(raw.find(wsl.WSL_END, raw.find(b'"--wsl"')), 0)   # the cut point exists
        self.assertEqual(wsl.version(), wsl.version())

    def test_state_and_an_old_scheme_record(self):
        """A ready.json written with the hash of 1.3.3 and earlier is 'stale': the updater's workspace check then
        runs setup_wsl.py --resume once, which writes the new version (a refresh, not a failure)."""
        from snaplab.harnesses import wsl
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            with mock.patch.object(wsl, "directory", lambda: d), mock.patch.object(wsl, "os", SimpleNamespace(name="nt")):
                self.assertEqual(wsl.state(), "missing")
                (d / "setup-result.json").write_text("{}")
                (d / "ready.json").write_text(json.dumps({"version": "0" * 64, "isolation_ok": True}))
                self.assertEqual(wsl.state(), "stale")
                self.assertFalse(wsl.ready())
                (d / "ready.json").write_text(json.dumps({"version": wsl.version(), "isolation_ok": True}))
                self.assertEqual(wsl.state(), "ready")
                self.assertTrue(wsl.ready())


if __name__ == "__main__":
    unittest.main()
