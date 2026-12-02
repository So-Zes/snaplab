"""SearXNG as the last web search source (2026-12-01, in place of RustXNG, whose source left GitHub): the pinned source
is checked against its commit, the JSON API of a (fake) SearXNG is read, the chain prefers SearXNG over an earlier
RustXNG, a running one is reused, and Settings installs, restarts and switches profiles."""
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from snaplab import searxng, websearch
from snaplab.rustxng import RustXNG
from snaplab.searxng import SearXNG, SearXNGError
from snaplab.websearch import Searcher, SearchError

ROOT = Path(__file__).resolve().parents[1]


def no_keys():
    return patch("snaplab.llm.get_api_key", return_value=None)


class FakeSearXNG:
    """A SearXNG that answers /healthz, /config and /search?format=json from canned data, on 127.0.0.1."""

    def __init__(self, results=None, unresponsive=None, status=200, name=None, version=None):
        self.results = results if results is not None else []
        self.unresponsive = unresponsive or []
        self.status, self.name = status, name or searxng.instance_name("full")
        self.version = version or searxng.load_pin()["version"]
        self.requests = []
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                outer.requests.append((self.path, dict(self.headers)))
                path, _, query = self.path.partition("?")
                if path == "/healthz":
                    return self.reply(200, b"OK", "text/plain")
                if path == "/config":
                    return self.reply(200, json.dumps({"instance_name": outer.name, "version": outer.version,
                                                       "engines": []}).encode())
                if path == "/search" and outer.status != 200:
                    return self.reply(outer.status, b"")
                if path == "/search":
                    q = urllib.parse.parse_qs(query)
                    results = outer.results
                    if callable(results):                    # a function of the page number (paging tests)
                        results = results(int(q.get("pageno", ["1"])[0]))
                    return self.reply(200, json.dumps({"query": q.get("q", [""])[0], "results": results,
                                                       "unresponsive_engines": outer.unresponsive}).encode())
                self.reply(404, b"")

            def reply(self, code, body, ctype="application/json"):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Ready(SearXNG):
    def __init__(self, url="http://127.0.0.1:29484", **cfg):
        super().__init__(cfg)
        self.url, self.ready, self.state = url, True, "ready"


class RxReady(RustXNG):
    def __init__(self):
        super().__init__({})
        self.ready, self.state = True, "ready"


def tar_of(files: dict, top="searxng-0123", comment=None, mode="w:gz") -> bytes:
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode=mode, format=tarfile.PAX_FORMAT,
                      pax_headers={"comment": comment} if comment else None) as tar:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}" if top else name)      # top=None: flat, as source_tar makes
            info.size, info.mode = len(data), 0o644
            tar.addfile(info, io.BytesIO(data))
    return out.getvalue()


class PinTest(unittest.TestCase):
    def test_the_shipped_pin_checks_out(self):
        pin = searxng.load_pin()
        self.assertRegex(pin["commit"], r"^[0-9a-f]{40}$")
        self.assertRegex(pin["tree"], r"^[0-9a-f]{40}$")
        self.assertTrue(pin["version"].endswith("+" + pin["commit"][:9]))
        self.assertEqual(pin["repo"], "https://github.com/searxng/searxng")

    def test_a_changed_commit_object_is_refused(self):
        pin = json.loads(searxng.PIN_FILE.read_text(encoding="utf-8"))
        obj = pin["commit_object"].replace("tree ", "tree ", 1).encode()
        self.assertEqual(searxng.commit_tree(obj, pin["commit"]), searxng.load_pin()["tree"])
        with self.assertRaises(SearXNGError):
            searxng.commit_tree(obj + b" ", pin["commit"])

    @unittest.skipUnless(shutil.which("git"), "needs git")
    def test_the_tree_of_a_git_archive_is_the_commit_tree(self):
        """The recomputed tree must equal git's own for what `git archive` (and GitHub's tarball) produces."""
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "repo"
            repo.mkdir()
            git = lambda *a: subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                                             "-c", "core.autocrlf=false", *a], cwd=repo, check=True,
                                            capture_output=True).stdout
            git("init", "-q")
            (repo / "searx" / "engines").mkdir(parents=True)
            (repo / "searx" / "engines" / "google.py").write_bytes(b"categories = ['general']\n")
            (repo / "searx" / "settings.yml").write_bytes("instance: 日本\n".encode())
            (repo / "manage").write_bytes(b"#!/bin/sh\necho hi\n")
            (repo / "a-b").write_bytes(b"sorts before a/ in git\n")
            (repo / "a").mkdir()
            (repo / "a" / "x").write_bytes(b"x\n")
            git("add", "-A")
            git("update-index", "--chmod=+x", "manage")
            git("commit", "-q", "-m", "test")
            commit = git("rev-parse", "HEAD").decode().strip()
            tree = git("rev-parse", "HEAD^{tree}").decode().strip()
            archive = git("archive", "--format=tar.gz", f"--prefix=searxng-{commit}/", commit)
            obj = git("cat-file", "commit", commit)
        self.assertEqual(searxng.commit_tree(obj, commit), tree)
        self.assertEqual(searxng.tree_of_tar(io.BytesIO(archive)), (tree, commit))

    def test_a_source_that_is_not_the_commit_is_deleted_and_nothing_is_installed(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SNAPLAB_SEARXNG_HOME": tmp}):
            pin = {"repo": "https://example.invalid/searxng", "commit": "a" * 40, "version": "2026.1.1+aaaaaaaaa",
                   "tree": "0" * 40}
            sx = SearXNG({}, pin=pin)
            sx.backend = searxng._Host(Path(tmp))
            fake = tar_of({"searx/__init__.py": b"print('not searxng')\n"})
            with patch.object(searxng, "_download", side_effect=lambda url, target, *a: Path(target).write_bytes(fake)), \
                    patch.object(searxng._Host, "install", side_effect=AssertionError("must not install")) as inst:
                self.assertFalse(sx.install())
            inst.assert_not_called()
            self.assertEqual(sx.state, "error")
            self.assertIn("not the pinned commit", sx.error)
            self.assertEqual(list((Path(tmp) / "downloads").glob("*.tar.gz")), [])

    def test_only_what_runs_is_kept_and_the_version_is_frozen(self):
        pin = searxng.load_pin()
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "s.tar.gz"
            path.write_bytes(tar_of({"searx/webapp.py": b"app = 1\n", "requirements.txt": b"flask==3.1.3\n",
                                     "requirements-server.txt": b"granian==2.8.9\ngranian[pname]==2.8.9\n",
                                     "docs/index.rst": b"docs\n", "client/simple/x.js": b"js\n"}))
            data = searxng.source_tar(path, pin)
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            names = sorted(tar.getnames())
            frozen = tar.extractfile("searx/version_frozen.py").read().decode()
        self.assertEqual(names, ["requirements-server.txt", "requirements.txt", "searx/version_frozen.py", "searx/webapp.py"])
        self.assertIn(repr(pin["version"]), frozen)
        self.assertEqual(searxng.granian_requirement_text(data), "granian==2.8.9")


class SettingsFileTest(unittest.TestCase):
    def load(self, text):
        return json.loads("\n".join(ln for ln in text.splitlines() if not ln.startswith("#")))

    def test_json_on_loopback_only_no_limiter_and_a_secret(self):
        cfg = self.load(searxng.settings_text("full", 29484, "s" * 64))
        self.assertEqual(cfg["search"]["formats"], ["html", "json"])
        self.assertEqual(cfg["server"]["bind_address"], "127.0.0.1")
        self.assertIs(cfg["server"]["limiter"], False)
        self.assertIs(cfg["server"]["public_instance"], False)
        self.assertEqual(cfg["server"]["secret_key"], "s" * 64)
        self.assertEqual(cfg["general"]["contact_url"], searxng.CONTACT)
        self.assertRegex(cfg["general"]["instance_name"], r"^SnapLab SearXNG \(full [0-9a-f]{8}\)$")
        self.assertEqual(cfg["general"]["instance_name"], searxng.instance_name("full"))
        self.assertIn('"127.0.0.0/8"', searxng.LIMITER_TOML)

    def test_profiles_choose_the_engines(self):
        full = self.load(searxng.settings_text("full", 1, "x"))
        self.assertIs(full["use_default_settings"], True)
        on = {e["name"] for e in full["engines"] if e.get("disabled") is False}
        # 1.3.1: every engine the pinned SearXNG ships turned off is turned on (So: remove every SearXNG restriction)
        self.assertEqual(on, set(searxng.load_pin()["engines_off"]) - {"wikipedia"})
        self.assertGreater(len(on), 150)
        self.assertTrue({"google", "bing", "yahoo", "qwant", "brave", "yandex", "naver"} <= on)
        self.assertEqual(full["outgoing"]["max_request_timeout"], searxng.MAX_WAIT_S, "a 20-second engine does not hold a search")
        with patch.object(searxng, "PIN_FILE", Path(tempfile.gettempdir()) / "no-such-pin.json"):
            old = self.load(searxng.settings_text("full", 1, "x"))      # a pin without the list: 1.3.0's four
            self.assertEqual({e["name"] for e in old["engines"] if e.get("disabled") is False}, set(searxng.FULL_EXTRA))
        standard = self.load(searxng.settings_text("standard", 1, "x"))
        self.assertEqual([e["name"] for e in standard["engines"]], ["wikipedia"])
        clean = self.load(searxng.settings_text("clean", 1, "x"))
        self.assertEqual(clean["use_default_settings"]["engines"]["keep_only"], list(searxng.CLEAN))
        self.assertTrue(all(e.get("disabled") is not True for e in clean["engines"]))
        self.assertEqual(self.load(searxng.settings_text("full", 1, "x", "mailto:me@example.com"))["general"]["contact_url"],
                         "mailto:me@example.com")

    def test_engines_off_reads_settings_yml(self):
        text = "\n".join([
            "general:", "  debug: false", "engines:",
            "  - name: google", "    engine: google", "    shortcut: go", "    disabled: true", "",
            "  - name: duckduckgo", "    engine: duckduckgo",                      # on by default: not listed
            "  # - name: commented", "  #   disabled: true",
            "  - name: broken", "    engine: x", "    disabled: true", "    inactive: true",   # SearXNG does not load it
            "  - name: \"360search videos\"", "    timeout: 20.0", "    disabled: true",
            "doi_resolvers:", "  - name: not-an-engine", "    disabled: true", ""])
        self.assertEqual(searxng.engines_off(text), ["google", "360search videos"])

    def test_the_secret_is_random_and_kept(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SNAPLAB_SEARXNG_HOME": tmp}):
            a = SearXNG({}).secret()
            self.assertRegex(a, r"^[0-9a-f]{64}$")
            self.assertEqual(SearXNG({}).secret(), a)
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SNAPLAB_SEARXNG_HOME": tmp}):
            self.assertNotEqual(SearXNG({}).secret(), a)


class JsonApiTest(unittest.TestCase):
    def setUp(self):
        self.fake = FakeSearXNG(results=[
            {"title": "Ubuntu &amp; WSL", "url": "https://example.com/a", "content": "first  &quot;one&quot;", "engine": "bing"},
            {"title": "duplicate", "url": "https://example.com/a", "content": "", "engine": "google"},
            {"title": "no link", "url": "javascript:alert(1)", "content": ""},
            {"title": "Second", "url": "https://example.org/b", "content": "two", "engine": "yahoo"}])
        self.addCleanup(self.fake.close)

    def test_results_are_read_cleaned_and_deduplicated(self):
        out = websearch.search_searxng("ubuntu wsl", 5, self.fake.url + "/")
        self.assertEqual(out, [{"title": "Ubuntu & WSL", "url": "https://example.com/a", "snippet": 'first "one"'},
                               {"title": "Second", "url": "https://example.org/b", "snippet": "two"}])
        path, headers = self.fake.requests[-1]
        q = urllib.parse.parse_qs(path.partition("?")[2])
        self.assertEqual(q["format"], ["json"])
        self.assertNotIn("language", q)
        self.assertEqual({k.lower(): v for k, v in headers.items()}.get("x-real-ip"), "127.0.0.1")

    def test_more_than_a_page_reads_the_next_pages(self):
        # 1.3.1: no cap of 10; pages are read until the count is reached or a page adds nothing new
        page = lambda n: [{"title": f"r{n}-{i}", "url": f"https://example.com/{n}/{i}", "content": ""} for i in range(10)] if n <= 3 else []
        self.fake.results = page
        out = websearch.search_searxng("q", 25, self.fake.url)
        self.assertEqual(len(out), 25)
        self.assertEqual([urllib.parse.parse_qs(p.partition("?")[2])["pageno"] for p, _ in self.fake.requests], [["1"], ["2"], ["3"]])
        self.fake.requests.clear()
        self.assertEqual(len(websearch.search_searxng("q", 500, self.fake.url)), 30, "it stops when a page adds nothing")
        self.assertEqual(len(self.fake.requests), 4)
        self.fake.requests.clear()
        self.assertEqual(len(websearch.search_searxng("q", 3, self.fake.url)), 3)
        self.assertEqual(len(self.fake.requests), 1, "one page when it is enough")

    def test_the_searcher_has_no_cap_of_its_own(self):
        s = Searcher({"provider": "searxng"})
        seen = []
        with patch.object(s, "chain", return_value=[("searxng", "http://127.0.0.1:1")]), \
             patch.object(s, "run", side_effect=lambda name, q, count, key: seen.append(count) or []):
            s.search("q", 40)
        self.assertEqual(seen, [40])

    def test_japanese_text_asks_for_japanese_pages(self):
        websearch.search_searxng("検索エンジン", 5, self.fake.url)
        q = urllib.parse.parse_qs(self.fake.requests[-1][0].partition("?")[2])
        self.assertEqual(q["language"], ["ja"])
        websearch.search_searxng("漢字", 5, self.fake.url)        # kanji alone may be Chinese
        self.assertNotIn("language", urllib.parse.parse_qs(self.fake.requests[-1][0].partition("?")[2]))

    def test_no_results_because_engines_refused_is_an_error_that_names_them(self):
        self.fake.results = []
        self.fake.unresponsive = [["duckduckgo", "CAPTCHA"], ["google", "Suspended: access denied"]]
        with self.assertRaises(SearchError) as cm:
            websearch.search_searxng("q", 5, self.fake.url)
        self.assertEqual(cm.exception.kind, "captcha")
        self.assertIn("duckduckgo: CAPTCHA", cm.exception.message)
        self.fake.unresponsive = [["bing", "timeout"]]
        with self.assertRaises(SearchError) as cm:
            websearch.search_searxng("q", 5, self.fake.url)
        self.assertEqual(cm.exception.kind, "network")
        self.fake.unresponsive = []
        self.assertEqual(websearch.search_searxng("q", 5, self.fake.url), [])   # nothing found is not an error

    def test_json_turned_off_and_not_running(self):
        self.fake.status = 403
        with self.assertRaises(SearchError) as cm:
            websearch.search_searxng("q", 5, self.fake.url)
        self.assertEqual(cm.exception.kind, "config")
        self.assertIn("json", cm.exception.message)
        self.fake.close()
        with self.assertRaises(SearchError) as cm:
            websearch.search_searxng("q", 5, self.fake.url)
        self.assertEqual(cm.exception.kind, "network")
        self.fake = FakeSearXNG()


class ChainTest(unittest.TestCase):
    def test_searxng_comes_last_and_an_earlier_rustxng_only_while_searxng_is_not_ready(self):
        s = Searcher({})
        with no_keys():
            self.assertEqual([n for n, _ in s.chain()], ["duckduckgo", "tavily-keyless"])
            s.rustxng = RxReady()
            self.assertEqual(s.chain()[-1], ("rustxng", "http://127.0.0.1:29483"))
            s.searxng = SearXNG({})                          # installing, not ready yet
            self.assertEqual(s.chain()[-1][0], "rustxng")
            s.searxng = Ready()
            self.assertEqual(s.chain()[-1], ("searxng", "http://127.0.0.1:29484"))
            self.assertNotIn("rustxng", [n for n, _ in s.chain()])
            s.searxng.enabled = False
            self.assertEqual(s.chain()[-1][0], "rustxng")
            s.provider = "searxng"
            self.assertEqual(s.chain(), [("searxng", None)])
            with self.assertRaises(SearchError) as cm:
                s.search("q")
            self.assertIn("not ready", str(cm.exception.message))

    def test_when_the_others_refuse_searxng_answers_and_the_bot_hears_about_the_profile(self):
        fake = FakeSearXNG(results=[{"title": "T", "url": "https://example.com/", "content": "c"}])
        self.addCleanup(fake.close)
        s = Searcher({})
        s.searxng = Ready(fake.url)
        limit = SearchError("limit", "Tavily says its free keyless limit is used up for this connection", 600)
        with no_keys(), patch.object(websearch, "search_duckduckgo", side_effect=SearchError("captcha", "DuckDuckGo asked for a human check")), \
                patch.object(websearch, "search_tavily", side_effect=limit):
            out = s.search("bug bounty")
            self.assertEqual(out["provider"], "searxng")
            self.assertEqual(out["results"][0]["url"], "https://example.com/")
            self.assertEqual(len(out["skipped"]), 2)
            self.assertNotIn("note", out)                    # full profile: nothing to warn about
            s.searxng.profile = "clean"
            self.assertIn("public API", s.search("bug bounty")["note"])
            view = s.view()
        self.assertEqual(view["searxng"]["profile"], "clean")
        self.assertIn({"name": "searxng", "label": "SearXNG", "paused_minutes": 0}, view["order"])

    def test_a_searxng_that_went_away_is_started_again(self):
        s = Searcher({"provider": "searxng"})
        s.searxng = Ready("http://127.0.0.1:9")
        with patch.object(SearXNG, "installed", return_value=True), patch.object(SearXNG, "start_in_background") as again, \
                patch.object(websearch._local_opener, "open", side_effect=OSError("refused")), no_keys():
            with self.assertRaises(SearchError):
                s.search("q")
        again.assert_called_once()
        self.assertFalse(s.searxng.ready)

    def test_one_that_failed_to_start_is_tried_again_now_and_then(self):
        s = Searcher({})
        s.searxng = SearXNG({})
        s.searxng.state = "error"
        with patch.object(SearXNG, "installed", return_value=True), patch.object(SearXNG, "start_in_background") as again,                 patch.object(websearch, "search_duckduckgo", return_value=[{"title": "t", "url": "https://e.com/", "snippet": ""}]),                 no_keys():
            s.search("q")
            s.search("q")                                  # not again within two minutes
            again.assert_called_once()
            s.searxng.revived -= 121
            s.search("q")
        self.assertEqual(again.call_count, 2)


class FakeBackend:
    kind = "host"

    def __init__(self):
        self.calls = []

    def write_settings(self, text):
        self.calls.append(("settings", text))

    def stop(self):
        self.calls.append(("stop",))

    def start(self, commit, port, log):
        self.calls.append(("start", commit, port))

    def prune(self, keep):
        self.calls.append(("prune", keep))


class LifecycleTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="searxng-test-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        env = patch.dict(os.environ, {"SNAPLAB_SEARXNG_HOME": self.tmp})
        env.start()
        self.addCleanup(env.stop)
        self.pin = searxng.load_pin()

    def installed(self, version=None):
        (Path(self.tmp) / "installed.json").write_text(json.dumps(
            {"commit": self.pin["commit"], "version": version or self.pin["version"]}), encoding="utf-8")

    def make(self, fake=None, **cfg):
        sx = SearXNG(cfg)
        sx.backend = FakeBackend()
        if fake:
            sx.url = fake.url
        return sx

    def test_one_that_already_answers_with_this_version_and_profile_is_used(self):
        fake = FakeSearXNG()
        self.addCleanup(fake.close)
        self.installed()
        sx = self.make(fake)
        self.assertTrue(sx.start())
        self.assertEqual(sx.backend.calls, [])
        self.assertTrue(sx.usable())
        self.assertTrue(sx.start(restart=True))         # Settings' Restart starts it again all the same
        self.assertEqual([c[0] for c in sx.backend.calls], ["settings", "stop", "start"])

    def test_another_profile_or_version_is_stopped_and_started_with_ours(self):
        fake = FakeSearXNG(name=searxng.instance_name("clean"))
        self.addCleanup(fake.close)
        self.installed()
        sx = self.make(fake)
        self.assertTrue(sx.start())
        kinds = [c[0] for c in sx.backend.calls]
        self.assertEqual(kinds, ["settings", "stop", "start"])
        self.assertIn('"' + searxng.instance_name("full") + '"', sx.backend.calls[0][1])
        self.assertEqual(sx.backend.calls[2][1:], (self.pin["commit"], 29484))

    def test_one_started_with_older_settings_is_started_again(self):
        """1.3.1 turned on every engine: a SearXNG still running from 1.3.0 (same version and profile, older
        settings) must not be reused, or the new engines would wait for the next restart of the PC."""
        fake = FakeSearXNG(name="SnapLab SearXNG (full)")          # the name 1.3.0 gave it
        self.addCleanup(fake.close)
        self.installed()
        sx = self.make(fake)
        self.assertTrue(sx.start())
        self.assertEqual([c[0] for c in sx.backend.calls], ["settings", "stop", "start"])
        self.assertNotEqual(searxng.instance_name("full"), searxng.instance_name("full", "mailto:me@example.com"),
                            "a setting that changes changes the name")
        self.assertEqual(searxng.instance_name("full"), searxng._settings("full", 1234, "s", searxng.CONTACT)["general"]["instance_name"],
                         "the port and the secret do not")

    def test_not_installed_stays_absent_and_never_downloads(self):
        sx = self.make()
        sx.url = "http://127.0.0.1:9"
        with patch.object(searxng, "_download", side_effect=AssertionError("no download")):
            self.assertFalse(sx.start())
        self.assertEqual(sx.state, "absent")

    def test_start_reports_one_that_does_not_answer(self):
        self.installed()
        sx = self.make()
        sx.url = "http://127.0.0.1:9"
        self.assertFalse(sx.start(wait_s=0.5))
        self.assertEqual(sx.state, "error")
        self.assertIn("did not answer", sx.error)

    def test_snaplab_start_installs_when_missing_or_old_and_starts_when_current(self):
        sx = self.make()
        with patch.object(SearXNG, "install_in_background") as install, patch.object(SearXNG, "start_in_background") as start:
            sx.ensure_in_background()
            install.assert_called_once()
            (Path(self.tmp) / "installed.json").write_text(json.dumps({"commit": "b" * 40, "version": "old"}), encoding="utf-8")
            sx.ensure_in_background()                    # an older pin: the new one is installed next to it
            self.assertEqual(install.call_count, 2)
            self.installed()
            sx.ensure_in_background()
            start.assert_called_once()
        off = self.make(enabled=False)
        with patch.object(SearXNG, "install_in_background") as install:
            off.ensure_in_background()
        install.assert_not_called()
        self.assertEqual(off.view()["state"], "off")

    def test_a_searxng_of_your_own_is_used_and_nothing_is_installed(self):
        fake = FakeSearXNG(name="someone else's")
        self.addCleanup(fake.close)
        sx = SearXNG({"url": fake.url})
        self.assertIsNone(sx.backend)
        with patch.object(searxng, "_download", side_effect=AssertionError("no download")):
            self.assertTrue(sx.install())
        self.assertTrue(sx.usable())
        self.assertEqual(sx.view()["where"], "external")
        self.assertIsNone(sx.note())

    def test_the_host_install_unpacks_only_into_its_folder_and_records_granian(self):
        pin = dict(self.pin)
        src = tar_of({"searx/webapp.py": b"app = 1\n", "requirements.txt": b"flask==3.1.3\n",
                      "requirements-server.txt": b"granian==2.8.9\n"}, top="x", mode="w")
        with tarfile.open(fileobj=io.BytesIO(src)) as t:     # source_tar's output has no top folder
            flat = io.BytesIO()
            with tarfile.open(fileobj=flat, mode="w") as out:
                for m in t:
                    m.name = m.name.split("/", 1)[1]
                    out.addfile(m, t.extractfile(m))
                evil = tarfile.TarInfo("../escape.py")
                evil.size = 1
                out.addfile(evil, io.BytesIO(b"x"))
        ran = []
        host = searxng._Host(Path(self.tmp))
        with patch.object(searxng._Host, "_run", side_effect=lambda cmd, log, failure: ran.append(cmd) or True), \
                open(Path(self.tmp) / "log", "wb") as log:
            self.assertTrue(host.install(pin["commit"], flat.getvalue(), log, lambda s: None))
        d = Path(self.tmp) / pin["commit"][:12]
        self.assertTrue((d / "src" / "searx" / "webapp.py").is_file())
        self.assertFalse((Path(self.tmp) / pin["commit"][:12] / "escape.py").exists())
        self.assertFalse((d / "escape.py").exists())
        self.assertEqual((d / "granian.ok").read_text().strip(), "granian==2.8.9")
        self.assertIn("venv", ran[0])
        self.assertIn("granian==2.8.9", ran[2])
        with patch.object(searxng._Host, "_run", side_effect=AssertionError("already installed")):
            self.assertTrue(host.install(pin["commit"], flat.getvalue(), None, lambda s: None))
        self.assertFalse((d / "hashes.ok").exists(), "lists made from other files are not used")
        self.assertIn(str(d / "src" / "requirements.txt"), ran[1])

    def test_packages_are_checked_by_sha256_when_the_lists_match_the_source(self):
        """1.3.2 (So, 2026-12-02): snaplab/searxng_lock/ lists every package with its hashes; pip installs them with
        --require-hashes --no-deps, but only for the source the lists were made from."""
        import hashlib
        req, server = b"flask==3.1.3\n", b"granian==2.8.9\ngranian[pname]==2.8.9\n"      # as SearXNG has it
        flat = tar_of({"searx/webapp.py": b"app = 1\n", "requirements.txt": req, "requirements-server.txt": server},
                      top=None, mode="w")
        locks = Path(self.tmp) / "lock"
        locks.mkdir()
        (locks / "requirements.txt").write_text("flask==3.1.3 --hash=sha256:" + "a" * 64 + "\n")
        (locks / "server.txt").write_text("granian==2.8.9 --hash=sha256:" + "b" * 64 + "\n")
        pin_file = Path(self.tmp) / "pin.json"
        pin_file.write_text(json.dumps({"packages": {"requirements_from": hashlib.sha256(req).hexdigest(),
                                                      "server_from": hashlib.sha256(server).hexdigest()}}))
        ran = []
        host = searxng._Host(Path(self.tmp) / "home")
        with patch.object(searxng, "LOCK_DIR", locks), patch.object(searxng, "PIN_FILE", pin_file), \
                patch.object(searxng._Host, "_run", side_effect=lambda cmd, log, failure: ran.append(cmd) or True), \
                open(Path(self.tmp) / "log", "wb") as log:
            self.assertTrue(host.install(self.pin["commit"], flat, log, lambda s: None))
        d = Path(self.tmp) / "home" / self.pin["commit"][:12]
        self.assertEqual(ran[1][-4:], ["--require-hashes", "--no-deps", "-r", str(d / "src" / "requirements-locked.txt")])
        self.assertEqual(ran[2][-4:], ["--require-hashes", "--no-deps", "-r", str(d / "src" / "server-locked.txt")])
        self.assertIn("--hash=sha256:", (d / "src" / "requirements-locked.txt").read_text())
        self.assertTrue((d / "hashes.ok").is_file())
        self.assertEqual((d / "granian.ok").read_text().strip(), "granian==2.8.9")
        # a pin moved to another commit without new lists: the old install, and the log says why
        pin_file.write_text(json.dumps({"packages": {"requirements_from": "0" * 64, "server_from": "0" * 64}}))
        with patch.object(searxng, "LOCK_DIR", locks), patch.object(searxng, "PIN_FILE", pin_file):
            self.assertEqual(searxng.locked_requirements(flat), {"requirements": None, "server": None})

    def test_the_shipped_lists_belong_to_the_shipped_pin(self):
        pin = json.loads(searxng.PIN_FILE.read_text(encoding="utf-8"))
        self.assertEqual(sorted(pin["packages"]), ["made_with", "requirements_from", "server_from"])
        for name in ("requirements.txt", "server.txt"):
            text = (searxng.LOCK_DIR / name).read_text(encoding="utf-8")
            lines = [ln for ln in text.splitlines() if ln and not ln.startswith(("#", " "))]
            self.assertTrue(lines and all("==" in ln for ln in lines), name)
            self.assertNotIn("\r", text)
        self.assertIn("granian==", (searxng.LOCK_DIR / "server.txt").read_text(encoding="utf-8"))


class PlatformTest(unittest.TestCase):
    def test_where_it_runs(self):
        with patch.object(searxng.sys, "platform", "win32"), patch.object(searxng, "_machine", return_value="amd64"):
            self.assertEqual(searxng.where(), ("wsl", ""))
        with patch.object(searxng.sys, "platform", "linux"), patch.object(searxng, "_machine", return_value="aarch64"), \
                patch.object(searxng.sys, "maxsize", 2 ** 63 - 1):
            self.assertEqual(searxng.where(), ("host", ""))
        with patch.object(searxng.sys, "platform", "linux"), patch.object(searxng, "_machine", return_value="aarch64"), \
                patch.object(searxng.sys, "maxsize", 2 ** 31 - 1):
            self.assertEqual(searxng.where(), (None, "32bit"))   # 32-bit Raspberry Pi OS on a 64-bit kernel
        with patch.object(searxng.sys, "platform", "darwin"), patch.object(searxng, "_machine", return_value="arm64"), \
                patch.object(searxng.sys, "maxsize", 2 ** 63 - 1):
            self.assertEqual(searxng.where(), ("host", ""))

    def test_the_windows_distribution_runs_it_as_its_own_account_and_stops_only_itself(self):
        calls = []

        class Done:
            returncode, stdout = 0, b""
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SNAPLAB_SEARXNG_DISTRO": "SnapLab-UnitTest"}), \
                patch.object(searxng.subprocess, "run", side_effect=lambda cmd, **k: calls.append(cmd) or Done()), \
                patch.object(searxng.subprocess, "Popen", side_effect=lambda cmd, **k: calls.append(cmd)), \
                patch.object(searxng.subprocess, "CREATE_NEW_PROCESS_GROUP", 0x200, create=True):
            w = searxng._Wsl(Path(tmp))
            w.start("c" * 40, 29484, None)
            w.stop()
            w.write_settings("{}")
        start, stop = calls[0], calls[1]
        self.assertEqual(start[:9], ["wsl.exe", "-d", "SnapLab-UnitTest", "-u", "searxng", "--cd", "/", "--exec", "/bin/sh"])
        self.assertEqual(start[9:], ["/opt/searxng/run.sh", "29484"])
        self.assertEqual(stop, ["wsl.exe", "--terminate", "SnapLab-UnitTest"])
        self.assertFalse(any("--shutdown" in c for c in calls))
        self.assertTrue(all(c[:3] == ["wsl.exe", "-d", "SnapLab-UnitTest"] for c in calls[2:]))
        source = (ROOT / "snaplab" / "searxng.py").read_text(encoding="utf-8")
        self.assertNotIn("apt-get", source)                  # no package mirrors: Python comes from GitHub


class SettingsActionTest(unittest.TestCase):
    def app(self):
        from types import SimpleNamespace
        saved = {}
        store = SimpleNamespace(update_settings=lambda **k: saved.update(k))
        app = SimpleNamespace(searcher=Searcher({}), store=store)
        app.searcher.searxng = SearXNG({})
        app.searcher.rustxng = RustXNG({})
        return app, saved

    def test_install_restart_and_profile(self):
        from snaplab import setup
        app, saved = self.app()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"SNAPLAB_SEARXNG_HOME": tmp}), no_keys(), \
                patch.object(SearXNG, "install_in_background") as install, patch.object(SearXNG, "start_in_background") as start, \
                patch.object(RustXNG, "start_in_background"):
            setup.search_key(app, {"action": "searxng"})
            install.assert_called_once()                  # missing: install
            (Path(tmp) / "installed.json").write_text(json.dumps({"commit": searxng.load_pin()["commit"]}), encoding="utf-8")
            app.searcher.searxng.state = "ready"
            setup.search_key(app, {"action": "searxng"})
            start.assert_called_once_with(restart=True)   # current and running: start it again
            out = setup.search_key(app, {"action": "searxng_profile", "profile": "clean"})
            self.assertEqual(out["search"]["searxng"]["profile"], "clean")
            self.assertEqual(app.searcher.rustxng.profile, "clean")
            self.assertEqual(saved, {"searxng_profile": "clean", "rustxng_profile": "clean"})
            with self.assertRaises(ValueError):
                setup.search_key(app, {"action": "searxng_profile", "profile": "anything"})
            self.assertIn("searxng", setup.search_key(app, {"action": "view"})["search"])


if __name__ == "__main__":
    unittest.main()
