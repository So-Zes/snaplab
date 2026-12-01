"""SnapCode reliability (third review, 2026-12-02): no false failures, no lost work, no limits nobody asked for.

Synthetic data only: a fake SSH peer over real pipes, a fake model server on a random loopback port, no API calls."""
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from helpers import fake_credentials, make_app, onboard, wait_until
from snaplab.harnesses import remote, wsl
from snaplab.harnesses import remote_worker as files
from snaplab.harnesses.adapters import NO_TIMEOUT_S
from snaplab.harnesses.base import TurnResult
from snaplab.sessions import Control

# The worker side of a turn, as a script: reads the request and uploads like remote_worker.main, then acts by the
# "mode:" word in the prompt.
FAKE_WORKER = r'''
import base64, json, os, sys, time

def emit(**event):
    print(json.dumps(event), flush=True)

request = json.loads(sys.stdin.buffer.readline())
emit(kind="need", paths=sorted(request["manifest"]), local=0)
files = {}
while True:
    item = json.loads(sys.stdin.buffer.readline())
    if item.get("kind") == "start":
        break
    files[item["path"]] = base64.b64decode(item["data"])
sent = dict(files)
prompt = request["prompt"]
mode = prompt.split("mode:", 1)[1].split()[0] if "mode:" in prompt else "done"

def finish(exit_code=0, stopped=False):
    for name, raw in files.items():
        if sent.get(name) != raw:
            emit(kind="file", path=name, data=base64.b64encode(raw).decode())
    emit(kind="deleted", paths=sorted(n for n in sent if n not in files))
    event = {"kind": "complete", "exit_code": exit_code}
    if stopped:
        event["stopped"] = True
    print(json.dumps(event), flush=True)

if mode in ("stop", "ignore-stop"):
    emit(kind="codex", event={"type": "item.completed", "item": {"type": "agent_message", "text": "Working on it."}})
    if mode == "ignore-stop":
        time.sleep(60)
        sys.exit(1)
    got = sys.stdin.buffer.read(1)
    if not got:
        sys.exit(1)
    files["partial.txt"] = b"made before Stop"
    finish(None, stopped=True)
    sys.exit(0)
if mode == "other-script":
    text = "作業はすべて終わりました。ファイルを作成して確認しました。"
elif mode == "no-summary":
    text = ""
else:
    text = "All done."
if text:
    emit(kind="codex", event={"type": "item.completed", "item": {"type": "agent_message", "text": text}})
emit(kind="codex", event={"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 5}})
files["out.txt"] = b"result"
files["timeout.txt"] = str(request["timeout"]).encode()
finish(1 if mode == "wrapper-exit" else 0)
if mode == "linger":
    sys.stdout.flush()
    os.close(1)
    time.sleep(40)
'''


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class RemoteTurnTest(unittest.TestCase):
    """harnesses/remote.py: how a turn is judged, Stop, and the steps before the job starts."""

    def setUp(self):
        self.creds = fake_credentials()
        self.creds.__enter__()
        self.addCleanup(self.creds.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, _, _ = make_app(tmp=self.tmp.name, codex={"backend": "ssh", "remote": {"host": "agent.invalid"}},
                                  sessions={"report_by_bot": False})
        self.addCleanup(self.app.archive.close)
        self.bot = onboard(self.app)["bot"]
        with patch("snaplab.gitops.available", return_value=False):
            self.project = self.app.create_project(name="Remote work", bot=self.bot["id"])
        with patch.object(self.app.sessions, "_start"), patch("snaplab.harnesses.remote.available", return_value=(True, "")):
            self.session = self.app.sessions.create(self.project, "codex", "Make a page", bot=self.bot["id"])
        self.sid = self.session["id"]
        self.folder = self.app.sessions.workdir(self.session, self.project)
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "input.txt").write_text("task input")
        self.ctl = Control(self.app.sessions, self.sid)
        # The translator saw a failed request on the way (a 502 the agent retried): it must not fail the turn.
        self.proxy = Mock(port=18499, incomplete=True, uncertain=True, last_error="model server answered 502",
                          calls=3, output_limit=0, length_count=1, call_limit_reached=False, checkpoint_required=False,
                          max_calls=0, fatal="")
        self.proxy.start.return_value = True
        self.script = Path(self.tmp.name) / "fake_worker.py"
        self.script.write_text(FAKE_WORKER, encoding="utf-8")
        self.real_popen = subprocess.Popen

    def fake_popen(self, command, **kw):
        if command[0] != "ssh":
            return self.real_popen(command, **kw)
        return self.real_popen([sys.executable, str(self.script)], **kw)

    def run_turn(self, prompt, session=None):
        with patch("snaplab.proxy.Translator", return_value=self.proxy), \
             patch("snaplab.harnesses.remote.subprocess.Popen", side_effect=self.fake_popen):
            return remote.run_turn(self.app, session or self.session, self.folder, prompt, self.ctl)

    def events(self):
        return self.app.store.session_events(self.sid)

    def test_a_finished_turn_is_done_although_a_request_failed_on_the_way(self):
        # A stale "_turn_deadline" in the session record no longer sets a time limit.
        res = self.run_turn("mode:done", {**self.session, "_turn_deadline": 1})
        self.assertTrue(res.ok, res.error)
        self.assertIsNone(res.error)
        self.assertEqual(res.last_message, "All done.")
        self.assertEqual((self.folder / "out.txt").read_text(), "result")
        self.assertEqual((self.folder / "timeout.txt").read_text(), "inf")
        self.proxy.stop.assert_called_once()

    def test_finished_without_a_summary_is_done(self):
        res = self.run_turn("mode:no-summary")
        self.assertTrue(res.ok, res.error)
        self.assertEqual(res.last_message, remote.NO_SUMMARY)

    def test_an_exit_code_after_the_agent_finished_does_not_fail_it(self):
        self.assertTrue(self.run_turn("mode:wrapper-exit").ok)

    def test_a_report_in_another_script_is_kept_and_not_a_failure(self):
        res = self.run_turn("mode:other-script")          # the room is English
        self.assertTrue(res.ok, res.error)
        self.assertIn("作業", res.last_message)
        self.assertTrue(any("not in the conversation's language" in str(e.get("text")) for e in self.events()))

    def test_ssh_that_stays_after_the_worker_finished_does_not_lose_the_files(self):
        started = time.monotonic()
        res = self.run_turn("mode:linger")
        self.assertTrue(res.ok, res.error)
        self.assertTrue((self.folder / "out.txt").exists())
        self.assertLess(time.monotonic() - started, 35)

    def test_first_stop_brings_the_files_back(self):
        out = {}
        worker = threading.Thread(target=lambda: out.setdefault("res", self.run_turn("mode:stop")))
        worker.start()
        self.assertTrue(wait_until(lambda: any(e.get("text") == "Working on it." for e in self.events()), 20))
        time.sleep(0.3)
        self.app.sessions.controls[self.sid] = self.ctl
        self.addCleanup(self.app.sessions.controls.pop, self.sid, None)
        with patch("snaplab.harnesses.codex.kill_tree") as kill:
            self.assertTrue(self.app.sessions.stop(self.sid))
            worker.join(30)
        kill.assert_not_called()
        res = out["res"]
        self.assertFalse(res.ok)
        self.assertEqual(res.error, "stopped")
        self.assertEqual((self.folder / "partial.txt").read_text(), "made before Stop")
        self.assertTrue(any("files made so far were brought back" in str(e.get("text")) for e in self.events()))

    def test_a_second_stop_ends_at_once(self):
        out = {}
        worker = threading.Thread(target=lambda: out.setdefault("res", self.run_turn("mode:ignore-stop")))
        worker.start()
        self.assertTrue(wait_until(lambda: any(e.get("text") == "Working on it." for e in self.events()), 20))
        time.sleep(0.3)
        self.app.sessions.controls[self.sid] = self.ctl
        self.addCleanup(self.app.sessions.controls.pop, self.sid, None)
        started = time.monotonic()
        self.assertTrue(self.app.sessions.stop(self.sid))
        time.sleep(1)
        self.assertTrue(worker.is_alive())                  # the worker was asked, not killed
        self.assertTrue(self.app.sessions.stop(self.sid))
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertLess(time.monotonic() - started, 25)
        self.assertEqual(out["res"].error, "stopped")
        self.assertTrue(self.ctl.forced)

    def test_a_permanent_model_problem_ends_the_turn_with_its_reason(self):
        out = {}
        worker = threading.Thread(target=lambda: out.setdefault("res", self.run_turn("mode:stop")))
        worker.start()
        self.assertTrue(wait_until(lambda: any(e.get("text") == "Working on it." for e in self.events()), 20))
        time.sleep(0.3)
        # The agent's model call was answered as final by the translator (proxy._Handler._permanent).
        self.proxy.fatal = "No API key is set on the SnapLab PC for this model. Add it in Settings > Models."
        worker.join(30)
        self.assertFalse(worker.is_alive())
        res = out["res"]
        self.assertFalse(res.ok)
        self.assertIn("No API key is set", res.error)
        self.assertIn("does not pass by waiting", res.error)
        self.assertEqual((self.folder / "partial.txt").read_text(), "made before Stop")
        self.assertFalse(res.extra.get("safe_fallback"))

    def test_a_private_file_name_is_named_and_nothing_starts(self):
        (self.folder / "cv-Taro.txt").write_text("hello")
        with patch.object(self.app.redactor, "contains_private", side_effect=lambda text, secrets=None: "Taro" in str(text)), \
             patch.object(self.app.redactor, "clean", side_effect=lambda text: str(text).replace("Taro", "[name]")), \
             patch("snaplab.proxy.Translator") as translator:
            res = remote.run_turn(self.app, self.session, self.folder, "mode:done", self.ctl)
        self.assertFalse(res.ok)
        self.assertIn("cv-[name].txt", res.error)
        self.assertNotIn("Taro", res.error)
        translator.assert_not_called()

    def test_a_failure_before_the_job_still_revokes_the_web_token(self):
        with patch("snaplab.web_mcp.WebMCP.activate", return_value="web-token"), \
             patch("snaplab.web_mcp.WebMCP.revoke") as revoke, \
             patch.object(self.app.models, "spec", side_effect=RuntimeError("model lookup failed")):
            with self.assertRaises(RuntimeError):
                remote.run_turn(self.app, self.session, self.folder, "mode:done", self.ctl)
        revoke.assert_called_once_with(self.sid)
        self.assertIsNone(self.ctl.on_stop)

    def test_a_returned_file_with_a_secret_stays_behind_alone(self):
        script = FAKE_WORKER.replace('files["out.txt"] = b"result"',
                                     'files["out.txt"] = b"result"\nfiles["leak.txt"] = request["token"].encode()')
        self.script.write_text(script, encoding="utf-8")
        res = self.run_turn("mode:done")
        self.assertTrue(res.ok, res.error)
        self.assertTrue((self.folder / "out.txt").exists())
        self.assertFalse((self.folder / "leak.txt").exists())
        self.assertEqual(res.extra["dropped_files"], ["leak.txt"])


class SshOptionTest(unittest.TestCase):
    """1-2: a user folder with a space (or a quote, or " #") in the ssh -o values."""

    def test_paths_are_quoted_only_when_needed(self):
        self.assertEqual(remote.option_path("/home/me/.snaplab/kh"), "/home/me/.snaplab/kh")
        self.assertEqual(remote.option_path(r"C:\Users\Taro\kh"), r"C:\Users\Taro\kh")
        quoted = remote.option_path(r"C:\Users\Taro Yamada\.snaplab\wsl\known_hosts")
        self.assertEqual(quoted, '"C:\\\\Users\\\\Taro Yamada\\\\.snaplab\\\\wsl\\\\known_hosts"')
        cmd = remote.ssh_command({"ssh_exe": "ssh", "ssh_port": 22, "user": "snaplab", "host": "127.0.0.1",
                                  "identity": r"C:\Users\Taro Yamada\id", "known_hosts": r"C:\Users\Taro Yamada\kh"}, 1, 2)
        self.assertIn('UserKnownHostsFile="C:\\\\Users\\\\Taro Yamada\\\\kh"', cmd)
        self.assertIn(r"C:\Users\Taro Yamada\id", cmd)          # -i is its own argument

    @unittest.skipUnless(os.name == "nt" and Path(os.environ.get("SYSTEMROOT", "C:/Windows"), "System32/OpenSSH/ssh.exe").exists(),
                         "Windows OpenSSH")
    def test_openssh_reads_each_path_as_one(self):
        ssh = str(Path(os.environ["SYSTEMROOT"], "System32/OpenSSH/ssh.exe"))
        for path in (r"C:\Users\Taro Yamada\.snaplab\wsl\known_hosts", r"C:\Users\O'Brien\kh", r"C:\Users\x #1\kh"):
            for option in ("IdentityAgent", "UserKnownHostsFile"):
                out = subprocess.run([ssh, "-F", "NUL", "-o", option + "=" + remote.option_path(path), "-G", "localhost"],
                                     capture_output=True, text=True, timeout=30)
                self.assertEqual(out.returncode, 0, out.stderr)
                line = next(x for x in out.stdout.splitlines() if x.startswith(option.lower() + " "))
                self.assertEqual(line.split(" ", 1)[1], path)


class LinkedRootTest(unittest.TestCase):
    """1-3: the data folder behind a junction (Windows) or a symlink: deliveries and transfers still work, and a link
    below the folder is still refused."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = Path(self.tmp.name)
        self.real = base / "real" / "work"
        self.real.mkdir(parents=True)
        (self.real / "out.png").write_bytes(b"\x89PNG\r\n\x1a\nhello")
        self.link = base / "link"
        if os.name == "nt":
            made = subprocess.run(["cmd", "/c", "mklink", "/J", str(self.link), str(base / "real")], capture_output=True)
            if made.returncode:
                self.skipTest("could not make a junction")
            self.addCleanup(lambda: os.rmdir(self.link) if self.link.exists() else None)
        else:
            os.symlink(base / "real", self.link)
        self.root = self.link / "work"

    def test_reading_and_returning_files_through_a_linked_data_folder(self):
        from snaplab.attachments import read_local
        self.assertEqual(read_local(self.root, "out.png"), b"\x89PNG\r\n\x1a\nhello")
        self.assertEqual(files.safe_path(self.root, "out.png"), Path(os.path.realpath(self.real / "out.png")))
        remote.apply_download(self.root, {"new/file.txt": b"new"}, ["out.png"], {"out.png": digest(b"x")})
        self.assertEqual((self.real / "new" / "file.txt").read_bytes(), b"new")
        self.assertFalse((self.real / "out.png").exists())

    def test_a_link_below_the_folder_is_still_refused(self):
        from snaplab.attachments import read_local
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("no")
        inner = self.real / "inner"
        if os.name == "nt":
            if subprocess.run(["cmd", "/c", "mklink", "/J", str(inner), str(outside)], capture_output=True).returncode:
                self.skipTest("could not make a junction")
            self.addCleanup(lambda: os.rmdir(inner) if inner.exists() else None)
        else:
            os.symlink(outside, inner)
        with self.assertRaises(ValueError):
            read_local(self.root, "inner/secret.txt")
        with self.assertRaises(ValueError):
            files.safe_path(self.root, "inner/secret.txt")


class LedgerTest(unittest.TestCase):
    """1-4: one read and at most one write of context/state.json per sync, however many sessions there are."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, _, _ = make_app(tmp=self.tmp.name)
        self.addCleanup(self.app.archive.close)
        self.bot = onboard(self.app)["bot"]
        with patch("snaplab.gitops.available", return_value=False):
            project = self.app.create_project(name="Ledger", bot=self.bot["id"])
        for i in range(60):
            self.app.store.save_session({"id": f"s-{i:08x}", "project": project["id"], "bot": self.bot["id"],
                                         "title": f"work {i}", "status": "review", "created": f"2026-12-01T00:{i:02d}:00"})

    @contextmanager
    def counted(self):
        st, counts = self.app.store, {"read": 0, "write": 0}
        read, write = st.read_json, st.write_json

        def counting_read(name, default):
            counts["read"] += "state.json" in str(name)
            return read(name, default)

        def counting_write(name, data):
            counts["write"] += "state.json" in str(name)
            return write(name, data)
        with patch.object(st, "read_json", side_effect=counting_read), patch.object(st, "write_json", side_effect=counting_write):
            yield counts

    def test_sync_reads_and_writes_the_state_once(self):
        s = self.app.store.session("s-00000003")
        self.app.store.write_json(self.app.store.path("sessions", "s-00000003.json"), {**s, "status": "failed"})
        with self.counted() as counts:
            view = self.app.ledger.concise(self.bot)
        self.assertLessEqual(counts["read"], 2)
        self.assertEqual(counts["write"], 1)
        self.assertEqual(view["items"][0]["status"], "failed")            # the change is there
        with self.counted() as counts:
            self.app.ledger.concise(self.bot)
        self.assertEqual(counts, {"read": 0, "write": 0})                  # nothing changed: kept in memory
        rows = self.app.store.read_json("context/state.json", {})
        self.assertEqual(rows["work:s-00000003"]["value"]["status"], "failed")
        self.assertEqual(len([k for k in rows if k.startswith("work:")]), 60)

    def test_a_single_record_still_writes_at_once(self):
        s = {**self.app.store.session("s-00000004"), "status": "failed"}
        self.app.ledger.record("work", s)
        self.assertEqual(self.app.store.read_json("context/state.json", {})["work:s-00000004"]["value"]["status"], "failed")


class TranslatorTest(unittest.TestCase):
    """1-5 and permanent problems: the translator's flags describe its latest request; only the user's call limit
    refuses requests; a missing key or a refused key is answered as final and kept as the turn's reason."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.answers = []

        test = self

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                status = test.answers.pop(0) if test.answers else 200
                if status != 200:
                    body = json.dumps({"error": {"message": "synthetic " + str(status)}}).encode()
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Connection", "close")
                self.end_headers()
                for ev in ({"choices": [{"delta": {"content": "Done."}, "finish_reason": None}]},
                           {"choices": [{"delta": {}, "finish_reason": "stop"}]},
                           {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2}}):
                    self.wfile.write(b"data: " + json.dumps(ev).encode() + b"\n\n")
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self.up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.up.daemon_threads = True
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self.addCleanup(self.up.server_close)
        self.addCleanup(self.up.shutdown)
        from snaplab.slots import Slots
        self.target = {"name": "m", "model": "m", "base_url": f"http://127.0.0.1:{self.up.server_address[1]}",
                       "key": "sk-synthetic", "api_key_env": "SYNTHETIC_KEY", "user_agent": "t", "timeout_s": None,
                       "effort_style": "none", "extra": {}, "slots": Slots(Path(self.tmp.name) / "locks", 2),
                       "context_limit": 32768,
                       "capabilities": {"protocol": "chat", "tools": True, "stream_usage": True, "token_parameter": "max_tokens"}}

    def translator(self, **kw):
        from snaplab.proxy import Translator
        t = Translator(port=0, api_cfg={"base_url": "http://invalid", "model": "m"}, slots=None, key_fn=lambda: None,
                       token="tok", log_path=Path(self.tmp.name) / "proxy.log", resolve=lambda _m: self.target, **kw)
        self.assertTrue(t.start())
        self.addCleanup(t.stop)
        return t

    def post(self, t):
        import urllib.error
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{t.port}/v1/responses", method="POST",
                                     data=json.dumps({"model": "m", "input": [{"role": "user", "content": "hi"}],
                                                      "stream": True}).encode(),
                                     headers={"Authorization": "Bearer tok", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                r.read()
                return r.status, ""
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "replace")

    def test_a_retry_that_works_clears_the_failure(self):
        t = self.translator(max_calls=3)
        self.answers[:] = [502]
        self.assertEqual(self.post(t)[0], 502)
        self.assertTrue(t.uncertain)
        self.assertIn("502", t.last_error)
        self.assertEqual(self.post(t)[0], 200)            # the same request again is not refused as a duplicate
        self.assertFalse(t.uncertain or t.incomplete)
        self.assertEqual(t.last_error, "")
        self.assertEqual(t.fatal, "")
        self.assertIsNotNone(t.activity()["last"])
        self.assertEqual(t.activity()["open"], 0)
        self.assertEqual(self.post(t)[0], 200)
        self.assertEqual(self.post(t)[0], 409)            # the user's own limit (3 calls) still applies
        self.assertTrue(t.call_limit_reached)

    def test_no_key_is_final(self):
        self.target["key"] = ""
        t = self.translator()
        status, body = self.post(t)
        self.assertEqual(status, 401)
        self.assertIn("No API key is set", body)
        self.assertIn("No API key is set", t.fatal)

    def test_a_refused_key_is_final_and_a_busy_server_is_not(self):
        t = self.translator()
        self.answers[:] = [503]
        self.assertEqual(self.post(t)[0], 503)
        self.assertEqual(t.fatal, "")
        self.answers[:] = [401]
        status, body = self.post(t)
        self.assertEqual(status, 401)
        self.assertIn("refused the work (401", t.fatal)
        self.assertEqual(json.loads(body)["error"]["code"], "snaplab_permanent")

    def test_an_app_model_cannot_serve_snapcode(self):
        self.target.update(key=None, kind="codex_cli")
        from snaplab.models import CLI_KINDS
        self.target["kind"] = CLI_KINDS[0]
        t = self.translator()
        self.assertEqual(self.post(t)[0], 400)
        self.assertIn("app on this PC", t.fatal)

    def test_connections_are_not_capped_at_sixteen(self):
        from snaplab.proxy import MAX_CONNECTIONS
        self.assertGreaterEqual(MAX_CONNECTIONS, 1024)


class ModelReadyTest(unittest.TestCase):
    """A harness whose model route cannot work is never chosen or started."""

    def test_model_ready(self):
        app = SimpleNamespace(models=SimpleNamespace(override=None, is_cli=lambda m, k: m == "cli",
                                                     has_key=lambda m, k: m == "keyed"))
        self.assertEqual(remote.model_ready(app, "keyed"), (True, ""))
        self.assertEqual(remote.model_ready(app, "nokey"), (False, "API key not set"))
        self.assertIn("app on this PC", remote.model_ready(app, "cli")[1])
        from snaplab.models import ConfigError

        def gone(m, k):
            raise ConfigError("The selected model is no longer configured.")
        app.models.is_cli = gone
        self.assertIn("no longer configured", remote.model_ready(app, "x")[1])

    def test_a_session_does_not_start_with_a_model_that_cannot_work(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app, _, _ = make_app(tmp=tmp.name, codex={"backend": "ssh", "remote": {"host": "agent.invalid"}})
        self.addCleanup(app.archive.close)
        bot = onboard(app)["bot"]
        with patch("snaplab.gitops.available", return_value=False):
            project = app.create_project(name="P", bot=bot["id"])
        with patch.object(app.sessions, "_start") as start, \
             patch("snaplab.harnesses.remote.available", return_value=(True, "")), \
             patch("snaplab.harnesses.remote.model_ready", return_value=(False, "API key not set")):
            with self.assertRaises(ValueError) as caught:
                app.sessions.create(project, "pi", "Make a game", bot=bot["id"])
        self.assertIn("API key not set", str(caught.exception))
        start.assert_not_called()
        self.assertEqual(app.store.sessions(), [])


class WorkerTest(unittest.TestCase):
    """remote_worker: work of a cut-off turn is kept, Stop sends the files back, end of input keeps them."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)
        (self.home / "jobs").mkdir()

    def sync(self, sid, pc):
        folder = self.home / "jobs" / sid
        folder.mkdir(exist_ok=True)
        events = []
        request = {"sid": sid, "manifest": {n: digest(r) for n, r in pc.items()}}

        class Wire:
            lines = None

            def readline(self, limit=-1):
                if self.lines is None:
                    need = next(e for e in events if e["kind"] == "need")["paths"]
                    self.lines = [json.dumps({"path": n, "data": base64.b64encode(pc[n]).decode()}).encode() + b"\n"
                                  for n in need] + [b'{"kind":"start"}\n']
                return self.lines.pop(0)
        with patch.object(files.sys, "stdin", SimpleNamespace(buffer=Wire())), \
             patch.object(files, "emit", side_effect=events.append):
            wanted, _ = files.sync(request, folder, self.home)
        return folder, events, wanted

    def test_adoptable(self):
        base = {"a": "1", "b": "2", ".snaplab/attachments.json": "3"}
        current = {"a": "9", "c": "4", ".snaplab/attachments.json": "5"}          # a edited, b deleted, c new
        self.assertEqual(files.adoptable(current, dict(base), base), {"a", "b", "c"})
        self.assertEqual(files.adoptable(current, {**base, "a": "7"}, base), {"b", "c"})   # the PC changed a too
        self.assertEqual(files.adoptable(current, base, None), set())                     # no record: as before

    def test_a_cut_off_turn_is_taken_up_by_the_next(self):
        pc = {"a.txt": b"a", "b.txt": b"b"}
        folder, _, _ = self.sync("s-1", pc)
        (folder / "a.txt").write_bytes(b"edited by the cut-off turn")
        (folder / "new.txt").write_bytes(b"made by the cut-off turn")
        (folder / "b.txt").unlink()
        _, events, wanted = self.sync("s-1", pc)
        self.assertEqual(next(e for e in events if e["kind"] == "need")["paths"], [])
        self.assertFalse(any(e["kind"] == "recovery" for e in events))
        self.assertEqual(next(e for e in events if e["kind"] == "adopted")["count"], 3)
        self.assertEqual((folder / "a.txt").read_bytes(), b"edited by the cut-off turn")
        self.assertFalse((folder / "b.txt").exists())
        final, _ = files.manifest(folder, {})
        self.assertEqual(sorted(n for n in final if wanted.get(n) != final[n]), ["a.txt", "new.txt"])
        self.assertEqual(sorted(n for n in wanted if n not in final), ["b.txt"])

    def request(self):
        return {"sid": "s-run", "manifest": {}, "token": "t", "config": "", "instructions": "", "prompt": "work",
                "codex_bin": ".local/bin/codex", "timeout": 30, "test_timeout": 10, "test_command": "",
                "helpers": {"adapters.py": Path(remote.__file__).with_name("adapters.py").read_text(encoding="utf-8")}}

    def run_worker(self, signal):
        job = self.home / "jobs" / "s-run"
        job.mkdir()

        def execute(cmd, folder, env, prompt, cancel, timeout, **kw):
            (folder / "made.txt").write_text("made before Stop")
            cancel.wait(10)
            return None, ""
        events = []
        with patch.object(files.sys, "stdin", SimpleNamespace(buffer=io.BytesIO(b'{"kind":"start"}\n'))), \
             patch.object(files, "execute", side_effect=execute), patch.object(files, "stdin_signal", return_value=signal), \
             patch.object(files, "emit", side_effect=events.append):
            code = files.run(self.request(), job, self.home)
        return code, events

    def test_stop_sends_the_files_back(self):
        code, events = self.run_worker(b"S")
        self.assertEqual(code, 0)
        self.assertIn("made.txt", [e.get("path") for e in events])
        self.assertEqual(events[-1], {"kind": "complete", "exit_code": None, "stopped": True})

    def test_end_of_input_keeps_the_files_for_the_next_turn(self):
        code, events = self.run_worker(b"")
        self.assertEqual(code, 1)
        self.assertFalse(any(e.get("kind") in ("file", "complete") for e in events))
        self.assertTrue((self.home / "jobs" / "s-run" / "made.txt").exists())

    @unittest.skipUnless(os.name == "posix", "process groups")
    def test_codex_that_stays_after_its_turn_is_ended_as_finished(self):
        script = Path(self.tmp.name) / "lingering.py"
        script.write_text('import json,time\nprint(json.dumps({"type":"turn.completed"}),flush=True)\ntime.sleep(60)\n')
        with patch.object(files, "DONE_GRACE_S", 0.5), patch.object(files, "emit"):
            started = time.monotonic()
            code, _ = files.execute([sys.executable, str(script)], self.tmp.name, dict(os.environ), "", threading.Event(),
                                    float("inf"), events=True)
        self.assertEqual(code, 0)
        self.assertLess(time.monotonic() - started, 20)


class SessionsTest(unittest.TestCase):
    """sessions.py: Stop, restarts, and how a turn's status is decided."""

    def setUp(self):
        self.creds = fake_credentials()
        self.creds.__enter__()
        self.addCleanup(self.creds.__exit__, None, None, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, _, _ = make_app(tmp=self.tmp.name, codex={"backend": "ssh", "remote": {"host": "agent.invalid"}},
                                  sessions={"report_by_bot": False})
        self.addCleanup(self.app.archive.close)
        self.bot = onboard(self.app)["bot"]
        with patch("snaplab.gitops.available", return_value=False):
            self.project = self.app.create_project(name="Example", bot=self.bot["id"])

    def new_session(self, prompt="Fix code"):
        with patch.object(self.app.sessions, "_start"), patch("snaplab.harnesses.remote.available", return_value=(True, "")):
            return self.app.sessions.create(self.project, prompt=prompt, started_by=self.bot["id"])

    def test_first_stop_asks_and_second_stop_ends(self):
        ctl = Control(self.app.sessions, "s-0000beef")
        ctl.on_stop = Mock(return_value=True)
        ctl.proc = Mock()
        self.app.sessions.controls["s-0000beef"] = ctl
        self.addCleanup(self.app.sessions.controls.pop, "s-0000beef", None)
        with patch("snaplab.harnesses.codex.kill_tree") as kill:
            self.assertTrue(self.app.sessions.stop("s-0000beef"))
            kill.assert_not_called()
            self.assertTrue(ctl.cancelled())
            self.assertTrue(self.app.sessions.stop("s-0000beef"))
            kill.assert_called_once_with(ctl.proc)
        ctl.on_stop.assert_called_once()
        self.assertTrue(ctl.forced)

    def test_queued_sessions_are_recovered_and_their_first_turn_runs(self):
        never = self.new_session("Build the game")
        later = self.new_session("Second one")
        self.app.store.save_session({**self.app.store.session(later["id"]), "status": "queued", "turns": 2})
        self.assertEqual(self.app.store.session(never["id"])["status"], "queued")
        with patch.object(self.app.sessions, "_start") as start:
            self.app.sessions.recover(resume=True)
        for s in (never, later):
            self.assertEqual(self.app.store.session(s["id"])["status"], "stopped")
        calls = {c.args[0]: c for c in start.call_args_list}
        self.assertEqual(calls[never["id"]].args[1], "Build the game")
        self.assertTrue(calls[never["id"]].kwargs["first"])
        self.assertEqual(calls[later["id"]].args[1], self.app.sessions.RESUME_PROMPT)

    def test_a_turn_finished_before_stop_keeps_its_result(self):
        s = self.new_session()
        ctl = Control(self.app.sessions, s["id"])

        def finished(session, folder, task, ctl_, first):
            ctl_.cancel.set()                                   # Stop arrived as the agent finished
            return TurnResult(ok=True, last_message="")
        with patch.object(self.app.sessions.harnesses["pi"], "run_turn", side_effect=finished):
            self.app.sessions._turn(s["id"], "Fix code", True, ctl)
        saved = self.app.store.session(s["id"])
        self.assertEqual(saved["status"], "done", saved.get("error"))
        self.assertEqual(saved["last_message"], remote.NO_SUMMARY)

    def test_result_card_names_kept_aside_and_dropped_files(self):
        from snaplab.sessions import result_card_text
        text = result_card_text({"session": "s-1", "status": "review", "turn": 2, "duration_s": 3,
                                 "recovery": {"folder": "s-1-recovery-x", "paths": ["a.txt"]},
                                 "dropped_files": ["leak.txt"]})
        self.assertIn("s-1-recovery-x", text)
        self.assertIn("a.txt", text)
        self.assertIn("leak.txt", text)


class BotOnlyTest(unittest.TestCase):
    """The "bot only" harness: a passing server error waits and goes on; the conversation is kept after a failure."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, _, _ = make_app(tmp=self.tmp.name)
        self.addCleanup(self.app.archive.close)
        self.bot = onboard(self.app)["bot"]
        with patch("snaplab.gitops.available", return_value=False):
            self.project = self.app.create_project(name="Notes", bot=self.bot["id"])
        with patch.object(self.app.sessions, "_start"):
            self.session = self.app.sessions.create(self.project, "bot", "Collect notes", bot=self.bot["id"])
        self.folder = self.app.sessions.workdir(self.session, self.project)
        self.ctl = Control(self.app.sessions, self.session["id"])
        self.harness = self.app.sessions.harnesses["bot"]

    def convo(self):
        return self.app.store.read_json(self.app.store.path("sessions", f"{self.session['id']}.convo.json"), None)

    def test_a_busy_server_is_waited_for(self):
        from snaplab.llm import ApiError
        calls = []

        def loop(llm, convo, *a, **kw):
            calls.append(len(convo))
            if len(calls) == 1:
                convo.append({"role": "assistant", "content": "", "tool_calls": [
                    {"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}}]})
                convo.append({"role": "tool", "tool_call_id": "c1", "content": "notes.md"})
                raise ApiError(503, "server-side problem", "busy")
            return SimpleNamespace(text="Collected.", input_tokens=1, output_tokens=1, calls=1)
        with patch("snaplab.harnesses.bot.run_loop", side_effect=loop):
            res = self.harness.run_turn(self.session, self.folder, "Collect notes", self.ctl, True)
        self.assertTrue(res.ok, res.error)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[1], calls[0] + 2)                 # the second try goes on from the step already done
        self.assertTrue(any("trying again" in str(e.get("text")) for e in self.app.store.session_events(self.session["id"])))

    def test_a_refused_key_fails_at_once_and_keeps_the_steps(self):
        from snaplab.llm import ApiError

        def loop(llm, convo, *a, **kw):
            convo.append({"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "list_files", "arguments": "{}"}},
                {"id": "c2", "type": "function", "function": {"name": "read_file", "arguments": "{}"}}]})
            convo.append({"role": "tool", "tool_call_id": "c1", "content": "notes.md"})
            raise ApiError(401, "the API key was not accepted")
        with patch("snaplab.harnesses.bot.run_loop", side_effect=loop) as run:
            res = self.harness.run_turn(self.session, self.folder, "Collect notes", self.ctl, True)
        self.assertFalse(res.ok)
        self.assertEqual(run.call_count, 1)
        saved = self.convo()
        self.assertEqual([m.get("tool_call_id") for m in saved if m.get("role") == "tool"], ["c1", "c2"])


class WslWorkerTest(unittest.TestCase):
    """3-3: a job that fails before it starts gives its place back, so the worker and its lock are released."""

    def test_a_failing_address_lookup_releases_the_worker(self):
        entered = []

        @contextmanager
        def fake(name):
            entered.append(name + " in")
            try:
                yield {"host": "127.0.0.1"}
            finally:
                entered.append(name + " out")
        saved = dict(wsl._shared)
        self.addCleanup(wsl._shared.update, saved)
        wsl._shared.update(jobs=0, cfg=None, stop=None, lock=None)
        with patch.object(wsl, "exclusive", lambda cancelled=None: fake("lock")), \
             patch.object(wsl, "_boot", lambda **kw: fake("boot")), \
             patch.object(wsl, "host_addresses", side_effect=RuntimeError("no interfaces")):
            with self.assertRaises(RuntimeError):
                with wsl.worker():
                    pass
        self.assertEqual(wsl._shared["jobs"], 0)
        self.assertEqual(entered, ["lock in", "boot in", "boot out", "lock out"])


class ConfigTest(unittest.TestCase):
    """No retry limit, idle cut or start-up limit of SnapLab's own in the agents' settings."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.app, _, _ = make_app(tmp=self.tmp.name)
        self.addCleanup(self.app.archive.close)

    def test_remote_codex(self):
        parsed = tomllib.loads(remote.config_text(self.app, None, 34000))
        self.assertEqual(parsed["model_providers"]["snaplab"]["stream_idle_timeout_ms"], NO_TIMEOUT_S * 1000)
        self.assertEqual(parsed["model_providers"]["snaplab"]["request_max_retries"], 100)

    def test_local_codex(self):
        from snaplab.harnesses import codex
        with patch.object(codex, "base_instructions", return_value=None):
            parsed = tomllib.loads(codex.config_text(self.app, workspace=Path(self.tmp.name), git_dir=None, sid="s-00000001"))
        provider = parsed["model_providers"]["snaplab"]
        self.assertEqual((provider["request_max_retries"], provider["stream_max_retries"]), (100, 100))
        self.assertEqual(provider["stream_idle_timeout_ms"], NO_TIMEOUT_S * 1000)
        self.assertEqual(parsed["mcp_servers"]["snaplab_web"]["startup_timeout_sec"], NO_TIMEOUT_S)

    def test_everyday_packages_in_the_workspace_setup(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
        self.addCleanup(sys.path.remove, str(Path(__file__).resolve().parents[1] / "tools"))
        import setup_wsl
        for name in ("fonts-noto-cjk", "fonts-noto-color-emoji", "python3-matplotlib", "python3-pip"):
            self.assertIn(name, setup_wsl.EVERYDAY_PACKAGES)


class DecisionWatchTest(unittest.TestCase):
    """A model that is writing its reply is progress for the decision watch."""

    def test_model_output_counts_as_progress(self):
        from snaplab.decision_watch import DecisionWatch
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        app, _, _ = make_app(tmp=tmp.name)
        self.addCleanup(app.archive.close)
        now = time.time()
        import datetime as dt
        old = dt.datetime.fromtimestamp(now - 1800).astimezone().isoformat()
        app.store.save_session({"id": "s-0000abcd", "project": "p-00000001", "status": "running", "started": old,
                                "harness": "pi", "title": "Long work"})
        app.store.session_event("s-0000abcd", {"kind": "start", "text": "npm run build", "ts": old})
        watch = DecisionWatch(app, decide=lambda state: (0.9, 0))
        self.assertGreater(watch.candidates(now)[0]["quiet_s"], 1700)
        ctl = SimpleNamespace(activity=lambda: {"last": now - 30, "open": 1, "open_since": now - 600})
        app.sessions.controls["s-0000abcd"] = ctl
        self.addCleanup(app.sessions.controls.pop, "s-0000abcd", None)
        c = watch.candidates(now)[0]
        self.assertLess(c["quiet_s"], 60)
        self.assertIn("model request has been open for 10.0 minutes", c["detail"])


class BrowserPanelTest(unittest.TestCase):
    """browser_live: a restored tab on a dead local address, and a device that joins a shown browser."""

    def lb(self):
        from snaplab.browser_live import LiveBrowser
        manager = SimpleNamespace(app=SimpleNamespace(bus=Mock(), log=Mock()), turn_running=lambda sid: False)
        return LiveBrowser(manager, "s-0000abcd")

    def test_local_tabs_open_a_blank_page_between_turns(self):
        lb = self.lb()
        lb.targets = {"T1": {"url": "http://127.0.0.1:33477/index.html", "title": ""},
                      "T2": {"url": "https://example.com/", "title": "Example"},
                      "T3": {"url": "http://localhost:8080", "title": ""}}
        calls = []
        lb.cmd = lambda method, params=None, session=None, timeout=15: (calls.append((method, params, session))
                                                                          or {"sessionId": "S"})
        lb._blank_local_pages()
        navigated = [c for c in calls if c[0] == "Page.navigate"]
        self.assertEqual(len(navigated), 2)
        self.assertEqual({c[1]["url"] for c in navigated}, {"about:blank"})
        self.assertEqual(lb.targets["T2"]["url"], "https://example.com/")
        self.assertEqual(lb.targets["T1"]["url"], "about:blank")

    def test_a_joining_device_gets_the_tabs(self):
        lb = self.lb()
        lb.cmd = lambda method, params=None, session=None, timeout=15: {"targetInfos": [
            {"targetId": "T1", "type": "page", "url": "https://example.com/", "title": "Example"}]}
        lb._fit = Mock()
        lb._still_frame = Mock()
        lb._refresh()
        self.assertEqual([t["url"] for t in lb.view()["tabs"]], ["https://example.com/"])
        lb._fit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
