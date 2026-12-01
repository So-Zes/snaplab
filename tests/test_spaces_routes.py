"""Spaces (1.3): HTTP routes, phone widget links, the bot tools and a space asking its bot."""
import io
import json
import tempfile
import unittest

from helpers import OWNER, make_app, onboard, wait_until

from snaplab import server
from snaplab.tools import Toolbox


class RouteBase(unittest.TestCase):
    @classmethod
    def req(cls, method, path, body=None, *, user=OWNER, cookie=True, xhdr=True, origin=None, extra=None):
        headers = {"Host": "test.local", "Connection": "close"}
        if user:
            headers["Tailscale-User-Login"] = user
        if cookie and cls.cookie:
            headers["Cookie"] = cls.cookie
        if origin:
            headers["Origin"] = origin
        data = json.dumps(body).encode() if body is not None else b""
        if body is not None:
            headers.update({"Content-Type": "application/json", "Content-Length": str(len(data))})
            if xhdr:
                headers["X-SnapLab"] = "1"
        headers.update(extra or {})
        raw_req = (f"{method} {path} HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in headers.items()) + "\r\n").encode() + data

        class Connection:
            output = bytearray()

            def makefile(self, *args):
                return io.BytesIO(raw_req)

            def sendall(self, raw):
                self.output.extend(raw)

        conn = Connection()
        type("H", (server.Handler,), {"app": cls.app})(conn, ("127.0.0.1", 1), None)
        head, raw = bytes(conn.output).split(b"\r\n\r\n", 1)
        lines = head.decode().split("\r\n")
        return int(lines[0].split()[1]), raw, dict(line.split(": ", 1) for line in lines[1:])

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.app, cls.llm, _ = make_app(tmp=cls.tmp.name)
        cls.addClassCleanup(cls.app.archive.close)
        cls.app.public_url = "http://test.local"
        token, _ = cls.app.auth.new_pairing("test")
        cls.cookie = None
        cls.cookie = cls.req("POST", "/api/pair", {"token": token}, cookie=False)[2]["Set-Cookie"].split(";")[0]
        onboard(cls.app)
        cls.lead = cls.app.store.bots()[0]

    def j(self, method, path, body=None, **kw):
        status, raw, headers = self.req(method, path, body, **kw)
        return status, json.loads(raw or b"{}"), headers


class SpaceRoutesTest(RouteBase):
    def test_list_create_change_and_delete(self):
        status, body, _ = self.j("POST", "/api/spaces", {"template": "tracker", "name": "Trip"})
        self.assertEqual(status, 200)
        sid = body["space"]["id"]
        self.assertEqual(body["space"]["bot"], self.lead["id"])        # the lead bot answers its questions
        status, body, _ = self.j("GET", "/api/spaces")
        self.assertIn(sid, [s["id"] for s in body["spaces"]])
        self.assertEqual({t["id"] for t in body["templates"]}, {"tracker", "planner", "board"})
        self.assertIn(sid, [s["id"] for s in self.app.bootstrap()["spaces"]])
        status, body, _ = self.j("POST", f"/api/spaces/{sid}/data", {"ops": [{"op": "append", "path": "entries", "value": {"id": "a", "amount": 500}}]})
        self.assertEqual((status, body["rev"], body["data"]["entries"][0]["amount"]), (200, 2, 500))
        self.assertEqual(self.j("POST", f"/api/spaces/{sid}/data", {"set": {"x": 1}, "base_rev": 1})[0], 409)
        self.assertEqual(self.j("POST", f"/api/spaces/{sid}/data", {"ops": [{"op": "nope"}]})[0], 400)
        self.assertEqual(self.j("POST", f"/api/spaces/{sid}/card", {"card": {"type": "pie"}})[0], 400)
        status, body, _ = self.j("POST", f"/api/spaces/{sid}", {"pin_home": True, "name": "Trip 2027"})
        self.assertEqual((body["space"]["name"], body["space"]["pins"]["home"]), ("Trip 2027", True))
        self.assertEqual(body["space"]["card"]["value"], 50)                  # 500 of the 1000 goal
        status, body, _ = self.j("GET", f"/api/spaces/{sid}")
        self.assertEqual([v["version"] for v in body["versions"]], [1])
        self.assertEqual(self.j("POST", f"/api/spaces/{sid}/restore", {"data_rev": 1})[0], 404)    # nothing was set aside yet
        self.assertEqual(self.req("POST", f"/api/spaces/{sid}/delete", {}, origin="https://evil.example")[0], 403)
        self.assertEqual(self.req("POST", f"/api/spaces/{sid}/delete", {}, xhdr=False)[0], 403)
        self.assertEqual(self.j("POST", f"/api/spaces/{sid}/delete", {})[0], 200)
        self.assertEqual(self.j("GET", f"/api/spaces/{sid}")[0], 404)
        self.assertEqual(self.j("GET", "/api/spaces/sp-zzzz")[0], 404)

    def test_the_app_document_is_sandboxed_and_only_for_a_frame(self):
        sid = self.app.spaces.create(name="Board", by="you", template="board")["id"]
        path = f"/spaces/{sid}/frame?v=1&theme=dark&lang=ja"
        self.assertEqual(self.req("GET", path, cookie=False)[0], 401)          # a paired device only
        self.assertEqual(self.req("GET", path, user=None)[0], 403)
        self.assertEqual(self.req("GET", path, extra={"Sec-Fetch-Dest": "document"})[0], 403)
        status, raw, headers = self.req("GET", path, extra={"Sec-Fetch-Dest": "iframe"})
        self.assertEqual(status, 200)
        csp = headers["Content-Security-Policy"]
        self.assertTrue(csp.startswith("sandbox allow-scripts"))
        self.assertNotIn("allow-same-origin", csp)
        self.assertIn("connect-src https:", csp)            # network on by default (the owner, 2026-12-01)
        self.assertNotIn("connect-src 'none'", csp)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.app.cfg["spaces"] = {"web": False}                # config can still turn it off
        try:
            csp = self.req("GET", path, extra={"Sec-Fetch-Dest": "iframe"})[2]["Content-Security-Policy"]
            self.assertIn("connect-src 'none'", csp)
            self.assertNotIn("allow-same-origin", csp)
        finally:
            self.app.cfg["spaces"] = {"web": True}
        self.assertIn(b"window.__snaplabSpace=", raw)
        self.assertIn(b'"lang":"ja"', raw.replace(b" ", b""))


class WidgetRoutesTest(RouteBase):
    def test_a_widget_link_reads_one_card_without_a_cookie_and_can_be_revoked(self):
        sid = self.app.spaces.create(name="Trip", by="you", template="tracker")["id"]
        status, made, _ = self.j("POST", "/api/widgets", {"kind": "space", "target": sid, "platform": "iphone"})
        self.assertEqual(status, 200)
        url = made["url"]
        self.assertRegex(url, r"^http://test\.local/widget/[A-Za-z0-9_-]{43}\.json$")
        token = url.rsplit("/", 1)[1][:-5]
        self.assertIn(url, made["script"])
        self.assertNotIn("__SNAPLAB_", made["script"])
        self.assertNotIn(token, self.app.store.path("widgets.json").read_text(encoding="utf-8"))   # only its digest is kept
        self.assertNotIn("digest", json.dumps(self.j("GET", "/api/widgets")[1]))
        path = f"/widget/{token}.json"
        status, body, headers = self.j("GET", path, cookie=False)
        self.assertEqual(status, 200)
        self.assertEqual(headers["Cache-Control"], "no-store")
        self.assertEqual((body["kind"], body["card"]["type"], body["flat"]["value"]), ("space", "progress", "0%"))
        self.assertEqual(body["open_url"], f"http://test.local/#/space/{sid}")
        self.assertEqual(self.req("GET", path, cookie=False, user=None)[0], 403)     # still the tailnet owner only
        self.assertEqual(self.req("GET", path, cookie=False, user="stranger@example.com")[0], 403)
        self.assertEqual(self.j("GET", "/widget/" + "A" * 43 + ".json", cookie=False)[0], 404)
        self.assertEqual(self.j("POST", path, {})[0], 404)                          # read only
        self.app.log(f"GET {path} 200")
        self.assertNotIn(token, self.app.log_path.read_text(encoding="utf-8"))
        wid = made["widget"]["id"]
        self.assertEqual(self.j("POST", f"/api/widgets/{wid}/revoke", {})[0], 200)
        self.assertEqual(self.j("GET", path, cookie=False)[0], 404)

    def test_dashboard_cards_and_a_deleted_space(self):
        self.app.update_dashboard("upsert", [{"id": "chores", "type": "list", "title": "Chores", "items": [{"text": "Bins", "done": False}]}], None, by="Marlin")
        made = self.j("POST", "/api/widgets", {"kind": "card", "target": "chores"})[1]
        body = self.j("GET", "/widget/" + made["url"].rsplit("/", 1)[1], cookie=False)[1]
        self.assertEqual((body["kind"], body["flat"]["lines"], body["open_url"]), ("card", "○ Bins", "http://test.local/#/dashboard"))
        self.assertEqual(self.j("POST", "/api/widgets", {"kind": "card", "target": "nothing"})[0], 404)
        sid = self.app.spaces.create(name="Gone", by="you", template="planner")["id"]
        made = self.j("POST", "/api/widgets", {"kind": "space", "target": sid})[1]
        self.app.spaces.delete(sid, by="you")
        self.assertEqual(self.j("GET", "/widget/" + made["url"].rsplit("/", 1)[1], cookie=False)[0], 404)
        self.assertNotIn(sid, [w["target"] for w in self.app.widgets.list()])

    def test_no_phone_address_no_widget(self):
        sid = self.app.spaces.create(name="Here", by="you", template="tracker")["id"]
        old, self.app.public_url = self.app.public_url, ""
        try:
            status, body, _ = self.j("POST", "/api/widgets", {"kind": "space", "target": sid})
            self.assertEqual(status, 400)
            self.assertIn("phone access", body["error"])
        finally:
            self.app.public_url = old


class AskAndToolsTest(RouteBase):
    def test_a_space_asks_its_bot_in_its_chat(self):
        sid = self.app.spaces.create(name="Trip", by="Marlin", bot=self.lead["id"], template="tracker")["id"]
        status, body, _ = self.j("POST", f"/api/spaces/{sid}/ask", {"text": "Any tip?"})
        self.assertEqual(status, 200)
        room = self.app.store.dm_room(self.lead["id"])
        self.assertEqual(body["room"], room["id"])
        msg = next(m for m in self.app.store.messages(room["id"], 20) if m.get("id") == body["message"])
        self.assertEqual(msg["text"], f'[Space "Trip" ({sid})] Any tip?')
        self.assertEqual(msg["space"], sid)
        self.assertTrue(wait_until(lambda: any(m.get("role") == "bot" and m.get("status") == "done"
                                               for m in self.app.store.messages(room["id"], 20)), 10))
        self.assertEqual(self.j("POST", f"/api/spaces/{sid}/ask", {"text": " "})[0], 400)

    def test_bot_tools_build_change_restore_and_delete(self):
        room = self.app.store.dm_room(self.lead["id"])
        box = Toolbox(self.app, self.lead, room=room)
        names = {t["function"]["name"] for t in box.schemas()}
        self.assertTrue({"list_spaces", "read_space", "create_space", "update_space", "delete_space"} <= names)
        res = box("create_space", {"name": "Renovation", "template": "board", "pin": ["dashboard"]}, "c1")
        sid = json.loads(res.content.split(" The user")[0])["space"]
        meta = self.app.spaces.need(sid)
        self.assertEqual((meta["bot"], meta["pins"]["dashboard"]), (self.lead["id"], True))
        res = box("update_space", {"space": "Renovation", "ops": [{"op": "append", "path": "cards", "value": {"id": "c", "title": "Tiles", "col": "todo"}}]}, "c2")
        self.assertIn("data saved", res.content)
        self.assertEqual(len(self.app.spaces.data_history(sid)), 1)          # the bot's change can be undone
        res = box("update_space", {"space": sid, "files": {"index.html": "<h1>New</h1>"}, "note": "simpler"}, "c3")
        self.assertIn("version 2", res.content)
        self.assertEqual(self.app.spaces.files(sid)["app.js"][:2], "/*")   # other files stay
        res = box("update_space", {"space": sid, "card": {"type": "stat", "value": "{{count:cards}}", "unit": "cards"}}, "c4")
        self.assertEqual(self.app.spaces.view(self.app.spaces.need(sid))["card"]["value"], "1")
        res = box("update_space", {"space": sid, "restore_version": 1}, "c5")
        self.assertIn("restored version 1", res.content)
        res = box("update_space", {"space": sid, "card": {"type": "pie"}}, "c6")
        self.assertTrue(res.content.startswith("Error:"))
        self.assertIn("window.space", box("read_space", {"guide": True}, "c7").content)
        self.assertIn("index.html", json.loads(box("read_space", {"template": "planner"}, "c8").content)["files"])
        read = json.loads(box("read_space", {"space": sid, "files": True}, "c9").content)
        self.assertIn("<html", read["files"]["index.html"])
        self.assertEqual(read["data"]["cards"][0]["title"], "Tiles")
        self.assertIn(sid, box("list_spaces", {}, "c10").content)
        self.assertIn('"deleted"', box("delete_space", {"space": sid}, "c11").content)
        self.assertTrue(box("read_space", {"space": sid}, "c12").content.startswith("Error:"))


if __name__ == "__main__":
    unittest.main()
