"""Connectors, part 4: what bots do with connections. The Connect card (request_connection) and the wake-up with
"connected", bots registering MCP servers they built (mcp_server, call_mcp_tool), the compact note in the bot's
instructions, and the HTTP routes with the sign-in callback page."""
import json
import shutil
import socket
import sys
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from unittest.mock import patch

from helpers import OWNER
from fake_connectors import AppMixin, FakeOAuthMCP, follow_authorize
from snaplab import connector_tools, connectors, mcp_admin, server
from snaplab.plugins import PluginContext
from snaplab.tools import Toolbox

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "stdio_mcp.py"


class CardTest(AppMixin, unittest.TestCase):
    def setUp(self):
        self.make_app()
        self.svc = self.fake(FakeOAuthMCP)
        self.room, self.bot = self.onboarded["room"], self.onboarded["bot"]
        self.woken = []
        p = patch.object(self.app.chat, "_enqueue", side_effect=lambda *a, **k: self.woken.append(a))
        p.start()
        self.addCleanup(p.stop)

    def ctx(self):
        return PluginContext(app=self.app, bot=self.bot, room=self.room, session=None, folder=None, lang="en", read_web=False)

    def test_card_sign_in_wakes_the_bot_with_its_new_tools(self):
        out = json.loads(connector_tools.request_connection(self.ctx(), self.svc.url, "to read the team notes"))
        self.assertTrue(out["card_shown"])
        card = next(m for m in self.app.store.messages(self.room["id"]) if m.get("connector_card"))
        self.assertEqual(card["connector_card"]["state"], "open")
        self.assertEqual(card["connector_card"]["bot"], self.bot["id"])
        self.assertEqual(card["key"], "connectors.card.asked")
        # The user presses Connect on the card (the same route the phone uses).
        started = connectors.api_post(self.app, {"action": "connect", "service": self.svc.url, "url": self.svc.url,
                                                 "room": self.room["id"], "card": card["id"]})
        self.assertIn("url", started)
        mid = next(m for m in self.app.store.messages(self.room["id"]) if m["id"] == card["id"])
        self.assertEqual(mid["connector_card"]["state"], "signing_in")
        ok, label = connectors.callback(self.app, urllib.parse.urlsplit(follow_authorize(started["url"])["location"]).query)
        self.assertTrue(ok, label)
        msgs = self.app.store.messages(self.room["id"])
        card = next(m for m in msgs if m["id"] == card["id"])
        self.assertEqual(card["connector_card"]["state"], "connected")
        self.assertEqual(card["connector_card"]["account"], "sam@example.com")
        done = msgs[-1]
        self.assertEqual(done["key"], "connectors.card.done")
        self.assertIn("connected", done["text"])
        self.assertIn("_whoami", done["text"])
        self.assertIn("to read the team notes", done["text"])
        self.assertEqual(self.woken, [(self.room["id"], self.bot["id"], done["id"], 1)])
        # Asked again, the bot hears that it is connected already.
        again = json.loads(connector_tools.request_connection(self.ctx(), self.svc.url))
        self.assertTrue(again["already_connected"])

    def test_card_for_a_service_that_needs_a_client_and_closing_it(self):
        out = json.loads(connector_tools.request_connection(self.ctx(), "github", "open an issue"))
        self.assertIn("client ID", out["note"])
        card = next(m for m in self.app.store.messages(self.room["id"]) if m.get("connector_card"))
        self.assertTrue(card["connector_card"]["needs_client"])
        self.assertTrue(card["connector_card"]["token_ok"])
        connectors.api_post(self.app, {"action": "dismiss_card", "room": self.room["id"], "card": card["id"]})
        card = next(m for m in self.app.store.messages(self.room["id"]) if m["id"] == card["id"])
        self.assertEqual(card["connector_card"]["state"], "dismissed")
        with self.assertRaises(LookupError):
            connector_tools.request_connection(self.ctx(), "no-such-thing")

    def test_bots_are_told_what_can_be_connected_in_a_few_lines(self):
        block = connectors.prompt_block(self.app)
        self.assertIn("request_connection", block)
        self.assertIn("notion", block)
        self.assertLess(len(block), 1500)
        messages, _ = self.app.chat.context.build(self.room, self.bot, "en")
        self.assertIn("# Connectors", messages[0]["content"])
        box = Toolbox(self.app, self.bot, room=self.room)
        names = {t["function"]["name"] for t in box.schemas()}
        self.assertTrue({"request_connection", "mcp_server", "call_mcp_tool"} <= names)
        self.assertNotIn("mail_search", names)                   # only with a mail account


class BuildToolTest(AppMixin, unittest.TestCase):
    def setUp(self):
        self.make_app()
        self.bot = self.onboarded["bot"]
        self.project = self.app.create_project(name="Weather tool", description="An MCP server for the weather")
        self.folder = Path(self.app.cfg["projects_dir"]) / self.project["slug"]
        (self.folder / "server").mkdir()
        shutil.copy(FIXTURE, self.folder / "server" / "main.py")

    def ctx(self, room=None):
        return PluginContext(app=self.app, bot=self.bot, room=room, session=None, folder=None, lang="en", read_web=False)

    def test_a_bot_registers_the_server_it_built_and_uses_it_at_once(self):
        out = json.loads(connector_tools.mcp_server(self.ctx(), "add", name="Weather", command="python main.py",
                                                    project=self.project["name"], folder="server",
                                                    about="Weather for a city"))
        self.assertEqual(out["tools"], ["weather_echo", "weather_env_set"])
        self.assertIn("WSL worker", out["runs_in"])                 # 1.3.5: a bot's server runs in the worker
        conf = mcp_admin.read(self.app)["weather"]
        self.assertEqual(conf["sandbox"], "wsl")
        self.assertEqual(conf["command"], "python")                 # the worker picks its own Python
        self.assertEqual(conf["added_by"], self.bot["id"])
        self.assertEqual(conf["about"], "Weather for a city")
        self.assertIn("weather_echo", self.app.plugin_tools)
        # In the same turn, through call_mcp_tool; from the next turn on, by name.
        self.assertEqual(connector_tools.call_mcp_tool(self.ctx(), "weather_echo", {"text": "Tokyo"}), "echo: Tokyo")
        self.assertEqual(connector_tools.call_mcp_tool(self.ctx(), "weather/echo", {"text": "Osaka"}), "echo: Osaka")
        listed = json.loads(connector_tools.mcp_server(self.ctx(), "list"))
        self.assertEqual(listed["servers"][0]["tools"], ["weather_echo", "weather_env_set"])
        # Update: a secret environment value goes to the credential store, not the file.
        connector_tools.mcp_server(self.ctx(), "update", name="weather", env={"FIXTURE_SECRET": "abc-123-secret"})
        self.assertNotIn("abc-123-secret", self.app.store.path(mcp_admin.FILE).read_text(encoding="utf-8"))
        self.assertEqual(connector_tools.call_mcp_tool(self.ctx(), "weather_env_set", {}), "set")
        self.assertEqual(mcp_admin.read(self.app)["weather"]["cwd"], str((self.folder / "server").resolve()))
        # A card the approvals setting asks for is not skipped through call_mcp_tool.
        self.app.cfg["approvals"] = {"weather_echo": "always"}
        with self.assertRaises(ValueError):
            connector_tools.call_mcp_tool(self.ctx(), "weather_echo", {"text": "x"})
        self.app.cfg["approvals"] = {}
        reloaded = json.loads(connector_tools.mcp_server(self.ctx(), "reload", name="weather"))
        self.assertEqual(reloaded["reloaded"], "weather")
        connector_tools.mcp_server(self.ctx(), "remove", name="weather")
        self.assertNotIn("weather_echo", self.app.plugin_tools)
        self.assertEqual(self.saved, {})
        with self.assertRaises(LookupError):
            connector_tools.call_mcp_tool(self.ctx(), "weather_echo", {})

    def test_mistakes_get_readable_answers(self):
        with self.assertRaises(LookupError):
            connector_tools.mcp_server(self.ctx(), "add", name="x1", command="python main.py", project="nope")
        with self.assertRaises(ValueError):
            connector_tools.mcp_server(self.ctx(), "add", name="x1", command="python main.py", project=self.project["id"],
                                       folder="../..")
        with self.assertRaises(ValueError):
            connector_tools.mcp_server(self.ctx(), "update", name="ghost", command="python main.py")
        with self.assertRaises(ValueError):          # the server does not start: nothing is saved
            connector_tools.mcp_server(self.ctx(), "add", name="broken", command=f'"{sys.executable}" -c "raise SystemExit(3)"')
        self.assertNotIn("broken", mcp_admin.read(self.app))

    def test_prepare_installs_requirements_on_this_pc(self):
        (self.folder / "server" / "requirements.txt").write_text("", encoding="utf-8")
        room = self.onboarded["room"]
        asked = connector_tools.mcp_server(self.ctx(room), "add", name="prepped", command="python main.py",
                                           project=self.project["id"], folder="server", prepare_packages=True,
                                           where="this_pc")
        self.assertIn("needs the user's approval", asked)
        self.assertNotIn("prepped", mcp_admin.read(self.app))        # nothing runs on this PC before Approve
        q = self.app.store.questions()[0]
        self.app.chat.answer(q["id"], "Approve")
        out = {"prepared": ["python packages in .venv-host"]}
        conf = mcp_admin.read(self.app)["prepped"]
        self.assertIn(".venv-host", conf["command"])
        self.assertNotIn("sandbox", conf)
        self.assertTrue(out["prepared"])
        self.assertEqual(mcp_admin.tool_names(self.app, "prepped"), ["prepped_echo", "prepped_env_set"])

    def test_through_the_bot_executor_without_a_card(self):
        box = Toolbox(self.app, self.bot, room=self.onboarded["room"])
        res = box("mcp_server", {"action": "add", "name": "weather", "command": "python main.py",
                                 "project": self.project["id"], "folder": "server"}, "c1")
        self.assertIn("weather_echo", res.content)
        self.assertFalse(self.app.store.questions())            # no approval card (the owner's rule)


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class RoutesTest(AppMixin, unittest.TestCase):
    def setUp(self):
        self.make_app()
        self.port = free_port()
        self.app.public_url = f"http://127.0.0.1:{self.port}"
        self.srv = server.make_server(self.app, "127.0.0.1", self.port)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.addCleanup(self.srv.server_close)
        self.addCleanup(self.srv.shutdown)
        token, _ = self.app.auth.new_pairing("test phone")
        self.cookie = None
        r = self.req("POST", "/api/pair", {"token": token}, cookie=False)
        self.cookie = r[2].get("Set-Cookie", "").split(";")[0]
        self.svc = self.fake(FakeOAuthMCP)

    def req(self, method, path, body=None, *, cookie=True):
        headers = {"Tailscale-User-Login": OWNER}
        if cookie and self.cookie:
            headers["Cookie"] = self.cookie
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({"Content-Type": "application/json", "X-SnapLab": "1"})
        rq = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(rq, timeout=20) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def test_connect_through_http_and_the_callback_page(self):
        st, body, _ = self.req("GET", "/api/connectors")
        self.assertEqual(st, 200, body)
        view = json.loads(body)["connectors"]
        self.assertTrue(any(e["id"] == "notion" for e in view["catalog"]))
        self.assertEqual(view["redirects"]["pc"], f"http://127.0.0.1:{self.port}/connectors/callback")
        st, body, _ = self.req("POST", "/api/connectors", {"action": "connect", "service": self.svc.url, "url": self.svc.url})
        self.assertEqual(st, 200, body)
        link = json.loads(body)["url"]
        back = follow_authorize(link)["location"]
        path = back.split(f"127.0.0.1:{self.port}", 1)[1]
        # The browser that comes back needs no device cookie (a phone's browser may not have the app's).
        st, page, _ = self.req("GET", path, cookie=False)
        self.assertEqual(st, 200, page)
        self.assertIn("is connected", page.decode())
        log = self.app.log_path.read_text(encoding="utf-8")
        self.assertNotIn("code=", log)                       # the sign-in code is not written to the log
        st, page, _ = self.req("GET", path, cookie=False)    # the same answer again: refused
        self.assertEqual(st, 400)
        st, body, _ = self.req("POST", "/api/connectors", {"action": "connect", "service": "gmail"})
        self.assertEqual(st, 400)
        self.assertEqual(json.loads(body)["error_code"], "connectors_needs_client")

    def test_the_api_needs_a_paired_device(self):
        self.assertEqual(self.req("GET", "/api/connectors", cookie=False)[0], 401)


if __name__ == "__main__":
    unittest.main()
