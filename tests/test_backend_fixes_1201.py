"""Backend fixes of 2026-12-01 (review of 1.1.7): no API calls, synthetic data only."""
import datetime as dt
import io
import json
import os
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from helpers import make_app, onboard, wait_until, fake_credentials
import test_round7
import snaplab.sessions as sessions_mod
from snaplab import attachments as attmod
from snaplab import push as pushmod
from snaplab.bus import Bus, CLOSED
from snaplab.evidence import artifact_version
from snaplab.server import Handler
from snaplab.store import Store
from snaplab.tasks import next_run


def _subscription(endpoint):
    key = pushmod.ec.generate_private_key(pushmod.ec.SECP256R1()).public_key()
    return {"endpoint": endpoint, "keys": {"p256dh": pushmod.b64u(pushmod.public_bytes(key)),
                                           "auth": pushmod.b64u(os.urandom(16))}}


class MemoryTidyRaceTest(unittest.TestCase):
    """1. A note written while the nightly tidy waits for the model is kept."""

    def setUp(self):
        self.holder = {}

        def responder(messages, tools, effort):
            if messages and "You tidy the long-term memory" in str(messages[0].get("content")):
                write = self.holder.get("during")
                if write:
                    write()
                return {"content": "- [2026-11-30] The user likes tea"}
            return {"content": "ok"}
        self.app, _, _ = make_app(responder)
        self.addCleanup(self.app.archive.close)
        self.bot = onboard(self.app)["bot"]["id"]
        for _ in range(3):
            self.app.memory_write(self.bot, "The user likes tea", by="Marlin")

    def test_note_added_during_tidy_survives(self):
        self.holder["during"] = lambda: self.app.memory_write(self.bot, "The phone number ends in 42", by="Marlin")
        self.assertEqual(self.app.tidy.tidy(self.bot, force=True), "tidied")
        memory = self.app.store.memory(self.bot)
        self.assertIn("The user likes tea", memory)
        self.assertIn("The phone number ends in 42", memory)
        self.assertEqual(memory.count("likes tea"), 1)

    def test_edit_during_tidy_wins(self):
        self.holder["during"] = lambda: self.app.store.write_memory(self.bot, "- my own edit", "replace")
        self.assertEqual(self.app.tidy.tidy(self.bot, force=True), "kept")
        self.assertEqual(self.app.store.memory(self.bot), "- my own edit\n")

    def test_parallel_appends_keep_every_note(self):
        threads = [threading.Thread(target=self.app.memory_write, args=(self.bot, f"note {i}"),
                                    kwargs={"scope": "user", "by": "Marlin"}) for i in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        note = self.app.store.user_note()
        for i in range(12):
            self.assertIn(f"note {i}\n", note)


class SessionTurnCrashTest(unittest.TestCase):
    """2. An unexpected error at the end of a turn no longer leaves the session "running"."""

    def test_crash_marks_failed_and_session_can_continue(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "Done with the notes."})
        self.addCleanup(app.archive.close)
        onboard(app)
        project = app.create_project(name="Notes")
        real = sessions_mod.artifact_version
        armed = {"on": True}

        def locked(folder, code_only=False):
            if armed["on"] and not code_only:
                raise PermissionError(13, "Permission denied")
            return real(folder, code_only=code_only)
        with patch.object(sessions_mod, "artifact_version", locked):
            s = app.sessions.create(project, "bot", "Collect notes", started_by="user")
            self.assertTrue(wait_until(lambda: (app.store.session(s["id"]) or {}).get("status") == "failed", 20))
            cur = app.store.session(s["id"])
            self.assertIn("PermissionError", cur["error"])
            self.assertEqual(cur["result"]["status"], "failed")
            self.assertNotIn(s["id"], app.sessions.controls)
            armed["on"] = False
            app.sessions.send(s["id"], "go on")          # no longer refused as "still running"
            self.assertTrue(wait_until(lambda: (app.store.session(s["id"]) or {}).get("status") in ("review", "done"), 20))

    @unittest.skipUnless(os.name == "nt", "a file opened without sharing is a Windows behaviour")
    def test_artifact_version_skips_a_file_locked_by_another_program(self):
        import ctypes
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "open.xlsx").write_bytes(b"x")
            (Path(tmp) / "a.txt").write_text("a", encoding="utf-8")
            k = ctypes.WinDLL("kernel32", use_last_error=True)
            k.CreateFileW.restype = ctypes.c_void_p
            k.CreateFileW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p,
                                      ctypes.c_uint32, ctypes.c_uint32, ctypes.c_void_p]
            handle = k.CreateFileW(str(Path(tmp) / "open.xlsx"), 0x80000000, 0, None, 3, 0x80, None)
            try:
                self.assertTrue(artifact_version(tmp).startswith("sha256:"))
            finally:
                k.CloseHandle(ctypes.c_void_p(handle))


class RoomTurnPreparationTest(unittest.TestCase):
    """3. An error before the model call ends the reply as an error; the room is not left busy."""

    def test_failed_preparation_frees_the_room(self):
        app, _, _ = make_app()
        self.addCleanup(app.archive.close)
        room = onboard(app)["room"]["id"]
        real = app.store.save_view
        calls = {"n": 0}

        def flaky(mid, view, keep=300):
            calls["n"] += 1
            if calls["n"] == 1:
                raise FileNotFoundError(2, "synthetic")
            return real(mid, view, keep)
        app.store.save_view = flaky
        app.chat.post(room, "hello")
        self.assertTrue(wait_until(lambda: not app.chat.busy(room) and calls["n"] >= 1, 5))
        time.sleep(0.2)
        self.assertEqual(app.chat.live_messages(room), [])
        failed = [m for m in app.store.messages(room) if m.get("role") == "bot" and m.get("status") == "error"]
        self.assertEqual(len(failed), 1)
        app.chat.retry(room, failed[0]["id"])            # "Try again" works
        self.assertTrue(wait_until(lambda: any(m.get("role") == "bot" and m.get("status") == "done"
                                               for m in app.store.messages(room)), 5))

    def test_save_view_tolerates_a_file_removed_meanwhile(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(tmp)
            for i in range(3):
                st.save_view(f"m-0000000{i}", {"x": i}, keep=2)
            gone = st.path("views", "m-deadbeef.json")
            real_glob = Path.glob

            def glob(self_, pattern):
                return list(real_glob(self_, pattern)) + [gone]
            with patch.object(Path, "glob", glob):
                st.save_view("m-00000009", {"x": 9}, keep=2)     # raised FileNotFoundError before
            self.assertIsNotNone(st.view("m-00000009"))


class PushAfterRevokeTest(unittest.TestCase):
    """4. A revoked device gets no more notifications."""

    def test_revoked_device_is_skipped_and_unsubscribed(self):
        app, _, sent = make_app()
        self.addCleanup(app.archive.close)
        onboard(app)
        token, _ = app.auth.new_pairing("phone")
        _, _, dev = app.auth.redeem(token, "iPhone")
        token2, _ = app.auth.new_pairing("pc")
        _, _, dev2 = app.auth.redeem(token2, "Windows")
        app.push.subscribe(_subscription("https://fcm.googleapis.com/fcm/send/lost"), device=dev["id"])
        app.push.subscribe(_subscription("https://fcm.googleapis.com/fcm/send/kept"), device=dev2["id"])
        app.auth.revoke(dev["id"])
        app.push.notify("needs_you", "Bot", "private text", force=True, wait=True)
        self.assertEqual([ep for ep, _, _ in sent], ["https://fcm.googleapis.com/fcm/send/kept"])
        self.assertEqual([s["device"] for s in app.push.subscriptions()], [dev2["id"]])


class CorruptJsonTest(unittest.TestCase):
    """5. Unreadable JSON is kept aside instead of being overwritten."""

    def test_broken_file_is_set_aside_before_the_next_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(tmp)
            notes = []
            st.on_problem = notes.append
            original = '[{"id": "b-00000001", "name": "Marlin"},]'       # a hand edit with a trailing comma
            st.path("bots.json").write_text(original, encoding="utf-8")
            self.assertEqual(st.bots(), [])
            aside = list(Path(tmp).glob("bots.json.corrupt-*"))
            self.assertEqual(len(aside), 1)
            self.assertEqual(aside[0].read_text(encoding="utf-8"), original)
            self.assertEqual(len(notes), 1)
            st.save_bot({"id": "b-00000002", "name": "New"})
            self.assertEqual(aside[0].read_text(encoding="utf-8"), original)

    def test_bom_is_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            st = Store(tmp)
            st.path("tasks.json").write_text('[{"id": "t-1"}]', encoding="utf-8-sig")
            self.assertEqual(st.read_json("tasks.json", []), [{"id": "t-1"}])
            self.assertEqual(list(Path(tmp).glob("*.corrupt-*")), [])


class EventStreamDropTest(unittest.TestCase):
    """6. A subscriber dropped for falling behind is told to close, so the browser reconnects."""

    def test_bus_puts_closed_marker(self):
        bus = Bus(max_queue=3)
        q = bus.subscribe()
        for i in range(4):
            bus.publish("message.delta", {"i": i})
        self.assertEqual(bus.listeners, 0)
        self.assertEqual(q.get_nowait(), CLOSED)
        self.assertTrue(q.empty())

    def test_event_stream_ends_on_closed_marker(self):
        app, _, _ = make_app()
        self.addCleanup(app.archive.close)
        token, _ = app.auth.new_pairing("phone")
        _, cookie, _ = app.auth.redeem(token, "iPhone")
        handler = object.__new__(Handler)
        handler.app = app
        handler.headers = {"Cookie": f"__Host-snaplab={cookie}"}
        handler.wfile = io.BytesIO()
        handler._headers = Mock()
        handler.via_phone = False
        q = queue.Queue()
        q.put({"type": "message.new", "text": "before"})
        q.put(CLOSED)
        q.put({"type": "message.new", "text": "after"})
        with patch.object(app.bus, "subscribe", return_value=q), patch.object(app.bus, "unsubscribe"):
            handler.events()
        out = handler.wfile.getvalue()
        self.assertIn(b"before", out)
        self.assertNotIn(b"after", out)


class DeliveryStreamTest(unittest.TestCase):
    """7. Deliveries are checked in pieces and served with HTTP Range."""

    def setUp(self):
        self.credentials = fake_credentials()
        self.credentials.__enter__()
        self.addCleanup(self.credentials.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, _, _ = make_app(tmp=self.tmp.name, sessions={"report_by_bot": False})
        self.addCleanup(self.app.archive.close)
        self.bot = onboard(self.app)["bot"]
        with patch("snaplab.gitops.available", return_value=False):
            self.project = self.app.create_project(name="Video", bot=self.bot["id"])
        with patch.object(self.app.sessions, "_start"), patch("snaplab.gitops.available", return_value=False):
            self.session = self.app.sessions.create(self.project, "bot", "Record", bot=self.bot["id"])
        self.folder = self.app.sessions.workdir(self.session, self.project)
        self.folder.mkdir(parents=True, exist_ok=True)

    def deliver(self, name, raw):
        (self.folder / name).write_bytes(raw)
        self.app.attachments.register_outputs(self.session, self.folder, [{"path": name, "change": "added"}])
        self.app.store.save_session(self.session)
        return self.app.attachments.create(self.session, name)

    def route(self):
        route = type("Routes", (), {"app": self.app, "cookie": None,
                                    "req": classmethod(test_round7.AvatarRouteTest.req.__func__)})
        token, _ = self.app.auth.new_pairing("synthetic phone")
        status, body, headers = route.req("POST", "/api/pair", {"token": token}, cookie=False)
        self.assertEqual(status, 200)
        route.cookie = headers["Set-Cookie"].split(";")[0]
        return route

    def test_scan_finds_a_value_split_between_pieces(self):
        secret = b"sk-synthetic-secret-value"
        raw = b"a" * 10 + secret + b"b" * 10
        with patch.object(attmod, "CHUNK", 16):
            digest, found = attmod.scan_stream(io.BytesIO(raw), [secret])
            self.assertTrue(found)
            self.assertEqual(digest, __import__("hashlib").sha256(raw).hexdigest())
            self.assertFalse(attmod.scan_stream(io.BytesIO(raw), [b"other-value-x"])[1])

    def test_secret_added_later_still_blocks_the_download(self):
        meta = self.deliver("notes.txt", b"hello sk-later-known-value-123 bye")
        self.assertIsNotNone(self.app.attachments.response(meta["id"], "download"))
        self.app.guard.add("sk-later-known-value-123")
        self.assertIsNone(self.app.attachments.response(meta["id"], "download"))

    def test_range_requests(self):
        raw = bytes(range(256)) * 40
        meta = self.deliver("clip.mp4", raw)
        route = self.route()
        base = f"/api/attachments/{meta['id']}/download"
        status, body, headers = route.req("GET", base)
        self.assertEqual((status, body, headers["Accept-Ranges"]), (200, raw, "bytes"))
        status, body, headers = route.req("GET", base, extra_headers={"Range": "bytes=100-199"})
        self.assertEqual((status, body), (206, raw[100:200]))
        self.assertEqual(headers["Content-Range"], f"bytes 100-199/{len(raw)}")
        status, body, _ = route.req("GET", base, extra_headers={"Range": "bytes=-10"})
        self.assertEqual((status, body), (206, raw[-10:]))
        status, body, _ = route.req("GET", base, extra_headers={"Range": "bytes=10000-"})
        self.assertEqual((status, body), (206, raw[10000:]))
        status, _, headers = route.req("GET", base, extra_headers={"Range": f"bytes={len(raw)}-"})
        self.assertEqual(status, 416)
        self.assertEqual(headers["Content-Range"], f"bytes */{len(raw)}")


class DaylightSavingTest(unittest.TestCase):
    """8. A daily task keeps its wall-clock time across a daylight-saving change."""

    def zone(self):
        try:
            from zoneinfo import ZoneInfo
            return ZoneInfo("America/New_York")
        except Exception:  # noqa: BLE001 - no time zone data on this PC
            self.skipTest("no tz database")

    def test_daily_and_weekly_keep_local_time(self):
        ny = self.zone()
        before = dt.datetime(2026, 3, 7, 9, 0, tzinfo=ny)          # the change is on Sunday 8 March 2026
        run = next_run({"kind": "daily", "time": "08:00"}, before)
        self.assertEqual((run.month, run.day, run.hour, run.minute), (3, 8, 8, 0))
        self.assertEqual(run.utcoffset(), dt.timedelta(hours=-4))
        weekly = next_run({"kind": "weekly", "time": "07:30", "days": ["mon"]}, dt.datetime(2026, 10, 31, 12, tzinfo=ny))
        self.assertEqual((weekly.month, weekly.day, weekly.hour, weekly.minute), (11, 2, 7, 30))
        self.assertEqual(weekly.utcoffset(), dt.timedelta(hours=-5))

    def test_local_fixed_offset_still_works(self):
        now = dt.datetime.now().astimezone()
        run = next_run({"kind": "daily", "time": "08:00"}, now)
        self.assertGreater(run, now)
        self.assertEqual((run.hour, run.minute), (8, 0))
        self.assertLessEqual(run - now, dt.timedelta(days=1, hours=1))


if __name__ == "__main__":
    unittest.main()
