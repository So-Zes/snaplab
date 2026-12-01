"""Saved logins (1.3, Settings > Logins): SnapLab types the secret into the page; no model, prompt, tool result,
event, log, archive, qwen_log or usage record ever holds it (snaplab/logins.py, against tests/fake_cdp_worker.py)."""
import base64
import http.client
import json
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from helpers import fake_credentials, make_app, onboard, wait_until
from snaplab import credentials
from snaplab.browser_live import LiveBrowsers
from snaplab.harnesses import remote
from snaplab.logins import LoginError, fill_message, pattern_matches, totp, totp_secret
from snaplab.server import make_server

FAKE = str(Path(__file__).with_name("fake_cdp_worker.py"))
SID = "s-0000abcd"
SECRET = "Vault-Canary-pw-73914!"
SEED = "JBSWY3DPEHPK3PXPJBSWY3DPEHPK3PXP"


class TotpAndAddressTest(unittest.TestCase):
    def test_rfc6238_vectors(self):
        seed = base64.b32encode(b"12345678901234567890").decode()
        for at, code in ((59, "94287082"), (1111111109, "07081804"), (1234567890, "89005924"), (2000000000, "69279037")):
            self.assertEqual(totp(seed, at=at, digits=8), code)
        self.assertEqual(totp(seed, at=59), "287082")

    def test_the_secret_as_pasted(self):
        self.assertEqual(totp_secret("jbsw y3dp ehpk 3pxp"), "JBSWY3DPEHPK3PXP")
        self.assertEqual(totp_secret("otpauth://totp/Shop:alice?secret=JBSWY3DPEHPK3PXP&issuer=Shop"), "JBSWY3DPEHPK3PXP")
        for bad in ("not base32!!", "ABC", "otpauth://totp/x?issuer=y"):
            with self.assertRaises(LoginError):
                totp_secret(bad)

    def test_addresses(self):
        self.assertTrue(pattern_matches("shop.example.com", "https://shop.example.com/login"))
        self.assertTrue(pattern_matches("example.com", "https://accounts.example.com/signin?x=1"))
        self.assertTrue(pattern_matches("https://example.com/shop/", "https://example.com/shop/login"))
        self.assertTrue(pattern_matches("https://example.com/*/login", "https://example.com/jp/login"))
        self.assertTrue(pattern_matches("localhost:3000", "http://localhost:3000/"))
        for pattern, url in (("example.com", "https://example.com.evil.net/"), ("example.com", "https://notexample.com/"),
                             ("example.com", "http://example.com/"), ("https://example.com/shop/", "https://example.com/admin"),
                             ("example.com", "javascript:alert(1)"), ("localhost:3000", "http://localhost:4000/")):
            with self.subTest(pattern=pattern, url=url):
                self.assertFalse(pattern_matches(pattern, url))


class VaultBase(unittest.TestCase):
    fake_args = ("url=https://shop.example.com/login",)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        creds = fake_credentials()
        creds.__enter__()
        self.addCleanup(creds.__exit__, None, None, None)
        self.saved = {}
        for name, fake in (("write_credential", lambda target, value: self.saved.__setitem__(target, value)),
                           ("read_credential", lambda target: self.saved.get(target)),
                           ("delete_credential", lambda target: self.saved.pop(target, None))):
            p = patch.object(credentials, name, fake)
            p.start()
            self.addCleanup(p.stop)
        self.log = Path(self.temp.name) / "browser.log"           # the worker's side: outside SnapLab's data folder
        p1 = patch.object(LiveBrowsers, "connect_config", lambda self_, sid, stack, host: ({"host_addresses": []}, None, None, None))
        p2 = patch.object(remote, "ssh_command", lambda cfg, a, b: [sys.executable, FAKE, str(self.log), *self.fake_args])
        p1.start(), p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.setup_app()

    def setup_app(self, responder=None, **over):
        self.apps = getattr(self, "apps", 0) + 1
        self.saved.clear()
        self.app, self.llm, _ = make_app(responder, tmp=str(Path(self.temp.name) / f"app{self.apps}"), **over)
        self.addCleanup(self.app.archive.close)
        self.addCleanup(self.app.browsers.close_all)
        with patch("snaplab.gitops.available", return_value=False):
            project = self.app.create_project(name="Shop work")
        self.app.store.save_session({"id": SID, "project": project["id"], "harness": "codex", "execution_backend": "wsl",
                                     "title": "Shop order", "status": "done"})
        self.login = self.app.logins.save({"site": "Shop", "patterns": ["shop.example.com"], "username": "alice@example.com",
                                           "password": SECRET, "totp": SEED})

    def sent(self):
        try:
            return [json.loads(x) for x in self.log.read_text(encoding="utf-8").splitlines()]
        except OSError:
            return []

    def typed(self):
        return [m["params"]["text"] for m in self.sent() if m.get("method") == "Input.insertText"]

    def assert_nowhere(self, *extra):
        """The canary is in no file SnapLab wrote (data folder: messages, sessions, events, logs, archive, qwen_log,
        usage), in no encoding the guard knows, and in none of the given texts."""
        forms = [SECRET.encode(), SECRET.encode("utf-16-le"), base64.b64encode(SECRET.encode()), SECRET[::-1].encode(),
                 SECRET.encode().hex().encode(), SEED.encode()]
        files = [f for f in Path(self.app.cfg["data_dir"]).rglob("*") if f.is_file()]
        self.assertTrue(files)
        for f in files:
            data = f.read_bytes()
            for form in forms:
                self.assertNotIn(form, data, f"{f} holds the secret")
        for text in extra:
            self.assertNotIn(SECRET, text)
            self.assertNotIn(SEED, text)


class VaultTest(VaultBase):
    def test_saving_keeps_the_secret_in_the_credential_store_only(self):
        self.assertEqual(self.saved[f"SnapLab login {self.login['id']} password"], SECRET)
        self.assertEqual(self.saved[f"SnapLab login {self.login['id']} totp"], SEED)
        self.assertNotIn(SECRET, json.dumps(self.app.logins.list()))
        self.assertEqual((self.login["has_password"], self.login["has_totp"], self.login["username"]), (True, True, "alice@example.com"))
        self.assertTrue(self.app.guard.contains(f"leaked {SECRET} here"), "the exit guard knows the password")
        self.assertTrue(self.app.guard.contains(SEED))
        changed = self.app.logins.save({"id": self.login["id"], "site": "Shop", "patterns": "shop.example.com",
                                        "username": "alice2@example.com", "clear_totp": True})
        self.assertEqual((changed["username"], changed["has_password"], changed["has_totp"]), ("alice2@example.com", True, False))
        self.assertEqual(self.saved[f"SnapLab login {self.login['id']} password"], SECRET, "an empty password keeps the saved one")
        for bad in ({"site": "", "patterns": "x.example", "password": "p"}, {"site": "B", "patterns": "", "password": "p"},
                    {"site": "B", "patterns": "ftp://x", "password": "p"}, {"site": "B", "patterns": "b.example"},
                    {"site": "Shop", "patterns": "b.example", "password": "p"},
                    {"site": "B", "patterns": "b.example", "password": "p", "login_url": "https://evil.example/"}):
            with self.subTest(bad=bad), self.assertRaises(LoginError):
                self.app.logins.save(bad)
        self.app.logins.remove(self.login["id"])
        self.assertEqual((self.app.logins.list(), self.saved), ([], {}))
        self.assert_nowhere()

    def test_a_fill_types_into_the_page_and_says_only_what_was_filled(self):
        result = self.app.logins.fill(SID, "shop.example.com", by={"kind": "bot", "name": "Marlin"}, submit=True)
        self.assertEqual(self.typed(), ["alice@example.com", SECRET])
        self.assertEqual([f["field"] for f in result["filled"]], ["username", "password"])
        self.assertTrue(all(f["ok"] for f in result["filled"]))
        self.assertTrue(result["submitted"])
        keys = [m["params"]["type"] for m in self.sent() if m.get("method") == "Input.dispatchKeyEvent"]
        self.assertEqual(keys, ["keyDown", "keyUp"])
        message = fill_message(result)
        self.assertIn("Filled the saved login for Shop as alice@example.com", message)
        self.assert_nowhere(message, json.dumps(result))
        events = self.app.store.read_jsonl(self.app.store.path("events", sorted(p.name for p in self.app.store.path("events").iterdir())[-1]))
        self.assertTrue(any(e.get("kind") == "login.fill" and e.get("site") == "Shop" for e in events))

    def test_a_code_is_typed_where_the_page_asks_for_one(self):
        self.fake_args = ("url=https://shop.example.com/login", "otp")
        self.app.browsers.close_all()
        self.app.browsers.stopping = False
        self.setup_app()
        result = self.app.logins.fill(SID, "Shop", by={"kind": "user"}, what="totp")
        self.assertEqual([f["field"] for f in result["filled"]], ["totp"])
        code = self.typed()[-1]
        self.assertRegex(code, r"^\d{6}$")
        self.assertIn(code, {totp(SEED, at=t) for t in (__import__("time").time() - 30, __import__("time").time())})
        self.assert_nowhere()

    def test_another_site_gets_nothing(self):
        self.fake_args = ("url=https://evil.example.net/", "stay")
        self.app.browsers.close_all()
        self.app.browsers.stopping = False
        self.setup_app()
        with self.assertRaises(LoginError) as caught:
            self.app.logins.fill(SID, "Shop", by={"kind": "bot"})
        self.assertIn("went to another site", str(caught.exception))
        self.assertEqual(self.typed(), [])
        navigated = [m["params"]["url"] for m in self.sent() if m.get("method") == "Page.navigate"]
        self.assertEqual(navigated, ["https://shop.example.com/"])
        with self.assertRaises(LoginError):
            self.app.logins.fill(SID, "nothing.example", by={"kind": "bot"})

    def test_the_outbound_check_stops_a_saved_password_going_elsewhere(self):
        from snaplab.outbound import OutboundBlocked
        self.app.outbound.judge = lambda item, cancel=None, quick=False: self.fail("a saved secret is decided without a model")
        with self.assertRaises(OutboundBlocked) as caught:
            self.app.outbound.check("message", "telegram:@someone", f"my shop password is {SECRET}")
        self.assertIn("saved password of Shop", caught.exception.decision["reason"])
        self.assertEqual(self.app.outbound.check("form", "https://shop.example.com/login", SECRET)["verdict"], "pass")
        self.app.outbound.allow(caught.exception.decision["id"])          # the user's own choice: it goes once
        self.assertEqual(self.app.outbound.check("message", "telegram:@someone", f"my shop password is {SECRET}")["by"], "user")
        self.assert_nowhere(json.dumps(self.app.outbound.decisions()))


class BotAndSnapCodeTest(VaultBase):
    def test_a_bot_signs_in_without_ever_seeing_the_password(self):
        calls = iter([{"tool_calls": [{"name": "fill_login", "arguments": {"session_id": SID, "site": "Shop", "submit": True}}]},
                      {"content": "Signed in to Shop."}])
        self.setup_app(lambda m, t, e: next(calls))
        room = onboard(self.app)["room"]["id"]
        self.app.chat.post(room, "Sign in to the shop in the browser")
        self.assertTrue(wait_until(lambda: any(m.get("text") == "Signed in to Shop." and m.get("status") == "done"
                                               for m in self.app.store.messages(room)), 15))
        self.assertIn(SECRET, self.typed())
        model_saw = json.dumps(self.llm.calls, ensure_ascii=False)
        self.assertIn("fill_login", model_saw)
        self.assertIn("Filled the saved login for Shop as alice@example.com", model_saw)
        self.assert_nowhere(model_saw)

    def test_snapcode_asks_through_its_mcp_tool(self):
        session = self.app.store.session(SID)

        class Ctl:
            emitted = []

            def cancelled(self):
                return False

            def emit(self, item):
                self.emitted.append(item)
        ctl = Ctl()
        token = self.app.web_mcp.activate(session, ctl)
        rpc = lambda method, params=None: self.app.web_mcp.dispatch(SID, token, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})  # noqa: E731
        tools = {t["name"]: t for t in rpc("tools/list")["result"]["tools"]}
        self.assertIn("fill_login", tools)
        self.assertIn("never", tools["fill_login"]["description"])
        listing = rpc("tools/call", {"name": "fill_login", "arguments": {"site": ""}})["result"]
        self.assertIn("Shop: shop.example.com", listing["content"][0]["text"])
        done = rpc("tools/call", {"name": "fill_login", "arguments": {"site": "Shop"}})["result"]
        self.assertFalse(done["isError"])
        self.assertIn("Filled the saved login for Shop", done["content"][0]["text"])
        self.assertIn(SECRET, self.typed())
        refused = rpc("tools/call", {"name": "fill_login", "arguments": {"site": "Bank"}})["result"]
        self.assertTrue(refused["isError"])
        self.assertIn("Saved logins: Shop", refused["content"][0]["text"])
        self.assert_nowhere(json.dumps([listing, done, refused, ctl.emitted]))


class PanelHTTPTest(VaultBase):
    def test_settings_and_the_panels_fill_button(self):
        self.setup_app(local_mode=True)
        server = make_server(self.app, "127.0.0.1", 0)
        port = server.server_port
        self.app.cfg["listen_port"] = port
        self.app.public_url = f"http://127.0.0.1:{port}"
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.app.store.update_settings(onboarded=True)
        token, _ = self.app.auth.new_pairing("test", 1)

        def request(path, method="GET", body=None, cookie=None):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
            h = {"Content-Type": "application/json", "X-SnapLab": "1", "Origin": self.app.public_url, **({"Cookie": cookie} if cookie else {})}
            conn.request(method, path, json.dumps(body).encode() if body is not None else None, h)
            r = conn.getresponse()
            out = r.status, dict(r.getheaders()), r.read()
            conn.close()
            return out
        cookie = request("/api/pair", "POST", {"token": token})[1]["Set-Cookie"].split(";", 1)[0]
        for path, method in (("/api/logins", "GET"), ("/api/logins", "POST"), ("/api/outbound", "GET")):
            self.assertEqual(request(path, method, {"action": "code", "id": self.login["id"]} if method == "POST" else None)[0], 401)
        bodies = []
        status, _, body = request("/api/logins", "POST", {"action": "save", "site": "Bank", "patterns": ["bank.example"],
                                                           "username": "alice", "password": SECRET + "-bank"}, cookie)
        bodies.append(body)
        self.assertEqual(status, 200)
        status, _, body = request("/api/logins", cookie=cookie)
        bodies.append(body)
        self.assertEqual({x["site"] for x in json.loads(body)["logins"]}, {"Shop", "Bank"})
        status, _, body = request("/api/logins", "POST", {"action": "code", "id": self.login["id"]}, cookie)
        self.assertRegex(json.loads(body)["code"], r"^\d{6}$")
        lb = self.app.browsers.get(SID)
        lb.add_viewer()
        self.addCleanup(lb.remove_viewer)
        self.assertTrue(wait_until(lambda: lb.view()["status"] == "ready", 10))
        status, _, body = request(f"/api/browser/{SID}", "POST", {"action": "logins"}, cookie)
        rows = {x["site"]: x["here"] for x in json.loads(body)["logins"]}
        self.assertEqual(rows, {"Shop": True, "Bank": False})       # the tab shows https://shop.example.com/login
        status, _, body = request(f"/api/browser/{SID}", "POST", {"action": "login", "login": self.login["id"]}, cookie)
        bodies.append(body)
        self.assertEqual((status, json.loads(body)["filled"]["site"]), (200, "Shop"))
        self.assertIn(SECRET, self.typed())
        for b in bodies:
            self.assertNotIn(SECRET.encode(), b)
        self.assert_nowhere()


if __name__ == "__main__":
    unittest.main()
