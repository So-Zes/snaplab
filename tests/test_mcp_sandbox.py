"""1.3.5: MCP servers a bot adds run in the WSL worker; this PC and addresses inside the home need a card, and so does
a command on a computer without a WSL worker (macOS, Linux, WSL not set up). Tests never start the real worker."""
import json
import shutil
import unittest
from pathlib import Path

import helpers  # noqa: F401  (puts the local stand-in for the worker in place)
from fake_connectors import AppMixin
from snaplab import connector_tools, mcp_admin, mcp_sandbox
from snaplab.mcp_sandbox import inside_url, server_files
from snaplab.plugins import PluginContext

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "stdio_mcp.py"


class InsideUrlTest(unittest.TestCase):
    def test_home_addresses_are_named(self):
        for url in ("http://localhost:8765/mcp", "http://127.0.0.1:8765/mcp/hobby", "http://192.168.0.195/mcp",
                    "http://10.1.2.3/", "http://100.88.179.116:8765/", "https://pc.tailnet-abc.ts.net/mcp",
                    "http://[::1]:80/", "http://router/", "http://nas.local/"):
            self.assertTrue(inside_url(url), url)

    def test_public_addresses_pass(self):
        self.assertEqual(inside_url("https://8.8.8.8/mcp"), "")
        self.assertEqual(inside_url("https://1.1.1.1/"), "")


class ServerFilesTest(unittest.TestCase):
    def test_installed_packages_are_not_copied(self):
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "server.py").write_text("print(1)")
            (root / "node_modules" / "x").mkdir(parents=True)
            (root / "node_modules" / "x" / "i.js").write_text("x")
            (root / ".venv").mkdir()
            (root / "lib").mkdir()
            (root / "lib" / "a.py").write_text("a")
            self.assertEqual(sorted(server_files(root)), ["lib/a.py", "server.py"])


class PlacementTest(AppMixin, unittest.TestCase):
    def setUp(self):
        self.make_app()
        self.bot = self.onboarded["bot"]
        self.room = self.onboarded["room"]
        self.project = self.app.create_project(name="Tool", description="An MCP server")
        self.folder = Path(self.app.cfg["projects_dir"]) / self.project["slug"]
        (self.folder / "server").mkdir()
        shutil.copy(FIXTURE, self.folder / "server" / "main.py")

    def ctx(self):
        return PluginContext(app=self.app, bot=self.bot, room=self.room, session=None, folder=None, lang="en",
                             read_web=False)

    def test_default_is_the_worker_without_a_card(self):
        started = mcp_sandbox.SandboxMCPClient.started    # the stand-in helpers.py installed
        started.clear()
        out = json.loads(connector_tools.mcp_server(self.ctx(), "add", name="tool", command="python main.py",
                                                    project=self.project["id"], folder="server"))
        self.assertEqual(out["tools"], ["tool_echo", "tool_env_set"])
        self.assertIn("tool", started)
        self.assertFalse(self.app.store.questions())

    def test_a_local_address_needs_the_card_and_a_made_up_mark_does_not_help(self):
        asked = connector_tools.mcp_server(self.ctx(), "add", name="xw", url="http://127.0.0.1:8765/mcp/hobby")
        self.assertIn("needs the user's approval", asked)
        self.assertNotIn("xw", mcp_admin.read(self.app))
        self.assertEqual(len(self.app.store.questions()), 1)
        again = connector_tools.mcp_server(self.ctx(), "add", name="xw", url="http://127.0.0.1:8765/mcp/hobby",
                                           approval="made-up")
        self.assertIn("needs the user's approval", again)
        action = self.app.store.questions()[0]["action"]
        self.assertNotIn(action["args"]["approval"], json.dumps(self.app.store.messages(self.room["id"])))

    def test_this_pc_after_approve(self):
        connector_tools.mcp_server(self.ctx(), "add", name="host", command="python main.py",
                                   project=self.project["id"], folder="server", where="this_pc")
        q = self.app.store.questions()[0]
        self.app.chat.answer(q["id"], "Approve")
        conf = mcp_admin.read(self.app)["host"]
        self.assertNotIn("sandbox", conf)
        # The mark works once: the same arguments again ask again.
        again = connector_tools.mcp_server(self.ctx(), "update", name="host", command="python main.py",
                                           project=self.project["id"], folder="server", where="this_pc",
                                           approval=q["action"]["args"]["approval"])
        self.assertIn("needs the user's approval", again)

    def test_a_server_already_on_this_pc_keeps_its_place(self):
        mcp_admin.add(self.app, "old", command="python", args=["main.py"], cwd=str(self.folder / "server"))
        out = json.loads(connector_tools.mcp_server(self.ctx(), "update", name="old", label="Old one"))
        self.assertTrue(out["updated"])
        self.assertNotIn("sandbox", mcp_admin.read(self.app)["old"])
        self.assertFalse(self.app.store.questions())


class NoWorkerTest(AppMixin, unittest.TestCase):
    """macOS, Linux, or Windows without the WSL workspace: a bot's command never runs on this PC on its own."""

    def setUp(self):
        self.make_app()
        self.bot = self.onboarded["bot"]
        self.room = self.onboarded["room"]
        self.project = self.app.create_project(name="Tool", description="An MCP server")
        self.folder = Path(self.app.cfg["projects_dir"]) / self.project["slug"]
        (self.folder / "server").mkdir()
        shutil.copy(FIXTURE, self.folder / "server" / "main.py")
        self.saved = mcp_sandbox.has_worker
        mcp_sandbox.has_worker = lambda: False
        self.addCleanup(setattr, mcp_sandbox, "has_worker", self.saved)

    def ctx(self, room="room"):
        return PluginContext(app=self.app, bot=self.bot, room=self.room if room == "room" else room, session=None,
                             folder=None, lang="en", read_web=False)

    def test_a_command_needs_the_card_and_says_why(self):
        started = mcp_sandbox.SandboxMCPClient.started
        started.clear()
        asked = connector_tools.mcp_server(self.ctx(), "add", name="tool", command="python main.py",
                                           project=self.project["id"], folder="server")
        self.assertIn("needs the user's approval", asked)
        self.assertIn("no WSL worker", asked)
        self.assertNotIn("tool", mcp_admin.read(self.app))
        self.assertNotIn("tool", started)
        q = self.app.store.questions()[0]
        self.assertIn("no WSL worker", q.get("detail") or json.dumps(q))
        self.app.chat.answer(q["id"], "Approve")
        conf = mcp_admin.read(self.app)["tool"]
        self.assertNotIn("sandbox", conf)                           # approved: it runs on this PC
        self.assertNotIn("tool", started)
        self.assertEqual(mcp_admin.tool_names(self.app, "tool"), ["tool_echo", "tool_env_set"])

    def test_without_a_chat_it_is_refused(self):
        with self.assertRaises(ValueError) as e:
            connector_tools.mcp_server(self.ctx(room=None), "add", name="tool", command="python main.py",
                                       project=self.project["id"], folder="server")
        self.assertIn("no WSL worker", str(e.exception))
        self.assertNotIn("tool", mcp_admin.read(self.app))

    def test_a_public_url_needs_no_card(self):
        self.assertEqual(inside_url("https://8.8.8.8/mcp"), "")     # only commands depend on the worker

    def test_has_worker_follows_the_wsl_state(self):
        from snaplab.harnesses import wsl
        from unittest import mock
        real = helpers.REAL_HAS_WORKER
        for state, want in (("ready", True), ("stale", True), ("missing", False)):
            with mock.patch.object(wsl, "state", return_value=state):
                self.assertEqual(real(), want, state)


if __name__ == "__main__":
    unittest.main()
