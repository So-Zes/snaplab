"""The built-in trigger sources (1.3): web page, feed, webhook, project files, MCP tool result and GitHub repository.

Each is a triggers.Source registered at import. Web, feed, MCP and GitHub reach the internet through
Triggers.http (by default triggers.safe_fetch: public addresses only, like read_page). A first check records what
is there now; later checks report what is new or different.
"""
from __future__ import annotations

import difflib
import fnmatch
import hashlib
import html
import json
import os
import re
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

from .i18n import CodedError
from .triggers import Source, register_source, wait_hint

UA = "SnapLab-trigger/1.3 (+https://github.com/So-Zes/snaplab)"


def digest(text: str) -> str:
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()


def norm_text(text: str) -> str:
    text = html.unescape(text or "")
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def diff_text(before: str, after: str) -> str:
    rows = [ln for ln in difflib.unified_diff(before.splitlines(), after.splitlines(), lineterm="", n=1)
            if not ln.startswith(("---", "+++"))]
    return "\n".join(rows)


def decode(body: bytes, headers: dict) -> str:
    m = re.search(r"charset=([\w\-]+)", headers.get("content-type") or "", re.I)
    enc = m.group(1) if m else None
    if not enc:
        m2 = re.search(rb"<meta[^>]+charset=[\"']?([\w\-]+)", body[:4000], re.I) or \
             re.search(rb"<\?xml[^>]+encoding=[\"']([\w\-]+)", body[:400], re.I)
        enc = m2.group(1).decode("ascii", "ignore") if m2 else "utf-8"
    try:
        return body.decode(enc, "replace")
    except LookupError:
        return body.decode("utf-8", "replace")


def _url(value) -> str:
    url = str(value or "").strip()
    if not re.match(r"^https?://[^\s/]+", url, re.I):
        raise CodedError("trigger.url", "url must be an http or https address")
    return url[:2000]


def _status_error(status: int) -> None:
    if status >= 400:
        raise CodedError("trigger.http", f"the address answered HTTP {status}", status=status)


# ------------------------------------------------------------------ a small HTML tree for CSS-selector focus

VOID = {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "source", "track", "wbr"}
SKIP_TEXT = {"script", "style", "noscript", "template", "svg", "head"}
BLOCK = {"p", "div", "br", "li", "ul", "ol", "h1", "h2", "h3", "h4", "h5", "h6", "tr", "table", "section", "article",
         "header", "footer", "pre", "blockquote", "dd", "dt", "hr", "main", "nav", "td", "th", "form", "aside"}


class Node:
    __slots__ = ("tag", "attrs", "kids", "parent")

    def __init__(self, tag: str, attrs: dict, parent=None):
        self.tag, self.attrs, self.kids, self.parent = tag, attrs, [], parent

    def text(self) -> str:
        parts: list[str] = []

        def walk(n):
            for k in n.kids:
                if isinstance(k, str):
                    parts.append(k)
                elif k.tag not in SKIP_TEXT:
                    if k.tag in BLOCK:
                        parts.append("\n")
                    walk(k)
                    if k.tag in BLOCK:
                        parts.append("\n")
        walk(self)
        return norm_text("".join(parts))


class _Tree(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = Node("#root", {})
        self.cur = self.root
        self.title = ""
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag == "title":
            self._in_title = True
        n = Node(tag, {k: (v or "") for k, v in attrs}, self.cur)
        self.cur.kids.append(n)
        if tag not in VOID:
            self.cur = n

    def handle_startendtag(self, tag, attrs):
        self.cur.kids.append(Node(tag, {k: (v or "") for k, v in attrs}, self.cur))

    def handle_endtag(self, tag):
        if tag == "title":
            self._in_title = False
        n = self.cur
        while n is not self.root and n.tag != tag:
            n = n.parent
        if n is not self.root:
            self.cur = n.parent

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        self.cur.kids.append(data)


def parse_html(text: str) -> _Tree:
    p = _Tree()
    try:
        p.feed(text)
        p.close()
    except Exception:  # noqa: BLE001 - broken HTML still gives what was parsed
        pass
    return p


SIMPLE = re.compile(r"([a-zA-Z][\w-]*|\*)?((?:[.#][\w-]+|\[[^\]]+\])*)")


def _compound(sel: str):
    m = SIMPLE.fullmatch(sel)
    if not m or not sel:
        raise CodedError("trigger.selector", f"the selector part {sel!r} is not supported (use tag, .class, #id, [attr] or "
                         "[attr=value])", part=sel)
    tag = (m.group(1) or "*").lower()
    tests = re.findall(r"[.#][\w-]+|\[[^\]]+\]", m.group(2) or "")

    def ok(n: Node) -> bool:
        if tag != "*" and n.tag != tag:
            return False
        for t in tests:
            if t[0] == ".":
                if t[1:] not in n.attrs.get("class", "").split():
                    return False
            elif t[0] == "#":
                if n.attrs.get("id") != t[1:]:
                    return False
            else:
                inner = t[1:-1]
                if "=" in inner:
                    k, v = inner.split("=", 1)
                    if n.attrs.get(k.strip()) != v.strip().strip("\"'"):
                        return False
                elif inner.strip() not in n.attrs:
                    return False
        return True
    return ok


def select(root: Node, selector: str) -> list[Node]:
    """A small CSS selector engine: compound selectors (tag, .class, #id, [attr], [attr=value]) joined by
    descendant (space) or child (>) combinators, several separated by commas."""
    out: list[Node] = []
    for group in selector.split(","):
        steps = re.findall(r">|[^\s>]+", group.strip())
        if not steps:
            continue
        parts, combos, want_child = [], [], False
        for s in steps:
            if s == ">":
                want_child = True
                continue
            parts.append(_compound(s))
            combos.append(">" if want_child else " ")
            want_child = False

        def matches(n: Node, i: int) -> bool:
            if not parts[i](n):
                return False
            if i == 0:
                return True
            p = n.parent
            if combos[i] == ">":
                return p is not None and p.tag != "#root" and matches(p, i - 1)
            while p is not None and p.tag != "#root":
                if matches(p, i - 1):
                    return True
                p = p.parent
            return False

        def walk(n: Node):
            for k in n.kids:
                if isinstance(k, Node):
                    if matches(k, len(parts) - 1) and k not in out:
                        out.append(k)
                    walk(k)
        walk(root)
    return out


def page_text(body: str, ctype: str, selector: str = "", pattern: str = "") -> tuple[str, str]:
    """The meaningful text of a page: no scripts, styles or markup; only the selected parts and the pattern's matches
    when they are given. Returns (title, text)."""
    title = ""
    if "html" in ctype or (not ctype and "<html" in body[:2000].lower()) or selector:
        tree = parse_html(body)
        title = " ".join(tree.title.split())[:200]
        nodes = select(tree.root, selector) if selector else [tree.root]
        text = "\n".join(n.text() for n in nodes)
    else:
        text = norm_text(body)
    if pattern:
        found = []
        for m in re.finditer(pattern, text, re.I | re.M):
            found.append(m.group(1) if m.groups() else m.group(0))
        text = "\n".join(norm_text(x) for x in found if x)
    return title, text


class WebPage(Source):
    kind = "web"
    polled = True
    default_minutes = 15
    help = ("web: {url, selector (optional CSS selector: only these parts count), pattern (optional regular expression: "
            "only its matches count)} - fires when the page's text changes")

    def clean(self, app, s):
        out = {"url": _url(s.get("url"))}
        sel = str(s.get("selector") or "").strip()[:300]
        if sel:
            select(Node("#root", {}), sel)            # check the syntax now
            out["selector"] = sel
        pat = str(s.get("pattern") or "").strip()[:500]
        if pat:
            try:
                re.compile(pat)
            except re.error as e:
                raise CodedError("trigger.pattern", f"pattern is not a valid regular expression: {e}") from None
            out["pattern"] = pat
        return out

    def describe(self, s):
        return f"web page {s['url']}" + (f" (only {s['selector']})" if s.get("selector") else "") + \
            (f" (only text matching {s['pattern']})" if s.get("pattern") else "")

    def check(self, app, trigger, state):
        s = trigger["source"]
        headers = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,text/plain;q=0.9,*/*;q=0.5"}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        if state.get("modified"):
            headers["If-Modified-Since"] = state["modified"]
        status, hdrs, body, final = app.triggers.http(s["url"], headers)
        state["_wait_s"] = wait_hint(status, hdrs)
        if status == 304:
            return []
        _status_error(status)
        ctype = (hdrs.get("content-type") or "").split(";")[0].strip().lower()
        title, text = page_text(decode(body, hdrs), ctype, s.get("selector", ""), s.get("pattern", ""))
        state["etag"], state["modified"] = hdrs.get("etag"), hdrs.get("last-modified")
        h = digest(text)
        old_text, old_hash = state.get("text") or "", state.get("hash")
        state.update(hash=h, text=text, title=title)
        if old_hash is None or h == old_hash:
            return []
        name = title or s["url"]
        return [{"title": f"The page changed: {name}"[:200], "url": final or s["url"],
                 "text": "Changes (- removed, + added):\n" + diff_text(old_text, text), "before": old_text,
                 "after": text}]


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child(el, *names):
    for k in el:
        if _local(k.tag) in names:
            return k
    return None


def _text_of(el) -> str:
    if el is None:
        return ""
    return "".join(el.itertext()).strip()


def parse_feed(body: str) -> tuple[str, list[dict]]:
    """RSS 2.0, RSS 1.0 (RDF) and Atom. Returns (feed title, items newest first as in the feed)."""
    body = re.sub(r"<!DOCTYPE[^>\[]*(\[[^\]]*\])?\s*>", "", body, flags=re.I | re.S)   # no entity declarations
    try:
        root = ET.fromstring(body.strip().encode("utf-8"))
    except ET.ParseError as e:
        raise CodedError("trigger.feed", f"the address did not return a readable RSS or Atom feed ({e})") from None
    items, title = [], ""
    if _local(root.tag) == "feed":                                     # Atom
        title = _text_of(_child(root, "title"))
        for e in root:
            if _local(e.tag) != "entry":
                continue
            link = ""
            for k in e:
                if _local(k.tag) == "link" and k.get("rel", "alternate") == "alternate":
                    link = k.get("href", "")
                    break
            body_el = _child(e, "summary") if _child(e, "summary") is not None else _child(e, "content")
            items.append({"id": _text_of(_child(e, "id")) or link, "title": _text_of(_child(e, "title")), "link": link,
                          "date": _text_of(_child(e, "updated")) or _text_of(_child(e, "published")),
                          "summary": _text_of(body_el)})
    else:                                                              # RSS 2.0 / RDF
        channel = _child(root, "channel")
        title = _text_of(_child(channel, "title")) if channel is not None else ""
        found = list(channel) if channel is not None else []
        found += [k for k in root if _local(k.tag) == "item"]
        for e in found:
            if _local(e.tag) != "item":
                continue
            link = _text_of(_child(e, "link"))
            items.append({"id": _text_of(_child(e, "guid")) or link or _text_of(_child(e, "title")),
                          "title": _text_of(_child(e, "title")), "link": link,
                          "date": _text_of(_child(e, "pubDate", "date")),
                          "summary": _text_of(_child(e, "description", "encoded"))})
    for it in items:
        if "<" in it["summary"]:
            it["summary"] = parse_html(it["summary"]).root.text()
    return title, items


class Feed(Source):
    kind = "rss"
    polled = True
    default_minutes = 15
    help = "rss: {url} - an RSS or Atom feed; fires for each new item"

    def clean(self, app, s):
        return {"url": _url(s.get("url"))}

    def describe(self, s):
        return f"feed {s['url']}"

    def check(self, app, trigger, state):
        s = trigger["source"]
        headers = {"User-Agent": UA, "Accept": "application/rss+xml,application/atom+xml,application/xml,text/xml;q=0.9,*/*;q=0.5"}
        if state.get("etag"):
            headers["If-None-Match"] = state["etag"]
        if state.get("modified"):
            headers["If-Modified-Since"] = state["modified"]
        status, hdrs, body, _ = app.triggers.http(s["url"], headers)
        state["_wait_s"] = wait_hint(status, hdrs)
        if status == 304:
            return []
        _status_error(status)
        name, items = parse_feed(decode(body, hdrs))
        state["etag"], state["modified"], state["title"] = hdrs.get("etag"), hdrs.get("last-modified"), name
        seen = state.get("seen")
        keys = [it["id"] or it["title"] for it in items]
        state["seen"] = (keys + [k for k in (seen or []) if k not in keys])[:1000]
        if seen is None:                                    # the first check: what is there now is not new
            return []
        new = [it for it in items if (it["id"] or it["title"]) not in set(seen)]
        new.reverse()                                       # oldest first
        return [{"title": (f"{name}: " if name else "") + (it["title"] or "(no title)"), "url": it["link"],
                 "text": "\n".join(x for x in (it["date"], it["summary"]) if x), "key": it["id"] or it["title"]}
                for it in new]


def webhook_event(body: bytes, headers: dict) -> dict:
    """The event of a webhook call: the whole body as text (JSON indented, a form as lines) and a few harmless headers."""
    h = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    ctype = h.get("content-type", "").split(";")[0].strip().lower()
    kind = h.get("x-github-event") or h.get("x-gitlab-event") or h.get("x-event-key") or h.get("x-event-type") or ""
    text = ""
    if body:
        raw = body.decode("utf-8", "replace") if (ctype.startswith("text/") or "json" in ctype or "xml" in ctype
                                                  or "form" in ctype or not ctype) else ""
        if "json" in ctype or (raw[:1] in "{[" and raw):
            try:
                raw = json.dumps(json.loads(raw), ensure_ascii=False, indent=1)
            except ValueError:
                pass
        if "form" in ctype and raw:
            from urllib.parse import parse_qsl
            raw = "\n".join(f"{k}: {v}" for k, v in parse_qsl(raw, keep_blank_values=True))
        text = raw if raw else f"({len(body)} bytes of {ctype or 'data'})"
    head = [f"{k}: {h[k]}" for k in ("content-type", "user-agent", "x-github-event", "x-gitlab-event", "x-event-key")
            if h.get(k)]
    return {"title": "Webhook call" + (f" ({kind})" if kind else ""), "text": "\n".join(head + ([""] if head else []) + [text or "(no body)"])}


class Webhook(Source):
    kind = "webhook"
    polled = False
    help = ("webhook: {} - SnapLab gives the trigger a secret address; another program or service wakes the bot by "
            "sending an HTTP POST there (the user copies the address from the trigger in SnapLab)")

    def describe(self, s):
        return "a call to its webhook address"


SKIP_DIRS = {".git", ".worktrees", "node_modules", "__pycache__", ".venv", ".snaplab", ".mypy_cache", ".pytest_cache"}


def _project(app, ref):
    p = app.store.project(str(ref or ""))
    if not p:
        raise CodedError("trigger.project", "give project: a project id or name (list_projects shows them)")
    return p


class ProjectFiles(Source):
    kind = "files"
    polled = True
    default_minutes = 1
    help = ("files: {project, path (optional folder inside it), pattern (optional file pattern such as *.md)} - "
            "fires when files are added, changed or removed")

    def clean(self, app, s):
        p = _project(app, s.get("project"))
        out = {"project": p["id"]}
        rel = str(s.get("path") or "").strip().strip("/\\")
        if rel and rel != ".":
            from .tools import inside
            inside(Path(app.cfg["projects_dir"]) / p["slug"], rel)
            out["path"] = rel.replace("\\", "/")
        pat = str(s.get("pattern") or "").strip()[:200]
        if pat:
            out["pattern"] = pat
        return out

    def describe(self, s):
        return f"files in project {s['project']}" + (f"/{s['path']}" if s.get("path") else "") + \
            (f" matching {s['pattern']}" if s.get("pattern") else "")

    def scan(self, app, s) -> dict:
        p = app.store.project(s["project"])
        if not p:
            raise ValueError("the project of this trigger is gone")
        base = Path(app.cfg["projects_dir"]) / p["slug"]
        top = base / s["path"] if s.get("path") else base
        files = {}
        if not top.exists():
            return files
        for dirpath, dirs, names in os.walk(top):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for n in names:
                f = Path(dirpath) / n
                rel = f.relative_to(base).as_posix()
                if s.get("pattern") and not (fnmatch.fnmatch(rel, s["pattern"]) or fnmatch.fnmatch(n, s["pattern"])):
                    continue
                try:
                    st = f.stat()
                except OSError:
                    continue
                files[rel] = [st.st_size, st.st_mtime_ns]
        return files

    def check(self, app, trigger, state):
        s = trigger["source"]
        now = self.scan(app, s)
        old = state.get("files")
        state["files"] = now
        if old is None:
            return []
        added = sorted(set(now) - set(old))
        removed = sorted(set(old) - set(now))
        changed = sorted(k for k in set(now) & set(old) if list(now[k]) != list(old[k]))
        if not (added or removed or changed):
            return []
        p = app.store.project(s["project"]) or {"name": s["project"]}
        size = lambda k: f"{now[k][0] / 1024:.1f} KB"  # noqa: E731
        rows = [f"added: {k} ({size(k)})" for k in added] + [f"changed: {k} ({size(k)})" for k in changed] + \
               [f"removed: {k}" for k in removed]
        n = len(rows)
        return [{"title": f"{n} file{'s' if n != 1 else ''} changed in {p['name']}", "text": "\n".join(rows)}]


class McpResult(Source):
    kind = "mcp"
    polled = True
    default_minutes = 15
    help = ("mcp: {tool (the name of a connected MCP tool), args (its arguments as an object)} - calls the tool on the "
            "interval and fires when its result is new or different")

    def clean(self, app, s):
        name = str(s.get("tool") or "").strip()
        tools = getattr(app, "plugin_tools", None) or {}
        if name not in tools:
            mcp = sorted(n for n, t in tools.items() if getattr(t, "mcp", None))
            raise CodedError("trigger.tool", f"no connected tool named {name!r}" + (f"; MCP tools now: {', '.join(mcp[:40])}"
                             if mcp else "; no MCP server is connected (Settings > MCP servers)"), name=name)
        args = s.get("args") or {}
        if isinstance(args, str):
            try:
                args = json.loads(args) if args.strip() else {}
            except ValueError:
                raise CodedError("trigger.args", "args must be a JSON object") from None
        if not isinstance(args, dict):
            raise CodedError("trigger.args", "args must be an object")
        return {"tool": name, "args": args}

    def describe(self, s):
        return f"the result of the tool {s['tool']}"

    def check(self, app, trigger, state):
        s = trigger["source"]
        tool = (getattr(app, "plugin_tools", None) or {}).get(s["tool"])
        if tool is None:
            raise ValueError(f"the tool {s['tool']} is not connected now")
        from .mcp_client import unattended_ok
        if not unattended_ok(app, tool):
            raise ValueError(f"the tool {s['tool']} asks for the user's approval on a card each time (Settings), so it "
                             "cannot run on its own")
        from .plugins import PluginContext
        bot = app.store.bot(trigger["bot"]) or {"id": "", "name": "Bot"}
        out = tool.run(PluginContext(app=app, bot=bot, room=None, session=None, folder=None, lang=app.lang, read_web=True),
                       **(s.get("args") or {}))
        text = norm_text(out if isinstance(out, str) else json.dumps(out, ensure_ascii=False, indent=1, sort_keys=True))
        h, old_hash, old_text = digest(text), state.get("hash"), state.get("text") or ""
        state.update(hash=h, text=text)
        if old_hash is None or h == old_hash:
            return []
        return [{"title": f"The result of {s['tool']} changed",
                 "text": "Changes (- removed, + added):\n" + diff_text(old_text, text), "before": old_text,
                 "after": text}]


GITHUB_EVENTS = ("issues", "pulls", "pushes", "releases")


class GitHubRepo(Source):
    kind = "github"
    polled = True
    default_minutes = 5
    help = ("github: {repo (owner/name), events (optional list of issues, pulls, pushes, releases; all by default), "
            "branch (optional, for pushes)} - fires for new issues, pull requests, pushes and releases")

    def clean(self, app, s):
        repo = str(s.get("repo") or "").strip()
        repo = re.sub(r"^https?://github\.com/", "", repo, flags=re.I).strip("/")
        if repo.endswith(".git"):
            repo = repo[:-4]
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
            raise CodedError("trigger.repo", "repo must be owner/name, for example octocat/hello-world")
        ev = s.get("events") or list(GITHUB_EVENTS)
        if isinstance(ev, str):
            ev = [x.strip() for x in ev.split(",")]
        ev = [{"issue": "issues", "pr": "pulls", "pull_requests": "pulls", "push": "pushes", "commits": "pushes",
               "release": "releases"}.get(str(x).lower(), str(x).lower()) for x in ev]
        ev = [x for x in GITHUB_EVENTS if x in ev]
        if not ev:
            raise CodedError("trigger.events", "events must name issues, pulls, pushes or releases")
        out = {"repo": repo, "events": ev}
        if s.get("branch"):
            out["branch"] = str(s["branch"]).strip()[:200]
        return out

    def describe(self, s):
        return f"GitHub {s['repo']} ({', '.join(s['events'])})"

    def _get(self, app, path: str, state: dict, key: str):
        from .credentials import read_credential
        base = str(app.triggers.cfg.get("github_api") or "https://api.github.com").rstrip("/")
        headers = {"User-Agent": UA, "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        try:
            token = os.environ.get("GITHUB_TOKEN") or read_credential("GITHUB_TOKEN")
        except OSError:
            token = None
        if token:
            app.guard.add(token)
            headers["Authorization"] = f"Bearer {token}"
        tags = state.setdefault("etags", {})
        if tags.get(key):
            headers["If-None-Match"] = tags[key]
        status, hdrs, body, _ = app.triggers.http(base + path, headers)
        wait = wait_hint(status, hdrs)
        state["_wait_s"] = max(float(state.get("_wait_s") or 0), wait)
        if status == 304:
            return None
        if status in (403, 429) and wait:
            raise ValueError(f"GitHub's rate limit is used up; the next check waits {int(wait // 60) + 1} minutes"
                             + ("" if token else " (a GitHub token in Settings raises the limit)"))
        if status == 404:
            raise ValueError(f"GitHub does not show {path.split('/')[2]}/{path.split('/')[3]}: no such repository, or "
                             "it is private (add a GitHub token in Settings)")
        _status_error(status)
        if hdrs.get("etag"):
            tags[key] = hdrs["etag"]
        try:
            data = json.loads(body.decode("utf-8", "replace"))
        except ValueError:
            raise ValueError("GitHub answered with something that is not JSON") from None
        if not isinstance(data, list):
            raise ValueError(f"GitHub answered unexpectedly: {str((data or {}).get('message') if isinstance(data, dict) else data)[:200]}")
        return [x for x in data if isinstance(x, dict)]

    def check(self, app, trigger, state):
        s = trigger["source"]
        repo = s["repo"]
        events, errors = [], []
        seen = state.setdefault("seen", {})
        state["_wait_s"] = 0

        def fresh(key: str, data: list, ident) -> tuple[list, bool]:
            """The items not seen before (oldest first); on the first look at this list nothing is new."""
            ids = [ident(x) for x in data]
            first = key not in seen
            old = set(seen.get(key) or [])
            seen[key] = (ids + [i for i in (seen.get(key) or []) if i not in ids])[:500]
            return ([] if first else [x for x in reversed(data) if ident(x) not in old]), first

        def issues():
            data = self._get(app, f"/repos/{repo}/issues?state=all&sort=created&direction=desc&per_page=30", state, "issues")
            if data is None:
                return
            new, _ = fresh("issues", data, lambda x: str(x.get("number")))
            for x in new:
                pr = "pull_request" in x
                if (pr and "pulls" not in s["events"]) or (not pr and "issues" not in s["events"]):
                    continue
                who = (x.get("user") or {}).get("login") or ""
                events.append({"title": f"{repo}: new {'pull request' if pr else 'issue'} #{x.get('number')} {x.get('title') or ''}".strip(),
                               "url": x.get("html_url"), "key": f"{'pr' if pr else 'issue'}:{x.get('number')}",
                               "text": (f"by {who}\n" if who else "") + str(x.get("body") or "")})

        def pushes():
            q = f"/repos/{repo}/commits?per_page=30" + (f"&sha={s['branch']}" if s.get("branch") else "")
            data = self._get(app, q, state, "commits")
            if data is None:
                return
            new, _ = fresh("commits", [x for x in data if x.get("sha")], lambda x: x["sha"])
            if new:
                new.reverse()                                        # newest first in the list
                def line(x):
                    c = x.get("commit") or {}
                    msg = (c.get("message") or "").strip().splitlines()
                    return f"{x['sha'][:7]} {msg[0][:200] if msg else ''} ({(c.get('author') or {}).get('name') or ''})"
                where = s.get("branch") or "the default branch"
                events.append({"title": f"{repo}: {len(new)} new commit{'s' if len(new) != 1 else ''} on {where}",
                               "url": new[0].get("html_url"), "key": f"push:{new[0]['sha']}",
                               "text": "\n".join(line(x) for x in new)})

        def releases():
            data = self._get(app, f"/repos/{repo}/releases?per_page=10", state, "releases")
            if data is None:
                return
            new, _ = fresh("releases", data, lambda x: str(x.get("id")))
            for x in new:
                events.append({"title": f"{repo}: new release {x.get('name') or x.get('tag_name') or ''}".strip(),
                               "url": x.get("html_url"), "key": f"release:{x.get('id')}",
                               "text": f"tag {x.get('tag_name') or ''}\n" + str(x.get("body") or "")})

        steps = []
        if "issues" in s["events"] or "pulls" in s["events"]:
            steps.append(issues)
        if "pushes" in s["events"]:
            steps.append(pushes)
        if "releases" in s["events"]:
            steps.append(releases)
        for step in steps:
            try:
                step()
            except ValueError as e:                  # one list failing does not lose what the others found
                errors.append(str(e))
        if errors and not events:
            raise ValueError(errors[0])
        return events


for _source in (WebPage(), Feed(), Webhook(), ProjectFiles(), McpResult(), GitHubRepo()):
    register_source(_source)
