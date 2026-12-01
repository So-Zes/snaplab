"""1.3 routes for triggers, goals and suggestions, and the webhook address, through the real web server."""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import patch

from helpers import OWNER, make_app, onboard

from snaplab import server
from test_server import free_port


class AutoHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cred = patch("snaplab.credentials.read_credential", return_value=None)     # never this PC's credential store
        cls.cred.start()
        cls.app, cls.llm, _ = make_app(lambda m, t, e: {"content": "Plan drafted."})
        onboard(cls.app)
        cls.app.triggers.start(loop=False)
        cls.port = free_port()
        cls.app.public_url = f"http://127.0.0.1:{cls.port}"
        cls.srv = server.make_server(cls.app, "127.0.0.1", cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        token, _ = cls.app.auth.new_pairing("test phone")
        cls.cookie = None
        r = cls.req("POST", "/api/pair", {"token": token}, cookie=False)
        cls.cookie = r[2].get("Set-Cookie", "").split(";")[0]
        cls.lead = cls.app.store.orchestrator()

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.cred.stop()

    @classmethod
    def req(cls, method, path, body=None, *, user=OWNER, cookie=True, xhdr=True, raw=None, ctype="application/json"):
        headers = {}
        if user:
            headers["Tailscale-User-Login"] = user
        if cookie and cls.cookie:
            headers["Cookie"] = cls.cookie
        data = raw
        if body is not None:
            data = json.dumps(body).encode()
        if data is not None:
            headers["Content-Type"] = ctype
            if xhdr:
                headers["X-SnapLab"] = "1"
        rq = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(rq, timeout=10) as r:
                return r.status, json.loads(r.read() or b"{}"), dict(r.headers)
        except urllib.error.HTTPError as e:
            raw = e.read()
            try:
                return e.code, json.loads(raw), dict(e.headers)
            except ValueError:
                return e.code, {"raw": raw.decode("utf-8", "replace")}, dict(e.headers)

    def test_bootstrap_carries_the_new_parts(self):
        st, j, _ = self.req("GET", "/api/bootstrap")
        self.assertEqual(st, 200)
        auto = j["auto"]
        self.assertEqual(auto["suggest_dial"], "fewer")
        self.assertTrue(auto["notify_changes"])
        self.assertEqual({k["kind"] for k in auto["trigger_kinds"]} >= {"web", "rss", "webhook", "files", "mcp", "github"}, True)
        self.assertIn("goals", auto)
        self.assertIn("next_steps", auto)

    def test_triggers_crud_and_the_webhook(self):
        st, j, _ = self.req("POST", "/api/triggers", {"title": "Deploys", "prompt": "Tell me what was deployed.", "source": {"kind": "webhook"}})
        self.assertEqual(st, 200, j)
        t = j["trigger"]
        self.assertTrue(t["hook_path"].startswith("/hook/"))
        self.assertEqual(t["bot"], self.lead["id"], "the lead bot unless another is chosen")
        # another program calls the address: no device cookie, no X-SnapLab header, any content type
        st, out, _ = self.req("POST", t["hook_path"], raw=b'{"service": "web", "status": "ok"}', cookie=False, xhdr=False)
        self.assertEqual(st, 200, out)
        self.assertTrue(out["fired"])
        room = self.app.store.dm_room(self.lead["id"])
        self.assertTrue(any(m.get("trigger") == t["id"] for m in self.app.store.messages(room["id"])))
        # a stranger outside the tailnet owner check is refused; a wrong address is not found
        self.assertEqual(self.req("POST", t["hook_path"], raw=b"x", cookie=False, user=None)[0], 403)
        self.assertEqual(self.req("POST", "/hook/" + "A" * 32, raw=b"x", cookie=False)[0], 404)
        self.assertEqual(self.req("GET", t["hook_path"], cookie=False)[0], 401, "only POST wakes a trigger")
        # list, update, pause, check, delete
        st, j, _ = self.req("GET", "/api/triggers")
        self.assertIn(t["id"], [x["id"] for x in j["triggers"]])
        st, j, _ = self.req("POST", f"/api/triggers/{t['id']}", {"action": "update", "title": "Deploys to prod"})
        self.assertEqual(j["trigger"]["title"], "Deploys to prod")
        st, j, _ = self.req("POST", f"/api/triggers/{t['id']}", {"action": "pause"})
        self.assertEqual(j["trigger"]["status"], "paused")
        st, out, _ = self.req("POST", t["hook_path"], raw=b"x", cookie=False, xhdr=False)
        self.assertEqual(out, {"ok": True, "fired": False, "paused": True})
        st, j, _ = self.req("GET", f"/api/triggers/{t['id']}/events")
        self.assertTrue(j["events"][0]["fired"])
        st, j, _ = self.req("POST", f"/api/triggers/{t['id']}", {"action": "delete"})
        self.assertIsNone(j["trigger"])
        self.assertEqual(self.req("POST", t["hook_path"], raw=b"x", cookie=False, xhdr=False)[0], 404)
        st, j, _ = self.req("POST", "/api/triggers", {"title": "x", "prompt": "p", "source": {"kind": "web", "url": "nope"}})
        self.assertEqual(st, 400)

    def test_hook_during_a_deploy_hold(self):
        st, j, _ = self.req("POST", "/api/triggers", {"title": "Held", "prompt": "p", "source": {"kind": "webhook"}})
        path = j["trigger"]["hook_path"]
        marker = Path(self.app.cfg["data_dir"]) / "deploy.json"
        marker.write_text(json.dumps({"hold": True, "written": time.time()}), encoding="utf-8")
        try:
            st, out, _ = self.req("POST", path, raw=b"during the hold", cookie=False, xhdr=False)
            self.assertEqual(out, {"ok": True, "fired": False, "queued": True})
        finally:
            marker.unlink()
        self.assertEqual(self.app.triggers.flush_pending(), 1)

    def test_goals_routes(self):
        st, j, _ = self.req("POST", "/api/goals", {"title": "Ship the app", "due": "2027-01-31"})
        self.assertEqual(st, 200, j)
        g = j["goal"]
        self.assertEqual(g["bot_name"], self.lead["name"])
        st, j, _ = self.req("POST", f"/api/goals/{g['id']}", {"action": "update", "steps": [{"text": "Listing"}, {"text": "Submit"}],
                                                               "checkin": {"kind": "weekly", "time": "09:00", "days": ["mon"]}})
        self.assertEqual(j["goal"]["steps_total"], 2)
        self.assertEqual(j["goal"]["checkin_when"], "on Mon at 09:00")
        st, j, _ = self.req("POST", f"/api/goals/{g['id']}", {"action": "step", "index": 1, "done": True})
        self.assertEqual(j["goal"]["progress_pct"], 50)
        st, j, _ = self.req("GET", f"/api/goals/{g['id']}")
        self.assertEqual(j["goal"]["next"]["text"], "Submit")
        st, j, _ = self.req("GET", "/api/goals")
        self.assertEqual(j["next_steps"][0]["step"]["text"], "Submit")
        st, j, _ = self.req("POST", f"/api/goals/{g['id']}", {"action": "ask"})
        self.assertEqual(j["room"], self.app.store.dm_room(self.lead["id"])["id"])
        self.assertIn("Ship the app", j["message"]["text"])
        self.assertEqual(self.req("POST", f"/api/goals/{g['id']}", {"action": "step", "index": "x"})[0], 400)
        st, j, _ = self.req("POST", f"/api/goals/{g['id']}", {"action": "delete"})
        self.assertIsNone(j["goal"])
        self.assertEqual(self.req("GET", f"/api/goals/{g['id']}")[0], 404)

    def test_suggestions_and_settings_routes(self):
        st, j, _ = self.req("POST", "/api/suggestions", {"action": "dial", "dial": "normal"})
        self.assertEqual(j["dial"], "normal")
        st, j, _ = self.req("POST", "/api/suggestions", {"action": "dial", "dial": "off", "bot": self.lead["id"]})
        self.assertEqual(self.app.store.bot(self.lead["id"])["suggest_dial"], "off")
        self.req("POST", "/api/suggestions", {"action": "dial", "dial": "default", "bot": self.lead["id"]})
        card = self.app.suggestions.add(self.lead, title="Tidy", text="Want me to tidy your notes?", request="Please tidy my notes.")
        st, j, _ = self.req("GET", "/api/suggestions")
        self.assertEqual(j["suggestions"][0]["id"], card["id"])
        st, j, _ = self.req("POST", "/api/suggestions", {"action": "dismiss", "id": card["id"]})
        self.assertEqual(j["suggestion"]["status"], "dismissed")
        self.assertEqual(self.req("POST", "/api/suggestions", {"action": "accept", "id": card["id"]})[0], 400)
        st, j, _ = self.req("POST", "/api/auto/settings", {"notify_changes": False})
        self.assertFalse(j["notify_changes"])
        self.req("POST", "/api/auto/settings", {"notify_changes": True})
        task = self.app.tasks.create(bot_id=self.lead["id"], title="Rates", prompt="p", schedule={"kind": "daily", "time": "07:00"})
        st, j, _ = self.req("POST", f"/api/tasks/{task['id']}/options", {"only_changes": True})
        self.assertTrue(j["task"]["only_changes"])
        self.assertEqual(self.req("POST", "/api/nothing/here", {})[0], 404)

    def test_the_ui_file_is_served_and_loaded(self):
        html = urllib.request.urlopen(urllib.request.Request(f"http://127.0.0.1:{self.port}/", headers={
            "Tailscale-User-Login": OWNER, "Cookie": self.cookie}), timeout=10).read().decode()
        self.assertIn("/auto.js", html)
        version = server.web_version()
        rq = urllib.request.Request(f"http://127.0.0.1:{self.port}/assets/{version}/auto.js", headers={
            "Tailscale-User-Login": OWNER, "Cookie": self.cookie})
        with urllib.request.urlopen(rq, timeout=10) as r:
            self.assertIn(b"SnapLabUI", r.read())
            self.assertIn("immutable", r.headers.get("Cache-Control"))


if __name__ == "__main__":
    unittest.main()
