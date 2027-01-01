"""Automatic updates (snaplab/updater.py, snaplab/update_runner.py), 1.3.

A local bare git repository stands in for GitHub (tags v1.2.2 -> v1.3.0 -> a broken v1.3.1), a local HTTP server stands
in for the releases API, and a tiny stand-in for `snaplab.py serve` (it answers /healthz with the VERSION of the folder
it runs from and stops on data/stop) lets the runner really stop, switch, start, check and go back. No network.
"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from helpers import OWNER, make_app, onboard, wait_until

from snaplab import update_runner as ur
from snaplab import updater as up

GIT = ur.find_git()

STUB = r'''
import json, os, re, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
HERE = Path(__file__).resolve().parent
VERSION = re.search(r'VERSION = "([^"]+)"', (HERE / "snaplab" / "__init__.py").read_text()).group(1)
DATA = Path(os.environ["FAKE_DATA"])
PORT = int(os.environ["FAKE_PORT"])
if (HERE / "BROKEN").exists():
    sys.exit(3)
deploy = DATA / "deploy.json"
seen = json.loads(deploy.read_text()) if deploy.exists() else None
(DATA / f"started-{VERSION}.json").write_text(json.dumps({"deploy": seen, "pid": os.getpid(), "argv": sys.argv}))
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        body = json.dumps({"ok": True, "app": "snaplab", "version": VERSION}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)
    def log_message(self, *a):
        pass
srv = ThreadingHTTPServer(("127.0.0.1", PORT), H)
(DATA / "server.json").write_text(json.dumps({"pid": os.getpid()}))
def watch():
    while True:
        if (DATA / "stop").exists():
            (DATA / "stop").unlink()
            srv.shutdown()
            return
        time.sleep(0.1)
threading.Thread(target=watch, daemon=True).start()
srv.serve_forever()
srv.server_close()
'''


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sh(cwd, *args):
    out = subprocess.run([GIT, "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "core.autocrlf=false",
                          *args], cwd=cwd, capture_output=True, text=True)
    if out.returncode:
        raise AssertionError(f"git {args}: {out.stderr}")
    return out.stdout.strip()


def make_repos(tmp: Path):
    """origin.git (the stand-in for GitHub) with v1.2.2, v1.3.0 (adds requirements.txt) and a broken v1.3.1; and an
    installation cloned from it at v1.2.2 on main."""
    work, bare, app = tmp / "work", tmp / "origin.git", tmp / "app"
    (work / "snaplab").mkdir(parents=True)
    sh(tmp, "init", "-q", "-b", "main", str(work))
    (work / ".gitattributes").write_text("* text=auto eol=lf\n")
    (work / ".gitignore").write_text("__pycache__/\n")
    (work / "snaplab.py").write_text(STUB)
    (work / "tools").mkdir()
    (work / "tools" / "setup_worker.sh").write_text("echo worker 1\n")

    def release(version, extra=None, broken=False):
        (work / "snaplab" / "__init__.py").write_text(f'VERSION = "{version}"\n')
        for name, text in (extra or {}).items():
            (work / name).write_text(text)
        if broken:
            (work / "BROKEN").write_text("x")
        sh(work, "add", "-A")
        sh(work, "commit", "-q", "-m", f"Version {version}")
        sh(work, "tag", f"v{version}")
    release("1.2.2")
    release("1.3.0", {"requirements.txt": "# none needed in the test\n"})
    release("1.3.1", broken=True)
    sh(tmp, "clone", "-q", "--bare", str(work), str(bare))
    sh(tmp, "clone", "-q", "--branch", "main", str(bare), str(app))
    sh(app, "reset", "-q", "--hard", "v1.2.2")
    return work, bare, app


class FakeReleases:
    """GET /releases/latest like api.github.com: an ETag, 304 for the same ETag, or a refusal (rate limit)."""

    def __init__(self):
        self.release = None
        self.refuse = False
        self.requests = []
        fake = self

        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                fake.requests.append(dict(self.headers))
                if fake.refuse:
                    self.send_response(403)
                    self.end_headers()
                    return
                body = json.dumps(fake.release).encode()
                etag = f'W/"{abs(hash(body))}"'
                if self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("ETag", etag)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/repos/So-Zes/snaplab/releases/latest"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def publish(self, version, body="", prerelease=False):
        self.release = {"tag_name": f"v{version}", "name": f"SnapLab {version}", "body": body, "draft": False,
                        "prerelease": prerelease, "published_at": "2026-12-02T00:00:00Z",
                        "html_url": f"https://github.com/So-Zes/snaplab/releases/tag/v{version}"}

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@unittest.skipIf(GIT is None, "git is not installed")
class UpdaterTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="snaplab-updater-"))
        self.work, self.bare, self.root = make_repos(self.tmp)
        self.api = FakeReleases()
        self.addCleanup(self.api.close)
        self.app, _, self.sent = make_app(tmp=str(self.tmp / "inst"), updates={"repo": str(self.bare), "api": self.api.url})
        self.addCleanup(self.app.archive.close)
        self.procs = []
        self.addCleanup(self.stop_stubs)

    def updater(self, version="1.2.2", **kw) -> up.Updater:
        u = up.Updater(self.app, root=self.root, version=version, **kw)
        self.app.updater = u
        return u

    # ---- the stand-in server
    def start_stub(self, port):
        env = dict(os.environ, FAKE_DATA=str(self.app.store.dir), FAKE_PORT=str(port))
        p = subprocess.Popen([sys.executable, str(self.root / "snaplab.py"), "serve"], env=env, cwd=self.root,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        self.assertTrue(wait_until(lambda: ur.health(f"http://127.0.0.1:{port}/healthz", 0.5), 20), "stub did not start")
        return p

    def stop_stubs(self):
        for _ in range(3):
            pid = None
            try:
                pid = json.loads((self.app.store.dir / "server.json").read_text()).get("pid")
            except (OSError, ValueError):
                pass
            if pid and ur.alive(pid):
                (self.app.store.dir / "stop").write_text("stop")
                wait_until(lambda: not ur.alive(pid), 10)
                ur.end_process(pid)
        for p in self.procs:
            if p.poll() is None:
                p.kill()
                p.wait(10)

    def plan_for(self, u, release, port, by="you"):
        with patch.object(u, "restart_method", return_value={
                "method": "respawn", "argv": [sys.executable, str(self.root / "snaplab.py"), "serve"], "cwd": str(self.root)}), \
             patch.object(u, "health_target", return_value={
                "url": f"http://127.0.0.1:{port}/healthz", "instance": None, "start_timeout_s": 30,
                "stop_timeout_s": 20, "stable_s": 0.5}):
            return u.prepare(release, by)


class VersionsAndAddressesTest(unittest.TestCase):
    def test_versions(self):
        self.assertEqual(ur.parse_version("v1.3.0"), (1, 3, 0))
        self.assertEqual(ur.parse_version("1.10.2"), (1, 10, 2))
        self.assertIsNone(ur.parse_version("v1.3.0-rc1"))
        self.assertIsNone(ur.parse_version("latest"))
        self.assertTrue(ur.newer("1.10.0", "1.9.9"))
        self.assertFalse(ur.newer("1.3.0", "1.3.0"))
        self.assertFalse(ur.newer("1.2.9", "1.3.0"))
        self.assertFalse(ur.newer("garbage", "1.3.0"))

    def test_the_official_repository_in_every_spelling(self):
        for url in ("https://github.com/So-Zes/snaplab.git", "https://github.com/So-Zes/snaplab",
                    "https://github.com/so-zes/snaplab/", "git@github.com:So-Zes/snaplab.git",
                    "ssh://git@github.com/So-Zes/snaplab"):
            self.assertTrue(ur.same_repo(url, up.OFFICIAL_REPO), url)
        for url in ("https://github.com/So-Zes/snaplab-fork.git", "https://github.com/Other/snaplab.git",
                    "https://github.com.example.net/So-Zes/snaplab.git", "", "C:/snaplab"):
            self.assertFalse(ur.same_repo(url, up.OFFICIAL_REPO), url)


class RunnerLockTest(unittest.TestCase):
    def test_a_lock_left_by_a_runner_that_died_long_ago_is_not_held(self):
        lock = Path(tempfile.mkdtemp(prefix="snaplab-lock-")) / "runner.lock"
        self.assertIsNone(ur.lock_owner(lock))
        lock.write_text(str(os.getpid()))
        self.assertEqual(ur.lock_owner(lock), os.getpid())
        old = time.time() - ur.LOCK_STALE_S - 60
        os.utime(lock, (old, old))
        self.assertIsNone(ur.lock_owner(lock), "a pid Windows gave to another process later does not hold it")


class QuietTimeRuleTest(unittest.TestCase):
    def rule(self, **kw):
        args = dict(quiet_looks=0, need_looks=2)
        args.update(kw)
        return up.should_install(**args)

    def test_two_quiet_looks_in_a_row(self):
        self.assertIsNone(self.rule(quiet_looks=1))
        self.assertEqual(self.rule(quiet_looks=2), "quiet")

    def test_only_a_quiet_moment_installs(self):
        # 1.3.1: no night install while work goes on (So, 2026-12-02); the Update button is there meanwhile.
        self.assertIsNone(self.rule(quiet_looks=0))


class CheckTest(UpdaterTestBase):
    def test_the_releases_api_with_an_etag(self):
        self.api.publish("1.3.0", "**New:** automatic updates")
        u = self.updater()
        v = u.check()
        self.assertTrue(v["available"])
        self.assertEqual((v["latest"]["version"], v["latest"]["tag"], v["source"]), ("1.3.0", "v1.3.0", "api"))
        self.assertEqual(v["latest"]["notes"], "**New:** automatic updates")
        self.assertTrue(u.state()["etag"])
        v = u.check()                                     # the same answer: 304, nothing downloaded, nothing lost
        self.assertEqual(self.api.requests[-1].get("If-None-Match"), u.state()["etag"])
        self.assertEqual(v["latest"]["version"], "1.3.0")
        self.assertIn("SnapLab/", self.api.requests[-1].get("User-Agent"))

    def test_git_tags_when_the_api_refuses(self):
        self.api.refuse = True
        sh(self.work, "tag", "v1.4.0-rc1")                 # a pre-release tag is not a release
        sh(self.work, "push", "-q", str(self.bare), "v1.4.0-rc1")
        u = self.updater()
        v = u.check()
        self.assertEqual((v["latest"]["version"], v["source"]), ("1.3.1", "git"))
        self.assertIsNone(v["error"])

    def test_nothing_reachable_keeps_the_last_answer(self):
        self.api.publish("1.3.0")
        u = self.updater()
        u.check()
        self.api.refuse = True
        with patch.dict(u.app.cfg, {"updates": {"repo": str(self.tmp / "missing.git"), "api": self.api.url}}):
            v = u.check()
        self.assertEqual(v["error"], "unreachable")
        self.assertEqual(v["latest"]["version"], "1.3.0")

    def test_a_prerelease_is_not_offered(self):
        self.api.publish("1.4.0", prerelease=True)
        u = self.updater()
        with patch.object(u, "_from_git", return_value=None):
            v = u.check()
        self.assertFalse(v["available"])


class CopyStateTest(UpdaterTestBase):
    def test_a_clean_clone_on_main_can_be_updated(self):
        ok, why, info = self.updater().copy_state(fresh=True)
        self.assertEqual((ok, why, info["branch"]), (True, None, "main"))

    def test_changed_files_are_kept_and_reported(self):
        (self.root / "snaplab.py").write_text("# my change\n")
        u = self.updater()
        ok, why, info = u.copy_state(fresh=True)
        self.assertEqual((ok, why, info["changed"]), (False, "local_edits", ["snaplab.py"]))
        with self.assertRaises(up.Refused) as e:
            u.prepare({"version": "1.3.0", "tag": "v1.3.0"}, "you")
        self.assertEqual(e.exception.code, "local_edits")
        self.assertEqual((self.root / "snaplab.py").read_text(), "# my change\n")

    def test_another_origin_or_branch_is_left_alone(self):
        sh(self.root, "remote", "set-url", "origin", "https://github.com/Someone/snaplab.git")
        self.assertEqual(self.updater().copy_state(fresh=True)[1], "not_official")
        sh(self.root, "remote", "set-url", "origin", str(self.bare))
        sh(self.root, "checkout", "-q", "-b", "mine")
        self.assertEqual(self.updater().copy_state(fresh=True)[1], "branch")

    def test_own_commits_are_kept(self):
        (self.root / "notes.txt").write_text("mine")
        sh(self.root, "add", "notes.txt")
        sh(self.root, "commit", "-q", "-m", "my own change")
        u = self.updater()
        with self.assertRaises(up.Refused) as e:
            u.prepare({"version": "1.3.0", "tag": "v1.3.0"}, "you")
        self.assertEqual(e.exception.code, "local_commits")

    def test_a_tag_that_does_not_hold_its_version_is_refused(self):
        (self.work / "snaplab" / "__init__.py").write_text('VERSION = "1.3.9"\n')
        sh(self.work, "commit", "-q", "-am", "wrong")
        sh(self.work, "tag", "v1.4.0")
        sh(self.work, "push", "-q", str(self.bare), "main", "v1.4.0")
        with self.assertRaises(up.Refused) as e:
            self.updater().prepare({"version": "1.4.0", "tag": "v1.4.0"}, "you")
        self.assertEqual(e.exception.code, "verify_failed")

    def test_a_local_tag_of_the_same_name_is_replaced_by_the_official_one(self):
        sh(self.root, "tag", "-f", "v1.3.0", "v1.2.2")              # someone made a fake v1.3.0 here
        plan = self.plan_for(self.updater(), {"version": "1.3.0", "tag": "v1.3.0"}, free_port())
        self.assertEqual(plan["to"]["commit"], sh(self.bare, "rev-parse", "v1.3.0^{commit}"))


class DiskSpaceTest(UpdaterTestBase):
    def test_a_disk_that_is_too_full_is_refused_before_anything_changes(self):
        u = self.updater()
        head = sh(self.root, "rev-parse", "HEAD")
        with patch.object(up.shutil, "disk_usage", return_value=SimpleNamespace(free=400_000_000)), \
             self.assertRaises(up.Refused) as e:
            u.prepare({"version": "1.3.0", "tag": "v1.3.0"}, "you")
        self.assertEqual((e.exception.code, e.exception.detail.split(" on ")[0]), ("disk_full", "0.4 GB free"))
        self.assertEqual(sh(self.root, "rev-parse", "HEAD"), head)
        self.assertFalse((self.app.store.dir / "backup").exists() and any((self.app.store.dir / "backup").glob("update-*")))

    def test_only_the_newest_copies_made_by_updates_stay(self):
        folder = self.app.store.path("backup")
        for name in [f"update-1.3.{i}-to-1.3.{i + 1}-202601{i + 10}-120000" for i in range(8)] + [
                "update-notes", "migrate-once-snapscribe-1", "mine"]:
            (folder / name).mkdir(parents=True)
        new = self.updater().backup("1.3.8", "1.3.9")
        left = sorted(p.name for p in folder.iterdir())
        self.assertEqual(left, sorted(["mine", "migrate-once-snapscribe-1", "update-notes", new.name]
                                      + [f"update-1.3.{i}-to-1.3.{i + 1}-202601{i + 10}-120000" for i in range(4, 8)]))


class ApplyTest(UpdaterTestBase):
    def test_update_and_rollback_with_real_restarts(self):
        port = free_port()
        env = {"FAKE_DATA": str(self.app.store.dir), "FAKE_PORT": str(port)}
        self.app.store.write_json("bots.json", [{"id": "b-1", "name": "Marlin"}])
        self.start_stub(port)
        # 1.2.2 -> 1.3.0: main is fast-forwarded, requirements.txt is new (pip runs), the new version starts held
        u = self.updater("1.2.2")
        plan = self.plan_for(u, {"version": "1.3.0", "tag": "v1.3.0"}, port)
        self.assertTrue(plan["to"]["ff"])
        self.assertTrue(plan["requirements_changed"])
        self.assertEqual(plan["from"]["branch"], "main")
        backup = Path(plan["backup"])
        self.assertTrue((backup / "bots.json").is_file(), "the small JSON files are copied first")
        pip_calls = []
        real_run = ur.run

        def fake_run(cmd, **kw):
            if "pip" in cmd:
                pip_calls.append(cmd)
                return subprocess.CompletedProcess(cmd, 0, "ok", "")
            return real_run(cmd, **kw)
        with patch.dict(os.environ, env), patch.object(ur, "run", side_effect=fake_run):
            result = ur.Runner(plan).run()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["now"], "1.3.0")
        self.assertEqual(sh(self.root, "rev-parse", "HEAD"), sh(self.bare, "rev-parse", "v1.3.0^{commit}"))
        self.assertEqual(sh(self.root, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(ur.health(f"http://127.0.0.1:{port}/healthz")["version"], "1.3.0")
        self.assertEqual(len(pip_calls), 1)
        self.assertIn("requirements.txt", pip_calls[0])
        started = json.loads((self.app.store.dir / "started-1.3.0.json").read_text())
        self.assertTrue(started["deploy"]["hold"], "the new version started held")
        self.assertFalse(json.loads((self.app.store.dir / "deploy.json").read_text())["hold"], "and was released")
        self.assertTrue((self.app.store.dir / "updates" / "result.json").is_file())
        # SnapLab picks the result up and says so (a notification, an activity line)
        seen = u.pick_result()
        self.assertTrue(seen["ok"])
        self.assertIsNone(u.pick_result(), "once")
        self.assertIn("act.update.done", [a.get("key") for a in self.app.store.recent_activity(5)])

        # 1.3.0 -> the broken 1.3.1: it never answers, so SnapLab goes back to 1.3.0 by itself
        u = self.updater("1.3.0")
        plan = self.plan_for(u, {"version": "1.3.1", "tag": "v1.3.1"}, port)
        self.assertFalse(plan["requirements_changed"])
        with patch.dict(os.environ, env):
            result = ur.Runner(plan).run()
        self.assertFalse(result["ok"])
        self.assertEqual((result["reason"], result["rolled_back"], result["now"]), ("not_started", True, "1.3.0"))
        self.assertEqual(sh(self.root, "rev-parse", "HEAD"), sh(self.bare, "rev-parse", "v1.3.0^{commit}"))
        self.assertEqual(sh(self.root, "symbolic-ref", "--short", "HEAD"), "main")
        self.assertEqual(ur.health(f"http://127.0.0.1:{port}/healthz")["version"], "1.3.0")
        self.assertFalse(json.loads((self.app.store.dir / "deploy.json").read_text())["hold"])
        res = u.pick_result()
        self.assertFalse(res["ok"])
        self.assertIn("1.3.1", u.state()["skipped"], "the automatic mode does not try it again")
        self.assertIn("act.update.kept", [a.get("key") for a in self.app.store.recent_activity(5)])
        log = (self.app.store.dir / "logs" / "update.log").read_text(encoding="utf-8")
        self.assertIn("step rollback", log)

    def test_on_a_release_tag_the_tag_is_checked_out_and_back(self):
        sh(self.root, "checkout", "-q", "--detach", "v1.3.0")
        port = free_port()
        env = {"FAKE_DATA": str(self.app.store.dir), "FAKE_PORT": str(port)}
        self.start_stub(port)
        u = self.updater("1.3.0")
        ok, why, info = u.copy_state(fresh=True)
        self.assertEqual((ok, info.get("tag")), (True, "v1.3.0"))
        plan = self.plan_for(u, {"version": "1.3.1", "tag": "v1.3.1"}, port)
        self.assertFalse(plan["to"]["ff"])
        with patch.dict(os.environ, env):
            result = ur.Runner(plan).run()
        self.assertEqual((result["ok"], result["now"]), (False, "1.3.0"))
        self.assertEqual(sh(self.root, "rev-parse", "HEAD"), sh(self.bare, "rev-parse", "v1.3.0^{commit}"))

    def test_the_copied_runner_runs_on_its_own(self):
        """apply(): the plan, the runner copied into data/updates and started as its own process (standard library
        only), the restart, and the result picked up by SnapLab."""
        port = free_port()
        env = {"FAKE_DATA": str(self.app.store.dir), "FAKE_PORT": str(port)}
        self.start_stub(port)
        self.api.publish("1.3.0")
        u = self.updater("1.2.2")
        u.check()
        with patch.dict(os.environ, env), \
             patch.object(u, "restart_method", return_value={"method": "respawn", "argv": [
                 sys.executable, str(self.root / "snaplab.py"), "serve"], "cwd": str(self.root)}), \
             patch.object(u, "health_target", return_value={"url": f"http://127.0.0.1:{port}/healthz", "instance": None,
                                                           "start_timeout_s": 30, "stop_timeout_s": 20, "stable_s": 0.5}):
            u.apply(by="you", wait=True)
            self.assertTrue((self.app.store.dir / "updates" / "runner.py").is_file())
            # requirements.txt is new in 1.3.0, so the runner really runs pip; the test's file lists no package, so
            # pip needs no network
            self.assertTrue(wait_until(lambda: (self.app.store.dir / "updates" / "result.json").is_file(), 90))
        result = json.loads((self.app.store.dir / "updates" / "result.json").read_text(encoding="utf-8"))
        self.assertTrue(result["ok"], result)
        self.assertEqual(ur.health(f"http://127.0.0.1:{port}/healthz")["version"], "1.3.0")
        self.assertTrue(wait_until(lambda: not (self.app.store.dir / "updates" / "runner.lock").exists(), 10))
        self.assertTrue(u.pick_result()["ok"])
        v = u.view()
        self.assertEqual(v["last_result"]["to"], "1.3.0")
        self.assertIsNone(v["busy"])


class PolicyTest(UpdaterTestBase):
    def test_off_does_not_look(self):
        self.api.publish("1.3.0")
        u = self.updater()
        u.set_mode("off")
        self.assertIsNone(u.tick(first=True))
        self.assertEqual(self.api.requests, [])

    def test_ask_sends_one_notification_with_an_update_button(self):
        self.api.publish("1.3.0")
        u = self.updater()
        u.set_mode("ask")
        notes = []
        with patch.object(self.app.push, "notify", side_effect=lambda *a, **k: notes.append((a, k))), \
             patch.object(u, "apply") as apply:
            self.assertEqual(u.tick(first=True), "asked")
            self.assertIsNone(u.tick())
        self.assertEqual(len(notes), 1)
        (kind, title, body), kw = notes[0]
        self.assertEqual(kind, "needs_you")
        self.assertEqual(kw["actions"][0]["action"], "update")
        self.assertEqual(kw["url"], "/#/settings/updates")
        apply.assert_not_called()

    def test_ask_does_not_ask_about_a_copy_it_cannot_update(self):
        self.api.publish("1.3.0")
        sh(self.root, "checkout", "-q", "-b", "mine")
        u = self.updater()
        u.set_mode("ask")
        with patch.object(self.app.push, "notify") as notify:
            self.assertIsNone(u.tick(first=True))
        notify.assert_not_called()

    def test_auto_installs_when_quiet_twice_and_waits_while_busy(self):
        self.api.publish("1.3.0")
        u = self.updater()
        u.set_mode("auto")
        self.app.chat.live["m-1"] = {"id": "m-1", "room": "r-1"}             # a reply is being written
        with patch.object(u, "apply") as apply:
            self.assertIsNone(u.tick(first=True))
            self.assertIsNone(u.tick())
            apply.assert_not_called()
            self.app.chat.live.clear()
            self.assertIsNone(u.tick())                                       # quiet once
            self.assertEqual(u.tick(), "quiet")                               # quiet twice in a row
            apply.assert_called_once_with(by="auto")
        self.assertTrue(u.state()["waiting_since"])

    def test_a_running_session_is_not_quiet(self):
        u = self.updater()
        self.app.store.save_session({"id": "s-0000abcd", "status": "running", "project": "p"})
        self.assertFalse(u.quiet())
        self.app.store.save_session({"id": "s-0000abcd", "status": "done", "project": "p"})
        self.assertTrue(u.quiet())

    def test_busy_for_days_never_installs_by_itself(self):
        # 1.3.0 installed at night after a day without a quiet moment; 1.3.1 waits for a quiet moment however long.
        self.api.publish("1.3.0")
        night = time.mktime((2026, 12, 3, 3, 0, 0, 0, 0, -1))
        u = self.updater(clock=lambda: night)
        u.set_mode("auto")
        u._save(waiting_since=night - 3 * 24 * 3600)
        self.app.chat.live["m-1"] = {"id": "m-1"}
        try:
            with patch.object(u, "apply") as apply:
                self.assertIsNone(u.tick(first=True))
                self.assertIsNone(u.tick())
                apply.assert_not_called()
            self.assertTrue(u.view()["available"], "the Update button at the top right shows it meanwhile")
        finally:
            self.app.chat.live.clear()

    def test_a_version_that_did_not_start_is_not_tried_again_by_itself(self):
        self.api.publish("1.3.1")
        u = self.updater("1.3.0")
        u.set_mode("auto")
        u._save(skipped=["1.3.1"])
        with patch.object(u, "apply") as apply:
            u.tick(first=True)
            u.tick()
            apply.assert_not_called()

    def test_another_copy_is_not_looked_after(self):
        sh(self.root, "remote", "set-url", "origin", "https://github.com/Someone/snaplab.git")
        self.api.publish("1.3.0")
        u = self.updater()
        self.assertIsNone(u.tick(first=True))
        self.assertEqual(self.api.requests, [], "no automatic look for a copy of another repository")

    def test_modes_and_the_api(self):
        u = self.updater()
        self.assertEqual(u.api({"action": "mode", "mode": "ask"})["updates"]["mode"], "ask")
        self.assertEqual(self.app.store.settings()["updates_mode"], "ask")
        with self.assertRaises(ValueError):
            u.api({"action": "mode", "mode": "sometimes"})
        with self.assertRaises(ValueError):
            u.api({"action": "apply"})                       # nothing newer
        self.api.publish("1.3.0")
        self.assertTrue(u.api({"action": "check"})["updates"]["available"])
        v = u.api({"action": "dismiss"})["updates"]
        self.assertEqual(v["dismissed"], "1.3.0")

    def test_the_default_asks_and_never_installs_by_itself(self):
        # 1.3.6 (So, 2026-12-11): public users get updates through the Update button, not installed silently.
        self.api.publish("1.3.0")
        u = self.updater()
        self.assertNotIn("updates_mode", self.app.store.settings())
        self.assertEqual(u.mode(), "ask", "the default")
        with patch.object(self.app.push, "notify") as notify, patch.object(u, "apply") as apply:
            self.assertEqual(u.tick(first=True), "asked")
            for _ in range(5):                                   # quiet looks: still waits for the button
                self.assertIsNone(u.tick())
            apply.assert_not_called()
        notify.assert_called_once()
        v = u.view()
        self.assertTrue(v["available"] and v["installable"], "the Update button at the top right is offered")
        self.assertEqual(v["mode"], "ask")

    def test_a_chosen_mode_is_kept(self):
        self.api.publish("1.3.0")
        self.app.store.update_settings(updates_mode="auto")       # chosen in Settings > Updates before 1.3.6
        u = self.updater()
        self.assertEqual(u.mode(), "auto")
        with patch.object(u, "apply") as apply:
            u.tick(first=True)
            self.assertEqual(u.tick(), "quiet")
            apply.assert_called_once_with(by="auto")
        self.app.store.update_settings(updates_mode="off")
        self.assertEqual(u.mode(), "off")
        self.app.store.update_settings(updates_mode="sometimes")  # unknown value: the default
        self.assertEqual(u.mode(), "ask")

    def test_config_can_turn_the_default_off(self):
        self.app.cfg["updates"] = {**self.app.cfg.get("updates", {}), "mode": "off"}
        self.assertEqual(self.updater().mode(), "off")


class RestartMethodTest(UpdaterTestBase):
    def test_how_this_snaplab_was_started(self):
        u = self.updater()
        with patch.object(sys, "argv", [str(self.root / "snaplab.py"), "serve"]):
            r = u.restart_method()
        if sys.platform == "darwin" and os.environ.get("XPC_SERVICE_NAME", "0") not in ("0", ""):
            self.skipTest("running under launchd")
        if os.name != "nt" and up.systemd_unit():
            self.skipTest("running under systemd")
        self.assertEqual(r["method"], "respawn")
        self.assertEqual(r["argv"][1:], [str(self.root / "snaplab.py"), "serve"])

    def test_systemd_unit_from_the_cgroup(self):
        with patch.dict(os.environ, {"INVOCATION_ID": "x"}), \
             patch.object(Path, "read_text", return_value="0::/user.slice/user-1000.slice/user@1000.service/app.slice/snaplab.service\n"):
            self.assertEqual(up.systemd_unit(), "snaplab.service")
        with patch.dict(os.environ, {"INVOCATION_ID": "x"}), \
             patch.object(Path, "read_text", return_value="0::/user.slice/user-1000.slice/session-3.scope\n"):
            self.assertIsNone(up.systemd_unit())


class HttpRouteTest(UpdaterTestBase):
    def test_the_routes(self):
        from snaplab import server
        import urllib.request
        onboard(self.app)
        self.updater()
        srv = server.make_server(self.app, "127.0.0.1", 0)
        port = srv.server_address[1]
        self.app.public_url = f"http://127.0.0.1:{port}"
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        token, _ = self.app.auth.new_pairing("test phone")
        who = {"Tailscale-User-Login": OWNER}
        pair = urllib.request.Request(f"http://127.0.0.1:{port}/api/pair", data=json.dumps({"token": token}).encode(),
                                      headers={"Content-Type": "application/json", "X-SnapLab": "1", **who}, method="POST")
        with urllib.request.urlopen(pair, timeout=10) as r:
            cookie = r.headers["Set-Cookie"].split(";")[0]
        get = urllib.request.Request(f"http://127.0.0.1:{port}/api/updates", headers={"Cookie": cookie, **who})
        with urllib.request.urlopen(get, timeout=10) as r:
            v = json.loads(r.read())["updates"]
        self.assertEqual((v["current"], v["mode"]), ("1.2.2", "ask"))
        post = urllib.request.Request(f"http://127.0.0.1:{port}/api/updates", data=json.dumps({"action": "mode", "mode": "off"}).encode(),
                                      headers={"Cookie": cookie, "Content-Type": "application/json", "X-SnapLab": "1", **who}, method="POST")
        with urllib.request.urlopen(post, timeout=10) as r:
            self.assertEqual(json.loads(r.read())["updates"]["mode"], "off")
        js = urllib.request.Request(f"http://127.0.0.1:{port}/updates.js", headers={"Cookie": cookie, **who})
        with urllib.request.urlopen(js, timeout=10) as r:
            self.assertIn(b"SnapLabUpdates", r.read())
        page = urllib.request.Request(f"http://127.0.0.1:{port}/", headers={"Cookie": cookie, **who})
        with urllib.request.urlopen(page, timeout=10) as r:
            self.assertIn(b"/updates.js", r.read())


class PushActionTest(unittest.TestCase):
    def test_a_notification_carries_its_button(self):
        app, _, sent = make_app()
        self.addCleanup(app.archive.close)
        msgs = []
        app.push.subscriptions = lambda: [{"endpoint": "https://fcm.googleapis.com/x", "keys": {}, "device": "d"}]
        app.push.send_one = lambda sub, msg, **kw: msgs.append(msg) or 201
        app.push.notify("needs_you", "SnapLab 1.3.1 is ready", "Tap Update", url="/#/settings/updates",
                        actions=[{"action": "update", "title": "Update"}], wait=True)
        self.assertEqual(msgs[0]["actions"], [{"action": "update", "title": "Update"}])


if __name__ == "__main__":
    unittest.main()
