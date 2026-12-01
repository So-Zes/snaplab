"""Fixes of 2026-12-02 (third review, chat, models and data): no API calls, local fake servers and synthetic data."""
import datetime as dt
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.request
from contextlib import nullcontext
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from helpers import fake_credentials, make_app, onboard, wait_until
from test_hybrid_index import rec, tscope
from snaplab import agent, config, mcp_admin, mcp_client, setup, usage
from snaplab import hybrid_index as hx
from snaplab import websearch
from snaplab.background import RETRY_FIRST_S, _later
from snaplab.llm import LLM, ApiError, Cancelled, FakeLLM, StreamCut, Usage, read_stream
from snaplab.privacy import Redactor
from snaplab.provider_protocol import RequestCancelled, open_request
from snaplab.qwen_log import QwenLog
from snaplab.slots import Slots
from snaplab.store import Store, salvage_json_object

FIXTURE = str(Path(__file__).resolve().parent / "fixtures" / "stdio_mcp.py")
KEY = "fake-model-key-0123456789"


def sse(events, done=True):
    lines = [("data: " + json.dumps(e) + "\n\n").encode() for e in events]
    if done:
        lines.append(b"data: [DONE]\n\n")
    return lines


class SilentModel:
    """A local OpenAI-compatible server that goes quiet: before the headers ("head") or after one piece ("body")."""

    def __init__(self, mode):
        self.release = threading.Event()
        owner = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if mode == "head":
                    owner.release.wait(60)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                piece = ("data: " + json.dumps({"choices": [{"delta": {"content": "Thinking"}}]}) + "\n\n").encode()
                self.wfile.write(f"{len(piece):x}\r\n".encode() + piece + b"\r\n")
                self.wfile.flush()
                owner.release.wait(60)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


def request_threads():
    return [t for t in threading.enumerate() if t.name.startswith("open-request")]


class StopWhileSilentTest(unittest.TestCase):
    """1-1. Stop ends a model request at once while the model sends nothing, and leaves no thread behind."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="snaplab-stop-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        creds = fake_credentials({"FAKE_MODEL_KEY": KEY})
        creds.__enter__()
        self.addCleanup(creds.__exit__, None, None, None)
        self.slots = Slots(Path(self.tmp) / "locks", 1)

    def run_stop(self, mode):
        model = SilentModel(mode)
        self.addCleanup(model.close)
        llm = LLM({"base_url": model.url, "model": "fake", "api_key_env": "FAKE_MODEL_KEY", "timeout_s": 0}, self.slots)
        stop = threading.Event()
        threading.Timer(0.6, stop.set).start()
        t0 = time.perf_counter()
        with self.assertRaises(Cancelled):
            llm.stream_chat([{"role": "user", "content": "hi"}], cancel=stop.is_set)
        took = time.perf_counter() - t0
        self.assertLess(took, 3.0)                       # before: only when the model sent its next piece
        self.assertTrue(wait_until(lambda: not request_threads(), 3.0), request_threads())
        self.assertEqual(self.slots.in_use(), 0)

    def test_stop_while_waiting_for_the_headers(self):
        self.run_stop("head")

    def test_stop_while_the_model_is_silent_mid_answer(self):
        self.run_stop("body")

    def test_open_request_ends_the_header_wait_at_once(self):
        model = SilentModel("head")
        self.addCleanup(model.close)
        stop = threading.Event()
        threading.Timer(0.4, stop.set).start()
        t0 = time.perf_counter()
        with self.assertRaises(RequestCancelled):
            open_request(urllib.request.Request(model.url + "/chat/completions", data=b"{}", method="POST"),
                         cancel=stop.is_set)
        self.assertLess(time.perf_counter() - t0, 2.0)
        self.assertTrue(wait_until(lambda: not request_threads(), 3.0), request_threads())


class OutputLimitTest(unittest.TestCase):
    """2-1. finish_reason length / content_filter is a finished reply with a note, not a cut connection."""

    def test_read_stream_keeps_a_reply_that_reached_the_limit(self):
        r = read_stream(sse([{"choices": [{"delta": {"content": "Hello, this is a long"}}]},
                             {"choices": [{"delta": {}, "finish_reason": "length"}]}]))
        self.assertTrue(r.finished)
        self.assertEqual((r.content, r.limited), ("Hello, this is a long", "length"))
        r = read_stream(sse([{"choices": [{"delta": {"content": "x"}, "finish_reason": "content_filter"}]}], done=False))
        self.assertTrue(r.finished)
        self.assertEqual(r.limited, "content_filter")

    def test_only_a_stream_without_an_end_is_cut(self):
        self.assertFalse(read_stream(sse([{"choices": [{"delta": {"content": "half"}}]}], done=False)).finished)
        done = read_stream(sse([{"choices": [{"delta": {"content": "whole"}}]}]))      # [DONE], no finish_reason
        self.assertTrue(done.finished)
        self.assertEqual(done.limited, "")

    def test_stream_chat_returns_the_limited_reply(self):
        class Resp(list):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        with fake_credentials({"FAKE_MODEL_KEY": KEY}):
            llm = LLM({"base_url": "https://upstream.invalid", "model": "fake", "api_key_env": "FAKE_MODEL_KEY"},
                      SimpleNamespace(acquire=lambda **kw: nullcontext()))
            body = Resp(sse([{"choices": [{"delta": {"content": "Part one"}}]},
                             {"choices": [{"delta": {}, "finish_reason": "length"}]}]))
            with patch("snaplab.llm.open_request", return_value=body):
                r = llm.stream_chat([{"role": "user", "content": "hi"}])
            self.assertEqual((r.content, r.limited), ("Part one", "length"))
            cut = Resp(sse([{"choices": [{"delta": {"content": "cut"}}]}], done=False))
            with patch("snaplab.llm.open_request", return_value=cut):
                with self.assertRaises(StreamCut):
                    llm.stream_chat([{"role": "user", "content": "hi"}])

    def test_agent_ends_the_turn_and_runs_no_tool_call_of_a_cut_reply(self):
        for args in ('{"text": "unfinish', '{}'):
            llm = FakeLLM(lambda m, t, e, a=args: {"content": "Here is the start", "finish_reason": "length",
                                                   "tool_calls": [{"name": "write_memory", "arguments": a}]})
            ran = []
            res = agent.run_loop(llm, [{"role": "user", "content": "hi"}],
                                 [{"type": "function", "function": {"name": "write_memory", "parameters": {}}}],
                                 lambda name, a, cid: ran.append(name), effort="low", max_steps=5, max_tokens=None,
                                 source="chat", check_claims=True, final_check=lambda text: "rewrite it")
            self.assertEqual((res.text, res.limited, res.stop_reason, res.calls), ("Here is the start", "length", "done", 1))
            self.assertEqual(ran, [])

    def test_chat_keeps_the_text_and_marks_the_note(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "A long answer that was cut by the limit",
                                              "finish_reason": "length"})
        self.addCleanup(app.archive.close)
        room = onboard(app)["room"]["id"]
        app.chat.post(room, "Tell me everything")
        saved = wait_until(lambda: next((m for m in app.store.messages(room) if m.get("role") == "bot"
                                         and not m.get("welcome") and m.get("status") != "streaming"), None))
        self.assertEqual(saved["status"], "done")
        self.assertEqual(saved["limited"], "length")
        self.assertIn("cut by the limit", saved["text"])
        self.assertNotIn("error_code", saved)


class HttpExceptionTest(unittest.TestCase):
    """3-5. A reply that is not HTTP is an ApiError (recorded as a failed call), not a raw exception."""

    def test_bad_status_line(self):
        import socket
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        port = srv.getsockname()[1]
        self.addCleanup(srv.close)

        def serve():
            conn, _ = srv.accept()
            conn.recv(65536)
            conn.sendall(b"XYZZY not http\r\n\r\n")
            conn.close()
        threading.Thread(target=serve, daemon=True).start()
        recorded = []
        with fake_credentials({"FAKE_MODEL_KEY": KEY}):
            llm = LLM({"base_url": f"http://127.0.0.1:{port}", "model": "fake", "api_key_env": "FAKE_MODEL_KEY"},
                      SimpleNamespace(acquire=lambda **kw: nullcontext()),
                      usage=Usage(on_record=lambda **kw: recorded.append(kw)))
            with self.assertRaises(ApiError) as caught:
                llm.stream_chat([{"role": "user", "content": "hi"}])
        self.assertIsNone(caught.exception.status)
        self.assertEqual([r["ok"] for r in recorded], [False])


class AccountNameTest(unittest.TestCase):
    """2-3. An account name that is also the user's own name is kept as a word and hidden only in paths."""

    def test_public_name_is_kept_outside_paths(self):
        r = Redactor(home="C:\\Users\\Mike", username="Mike", computer="DESK-01")
        self.assertEqual(r.clean("Call the user Mike."), "Call the user snapuser.")       # not told: hidden
        r.set_public_names(["Mike", ""])
        self.assertEqual(r.clean("Call the user Mike. Mike Tyson boxed."), "Call the user Mike. Mike Tyson boxed.")
        self.assertEqual(r.clean("C:\\Users\\Mike\\notes.txt"), "C:\\Users\\snapuser\\notes.txt")
        self.assertEqual(r.clean("D:\\Backup\\Mike\\a.txt and /srv/mike/b"), "D:\\Backup\\snapuser\\a.txt and /srv/snapuser/b")
        r.set_public_names(["Mike Tyson"])                                # a word of the name counts too
        self.assertEqual(r.clean("Mike"), "Mike")
        r.set_public_names([])
        self.assertEqual(r.clean("Mike"), "snapuser")

    def test_the_app_learns_the_names_the_user_gave(self):
        # Since 1.3 (outbound policy, 2026-12-01) the app keeps the account name in text whatever the user told it:
        # it is the user's own name, which a bot may type into a booking. Paths still hide it.
        app, _, _ = make_app()
        self.addCleanup(app.archive.close)
        app.redactor.username = "Mike"
        app.redactor._build()
        self.assertEqual(app.redactor.clean("Mike"), "Mike")
        self.assertEqual(app.redactor.clean("C:\\Users\\Mike\\a.txt"), "C:\\Users\\snapuser\\a.txt")
        app.onboard(lang="en", name="Marlin", color="#2F6FED", tone="friendly", tone_custom="", call_user="Mike")
        self.assertEqual(app.redactor.clean("Call the user Mike"), "Call the user Mike")
        app.store.update_settings(user_name="")
        bot = app.store.orchestrator()
        app.store.save_bot({**bot, "call_user": "Boss"})
        self.assertEqual(app.redactor.clean("Book a table for Mike Tyson"), "Book a table for Mike Tyson")


class CaptchaTest(unittest.TestCase):
    """2-4. Words such as "robot" in a normal page or a search are not a CAPTCHA."""

    def test_titles_count_only_with_a_refusing_status(self):
        self.assertFalse(websearch.looks_like_captcha(200, "<html><title>Robot - Wikipedia</title>robots</html>"))
        self.assertFalse(websearch.looks_like_captcha(200, "<title>Access denied (film)</title>"))
        self.assertTrue(websearch.looks_like_captcha(403, "<title>Access denied</title>"))
        self.assertTrue(websearch.looks_like_captcha(503, "<title>Just a moment...</title>"))
        self.assertTrue(websearch.looks_like_captcha(200, '<div class="anomaly-modal">bots use DuckDuckGo too</div>'))
        self.assertTrue(websearch.looks_like_captcha(200, '<form id="challenge-form" action="/cdn-cgi/cf-chl-x">'))

    def test_a_duckduckgo_search_for_robots_returns_its_results(self):
        page = ('<html><head><title>robot vacuum at DuckDuckGo</title></head><body>'
                '<a class="result__a" href="https://example.com/robot">Robot vacuums</a>'
                '<a class="result__snippet">Are you a robot? No, a vacuum.</a></body></html>').encode()
        with patch.object(websearch, "_http", return_value=(200, {}, page, "")):
            out = websearch.search_duckduckgo("robot vacuum", 5)
        self.assertEqual([r["url"] for r in out], ["https://example.com/robot"])
        wall = b'<html><title>DuckDuckGo</title><div class="anomaly-modal"></div></html>'
        with patch.object(websearch, "_http", return_value=(202, {}, wall, "")):
            with self.assertRaises(websearch.SearchError) as caught:
                websearch.search_duckduckgo("robot", 5)
        self.assertEqual(caught.exception.kind, "captcha")


class LostSettingsTest(unittest.TestCase):
    """2-5 and 3-10. A lost or wrong-shaped settings.json keeps an onboarded SnapLab set up, with one lead."""

    def setUp(self):
        self.app, _, _ = make_app()
        self.addCleanup(self.app.archive.close)
        onboard(self.app, lang="ja")
        self.app.store.update_settings(theme="dark", tour_done=True)
        self.settings = self.app.store.path("settings.json")

    def test_an_emptied_file_is_rebuilt_from_the_bots_and_the_copy(self):
        whole = self.settings.read_text(encoding="utf-8")
        cut = whole[: whole.index('"tour_done"')]                       # a write cut short by a power failure
        self.settings.write_text(cut, encoding="utf-8")
        s = self.app.store.settings()
        self.assertTrue(s["onboarded"])
        self.assertEqual((s["lang"], s["theme"]), ("ja", "dark"))
        self.assertTrue(list(self.app.store.dir.glob("settings.json.corrupt-*")))
        self.assertTrue(json.loads(self.settings.read_text(encoding="utf-8"))["onboarded"])
        self.app.cfg["local_mode"] = True
        self.assertFalse(setup.needed(self.app))
        with self.assertRaises(ValueError):
            onboard(self.app)
        self.assertEqual(sum(1 for b in self.app.store.bots() if b.get("orchestrator")), 1)

    def test_an_empty_file_and_a_wrong_shape(self):
        self.settings.write_text("", encoding="utf-8")
        self.assertTrue(self.app.store.settings()["onboarded"])
        self.settings.write_text("[1, 2]", encoding="utf-8")
        self.assertTrue(self.app.store.settings()["onboarded"])
        self.assertTrue(list(self.app.store.dir.glob("settings.json.corrupt-*")))

    def test_a_new_install_still_gets_the_setup(self):
        app, _, _ = make_app(local_mode=True)
        self.addCleanup(app.archive.close)
        self.assertFalse(app.store.settings()["onboarded"])
        self.assertTrue(setup.needed(app))

    def test_salvage_reads_the_whole_pairs_before_the_break(self):
        self.assertEqual(salvage_json_object('{\n "lang": "ja",\n "notify": {"a": true},\n "theme": "da'),
                         {"lang": "ja", "notify": {"a": True}})
        self.assertEqual(salvage_json_object(""), {})


class WrongShapeTest(unittest.TestCase):
    """3-10. JSON of the wrong shape is set aside instead of failing every request."""

    def test_wrong_shapes(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-shape-")
        self.addCleanup(shutil.rmtree, tmp, True)
        st = Store(tmp)
        (Path(tmp) / "bots.json").write_text('{"id": "b-1"}', encoding="utf-8")
        self.assertEqual(st.bots(), [])
        self.assertTrue(list(Path(tmp).glob("bots.json.corrupt-*")))
        (Path(tmp) / "rooms.json").write_text('[{"id": "r-1", "name": "A"}, "junk", 3]', encoding="utf-8")
        self.assertEqual([r["id"] for r in st.rooms()], ["r-1"])
        self.assertTrue(list(Path(tmp).glob("rooms.json.corrupt-*")))
        self.assertEqual(json.loads((Path(tmp) / "rooms.json").read_text(encoding="utf-8")), [{"id": "r-1", "name": "A"}])
        (Path(tmp) / "dashboard.json").write_text("[]", encoding="utf-8")
        self.assertEqual(st.dashboard()["widgets"], [])


class MemoryTidyTest(unittest.TestCase):
    """2-6. One bot's failure does not stop the others; "tidy now" failures are announced; a broken rewrite is not used."""

    def setUp(self):
        self.reply = {}

        def responder(messages, tools, effort):
            system = str(messages[0].get("content")) if messages else ""
            if "You tidy the long-term memory" in system:
                for name, out in self.reply.items():
                    if f"of the bot {name}" in system or (name == "user" and "about the user" in system):
                        if isinstance(out, Exception):
                            raise out
                        return out
                return {"content": "- [2026-12-01] kept note"}
            return {"content": "ok"}
        self.app, _, _ = make_app(responder, memory_tidy={"min_chars": 10})
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]["id"]
        self.ken = self.app.create_bot(name="Ken")["id"]
        for bot in (self.lead, self.ken):
            for i in range(6):
                self.app.memory_write(bot, f"Note number {i} about tea and work", by="Marlin")

    def test_one_failure_does_not_skip_the_others(self):
        self.reply["Marlin"] = ApiError(500, "server-side problem")
        out = self.app.tidy.run_all()
        self.assertEqual(out[self.lead], "failed")
        self.assertEqual(out[self.ken], "kept")                          # 1 of 6 notes left: not used at night
        events = self.app.store.read_jsonl(self.app.store.path("events", f"{dt.date.today().isoformat()}.jsonl"))
        self.assertTrue(any(e["kind"] == "memory.tidy_failed" and e["where"] == self.lead for e in events))

    def test_a_drastically_shorter_rewrite_is_kept_out_at_night_but_used_when_asked(self):
        before = self.app.store.memory(self.ken)
        self.assertEqual(self.app.tidy.tidy(self.ken), "kept")
        self.assertEqual(self.app.store.memory(self.ken), before)
        self.reply["Ken"] = {"content": "\n".join(f"- [2026-12-01] Note number {i} about tea" for i in range(3))}
        self.assertEqual(self.app.tidy.tidy(self.ken, force=True), "tidied")
        self.reply["Ken"] = {"content": "- [2026-12-01] (nothing important)"}
        self.app.memory_write(self.ken, "One more note", by="Marlin")
        self.assertEqual(self.app.tidy.tidy(self.ken, force=True), "tidied")      # "tidy now" is the user's choice

    def test_tidy_now_failures_are_announced(self):
        seen = []
        orig = self.app.bus.publish
        self.app.bus.publish = lambda kind, data: (seen.append((kind, data)), orig(kind, data))
        self.reply["Ken"] = ApiError(None, "cannot reach the API server")
        self.assertEqual(self.app.tidy.tidy_safe(self.ken, force=True), "failed")
        tidy = [d for k, d in seen if k == "memory.tidy"]
        self.assertEqual((tidy[-1]["result"], tidy[-1]["error_code"]), ("failed", "unreachable"))

    def test_a_reply_cut_by_the_output_limit_is_not_used(self):
        self.reply["Ken"] = {"content": "- [2026-12-01] Note number 1 about tea\n- [2026-12-01] Note num",
                             "finish_reason": "length"}
        before = self.app.store.memory(self.ken)
        self.assertEqual(self.app.tidy.tidy(self.ken, force=True), "kept")
        self.assertEqual(self.app.store.memory(self.ken), before)

    def test_times_are_compared_as_times(self):
        # 01:30 at -04:00 is 05:30 UTC, before 01:10 at -05:00 (06:10 UTC); as text it looked later
        self.assertFalse(_later("2026-11-01T01:30:00-04:00", "2026-11-01T01:10:00-05:00"))
        self.assertTrue(_later("2026-11-01T01:10:00-05:00", "2026-11-01T01:30:00-04:00"))
        self.assertTrue(_later("2026-12-02", "2026-12-01T00:00:00+09:00"))       # mixed forms still decide


class StdioMcpTest(unittest.TestCase):
    """2-7. Closed clients stay closed; one server is reloaded alone; ordinary values are not secrets."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        creds = fake_credentials()
        creds.__enter__()
        self.addCleanup(creds.__exit__, None, None, None)
        self.app, _, _ = make_app(tmp=self.temp.name)
        self.addCleanup(self.app.archive.close)
        self.addCleanup(self.app.close_mcp)
        self.saved = {}
        for name, fake in (("write_credential", lambda target, value: self.saved.__setitem__(target, value)),
                           ("read_credential", lambda target: self.saved.get(target)),
                           ("delete_credential", lambda target: self.saved.pop(target, None))):
            p = patch(f"snaplab.credentials.{name}", side_effect=fake)
            p.start()
            self.addCleanup(p.stop)

    def test_a_closed_client_does_not_start_its_program_again(self):
        client = mcp_client.StdioMCPClient("fixture", sys.executable, [FIXTURE], timeout_s=20)
        self.addCleanup(client.close)
        self.assertEqual(client.call_tool("echo", {"text": "a"})[0], "echo: a")
        client.close()
        with self.assertRaises(mcp_client.MCPError):
            client.call_tool("echo", {"text": "b"})
        self.assertIsNone(client.proc)

    def test_retest_and_changes_touch_only_their_server(self):
        mcp_admin.add(self.app, "one", command=sys.executable, args=[FIXTURE])
        held = self.app.plugin_tools["one_echo"]                     # a turn that took its tools before the change
        mcp_admin.add(self.app, "two", command=sys.executable, args=[FIXTURE])
        first = self.app.mcp_clients["one"]
        pid = first.proc.pid if first.proc else None
        self.assertEqual(held.run(None, text="x"), "echo: x")
        mcp_admin.retest(self.app, "two")
        self.assertIs(self.app.mcp_clients["one"], first)              # "one" kept running
        self.assertEqual(first.proc.pid, pid)
        mcp_admin.retest(self.app, "one")
        self.assertIsNot(self.app.mcp_clients["one"], first)
        self.assertTrue(first.closed)
        self.assertEqual(held.run(None, text="y"), "echo: y")          # the old tool reaches the server that runs now
        self.assertIn("two_echo", self.app.plugin_tools)
        mcp_admin.remove(self.app, "one")
        with self.assertRaises(Exception):
            held.run(None, text="z")                                   # removed: the closed client refuses
        self.assertIn("two_echo", self.app.plugin_tools)

    def test_only_secret_values_reach_the_guard(self):
        self.assertTrue(mcp_admin.is_secret_name("GITHUB_TOKEN"))
        self.assertTrue(mcp_admin.is_secret_name("OPENAI_API_KEY"))
        self.assertTrue(mcp_admin.is_secret_name("clientsecret"))
        self.assertFalse(mcp_admin.is_secret_name("VAULT_PATH"))
        self.assertFalse(mcp_admin.is_secret_name("PWD"))
        mcp_admin.add(self.app, "vault", command=sys.executable, args=[FIXTURE],
                      env="VAULT_PATH=C:\\Users\\me\\Notes\nVAULT_TOKEN=tok-0123456789abc\nPLAIN_MARKED=marked-value-123",
                      secret_env=["PLAIN_MARKED"])
        self.assertEqual(self.app.guard.clean("C:\\Users\\me\\Notes"), "C:\\Users\\me\\Notes")
        self.assertNotIn("tok-0123456789abc", self.app.guard.clean("tok-0123456789abc"))
        self.assertNotIn("marked-value-123", self.app.guard.clean("marked-value-123"))

    def test_json_import_with_odd_headers_and_args(self):
        with self.assertRaises(ValueError):
            mcp_admin.from_json('{"mcpServers": {"x": {"url": "https://x/mcp", "headers": ["Authorization: Bearer a"]}}}')
        [(name, spec)] = mcp_admin.from_json('{"mcpServers": {"x": {"command": "npx", "args": "-y some-server"}}}')
        self.assertEqual(spec["args"], ["-y", "some-server"])
        [(name, spec)] = mcp_admin.from_json('{"mcpServers": {"y": {"url": "https://x/mcp", '
                                             '"headers": {"authorization": "Bearer abc"}}}}')
        self.assertEqual(spec["token"], "abc")


class RestartTest(unittest.TestCase):
    """2-9. A message left waiting by a restart is answered; the first piece of a reply is in the draft at once."""

    def test_a_message_sent_while_busy_is_answered_after_a_restart(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-restart-")
        self.addCleanup(shutil.rmtree, tmp, True)
        app, _, _ = make_app(tmp=tmp)
        room = onboard(app)["room"]["id"]
        bot = app.store.orchestrator()["id"]
        first = app.store.add_message(room, {"role": "user", "text": "First question"})
        app.store.add_message(room, {"role": "bot", "bot": bot, "status": "streaming", "text": "Part"})
        app.store.add_message(room, {"role": "user", "text": "And a second one"})    # was only in the memory queue
        self.assertTrue(first["id"])
        app.archive.close()
        again, llm, _ = make_app(lambda m, t, e: {"content": "Both answered"}, tmp=tmp)
        self.addCleanup(again.archive.close)
        done = wait_until(lambda: [m for m in again.store.messages(room) if m.get("text") == "Both answered"
                                   and m.get("status") == "done"], 5.0)
        self.assertTrue(done)
        msgs = again.store.messages(room)
        self.assertEqual([m.get("error_code") for m in msgs if m.get("text") == "Part"], ["restart"])
        self.assertEqual(len(llm.calls), 1)

    def test_nothing_is_started_when_the_last_message_is_answered(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-restart-")
        self.addCleanup(shutil.rmtree, tmp, True)
        app, _, _ = make_app(tmp=tmp)
        room = onboard(app)["room"]["id"]
        app.store.add_message(room, {"role": "user", "text": "stop"})
        app.archive.close()
        again, llm, _ = make_app(tmp=tmp)
        self.addCleanup(again.archive.close)
        self.assertEqual(again.chat.answer_waiting(), [])
        time.sleep(0.3)
        self.assertEqual(llm.calls, [])

    def test_the_first_piece_is_saved_at_once(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "A reply that streams in pieces", "reasoning": "hmm"})
        self.addCleanup(app.archive.close)
        room = onboard(app)["room"]["id"]
        saved = []
        orig = app.store.save_draft
        app.store.save_draft = lambda mid, text, thinking: (saved.append((text, thinking)), orig(mid, text, thinking))
        app.chat.post(room, "Hello")
        wait_until(lambda: any(m.get("role") == "bot" and m.get("status") == "done" and not m.get("welcome")
                               for m in app.store.messages(room)))
        self.assertTrue(saved)                                      # before: none within the first 3 seconds
        self.assertTrue(saved[0][0] or saved[0][1])                 # the first piece itself


class GroupTest(unittest.TestCase):
    """3-1: a group whose members use different models still gets its summary (from a member's model).
    Usage by bot: each bot's calls in a group room are counted for that bot, and "by room" still has the room."""

    def setUp(self):
        from snaplab import summary_schema
        whole = json.dumps({k: ["x"] for k in summary_schema.FIELDS})
        self.app, self.llm, _ = make_app(lambda m, t, e: {"content": whole} if "running summary" in str(m[0]["content"])
                                         else {"content": "ok"}, summary={"every_messages": 2})
        self.addCleanup(self.app.archive.close)
        self.lead = onboard(self.app)["bot"]
        self.other = self.app.create_bot(name="Ken")
        self.room = self.app.create_group("Team", [self.lead["id"], self.other["id"]])

    def test_mixed_models(self):
        self.app.store.save_bot({**self.app.store.bot(self.other["id"]), "model": "other-model"})
        for i in range(3):
            self.app.store.add_message(self.room["id"], {"role": "user", "text": f"message {i}"})
        self.assertTrue(self.app.summaries.run(self.room["id"]))
        self.assertTrue(any(c["source"] == "summary" for c in self.llm.calls))

    def test_usage_by_bot_in_a_group(self):
        records = []
        orig = self.app.store.record_usage
        self.app.usage.on_record = lambda **kw: (records.append(kw), orig(**kw))
        real = self.app.models.get(None, "chat")

        class Counting:                                       # a client that records usage as LLM does
            agentic = False

            def stream_chat(inner, *a, **kw):
                self.app.usage.record(input_tokens=7, output_tokens=3, ok=True, source="chat", model="m")
                return real.stream_chat(*a, **kw)
        with patch.object(self.app.models, "get", return_value=Counting()):
            for bot in (self.lead["id"], self.other["id"]):
                self.app.chat.run_turn(self.room["id"], bot)
        self.assertEqual([(r["caller"], r.get("bot")) for r in records],
                         [(self.room["id"], self.lead["id"]), (self.room["id"], self.other["id"])])
        today = dt.date.today().isoformat()
        out = usage.detail(self.app, today, today)
        by_bot = {r["id"]: r["calls"] for r in out["bots"]}
        self.assertEqual(by_bot, {self.lead["id"]: 1, self.other["id"]: 1})
        self.assertEqual({r["id"]: r["name"] for r in out["bots"]}[self.other["id"]], "Ken")
        self.assertEqual([(c["id"], c["calls"], c["group"]) for c in out["callers"]], [(self.room["id"], 2, True)])

    def test_a_cli_turn_carries_its_bot_too(self):
        seen = []

        class Agentic:
            agentic = True

            def run_agent(inner, *a, **kw):
                from snaplab.qwen_log import caller_bot, caller_id
                seen.append((caller_id.get(), caller_bot.get()))
                return agent.LoopResult("done", "done", 1, 1, 1, 1)
        agent.run_loop(Agentic(), [], None, None, effort="low", max_steps=1, max_tokens=None, source="chat",
                       caller_id="r-1", bot_id="b-1")
        self.assertEqual(seen, [("r-1", "b-1")])

    def test_older_days_still_count_by_what_the_caller_says(self):
        dm = self.app.store.dm_room(self.lead["id"])
        self.app.store.record_usage(input_tokens=5, output_tokens=1, ok=True, source="chat", caller=dm["id"])
        self.app.store.record_usage(input_tokens=5, output_tokens=1, ok=True, source="chat", caller=self.room["id"])
        today = dt.date.today().isoformat()
        by_bot = {r["id"]: r["calls"] for r in usage.detail(self.app, today, today)["bots"]}
        self.assertEqual(by_bot, {self.lead["id"]: 1, "": 1})


class SummaryRetryTest(unittest.TestCase):
    """A room summary that keeps failing waits before trying again, is recorded once, and works again after a success."""

    def setUp(self):
        from snaplab import summary_schema
        self.good = json.dumps({k: ["x"] for k in summary_schema.FIELDS})
        self.answer = {"text": "not JSON at all"}
        self.app, self.llm, _ = make_app(lambda m, t, e: {"content": self.answer["text"]}
                                         if "running summary" in str(m[0]["content"]) else {"content": "ok"},
                                         summary={"every_messages": 3})
        self.addCleanup(self.app.archive.close)
        self.room = onboard(self.app)["room"]["id"]
        self.add(4)

    def add(self, n):
        for i in range(n):
            self.app.store.add_message(self.room, {"role": "user", "text": f"note {time.time()} {i}"})

    def summary_calls(self):
        return sum(1 for c in self.llm.calls if c["source"] == "summary")

    def schedule(self, **kw):
        started = self.app.summaries.maybe_schedule(self.room, **kw)
        wait_until(lambda: self.room not in self.app.summaries.running, 5.0)
        return started

    def failed_events(self):
        path = self.app.store.path("events", f"{dt.date.today().isoformat()}.jsonl")
        return [e for e in self.app.store.read_jsonl(path) if e["kind"] == "summary.failed" and e["where"] == self.room]

    def test_a_failing_summary_waits_and_is_recorded_once(self):
        self.assertTrue(self.schedule())
        self.assertEqual(self.summary_calls(), 1)
        for _ in range(5):                                       # every following turn, and the over-budget force
            self.assertFalse(self.schedule())
            self.assertFalse(self.schedule(force=True))
        self.assertEqual(self.summary_calls(), 1)
        self.add(3)                                              # every_messages more messages: one more try
        self.assertTrue(self.schedule())
        self.assertEqual(self.summary_calls(), 2)
        self.assertFalse(self.schedule())
        self.assertEqual(len(self.failed_events()), 1)           # one record for the run of failures
        state = self.app.summaries.failure(self.room)
        self.assertEqual(state["failures"], 2)
        self.assertGreater(state["retry_at"] - time.time(), RETRY_FIRST_S * 1.5)     # the wait grows
        self.assertTrue(self.app.summaries.retry_ok(self.room, now=state["retry_at"] + 1))   # and then ends

    def test_the_user_can_ask_and_a_success_clears_the_failure(self):
        self.assertTrue(self.schedule())
        self.assertFalse(self.schedule(force=True))
        self.answer["text"] = self.good
        self.assertTrue(self.schedule(force=True, asked=True))   # "Summarize now" does not wait
        self.assertEqual(self.summary_calls(), 2)
        self.assertEqual(self.app.summaries.failure(self.room), {})
        self.assertTrue(self.app.store.path("rooms", self.room, "SUMMARY.md").exists())
        self.add(3)
        self.assertTrue(self.schedule())                         # back to the normal rhythm
        self.assertEqual(self.summary_calls(), 3)
        path = self.app.store.path("events", f"{dt.date.today().isoformat()}.jsonl")
        self.assertTrue(any(e["kind"] == "summary.recovered" for e in self.app.store.read_jsonl(path)))

    def test_an_error_counts_as_a_failure_too(self):
        self.answer["text"] = None

        def broken(*a, **kw):
            raise ApiError(500, "server-side problem")
        with patch.object(self.llm, "stream_chat", side_effect=broken):
            self.assertTrue(self.schedule())
            self.assertFalse(self.schedule(force=True))
        self.assertEqual(self.app.summaries.failure(self.room)["reason"], "ApiError")
        self.assertEqual(len(self.failed_events()), 1)


class SmallFixesTest(unittest.TestCase):
    def test_qwen_log_drops_old_days(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-qlog-")
        self.addCleanup(shutil.rmtree, tmp, True)
        folder = Path(tmp) / "qwen_log"
        folder.mkdir()
        today = dt.datetime.now().astimezone().date()
        old, recent = today - dt.timedelta(days=40), today - dt.timedelta(days=3)
        for d in (old, recent):
            (folder / f"{d.isoformat()}.jsonl").write_text("{}\n", encoding="utf-8")
            (folder / f"wire-{d.isoformat()}.jsonl").write_text("{}\n", encoding="utf-8")
        (folder / "notes.txt").write_text("mine", encoding="utf-8")
        guard = SimpleNamespace(clean=lambda s: s)
        reply = SimpleNamespace(reasoning="", content="hi", tool_calls=[], input_tokens=1, output_tokens=1,
                                finished=True, reasoning_tokens=None, finish_reason="stop")
        QwenLog(tmp, guard, True, keep_days=0).prune(today)
        self.assertTrue((folder / f"{old.isoformat()}.jsonl").exists())             # 0 keeps every day
        QwenLog.from_config({"data_dir": tmp, "qwen_log": {"enabled": True, "keep_days": 30}}, guard).write(
            "Bot", "r-1", "qwen-x", reply)
        names = sorted(p.name for p in folder.iterdir())
        self.assertNotIn(f"{old.isoformat()}.jsonl", names)
        self.assertNotIn(f"wire-{old.isoformat()}.jsonl", names)
        self.assertIn(f"{recent.isoformat()}.jsonl", names)
        self.assertIn(f"{today.isoformat()}.jsonl", names)
        self.assertIn("notes.txt", names)
        off = Path(tmp) / "off"
        QwenLog(off, guard, False).write("Bot", "r-1", "qwen-x", reply)
        self.assertFalse((off / "qwen_log").exists())

    def test_config_with_a_bom(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-bom-")
        self.addCleanup(shutil.rmtree, tmp, True)
        p = Path(tmp) / "config.json"
        p.write_text(json.dumps({"data_dir": str(Path(tmp) / "data"), "local_mode": True}), encoding="utf-8-sig")
        (Path(tmp) / "data").mkdir()
        (Path(tmp) / "data" / "provider.json").write_text(json.dumps({"routing": {}}), encoding="utf-8-sig")
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SNAPLAB_DATA", None)
            cfg = config.load(p)
        self.assertTrue(cfg["local_mode"])

    def test_one_word_search_with_punctuation(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-hx-")
        self.addCleanup(shutil.rmtree, tmp, True)
        idx = hx.HybridIndex(Path(tmp) / "index.sqlite3")
        self.addCleanup(idx.close)
        idx.add(rec(1, "We deploy the site on Fridays."))
        idx.add(rec(2, "Nothing about that here."))
        for q in ("deploy", "deploy.", "deploy*", "-deploy", "#deploy"):
            self.assertEqual([h["id"] for h in idx.search(q, tscope())], ["a-00000001"], q)

    def test_a_phone_does_not_get_the_pairing_link(self):
        app, _, _ = make_app()
        self.addCleanup(app.archive.close)
        with patch.object(app.phone, "tailscale", return_value={"installed": True, "backend": "Running",
                                                               "dns_name": "pc.example.ts.net"}):
            app.phone.new_pairing()
            with app.phone.lock:
                app.phone.state["step"] = "pair"
            self.assertIn("pair_token", app.phone.summary())
            self.assertNotIn("pair_token", app.phone.summary(via_phone=True))
            self.assertNotIn("qr", app.phone.summary(via_phone=True))

    def test_usage_detail_reads_only_recorded_days(self):
        app, _, _ = make_app()
        self.addCleanup(app.archive.close)
        app.store.record_usage(input_tokens=10, output_tokens=5, ok=True, source="chat", model="m", caller="r-1")
        t0 = time.perf_counter()
        out = usage.detail(app, "0001-01-01", "9999-12-31")
        self.assertLess(time.perf_counter() - t0, 1.0)
        self.assertEqual((out["sum"]["calls"], out["sum"]["input_tokens"]), (1, 10))
        self.assertEqual(out["days"], (dt.date(9999, 12, 31) - dt.date(1, 1, 1)).days + 1)
        self.assertEqual(sum(h["calls"] for h in out["hours"]), 1)

    def test_notes_are_written_with_lf(self):
        tmp = tempfile.mkdtemp(prefix="snaplab-lf-")
        self.addCleanup(shutil.rmtree, tmp, True)
        st = Store(tmp)
        st.write_memory("b-1", "- one\n- two", "replace")
        st.save_note_file(("shared", "user.md"), "- a\n- b\n")
        self.assertNotIn(b"\r\n", (Path(tmp) / "bots" / "b-1" / "memory.md").read_bytes())
        self.assertNotIn(b"\r\n", (Path(tmp) / "shared" / "user.md").read_bytes())

    def test_setup_check_waits_for_a_slow_model(self):
        seen = {}

        class Opener:
            def open(self, req, timeout=None):
                seen["timeout"] = timeout
                raise OSError("stop here")
        with patch("urllib.request.build_opener", return_value=Opener()):
            with self.assertRaises(ValueError):
                setup.check_connection("https://x.invalid/v1", "m", KEY, "none",
                                       Slots(tempfile.mkdtemp(prefix="snaplab-slot-"), 1))
        self.assertIsNone(seen["timeout"])                     # was 30 s: a slower model failed the setup


if __name__ == "__main__":
    unittest.main()
