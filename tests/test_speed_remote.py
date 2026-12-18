"""Tests for remote-phone speed optimizations (compact bootstrap, ETag/304, SSE replay, pagination, per-language i18n)."""
from __future__ import annotations

import json
import socket
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

from helpers import OWNER, fake_credentials, make_app, onboard

from snaplab import i18n, server
from snaplab.bus import Bus


def free_port() -> int:
    for port in range(18580, 18599):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise unittest.SkipTest("no free port in 18580-18599")


class BusReplayTest(unittest.TestCase):
    def test_subscribe_since_replays_missed_and_detects_gap(self):
        bus = Bus(max_queue=20, history_size=3)
        bus.publish("a", {"v": 1})
        bus.publish("b", {"v": 2})
        q, missed, synced, seq = bus.subscribe_since(bus.boot, 1)
        self.assertTrue(synced)
        self.assertEqual(seq, 2)
        self.assertEqual([e["type"] for e in missed], ["b"])
        bus.unsubscribe(q)

        # Already up to date -> synced with 0 missed
        q, missed, synced, seq = bus.subscribe_since(bus.boot, 2)
        self.assertTrue(synced)
        self.assertEqual(missed, [])
        bus.unsubscribe(q)

        # Wrong boot id (server restarted) -> not synced
        q, missed, synced, _ = bus.subscribe_since("otherboot", 2)
        self.assertFalse(synced)
        self.assertEqual(missed, [])
        bus.unsubscribe(q)

        # Overflow history ring buffer -> old seq is no longer synced
        for i in range(5):
            bus.publish("c", {"v": i})
        q, missed, synced, _ = bus.subscribe_since(bus.boot, 1)
        self.assertFalse(synced)
        bus.unsubscribe(q)


class SpeedRemoteHTTPTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._cred = fake_credentials()
        cls._cred.__enter__()
        cls._tmp = tempfile.TemporaryDirectory()
        cls.app, _, _ = make_app(tmp=cls._tmp.name)
        cls.lead = onboard(cls.app)["bot"]
        cls.room = cls.app.store.dm_room(cls.lead["id"])
        cls.app.store.update_settings(lang="ja")
        cls.proj = cls.app.create_project(name="Alpha", description="desc", bot=cls.lead["id"])
        # Create 40 sessions (1 waiting, 39 done) with bulky plan steps & diff
        for i in range(40):
            sid = f"s-{i:08x}"
            cls.app.store.save_session({
                "id": sid,
                "project": cls.proj["id"],
                "harness": "codex",
                "title": f"Job {i}",
                "status": "waiting" if i == 0 else "done",
                "created": f"2026-12-01T00:{i:02d}:00+00:00",
                "updated": f"2026-12-01T00:{i:02d}:00+00:00",
                "plan": {"done": 2, "total": 5, "now": "step 3", "steps": [{"text": "big " * 50, "done": False}] * 5},
                "diff": {"files": 3, "insertions": 100, "deletions": 20, "stat": "x" * 2000},
                "changed_files": ["a.py", "b.py"],
            })
        # Add 15 messages, some with long thinking
        for i in range(15):
            cls.app.store.add_message(cls.room["id"], {
                "id": f"m-{i:08x}",
                "role": "bot" if i % 2 else "user",
                "bot": cls.lead["id"] if i % 2 else None,
                "status": "done",
                "text": f"Message {i}",
                "thinking": ("deep thought " * 40) if i % 2 else "",
                "thinking_s": 5 if i % 2 else 0,
            })
        cls.port = free_port()
        cls.app.public_url = f"http://127.0.0.1:{cls.port}"
        cls.srv = server.make_server(cls.app, "127.0.0.1", cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        token, _ = cls.app.auth.new_pairing("phone")
        cls.cookie = None
        _, _, hdrs = cls.req("POST", "/api/pair", {"token": token}, cookie=False)
        cls.cookie = hdrs["Set-Cookie"].split(";")[0]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.app.archive.close()
        cls._tmp.cleanup()
        cls._cred.__exit__(None, None, None)

    @classmethod
    def req(cls, method, path, body=None, *, cookie=True, extra_headers=None):
        headers = {"Tailscale-User-Login": OWNER, **(extra_headers or {})}
        if cookie and cls.cookie:
            headers["Cookie"] = cls.cookie
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({"Content-Type": "application/json", "X-SnapLab": "1"})
        rq = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(rq, timeout=10) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def test_bootstrap_compact_pagination_and_etag_304(self):
        st, raw, hdrs = self.req("GET", "/api/bootstrap?sessions=10")
        self.assertEqual(st, 200)
        etag = hdrs.get("ETag")
        self.assertTrue(etag)
        j = json.loads(raw)
        # 1 waiting (s-00000000) + newest 10 -> 11 sessions, total 40
        self.assertEqual(j["sessions_total"], 40)
        self.assertTrue(j["sessions_has_more"])
        self.assertEqual(len(j["sessions"]), 11)
        self.assertIn("s-00000000", [s["id"] for s in j["sessions"]])
        # Compact brief omits diff and plan.steps
        s0 = j["sessions"][0]
        self.assertNotIn("diff", s0)
        self.assertEqual(s0["plan"], {"done": 2, "total": 5, "now": "step 3"})
        # ETag hits 304 Not Modified even after wall clock ticks
        time.sleep(1.1)
        st2, raw2, _ = self.req("GET", "/api/bootstrap?sessions=10", extra_headers={"If-None-Match": etag})
        self.assertEqual(st2, 304)
        self.assertEqual(raw2, b"")

    def test_sessions_pagination_endpoint_and_auth(self):
        self.assertEqual(self.req("GET", "/api/sessions", cookie=False)[0], 401)
        st, raw, _ = self.req("GET", f"/api/sessions?project={self.proj['id']}&offset=10&limit=15")
        self.assertEqual(st, 200)
        j = json.loads(raw)
        self.assertEqual(j["total"], 40)
        self.assertEqual(len(j["sessions"]), 15)
        self.assertTrue(j["has_more"])

    def test_room_messages_compact_pagination_etag_and_thinking_on_demand(self):
        path = f"/api/rooms/{self.room['id']}/messages?limit=5&compact=1"
        st, raw, hdrs = self.req("GET", path)
        self.assertEqual(st, 200)
        etag = hdrs.get("ETag")
        self.assertTrue(etag)
        j = json.loads(raw)
        self.assertEqual(len(j["messages"]), 5)
        self.assertTrue(j["has_more"])
        # Bot messages with long thinking are compacted
        bot_msgs = [m for m in j["messages"] if m.get("role") == "bot"]
        self.assertTrue(bot_msgs)
        for bm in bot_msgs:
            self.assertNotIn("thinking", bm)
            self.assertTrue(bm.get("has_thinking"))
            self.assertGreater(bm.get("thinking_len", 0), 200)
        # Fetch full thinking on demand (paired only)
        mid = bot_msgs[0]["id"]
        self.assertEqual(self.req("GET", f"/api/rooms/{self.room['id']}/messages/{mid}/thinking", cookie=False)[0], 401)
        st_th, raw_th, _ = self.req("GET", f"/api/rooms/{self.room['id']}/messages/{mid}/thinking")
        self.assertEqual(st_th, 200)
        self.assertIn("deep thought", json.loads(raw_th)["thinking"])
        # ETag 304 on room messages
        st304, raw304, _ = self.req("GET", path, extra_headers={"If-None-Match": etag})
        self.assertEqual(st304, 304)
        self.assertEqual(raw304, b"")
        # Cursor pagination before oldest returned message
        oldest_id = j["messages"][0]["id"]
        st_prev, raw_prev, _ = self.req("GET", f"/api/rooms/{self.room['id']}/messages?limit=5&compact=1&before={oldest_id}")
        self.assertEqual(st_prev, 200)
        j_prev = json.loads(raw_prev)
        self.assertEqual(len(j_prev["messages"]), 5)
        self.assertTrue(set(m["id"] for m in j_prev["messages"]).isdisjoint(m["id"] for m in j["messages"]))

    def test_per_language_i18n_and_root_etag_headers(self):
        # Unpaired device still refused on /
        self.assertEqual(self.req("GET", "/", cookie=False)[0], 401)
        st, body, hdrs = self.req("GET", "/")
        self.assertEqual(st, 200)
        self.assertEqual(hdrs.get("X-SnapLab-App"), "1")
        ver = server.web_version()
        # each file is named by its own content (2026-12-15)
        self.assertIn(f"/assets/{server.asset_tag('i18n-ja.js')}/i18n-ja.js".encode(), body)
        # Root ETag 304
        st304, raw304, _ = self.req("GET", "/", extra_headers={"If-None-Match": hdrs["ETag"]})
        self.assertEqual(st304, 304)
        self.assertEqual(raw304, b"")
        # Single-language bundle is much smaller than full bundle and includes SNAPLAB_LANGS
        ja_st, ja_js, ja_hdrs = self.req("GET", f"/assets/{ver}/i18n-ja.js")
        self.assertEqual(ja_st, 200)
        self.assertIn("immutable", ja_hdrs.get("Cache-Control", ""))
        self.assertIn(b"window.SNAPLAB_LANGS =", ja_js)
        self.assertIn(b"window.SNAPLAB_I18N.ja =", ja_js)
        self.assertNotIn(b"window.SNAPLAB_I18N.ru =", ja_js)
        self.assertLess(len(ja_js), len(i18n.bundle()) * 0.5)
        # On-demand language script
        ru_st, ru_js, _ = self.req("GET", f"/assets/{ver}/lang-ru.js")
        self.assertEqual(ru_st, 200)
        self.assertIn(b"window.SNAPLAB_I18N.ru =", ru_js)

    def test_store_session_cache_invalidates_on_write_and_delete(self):
        sid = "s-abcdef12"
        self.app.store.save_session({"id": sid, "project": self.proj["id"], "status": "done", "title": "v1"})
        found = [s for s in self.app.store.sessions() if s["id"] == sid]
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["title"], "v1")
        self.app.store.save_session({"id": sid, "project": self.proj["id"], "status": "done", "title": "v2"})
        found2 = [s for s in self.app.store.sessions() if s["id"] == sid]
        self.assertEqual(found2[0]["title"], "v2")
        self.app.store.path("sessions", f"{sid}.json").unlink()
        self.assertEqual([s for s in self.app.store.sessions() if s["id"] == sid], [])


if __name__ == "__main__":
    unittest.main()


class AvatarCacheTest(SpeedRemoteHTTPTest):
    """2026-12-15: uploaded faces (~150 KB PNG each) were sent with no-store and fetched again on every screen."""

    def _upload(self):
        import base64
        import io
        from snaplab import avatars
        try:
            from PIL import Image
        except ImportError:
            raise unittest.SkipTest("Pillow is not installed")
        buf = io.BytesIO()
        Image.new("RGB", (512, 512), (200, 30, 40)).save(buf, "PNG")
        return avatars.save_upload(self.app.store, base64.b64encode(buf.getvalue()).decode())

    def test_upload_is_kept_and_revalidated(self):
        name = self._upload()
        status, body, hdrs = self.req("GET", f"/api/avatars/{name}")
        self.assertEqual(status, 200)
        self.assertIn("no-cache", hdrs["Cache-Control"])          # kept on the phone, asked again each load
        self.assertNotIn("no-store", hdrs["Cache-Control"])
        self.assertNotIn("max-age", hdrs["Cache-Control"])        # never shown without asking (revocation)
        status, body2, _ = self.req("GET", f"/api/avatars/{name}", extra_headers={"If-None-Match": hdrs["ETag"]})
        self.assertEqual((status, body2), (304, b""))

    def test_small_size_is_a_webp_thumbnail(self):
        name = self._upload()
        _, original, _ = self.req("GET", f"/api/avatars/{name}")
        status, small, hdrs = self.req("GET", f"/api/avatars/{name}?s=96")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs["Content-Type"].split(";")[0], "image/webp")
        self.assertLess(len(small), len(original))
        from PIL import Image
        import io
        self.assertEqual(Image.open(io.BytesIO(small)).size, (96, 96))
        self.assertTrue(self.app.store.path("avatars", "thumbs").is_dir())
        # an unknown size gets the original, never an error
        status, odd, _ = self.req("GET", f"/api/avatars/{name}?s=7")
        self.assertEqual((status, odd), (200, original))

    def test_unpaired_device_gets_no_face(self):
        name = self._upload()
        status, _, _ = self.req("GET", f"/api/avatars/{name}?s=96", cookie=False)
        self.assertIn(status, (401, 403))


class AssetAddressTest(SpeedRemoteHTTPTest):
    """2026-12-15: every script was named by one version of all of web/, so any update made the phone download all of
    them again (~290 KB, twice). Each is now named by its own content."""

    def test_page_names_each_file_by_its_content(self):
        import hashlib
        import re
        status, body, _ = self.req("GET", "/")
        self.assertEqual(status, 200)
        html = body.decode()
        self.assertNotIn("__SNAPLAB", html)
        app_tag = hashlib.sha256((server.WEB / "app.js").read_bytes()).hexdigest()[:12]
        self.assertIn(f"/assets/{app_tag}/app.js", html)
        css_tag = hashlib.sha256((server.WEB / "app.css").read_bytes()).hexdigest()[:12]
        self.assertIn(f"/assets/{css_tag}/app.css", html)
        lang = re.search(r"/assets/([0-9a-f]{12})/(i18n-[a-z_]+\.js)", html)
        self.assertEqual(lang.group(1), hashlib.sha256(i18n.bundle_for(lang.group(2)[5:-3])).hexdigest()[:12])
        self.assertIn(f'data-version="{server.web_version()}"', html)      # update.js still compares the whole version

    def test_kept_only_when_the_address_names_what_is_served(self):
        tag = server.asset_tag("app.js")
        for good in (tag, server.web_version()):
            status, _, hdrs = self.req("GET", f"/assets/{good}/app.js")
            self.assertEqual(status, 200)
            self.assertIn("immutable", hdrs.get("Cache-Control", ""))
        status, _, hdrs = self.req("GET", "/assets/000000000000/app.js")
        self.assertEqual(status, 200)
        self.assertNotIn("immutable", hdrs.get("Cache-Control", ""))
        lang_tag = server.asset_tag("i18n-ja.js")
        _, _, hdrs = self.req("GET", f"/assets/{lang_tag}/i18n-ja.js")
        self.assertIn("immutable", hdrs.get("Cache-Control", ""))

    def test_sw_and_public_shell_etag_304(self):
        for p in ("/sw.js", "/manifest.webmanifest", "/offline.html", "/offline.js"):
            st, body, hdrs = self.req("GET", p)
            self.assertEqual(st, 200, p)
            self.assertIn("no-cache", hdrs.get("Cache-Control", ""), p)
            self.assertTrue(hdrs.get("ETag"), p)
            self.assertTrue(body, p)
            st2, body2, _ = self.req("GET", p, extra_headers={"If-None-Match": hdrs["ETag"]})
            self.assertEqual((st2, body2), (304, b""), p)

    def test_bootstrap_304_carries_web_version_header(self):
        st, raw, hdrs = self.req("GET", "/api/bootstrap?sessions=10")
        self.assertEqual(st, 200)
        etag = hdrs.get("ETag")
        self.assertEqual(hdrs.get("X-SnapLab-Version"), server.web_version())
        self.assertEqual(json.loads(raw).get("web_version"), server.web_version())
        # Even if web_version changes while data is unchanged, bootstrap still returns 304 with the new header.
        orig = server.web_version
        try:
            server.web_version = lambda: "newver123456"
            st2, raw2, hdrs2 = self.req("GET", "/api/bootstrap?sessions=10", extra_headers={"If-None-Match": etag})
            self.assertEqual(st2, 304)
            self.assertEqual(raw2, b"")
            self.assertEqual(hdrs2.get("X-SnapLab-Version"), "newver123456")
        finally:
            server.web_version = orig

    def test_index_lazy_assets_and_script_order(self):
        st, body, _ = self.req("GET", "/")
        self.assertEqual(st, 200)
        html = body.decode()
        # teamwork.js is lazy-loaded via data-assets, not an eager <script src=...> tag
        self.assertNotIn('/teamwork.js"></script>', html)
        self.assertIn(f"/assets/{server.asset_tag('teamwork.js')}/teamwork.js", html)
        self.assertIn(f"/assets/{server.asset_tag('avatars.json')}/avatars.json", html)
        # app.js appears before spaces.js so app.js is not blocked waiting for spaces.js
        self.assertLess(html.index("/app.js"), html.index("/spaces.js"))
