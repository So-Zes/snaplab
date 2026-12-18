"""The Skills, People and Team work screens over HTTP (server.py -> teamwork_api.py) and the page script teamwork.js.
The server runs in this process on a port from 18540-18549 (never the production ports)."""
import json
import socket
import threading
import unittest
import urllib.error
import urllib.request

from helpers import OWNER, make_app, onboard

from snaplab import server


def free_port() -> int:
    for port in range(18540, 18550):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise unittest.SkipTest("no free port in 18540-18549")


class TeamworkServerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, _, _ = make_app(lambda m, t, e: {"content": "On it."})
        cls.lead = onboard(cls.app)["bot"]
        cls.wi = cls.app.create_bot(name="Wi", role="research")
        cls.port = free_port()
        cls.app.public_url = f"http://127.0.0.1:{cls.port}"
        cls.srv = server.make_server(cls.app, "127.0.0.1", cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        token, _ = cls.app.auth.new_pairing("test phone")
        cls.cookie = None
        cls.cookie = cls.req("POST", "/api/pair", {"token": token}, cookie=False)[2].get("Set-Cookie", "").split(";")[0]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.app.archive.close()

    @classmethod
    def req(cls, method, path, body=None, *, cookie=True):
        headers = {"Tailscale-User-Login": OWNER}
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

    def test_the_page_loads_teamwork_js(self):
        status, page, _ = self.req("GET", "/")
        self.assertEqual(status, 200)
        version = server.asset_tag("teamwork.js")              # each file is named by its content (2026-12-15)
        self.assertIn(f"/assets/{version}/teamwork.js".encode(), page)
        status, js, headers = self.req("GET", f"/assets/{version}/teamwork.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", headers.get("Content-Type", ""))
        self.assertIn(b"window.snapExt", js)
        self.assertEqual(self.req("GET", "/teamwork.js", cookie=False)[0], 401)       # a paired device only

    def test_skills_people_and_handoff_over_http(self):
        self.assertEqual(self.req("GET", "/api/skills", cookie=False)[0], 401)
        status, _, _ = self.req("POST", "/api/skills", {"action": "save", "name": "trip-plan",
                                                        "text": "---\nname: trip-plan\ndescription: Plan trips.\n---\nSteps."})
        self.assertEqual(status, 200)
        view = json.loads(self.req("GET", "/api/skills")[1])
        self.assertEqual([s["name"] for s in view["skills"]], ["trip-plan"])
        self.assertEqual(json.loads(self.req("GET", "/api/skills/trip-plan")[1])["skill"]["body"], "Steps.")
        self.assertEqual(self.req("POST", "/api/skills", {"action": "save", "name": "bad", "text": "no front matter"})[0], 400)
        made = json.loads(self.req("POST", "/api/people", {"action": "create", "name": "Ana", "relationship": "sister"})[1])
        pid = made["person"]["id"]
        self.assertEqual(json.loads(self.req("GET", f"/api/people/{pid}")[1])["person"]["name"], "Ana")
        self.assertEqual(self.req("GET", "/api/people/pe-ffffffff")[0], 404)
        t = self.app.tasks.create(bot_id=self.lead["id"], title="News", prompt="Collect", schedule={"kind": "daily", "time": "08:00"})
        status, raw, _ = self.req("POST", "/api/teamwork/handoff", {"item": "task:" + t["id"], "to": self.wi["id"], "note": "Yours"})
        self.assertEqual(status, 200, raw)
        self.assertEqual(self.app.tasks.get(t["id"])["bot"], self.wi["id"])
        now = json.loads(self.req("GET", f"/api/teamwork/now/{self.wi['id']}")[1])["now"]
        self.assertEqual(now["now"]["tasks"][0]["title"], "News")
        overview = json.loads(self.req("GET", "/api/teamwork")[1])
        self.assertEqual(overview["recent_handoffs"][0]["to"], self.wi["id"])
        self.assertEqual(self.req("POST", "/api/teamwork/handoff", {"item": "task:t-ffffffff", "to": "Wi"})[0], 404)


if __name__ == "__main__":
    unittest.main()
