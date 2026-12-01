"""1.3 event triggers: the event layer, the six built-in sources against local fake servers, deploy holds and the bot tools."""
import json
import os
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from helpers import make_app, onboard, wait_until

from snaplab import triggers as trig
from snaplab.plugins import PluginTool
from snaplab.tools import Toolbox, UNTRUSTED_HEAD


class Site:
    """A local HTTP server whose answers the test changes: pages, feeds and a fake GitHub API."""

    def __init__(self):
        self.pages: dict[str, tuple] = {}      # path -> (status, headers, body)
        self.seen: list[dict] = []
        site = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                site.seen.append({"path": self.path, "headers": dict(self.headers)})
                status, headers, body = site.pages.get(self.path, (404, {}, b"not here"))
                etag = headers.get("ETag")
                if etag and self.headers.get("If-None-Match") == etag:
                    self.send_response(304)
                    self.send_header("ETag", etag)
                    self.end_headers()
                    return
                body = body.encode() if isinstance(body, str) else body
                self.send_response(status)
                for k, v in headers.items():
                    self.send_header(k, v)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.base = f"http://127.0.0.1:{self.srv.server_address[1]}"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def put(self, path, body, status=200, ctype="text/html; charset=utf-8", **headers):
        self.pages[path] = (status, {"Content-Type": ctype, **headers}, body)

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


def local_fetch(url, headers=None, max_bytes=5_000_000):
    """The test fetcher: like safe_fetch, but it may reach the local test server."""
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read(max_bytes), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in (e.headers or {}).items()}, e.read(), url


def page(body: str) -> str:
    return f"<html><head><title>Kettle shop</title><script>var t = {time.time()}</script></head><body>{body}</body></html>"


class Base(unittest.TestCase):
    responder = None

    def setUp(self):
        self.site = Site()
        self.addCleanup(self.site.close)
        cred = patch("snaplab.credentials.read_credential", return_value=None)     # never this PC's credential store
        cred.start()
        self.addCleanup(cred.stop)
        self.replies = []

        def responder(messages, tools, effort):
            system = messages[0]["content"] if messages else ""
            if "You compare two results" in system:
                return {"content": self.judge}
            self.replies.append(messages)
            return {"content": "Noted the event."}
        self.judge = '{"changed": true, "what": "something"}'
        self.app, self.llm, self.sent = make_app(responder, triggers={"github_api": self.site.base})
        onboard(self.app)
        self.app.triggers.http = local_fetch
        self.app.triggers.start(loop=False)
        self.lead = self.app.store.orchestrator()
        self.dm = self.app.store.dm_room(self.lead["id"])

    def notes(self):
        return [m for m in self.app.store.messages(self.dm["id"], 200) if m.get("trigger")]

    def make(self, source, **kw):
        return self.app.triggers.create(bot_id=self.lead["id"], title=kw.pop("title", "Watch"), prompt=kw.pop("prompt", "Tell me."),
                                        source=source, **kw)


class WebPageTest(Base):
    def test_first_check_is_a_baseline_then_a_text_change_wakes_the_bot(self):
        self.site.put("/kettle", page("<p>Blue kettle</p><p class='price'>1200 yen</p>"))
        t = self.make({"kind": "web", "url": self.site.base + "/kettle"}, every_minutes=0.5)
        self.assertEqual(t["every_minutes"], 0.5, "any interval above 0 is allowed")
        self.assertEqual(self.app.triggers.poll(t["id"]), [])
        self.assertEqual(self.notes(), [])
        self.site.put("/kettle", page("<p>Blue kettle</p><p class='price'>1200 yen</p>"))     # only the script changed
        self.assertEqual(self.app.triggers.poll(t["id"]), [], "scripts and markup are not meaningful text")
        self.site.put("/kettle", page("<p>Blue kettle</p><p class='price'>990 yen</p>"))
        events = self.app.triggers.poll(t["id"])
        self.assertEqual(len(events), 1)
        self.assertIn("990 yen", events[0]["text"])
        self.assertIn("-1200 yen", events[0]["text"])
        notes = self.notes()
        self.assertEqual(len(notes), 1)
        note = notes[0]
        self.assertEqual(note["key"], "trigger.note.fired")
        self.assertIn(UNTRUSTED_HEAD, note["text"], "events are outside material")
        self.assertIn("[SILENT]", note["text"])
        self.assertTrue(self.app.chat.dialogue.web_reads(note["id"]), "the turn counts as one that read outside material")
        self.assertTrue(wait_until(lambda: any(m.get("role") == "bot" and m.get("status") == "done"
                                                for m in self.app.store.messages(self.dm["id"], 50)[-2:])))
        got = self.app.triggers.get(t["id"])
        self.assertEqual(got["fired"], 1)
        self.assertTrue(got["last_fired"])
        self.assertIn("Kettle shop", got["last_event"])

    def test_selector_and_pattern_focus(self):
        self.site.put("/p", page("<div id='news'>Old news</div><div class='price'>Price: 100</div>"))
        t = self.make({"kind": "web", "url": self.site.base + "/p", "selector": "div.price"})
        self.app.triggers.poll(t["id"])
        self.site.put("/p", page("<div id='news'>Fresh news</div><div class='price'>Price: 100</div>"))
        self.assertEqual(self.app.triggers.poll(t["id"]), [], "a change outside the selected part does not count")
        self.site.put("/p", page("<div id='news'>Fresh news</div><div class='price'>Price: 80</div>"))
        self.assertEqual(len(self.app.triggers.poll(t["id"])), 1)
        t2 = self.make({"kind": "web", "url": self.site.base + "/p", "pattern": r"Price: (\d+)"})
        self.app.triggers.poll(t2["id"])
        self.site.put("/p", page("<div id='news'>Other news</div><div class='price'>Price: 80</div>"))
        self.assertEqual(self.app.triggers.poll(t2["id"]), [])
        with self.assertRaises(ValueError):
            self.make({"kind": "web", "url": "https://x.example", "pattern": "("})
        with self.assertRaises(ValueError):
            self.make({"kind": "web", "url": "ftp://x.example"})

    def test_etag_rate_limit_and_errors(self):
        self.site.put("/e", page("<p>v1</p>"), ETag='"v1"')
        t = self.make({"kind": "web", "url": self.site.base + "/e"}, every_minutes=1)
        self.app.triggers.poll(t["id"])
        self.app.triggers.poll(t["id"])
        self.assertEqual(self.site.seen[-1]["headers"].get("If-None-Match"), '"v1"')
        self.site.put("/e", "slow down", status=429, ctype="text/plain", **{"Retry-After": "3600"})
        self.app.triggers.poll(t["id"])
        got = self.app.triggers.get(t["id"])
        self.assertIn("429", got["last_error"])
        import datetime as dt
        wait = dt.datetime.fromisoformat(got["next_check"]) - dt.datetime.fromisoformat(got["last_check"])
        self.assertGreaterEqual(wait.total_seconds(), 3500, "the site's Retry-After is respected")
        self.site.put("/e", page("<p>v2</p>"))
        self.app.triggers.poll(t["id"])
        self.assertIsNone(self.app.triggers.get(t["id"])["last_error"], "a good check clears the error")

    def test_only_changes_asks_whether_the_change_matters_before_waking(self):
        self.site.put("/n", page("<p>Today is Monday. Price 100</p>"))
        t = self.make({"kind": "web", "url": self.site.base + "/n"}, only_changes=True)
        self.app.triggers.poll(t["id"])
        self.judge = '{"changed": false, "what": ""}'
        self.site.put("/n", page("<p>Today is Tuesday. Price 100</p>"))
        self.app.triggers.poll(t["id"])
        self.assertEqual(self.notes(), [], "a change that does not matter wakes nobody")
        self.assertEqual(self.app.triggers.get(t["id"])["skipped"], 1)
        self.judge = '{"changed": true, "what": "The price fell to 90"}'
        self.site.put("/n", page("<p>Today is Tuesday. Price 90</p>"))
        self.app.triggers.poll(t["id"])
        notes = self.notes()
        self.assertEqual(len(notes), 1)
        self.assertIn("What changed: The price fell to 90", notes[0]["text"])

    def test_a_change_while_snaplab_was_off_fires_once_after_a_restart(self):
        import datetime as dt
        from helpers import OWNER
        from snaplab.app import App
        self.site.put("/r", page("<p>before</p>"))
        t = self.make({"kind": "web", "url": self.site.base + "/r"})
        self.app.triggers.poll(t["id"])
        self.site.put("/r", page("<p>after</p>"))                     # changed while SnapLab was off
        app2 = App(self.app.cfg, llm=self.llm, searcher=self.app.searcher, page_reader=lambda u: {}, start_translator=False,
                   owner=OWNER)
        app2.triggers.http = local_fetch
        app2.triggers.start(loop=False)
        later = dt.datetime.now().astimezone() + dt.timedelta(minutes=20)
        self.assertEqual(app2.triggers.tick(now=later, wait=True), [t["id"]], "a check that was due while off runs at once")
        self.assertEqual(len([m for m in app2.store.messages(self.dm["id"], 200) if m.get("trigger")]), 1)
        self.assertEqual(app2.triggers.tick(wait=True), [], "the next check is one interval later")
        self.assertEqual(len([m for m in app2.store.messages(self.dm["id"], 200) if m.get("trigger")]), 1)

    def test_the_default_fetcher_refuses_local_addresses(self):
        with self.assertRaises(ValueError) as cm:
            trig.safe_fetch("http://127.0.0.1:9/x")
        self.assertIn("public", str(cm.exception))


RSS = """<?xml version="1.0"?><!DOCTYPE rss [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;">]>
<rss version="2.0"><channel><title>Kettle news</title>{items}</channel></rss>"""
ITEM = "<item><title>{t}</title><link>https://example.com/{g}</link><guid>{g}</guid><description>&lt;p&gt;About {t}&lt;/p&gt;</description></item>"
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom"><title>Blog</title>{entries}</feed>"""
ENTRY = '<entry><id>tag:{g}</id><title>{t}</title><link href="https://blog.example/{g}"/><updated>2026-12-01T10:00:00Z</updated><summary>{t} text</summary></entry>'


class FeedTest(Base):
    def test_new_items_fire_once_each_oldest_first(self):
        self.site.put("/rss", RSS.format(items=ITEM.format(t="One", g="1")), ctype="application/rss+xml")
        t = self.make({"kind": "rss", "url": self.site.base + "/rss"})
        self.assertEqual(self.app.triggers.poll(t["id"]), [])
        self.site.put("/rss", RSS.format(items=ITEM.format(t="Three", g="3") + ITEM.format(t="Two", g="2") + ITEM.format(t="One", g="1")),
                      ctype="application/rss+xml")
        events = self.app.triggers.poll(t["id"])
        self.assertEqual([e["title"] for e in events], ["Kettle news: Two", "Kettle news: Three"])
        self.assertEqual(events[0]["url"], "https://example.com/2")
        self.assertIn("About Two", events[0]["text"])
        self.assertNotIn("<p>", events[0]["text"])
        self.assertEqual(len(self.notes()), 1, "one wake-up carries every new item")
        self.assertEqual(self.app.triggers.poll(t["id"]), [])

    def test_atom(self):
        self.site.put("/atom", ATOM.format(entries=ENTRY.format(t="A", g="a")), ctype="application/atom+xml")
        t = self.make({"kind": "rss", "url": self.site.base + "/atom"})
        self.app.triggers.poll(t["id"])
        self.site.put("/atom", ATOM.format(entries=ENTRY.format(t="B", g="b") + ENTRY.format(t="A", g="a")), ctype="application/atom+xml")
        events = self.app.triggers.poll(t["id"])
        self.assertEqual([e["title"] for e in events], ["Blog: B"])
        self.assertEqual(events[0]["url"], "https://blog.example/b")

    def test_not_a_feed_is_an_error(self):
        self.site.put("/bad", "<html>no</feed>")
        t = self.make({"kind": "rss", "url": self.site.base + "/bad"})
        self.app.triggers.poll(t["id"])
        self.assertIn("feed", self.app.triggers.get(t["id"])["last_error"])


class WebhookAndHoldTest(Base):
    def test_hook_fires_with_the_body(self):
        t = self.make({"kind": "webhook"}, title="Deploys")
        self.assertTrue(trig.TOKEN_RE.match(t["hook"]))
        self.assertIsNone(t["every_minutes"])
        out = self.app.triggers.hook(t["hook"], json.dumps({"ref": "main", "ok": True}).encode(),
                                     {"Content-Type": "application/json", "X-GitHub-Event": "push", "Authorization": "Bearer secret-x"})
        self.assertTrue(out["fired"])
        note = self.notes()[-1]
        self.assertIn('"ref": "main"', note["text"])
        self.assertIn("x-github-event: push", note["text"])
        self.assertNotIn("secret-x", note["text"], "only a few harmless headers are passed on")
        with self.assertRaises(LookupError):
            self.app.triggers.hook("x" * 32, b"", {})
        self.app.triggers.change(t["id"], "pause")
        self.assertEqual(self.app.triggers.hook(t["hook"], b"", {}), {"fired": False, "paused": True})
        old = t["hook"]
        self.app.triggers.change(t["id"], "new_hook")
        self.assertIsNone(self.app.triggers.by_hook(old))

    def test_a_long_event_fits_the_note_and_stays_whole_in_the_record(self):
        import re
        from snaplab.archive import Scope
        from snaplab.context import estimate_tokens
        t = self.make({"kind": "webhook"})
        self.app.triggers.hook(t["hook"], ("line of a long report\n" * 3000).encode(), {"Content-Type": "text/plain"})
        note = self.notes()[-1]["text"]
        self.assertLess(estimate_tokens(note), 900, "the whole note survives the per-message budget of the context")
        self.assertLess(note.index("[SILENT]"), note.index(UNTRUSTED_HEAD), "the instruction comes before the events")
        self.assertTrue(note.rstrip().endswith(">>"), "the outside material is closed")
        rid = re.search(r'recall\(record="(a-[0-9a-f]+)"\)', note).group(1)
        rec = self.app.archive.get(rid, Scope(everything=True))
        self.assertEqual(rec["text"].count("line of a long report"), 3000)

    def test_bots_never_see_the_hook_secret(self):
        t = self.make({"kind": "webhook"})
        self.assertNotIn(t["hook"], json.dumps(self.app.triggers.bot_view(t)))
        box = Toolbox(self.app, self.lead, room=self.dm, lang="en")
        self.assertNotIn(t["hook"], box("list_triggers", {}, "c1").content)
        self.assertEqual(self.app.triggers.view(t)["hook_path"], "/hook/" + t["hook"])

    def test_events_during_a_deploy_hold_wait_and_fire_once_afterwards(self):
        t = self.make({"kind": "webhook"})
        (Path(self.app.cfg["data_dir"]) / "deploy.json").write_text(json.dumps({"hold": True, "written": time.time()}), encoding="utf-8")
        self.assertFalse(self.app.triggers.ready())
        self.assertTrue(self.app.triggers.hook(t["hook"], b"first", {"Content-Type": "text/plain"})["queued"])
        self.assertTrue(self.app.triggers.hook(t["hook"], b"second", {"Content-Type": "text/plain"})["queued"])
        self.assertEqual(self.notes(), [], "nothing fires while an updater holds SnapLab")
        (Path(self.app.cfg["data_dir"]) / "deploy.json").unlink()
        self.app.triggers.start(loop=False)
        notes = self.notes()
        self.assertEqual(len(notes), 1, "what waited fires once")
        self.assertIn("first", notes[0]["text"])
        self.assertIn("second", notes[0]["text"])
        self.assertEqual(self.app.triggers.flush_pending(), 0)

    def test_before_the_start_events_wait_too(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "ok"})
        onboard(app)
        lead = app.store.orchestrator()
        t = app.triggers.create(bot_id=lead["id"], title="H", prompt="p", source={"kind": "webhook"})
        self.assertTrue(app.triggers.hook(t["hook"], b"early", {})["queued"])
        app.triggers.start(loop=False)
        room = app.store.dm_room(lead["id"])
        self.assertEqual(len([m for m in app.store.messages(room["id"]) if m.get("trigger")]), 1)


class EmitTest(Base):
    def test_another_part_registers_a_source_and_emits_events(self):
        class Mail(trig.Source):
            kind = "email_test"
            help = "email_test: {sender}"

            def clean(self, app, s):
                return {"sender": str(s.get("sender") or "")}

            def matches(self, app, trigger, event):
                return trigger["source"]["sender"] in event.get("title", "")
        trig.register_source(Mail())
        self.addCleanup(trig.SOURCES.pop, "email_test", None)
        a = self.make({"kind": "email_test", "sender": "boss@"}, title="Boss mail")
        b = self.make({"kind": "email_test", "sender": "news@"}, title="News mail")
        fired = self.app.triggers.emit("email_test", {"title": "New email from boss@example.com", "text": "Meet at 3", "key": "m1"})
        self.assertEqual(fired, [a["id"]])
        self.assertEqual(self.app.triggers.emit("email_test", {"title": "New email from boss@example.com", "key": "m1"}), [],
                         "an event with a key fires once")
        self.app.triggers.change(a["id"], "pause")
        self.assertEqual(self.app.triggers.emit("email_test", {"title": "boss@ again", "key": "m2"}), [])
        self.assertIn("email_test", [k["kind"] for k in self.app.triggers.kinds()])
        self.assertIsNone(b.get("every_minutes"))


class FilesTest(Base):
    def test_added_changed_and_removed_files(self):
        p = self.app.create_project(name="Notes app")
        folder = Path(self.app.cfg["projects_dir"]) / p["slug"]
        (folder / "docs").mkdir()
        (folder / "docs" / "a.md").write_text("one", encoding="utf-8")
        (folder / "docs" / "b.txt").write_text("two", encoding="utf-8")
        t = self.make({"kind": "files", "project": p["name"], "path": "docs", "pattern": "*.md"})
        self.assertEqual(t["source"]["project"], p["id"])
        self.assertEqual(t["every_minutes"], 1)
        self.app.triggers.poll(t["id"])
        (folder / "docs" / "b.txt").write_text("changed but not watched", encoding="utf-8")
        self.assertEqual(self.app.triggers.poll(t["id"]), [])
        (folder / "docs" / "c.md").write_text("three", encoding="utf-8")
        (folder / "docs" / "a.md").write_text("one more", encoding="utf-8")
        events = self.app.triggers.poll(t["id"])
        self.assertEqual(len(events), 1)
        self.assertIn("added: docs/c.md", events[0]["text"])
        self.assertIn("changed: docs/a.md", events[0]["text"])
        (folder / "docs" / "c.md").unlink()
        self.assertIn("removed: docs/c.md", self.app.triggers.poll(t["id"])[0]["text"])
        with self.assertRaises(ValueError):
            self.make({"kind": "files", "project": p["id"], "path": "../outside"})
        with self.assertRaises(ValueError):
            self.make({"kind": "files", "project": "nope"})


class McpTest(Base):
    def test_a_tool_result_that_changes(self):
        box = {"value": "3 open tickets"}
        tool = PluginTool(name="tickets_count", description="", parameters={"type": "object", "properties": {}},
                          run=lambda ctx, **a: {"open": box["value"], "who": a.get("team")}, scope=("chat",))
        tool.mcp = {"server": "desk"}
        self.app.plugin_tools["tickets_count"] = tool
        with self.assertRaises(ValueError):
            self.make({"kind": "mcp", "tool": "nope"})
        t = self.make({"kind": "mcp", "tool": "tickets_count", "args": '{"team": "blue"}'})
        self.assertEqual(t["source"]["args"], {"team": "blue"})
        self.assertEqual(self.app.triggers.poll(t["id"]), [])
        self.assertEqual(self.app.triggers.poll(t["id"]), [])
        box["value"] = "5 open tickets"
        events = self.app.triggers.poll(t["id"])
        self.assertEqual(len(events), 1)
        self.assertIn("5 open tickets", events[0]["after"])
        tool.approval = "always"            # a tool that needs a card each time cannot run on its own
        box["value"] = "6"
        self.app.triggers.poll(t["id"])
        self.assertIn("approval", self.app.triggers.get(t["id"])["last_error"])


class GitHubTest(Base):
    def put_json(self, path, data, **headers):
        self.site.put(path, json.dumps(data), ctype="application/json", **headers)

    def test_issues_pulls_pushes_and_releases(self):
        repo = "/repos/octo/app"
        q_issues = repo + "/issues?state=all&sort=created&direction=desc&per_page=30"
        q_commits = repo + "/commits?per_page=30"
        q_rel = repo + "/releases?per_page=10"
        self.put_json(q_issues, [{"number": 1, "title": "Old bug", "html_url": "https://github.com/octo/app/issues/1"}], ETag='"i1"')
        self.put_json(q_commits, [{"sha": "a" * 40, "commit": {"message": "first", "author": {"name": "Ann"}}}])
        self.put_json(q_rel, [])
        t = self.make({"kind": "github", "repo": "https://github.com/octo/app.git"})
        self.assertEqual(t["source"], {"kind": "github", "repo": "octo/app", "events": ["issues", "pulls", "pushes", "releases"]})
        self.assertEqual(t["every_minutes"], 5)
        self.assertEqual(self.app.triggers.poll(t["id"]), [], "the first look records what is there")
        self.put_json(q_issues, [{"number": 3, "title": "Add dark mode", "pull_request": {}, "user": {"login": "kim"},
                                  "html_url": "https://github.com/octo/app/pull/3", "body": "Please review"},
                                 {"number": 2, "title": "Crash on start", "html_url": "https://github.com/octo/app/issues/2"},
                                 {"number": 1, "title": "Old bug"}], ETag='"i2"')
        self.put_json(q_commits, [{"sha": "b" * 40, "html_url": "https://github.com/octo/app/commit/b",
                                   "commit": {"message": "Fix crash\n\nlong text", "author": {"name": "Bo"}}},
                                  {"sha": "a" * 40, "commit": {"message": "first"}}])
        self.put_json(q_rel, [{"id": 9, "tag_name": "v1.0", "name": "v1.0", "html_url": "https://github.com/octo/app/releases/9", "body": "Notes"}])
        with patch.dict(os.environ, {"GITHUB_TOKEN": "ghp_testtoken123456"}):
            events = self.app.triggers.poll(t["id"])
        titles = [e["title"] for e in events]
        self.assertIn("octo/app: new issue #2 Crash on start", titles)
        self.assertIn("octo/app: new pull request #3 Add dark mode", titles)
        self.assertIn("octo/app: 1 new commit on the default branch", titles)
        self.assertIn("octo/app: new release v1.0", titles)
        self.assertEqual(self.site.seen[-1]["headers"].get("Authorization"), "Bearer ghp_testtoken123456")
        self.assertNotIn("ghp_testtoken123456", self.app.guard.clean("x ghp_testtoken123456"), "the token is a protected value")
        issue_calls = [s for s in self.site.seen if s["path"] == q_issues]
        self.assertEqual(issue_calls[-1]["headers"].get("If-None-Match"), '"i1"', "GitHub is asked with the last ETag")
        # only pull requests: a new issue is not reported
        t2 = self.make({"kind": "github", "repo": "octo/app", "events": ["pr"]})
        self.app.triggers.poll(t2["id"])
        self.assertEqual(self.app.triggers.get(t2["id"])["source"]["events"], ["pulls"])

    def test_rate_limit_waits_until_reset(self):
        repo = "/repos/octo/lim"
        self.site.put(repo + "/releases?per_page=10", json.dumps({"message": "API rate limit exceeded"}), status=403,
                      ctype="application/json", **{"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": str(int(time.time()) + 1800)})
        t = self.make({"kind": "github", "repo": "octo/lim", "events": ["releases"]})
        self.app.triggers.poll(t["id"])
        got = self.app.triggers.get(t["id"])
        self.assertIn("rate limit", got["last_error"])
        import datetime as dt
        wait = dt.datetime.fromisoformat(got["next_check"]) - dt.datetime.fromisoformat(got["last_check"])
        self.assertGreater(wait.total_seconds(), 1500)

    def test_bad_repo_names(self):
        for bad in ("octo", "a/b/c", "https://gitlab.com/a/b"):
            with self.assertRaises(ValueError):
                self.make({"kind": "github", "repo": bad})


class ToolsAndLifecycleTest(Base):
    def test_bot_tools(self):
        box = Toolbox(self.app, self.lead, room=self.dm, lang="en")
        names = {s["function"]["name"] for s in box.schemas()}
        self.assertTrue({"create_trigger", "list_triggers", "update_trigger", "create_goal", "update_goal", "list_goals"} <= names)
        out = json.loads(box("create_trigger", {"title": "Kettle", "prompt": "Tell me the price.", "kind": "web",
                                                 "settings": {"url": "https://example.com/k"}, "every_minutes": 60}, "c1").content)
        t = self.app.triggers.get(out["trigger_id"])
        self.assertEqual(t["room"], self.dm["id"], "wake-ups go to the bot's own chat by default")
        self.assertEqual(t["every_minutes"], 60)
        group = self.app.create_group("Shop", [self.lead["id"]])
        gbox = Toolbox(self.app, self.lead, room=group, lang="en")
        out2 = json.loads(gbox("create_trigger", {"title": "Here", "prompt": "p", "kind": "webhook", "where": "here"}, "c2").content)
        self.assertEqual(self.app.triggers.get(out2["trigger_id"])["room"], group["id"])
        self.assertIn("webhook", out2)
        listed = json.loads(box("list_triggers", {}, "c3").content)
        self.assertEqual(len(listed["triggers"]), 2)
        self.assertIn("github", [k["kind"] for k in listed["kinds"]])
        box("update_trigger", {"trigger_id": t["id"], "action": "update", "prompt": "New prompt", "only_changes": True}, "c4")
        self.assertEqual(self.app.triggers.get(t["id"])["prompt"], "New prompt")
        self.assertTrue(self.app.triggers.get(t["id"])["only_changes"])
        box("update_trigger", {"trigger_id": t["id"], "action": "pause"}, "c5")
        self.assertEqual(self.app.triggers.get(t["id"])["status"], "paused")
        res = box("create_trigger", {"title": "x", "prompt": "p", "kind": "nope"}, "c6")
        self.assertIn("kind must be one of", res.content)
        box("update_trigger", {"trigger_id": t["id"], "action": "delete"}, "c7")
        self.assertIsNone(self.app.triggers.get(t["id"]))

    def test_a_card_when_approvals_ask_for_one(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "ok"}, approvals={"create_trigger": "always"})
        onboard(app)
        lead = app.store.orchestrator()
        room = app.store.dm_room(lead["id"])
        box = Toolbox(app, lead, room=room, lang="en")
        res = box("create_trigger", {"title": "Feed", "prompt": "p", "kind": "rss", "settings": {"url": "https://example.com/f"}}, "c1")
        self.assertTrue(res.stop)
        self.assertEqual(app.triggers.all(), [])
        app.chat.answer(box.asked["id"], "Approve")
        self.assertEqual(len(app.triggers.all()), 1)

    def test_tick_checks_only_what_is_due(self):
        self.site.put("/t", page("<p>a</p>"))
        t = self.make({"kind": "web", "url": self.site.base + "/t"}, every_minutes=10)
        hook = self.make({"kind": "webhook"})
        self.assertEqual(self.app.triggers.tick(wait=True), [t["id"]], "a new polled trigger is due at once; a webhook never")
        self.assertEqual(self.app.triggers.tick(wait=True), [])
        self.app.triggers.change(t["id"], "resume")
        self.assertEqual(self.app.triggers.tick(wait=True), [t["id"]])
        self.assertTrue(hook)

    def test_deleting_and_archiving_a_bot(self):
        bot = self.app.create_bot(name="Coral", role="shop watcher")
        t = self.app.triggers.create(bot_id=bot["id"], title="w", prompt="p", source={"kind": "webhook"})
        self.app.archive_bot(bot["id"], confirmed=True)
        self.assertEqual(self.app.triggers.get(t["id"])["status"], "paused")
        self.app.restore_bot(bot["id"])
        self.assertEqual(self.app.triggers.get(t["id"])["status"], "active")
        self.app.delete_bot(bot["id"], confirmed=True)
        self.assertIsNone(self.app.triggers.get(t["id"]))


if __name__ == "__main__":
    unittest.main()
