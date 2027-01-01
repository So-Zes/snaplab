"""The SnapLab application object: wires settings, storage, the model client, tools, chat, sessions,
notifications and the Codex translator together. The web server (server.py) is a thin layer on top.
"""
from __future__ import annotations

import json

import datetime as dt
import secrets
import threading
from pathlib import Path

from . import VERSION, auth, i18n, prompts
from . import dashboard as dashmod
from . import avatars
from .bus import Bus
from .guard import Guard
from .chat import ChatManager
from . import gitops
from .llm import Usage
from .models import ModelRegistry
from .privacy import Redactor
from .proxy import Translator
from .push import Push
from .sessions import SessionManager
from .workspace_tidy import WorkspaceTidy
from .slots import Slots
from .store import Store, new_id, now_iso, slugify
from .websearch import Searcher, read_page

PALETTE = ["#E5162B", "#2F6FED", "#12A37F", "#8B5CF6", "#F59E0B", "#0EA5E9", "#EC4899", "#64748B"]
NAME_LIMIT = 24


def initials_of(name: str) -> str:
    parts = [p for p in (name or "").replace("_", " ").replace("-", " ").split() if p]
    if not parts:
        return "?"
    if len(parts) == 1:
        w = parts[0]
        return w[:1].upper()
    return (parts[0][:1] + parts[1][:1]).upper()


def clean_name(name: str) -> str:
    name = " ".join((name or "").replace("@", "").split())[:NAME_LIMIT]
    if not name:
        raise ValueError("a name is required")
    return name


def clean_color(color: str, fallback: str) -> str:
    c = (color or "").strip()
    if len(c) == 7 and c.startswith("#") and all(ch in "0123456789abcdefABCDEF" for ch in c[1:]):
        return c.upper()
    return fallback


def brief_text(name: str, desc: str, tests: str, lang: str = "en", *, ssh: bool = False) -> str:
    """BRIEF.md: the project's goal and notes, in the app language. Agents read it; the user (or a bot) edits it.
    ssh=True means a Linux worker with internet (codex.backend "ssh" or "wsl"), which the brief states as a fact.
    It carries no rules about where to work or what not to install: the sandbox itself draws the boundary."""
    t = lambda k, **v: i18n.text(lang, k, **v)  # noqa: E731
    done = "- " + (t("srv.brief.tests_pass", cmd=tests) if tests else t("srv.brief.user_confirms"))
    lines = [f"# {name}", "", "## " + t("srv.brief.goal"), desc or t("srv.brief.goal_ph"), "", "## " + t("srv.brief.done"),
             done, "", "## " + t("srv.brief.rules"), *(["- " + t("srv.brief.rule2_ssh")] if ssh else []),
             "- " + t("srv.brief.rule4"), ""]
    return "\n".join(lines)


def agents_text(name: str) -> str:
    lines = [f"# {name}", "", "Read BRIEF.md first (goal, done-when, rules). SnapLab keeps the current state in",
             ".snaplab/STATE.md inside each session folder. Do not run git commit; SnapLab records changes.",
             "The files are UTF-8. In Windows PowerShell read them with: Get-Content -Encoding UTF8 BRIEF.md", ""]
    return "\n".join(lines)


def bot_cap(cfg: dict) -> int | None:
    """The configured most bots, or None when there is no limit (the default)."""
    v = cfg.get("max_bots")
    return int(v) if v else None


class App:
    def __init__(self, cfg: dict, *, llm=None, searcher=None, page_reader=None, push_sender=None,
                 start_translator: bool = True, owner: str | None = None):
        self.cfg = cfg
        self.version = VERSION
        self.store = Store(cfg["data_dir"])
        self.guard = Guard(extra_env=list((cfg.get("guard") or {}).get("secret_env") or []))
        self.store.guard = self.guard
        # the log is ready first: reading the data below can already set a broken file aside and say so
        self._log_lock = threading.Lock()
        self.log_path = self.store.path("logs", "server.log")
        self.store.on_problem = lambda line: self.log(line)
        self.bus = Bus()
        self.slots = Slots(cfg["slots"]["dir"], cfg["slots"]["count"], cfg["slots"].get("session_max"),
                           cfg["slots"].get("background_max") or 1)
        # The account name is the user's own name in text (hidden only inside paths): outbound policy, 2026-12-01.
        self.redactor = Redactor(extra_terms=list(cfg.get("private_terms") or []), guard=self.guard,
                                 account_name_public=True)
        self.store.on_people = self._learn_public_names      # settings.json or bots.json was written
        self.usage = Usage(on_record=self._on_usage)
        from .qwen_log import QwenLog
        self.qwen_log = QwenLog.from_config(cfg, self.guard)
        self.models = ModelRegistry(cfg, self.slots, self.redactor, self.usage, override=llm)
        self.guard.extra_env = sorted(set(self.guard.extra_env) | set(self.models.key_envs()) | {"BRAVE_API_KEY", "TAVILY_API_KEY"})
        self.searcher = searcher or Searcher(cfg.get("search") or {}, self.redactor)
        if searcher is None:                       # SearXNG starts with the other background work (server.py)
            from .rustxng import RustXNG
            from .searxng import PROFILES, SearXNG
            search_cfg = cfg.get("search") or {}
            self.searcher.searxng = SearXNG(search_cfg.get("searxng") or {})
            self.searcher.rustxng = RustXNG(search_cfg.get("rustxng") or {})   # only an earlier download
            chosen = self.store.settings()                 # the profile chosen in Settings > Web search
            profile = chosen.get("searxng_profile") or chosen.get("rustxng_profile")
            if profile in PROFILES:
                self.searcher.searxng.profile = self.searcher.rustxng.profile = profile
        self._page_reader = page_reader
        self.push = Push(self.store, (cfg.get("push") or {}).get("subject") or "mailto:snaplab@example.com",
                         sender=push_sender, guard=self.guard)
        self.auth = auth.AuthStore(self.store.path("auth.json"))
        self.push.revoked = self.auth.revoked_device         # no notifications to a device whose pairing was revoked
        self.owner = auth.Owner(owner or cfg.get("owner_login"), cfg.get("tailscale_exe") or "tailscale")
        self.public_url = (cfg.get("public_url") or "").rstrip("/")
        self.proxy_token = secrets.token_urlsafe(32)
        from .web_mcp import WebMCP
        self.web_mcp = WebMCP(self)
        from .phone import Phone
        self.phone = Phone(self)
        from .browser_live import LiveBrowsers
        self.browsers = LiveBrowsers(self)
        # Saved logins (their secrets join the exit guard) and the outbound check (1.3, owner's decision 2026-12-01)
        from .logins import Logins
        from .outbound import OutboundPolicy
        self.logins = Logins(self)
        self.outbound = OutboundPolicy(self)
        self.translator = None
        self.health: dict = {"model_ok": None, "model_error": None}
        self._status_stop = threading.Event()
        self._learn_public_names()
        from . import plugins as plugmod
        from .tools import builtin_tool_names
        self.plugin_tools = plugmod.load(cfg, builtin_tool_names(), log=self.log)
        from . import connector_tools          # Settings > Connectors: request_connection, mcp_server, mail, calendar
        connector_tools.install(self)
        self.mcp_clients: dict = {}
        self.mcp_errors: dict = {}
        self._mcp_lock = threading.Lock()
        self.plugin_tools.update(self._load_mcp())
        self.store.on_activity = lambda rec: self.bus.publish("activity.new", {"activity": rec})
        from .archive import Archive
        self.archive = Archive(self)
        self.store.on_message = self.archive.on_message
        self.chat = ChatManager(self)
        from .background import Housekeeper, MemoryTidy, RoomSummaries
        self.summaries = RoomSummaries(self)
        self.tidy = MemoryTidy(self)
        self.housekeeper = Housekeeper(self)
        self.sessions = SessionManager(self)
        self.workspaces = WorkspaceTidy(self)
        from .attachments import Attachments
        self.attachments = Attachments(self)
        from .spaces import Spaces                 # small apps bots build, and phone home-screen widgets (1.3)
        from .widgets import Widgets
        self.spaces = Spaces(self)
        self.widgets = Widgets(self)
        from .tasks import Scheduler
        self.tasks = Scheduler(self)
        from .decision_watch import DecisionWatch          # experimental; on by default, switched in Settings
        self.decision_watch = DecisionWatch(self)
        from .telegram import Telegram                     # Telegram channel; polls once the background work starts
        self.telegram = Telegram(self)
        # 1.3: things that happen by themselves (triggers, change-only results, suggestions, goals)
        from .changes import ChangeGate
        from .goals import Goals
        from .suggestions import Suggestions
        from .triggers import Triggers
        self.changes = ChangeGate(self)
        self.triggers = Triggers(self)
        self.goals = Goals(self)
        self.suggestions = Suggestions(self)
        from . import teamwork_auto                         # goals and triggers as work items (team_overview, hand_off)
        teamwork_auto.install(self)
        from .ledger import StateLedger
        from .facts import MemoryFacts
        self.ledger = StateLedger(self)
        self.facts = MemoryFacts(self)
        from .skills import SkillLibrary                  # skills, people cards (1.3; teamwork.py needs no object)
        from .people import People
        self.skills = SkillLibrary(self)
        self.people = People(self)
        self.store.on_state = self.ledger.record
        from .updater import Updater                       # 1.3: automatic updates (looks once the background starts)
        self.updater = Updater(self)
        from . import migrate
        self.migration_notes = migrate.run(self)
        from . import deploy
        if not deploy.held(self):        # during a deploy check this waits until the check passes (deploy.py)
            self.recover(resume=bool(deploy.read(self).get("resume")))
            deploy.clear(self)
        Path(cfg["projects_dir"]).mkdir(parents=True, exist_ok=True)
        if start_translator:
            self.start_translator()

    def _learn_public_names(self) -> None:
        """The names the user gave for themselves reach the privacy filter, so a Windows account name that is also
        the user's name is not replaced in what bots are told (privacy.Redactor.set_public_names)."""
        try:
            names = [self.store.settings().get("user_name")] + [b.get("call_user") for b in self.store.bots()
                                                                if isinstance(b, dict)]
            self.redactor.set_public_names(names)
        except Exception as e:  # noqa: BLE001 - the filter keeps its previous names
            if hasattr(self, "_log_lock"):
                self.log(f"privacy names not updated: {e!r}")

    def recover(self, resume: bool = False) -> None:
        """After a restart: mark the replies and sessions it cut off. resume (a restart by an update): also
        write those replies again and tell those sessions to go on, so a deploy needs nothing stopped first."""
        self.sessions.recover(resume)
        self.chat.recover(resume)

    # ------------------------------------------------------------ plumbing

    def log(self, line: str) -> None:
        line = self.redact_log(line)
        if "/widget/" in line:          # a phone widget's read-only link stays out of the log (widgets.py)
            import re
            line = re.sub(r"/widget/[A-Za-z0-9_-]+", "/widget/***", line)
        with self._log_lock:
            try:
                if self.log_path.exists() and self.log_path.stat().st_size > 5_000_000:
                    self.log_path.replace(self.log_path.with_suffix(".old.log"))
                with open(self.log_path, "a", encoding="utf-8") as f:
                    f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {line}\n")
            except OSError:
                pass

    def _load_mcp(self, start_timeout_s: float | None = None, only: str | None = None) -> dict:
        """MCP servers from config.json and from Settings (mcp_admin), connected and turned into tools."""
        from . import mcp_admin, mcp_client
        from .tools import builtin_tool_names
        mcp_client.SANDBOX_APP = self
        servers = mcp_admin.merged(self)
        if only is not None:
            servers = {n: c for n, c in servers.items() if n == only}
        if start_timeout_s:
            servers = {n: ({**c, "start_timeout_s": start_timeout_s} if isinstance(c, dict) else c)
                       for n, c in servers.items()}
        # tools of the other servers (kept running when only one changes) keep their names
        reserved = builtin_tool_names() | {n for n, t in self.plugin_tools.items()
                                           if not getattr(t, "mcp", None) or (only is not None and t.mcp.get("server") != only)}
        errors: dict = {}
        tools = mcp_client.load({**self.cfg, "mcp_servers": servers}, reserved, log=self.log, opened=self.mcp_clients,
                                secret=mcp_admin.secret, errors=errors, resolve=lambda name: self.mcp_clients.get(name))
        self.mcp_errors = errors if only is None else {**{k: v for k, v in self.mcp_errors.items() if k != only}, **errors}
        for conf in servers.values():                  # tokens and secret values stay protected after a restart too
            for value in mcp_admin.secret_values(conf):
                self.guard.add(value)
        return tools

    def reload_mcp(self, start_timeout_s: float | None = None, only: str | None = None) -> None:
        """Apply a change made in Settings without a restart. only: the one server that was added, removed, switched
        or tested again; it alone is stopped and connected again, the others keep running (2026-12-02: testing one
        server again stopped all of them, and calls that other turns were making failed). None: all of them."""
        with self._mcp_lock:
            if only is None:
                old, self.mcp_clients = self.mcp_clients, {}
            else:
                old = {n: c for n, c in self.mcp_clients.items() if n == only}
                self.mcp_clients = {n: c for n, c in self.mcp_clients.items() if n != only}
            for client in old.values():
                try:
                    client.close()
                except Exception:  # noqa: BLE001
                    pass
            kept = {n: t for n, t in self.plugin_tools.items()
                    if not getattr(t, "mcp", None) or (only is not None and t.mcp.get("server") != only)}
            kept.update(self._load_mcp(start_timeout_s, only))
            self.plugin_tools = kept          # swapped whole: readers never see a half-changed dict
        self.bus.publish("mcp.updated", {})

    def close_mcp(self) -> None:
        for client in list(self.mcp_clients.values()):
            try:
                client.close()
            except Exception:  # noqa: BLE001
                pass

    def redact_log(self, text: str) -> str:
        import re
        text = re.sub(r"/pair/[A-Za-z0-9_-]+", "/pair/***", text)
        text = re.sub(r"(/connectors/callback)\?\S*", r"\1?***", text)     # a sign-in code and its state
        return self.guard.clean(text)

    def _on_usage(self, **kw) -> None:
        self.store.record_usage(**kw)
        if kw.get("ok"):                     # failures are noted with their reason by note_model_error()
            self.health["model_ok"] = now_iso()
            self.health["model_error"] = None
        self.bus.publish("usage.updated", {"usage": self.usage_view()})

    def note_model_error(self, code: str) -> None:
        """Remember the last model error for the connection band (F18). Stopping is not an error."""
        if code and code not in ("restart",):
            self.health["model_error"] = {"code": code, "ts": now_iso()}

    def background_view(self) -> dict:
        from .background import SUMMARY_DEFAULTS, TIDY_DEFAULTS
        s = {**SUMMARY_DEFAULTS, **(self.cfg.get("summary") or {})}
        m = {**TIDY_DEFAULTS, **(self.cfg.get("memory_tidy") or {})}
        return {"summary": {k: s[k] for k in ("enabled", "every_messages", "recent_tokens")},
                "memory_tidy": {k: m[k] for k in ("enabled", "hour", "every_days")},
                "last_tidy": self.tidy.state().get("last_run")}

    def status(self, sessions: list[dict] | None = None) -> dict:
        """The real state of the parts the phone depends on, for the connection band (F18).
        level: ok | warn | bad. Nothing here calls the model: the model state comes from the last real call."""
        items = []
        key_set = self.models.has_key(None, "chat")
        sp = self.models.spec(None, "chat")
        err = self.health.get("model_error")
        if not key_set:
            items.append({"id": "model", "state": "bad", "code": "nokey", "label": sp["label"]})
        elif err and err.get("code") in ("key", "unreachable", "config", "nokey", "denied"):
            items.append({"id": "model", "state": "bad", "code": err["code"], "since": err["ts"], "label": sp["label"]})
        elif err:
            items.append({"id": "model", "state": "warn", "code": err["code"], "since": err["ts"], "label": sp["label"]})
        else:
            items.append({"id": "model", "state": "ok", "code": "ok" if self.health.get("model_ok") else "idle",
                          "since": self.health.get("model_ok"), "label": sp["label"]})
        waiting, in_use = self.slots.waiting, self.slots.in_use()
        full = in_use >= self.slots.count
        items.append({"id": "slots", "state": "warn" if (waiting or full) else "ok", "code": "full" if full else None,
                      "in_use": in_use, "count": self.slots.count, "waiting": waiting})
        # The WSL workspace that runs SnapCode on this PC (worker "main"). Until 12/07 a workspace that was set up for
        # other files went quiet here (the translator line just left out), and nobody noticed for five days.
        try:
            from .harnesses.remote import backend
            if backend(self) == "wsl":
                from .harnesses import wsl as wsl_mod
                ws = wsl_mod.state()
                items.append({"id": "worker", "state": "ok" if ws == "ready" else "bad", "code": ws})
        except Exception:  # noqa: BLE001 - the status must always answer
            pass
        if "codex" in getattr(self.sessions, "harnesses", {}) and self.sessions.harnesses["codex"].available()[0]:
            if self.translator is None:
                items.append({"id": "translator", "state": "warn", "code": "off"})
            elif self.translator.server is None:
                items.append({"id": "translator", "state": "bad", "code": "error"})
            else:
                items.append({"id": "translator", "state": "ok", "code": "ok"})
        if hasattr(self.searcher, "paused_minutes"):     # paused only when every search source is paused
            minutes = self.searcher.paused_minutes()
        else:
            paused = {k: v for k, v in (getattr(self.searcher, "paused_until", None) or {}).items() if v > __import__("time").time()}
            minutes = int((max(paused.values()) - __import__("time").time()) / 60) + 1 if paused else 0
        items.append({"id": "search", "state": "warn" if minutes else "ok", "code": "paused" if minutes else "ok",
                      "minutes": minutes})
        all_sessions = self.store.sessions() if sessions is None else sessions
        running = sum(1 for s in all_sessions if s.get("status") == "running")
        items.append({"id": "sessions", "state": "ok", "running": running})
        level = "bad" if any(i["state"] == "bad" for i in items) else "warn" if any(i["state"] == "warn" for i in items) else "ok"
        return {"level": level, "items": items, "checked": now_iso()}

    def start_status_watch(self, every_s: float = 3.0) -> None:
        """Publish status.updated whenever the state changes (checked every few seconds; F18 wants < 10 s)."""
        def loop():
            last = None
            while not self._status_stop.wait(every_s):
                try:
                    st = self.status()
                    key = [(i["id"], i["state"], i.get("code"), i.get("waiting"), i.get("in_use"), i.get("running"))
                           for i in st["items"]]
                    if key != last:
                        last = key
                        self.bus.publish("status.updated", {"status": st})
                except Exception as e:  # noqa: BLE001
                    self.log(f"status watch: {e!r}")
        threading.Thread(target=loop, daemon=True, name="status-watch").start()

    def start_translator(self) -> None:
        self.translator = Translator(port=self.cfg["proxy"]["port"], api_cfg=self.cfg["api"], slots=self.slots,
                                     key_fn=self.llm.key if hasattr(self.llm, "key") else (lambda: None),
                                     resolve=self._translator_target,
                                     token=self.proxy_token, log_path=self.store.path("logs", "proxy.log"),
                                     redactor=self.redactor, on_usage=self._on_usage, web_mcp=self.web_mcp,
                                     qwen_log=self.qwen_log,
                                     output_limit=int(self.cfg["api"].get("work_max_tokens") or 0))
        if not self.translator.start():
            self.log(f"translator did not start: {self.translator.error}")
        elif self.cfg.get("local_mode"):
            self.cfg["proxy"]["port"] = self.translator.port

    @property
    def llm(self):
        """The default model's client (routing "default")."""
        return self.models.get(None, "chat")

    def _translator_target(self, model_ref: str | None) -> dict:
        name = self.models.find(model_ref)
        sp = self.models.spec(name)
        from .llm import get_api_key
        return {**sp, "key": get_api_key(sp["api_key_env"]), "slots": self.models.slots_for(name), "error_language": self.lang}

    def proxy_ready(self) -> bool:
        return bool(self.translator and self.translator.server)

    def read_page(self, url: str) -> dict:
        self.guard.reject_web_args({"url": url})
        if self._page_reader:
            return self._page_reader(url)
        return read_page(url, redactor=self.redactor)

    @property
    def lang(self) -> str:
        return self.store.settings().get("lang") or "en"

    def t(self, key: str, **vars) -> str:
        """A string from the language files in the app's language (English when missing)."""
        return i18n.text(self.lang, key, **vars)

    def who(self, by: str) -> str:
        """For string values: "@srv.you" is shown as You / あなた / ... in whatever language reads it."""
        return "@srv.you" if by in ("you", "user", "") else by

    def memory_write(self, bot_id: str, text: str, mode: str = "append", scope: str = "self", by: str | None = None,
                     source_type: str = "bot", sources: list | None = None) -> str:
        """Write a bot's memory or the shared notes about the user (see memory.py). Raises MemoryFull."""
        from . import memory as mem
        bot = self.store.bot(bot_id) or {"id": bot_id, "name": by or "Bot"}
        user = scope == "user"
        from .config import limit as cap
        limit = cap(self.cfg.get("user_note_chars" if user else "memory_chars"))     # 0 (the default) = no limit
        with self.store.lock:          # read and write as one step: two rooms adding notes at once must keep both
            cur = self.store.user_note() if user else self.store.memory(bot_id)
            if mode == "forget":
                new, gone = mem.forget(cur, text)
                if not gone:
                    raise ValueError("no note contains that text; nothing was removed")
            elif mode == "replace":
                new = text.strip() + "\n" if text.strip() else ""
            else:
                new = (cur.rstrip() + "\n" if cur.strip() else "") + mem.stamp_line(text) + "\n"
            if len(new) > limit:
                raise mem.MemoryFull(f"{'The notes about the user are' if user else 'Memory is'} full ({len(cur)}/{int(limit)} characters). "
                                     "Nothing was saved. Rewrite them shorter with mode=\"replace\" (merge or drop old notes), "
                                     "then add the new note.")
            if user:
                self.store.save_note_file(("shared", "user.md"), new)
            else:
                self.store.write_memory(bot_id, new, "replace", limit=limit)
        self.store.memory_log(bot_id if not user else "_user", f"{bot['name']} {mode}{' (about the user)' if user else ''}: {' '.join(text.split())[:400]}")
        self.archive_memory(None if user else bot_id, source_type=source_type, sources=sources)
        self.store.event("memory.write", actor=bot_id, where="user" if user else bot_id, visible_to=None if user else bot_id,
                         data={"mode": mode, "chars": len(text), "scope": scope})
        key = "act.user_note" if user else ("act.memory_forgot" if mode == "forget" else "act.memory")
        self.act("memory", key, ref=bot_id, bot=bot["name"])
        return new

    def archive_memory(self, bot_id: str | None, *, source_type: str = "user", sources: list | None = None) -> None:
        """Every version of a memory goes to the raw archive, so a deleted note can still be found (round 6)."""
        if bot_id:
            b = self.store.bot(bot_id) or {"name": "bot"}
            self.archive.add("memory", self.store.memory(bot_id) or "(empty)", key=f"memory:{bot_id}", bot=bot_id,
                             title=b["name"], ref=f"#/bot/{bot_id}",
                             meta={"source_type": source_type, "sources": sources or [], "method": "markdown_snapshot",
                                   "source_file": f"bots/{bot_id}/memory.md", "status": "unverified"})
        else:
            self.archive.add("memory", self.store.user_note() or "(empty)", key="memory:user", shared=True,
                             title="about the user", ref="#/settings",
                             meta={"source_type": source_type, "sources": sources or [], "method": "markdown_snapshot",
                                   "source_file": "shared/user.md", "status": "unverified"})

    def act(self, kind: str, key: str, ref: str | None = None, extra: dict | None = None, **vars) -> dict:
        """An activity line: the text in the app's language plus the key and values, so the phone can show it in
        the language it uses now."""
        vars = {k: (v if isinstance(v, str) else str(v)) for k, v in vars.items()}
        return self.store.activity(kind, self.t(key, **vars), ref=ref, key=key, vars=vars, **(extra or {}))

    def learn_private_terms(self, *terms: str) -> None:
        for t in terms:
            if t:
                self.redactor.add_term(t)

    # ------------------------------------------------------------ onboarding and bots

    def preview_prompt(self, *, lang: str, name: str, tone: str, tone_custom: str, call_user: str) -> str:
        return prompts.persona_prompt(name=clean_name(name), tone=tone, tone_custom=tone_custom, call_user=call_user,
                                      lang=i18n.valid(lang), orchestrator=True)

    def onboard(self, *, lang: str, name: str, color: str, tone: str, tone_custom: str, call_user: str,
                system_prompt: str | None = None, avatar: str | None = None) -> dict:
        lang = i18n.valid(lang)
        name = clean_name(name)
        call_user = " ".join((call_user or "").split())[:32]   # may stay empty: the bot then says "you"
        with self.store.lock:
            # A lead bot also means set up: a lost settings.json must not lead to a second lead (2026-12-02)
            if self.store.settings().get("onboarded") or self.store.orchestrator():
                raise ValueError("SnapLab is already set up")
            prompt = (system_prompt or "").strip() or self.preview_prompt(lang=lang, name=name, tone=tone,
                                                                          tone_custom=tone_custom, call_user=call_user)
            bot = {"id": new_id("b"), "name": name, "color": clean_color(color, PALETTE[0]), "initials": initials_of(name),
                   "tone": tone if tone in (*prompts.TONES, "custom") else "friendly", "tone_custom": tone_custom[:200],
                   "call_user": call_user, "role": "orchestrator", "orchestrator": True, "projects": [],
                   "system_prompt": prompt,
                   "avatar": avatars.validate_choice(avatar if avatar is not None else avatars.default_face(lead=True), self.store)}
            self.store.save_bot(bot)
            room = self.store.ensure_dm(bot)
            self.store.add_message(room["id"], {"role": "bot", "bot": bot["id"], "status": "done", "welcome": True,
                                                "text": prompts.welcome_message(name=name, call_user=call_user, lang=lang)})
            self.store.update_settings(lang=lang, onboarded=True, user_name=call_user, onboarded_at=now_iso())
            from . import migrate
            self.store.write_json("schema.json", {"version": migrate.SCHEMA, "updated": now_iso()})
            if not self.store.dashboard()["widgets"]:
                self.store.save_dashboard([{
                    "id": "welcome", "type": "note", "size": "full",
                    "title": i18n.text(lang, "srv.board.title"), "text": i18n.text(lang, "srv.board.text")}], by="SnapLab")
            self.act("setup", "act.setup", ref=bot["id"], name=name)
        if call_user and not self.store.user_note().strip():
            self.store.save_note_file(("shared", "user.md"), i18n.text(lang, "srv.user.call", call=call_user) + "\n")
        self.bus.publish("state.reload", {})
        return {"bot": bot, "room": room}

    def create_bot(self, *, name: str, role: str = "", color: str = "", tone: str = "", tone_custom: str = "",
                   call_user: str = "", projects: list | None = None, system_prompt: str = "", by: str = "you",
                   avatar: str | None = None) -> dict:
        name = clean_name(name)
        if self.store.bot_by_name(name):
            raise ValueError(f"a bot named {name!r} already exists")
        cap = bot_cap(self.cfg)
        if cap is not None and len(self.store.bots()) >= cap:
            raise ValueError(f"SnapLab allows {cap} bots; remove one or give the work to an existing bot")
        settings = self.store.settings()
        lang = settings.get("lang") or "en"
        orch = self.store.orchestrator() or {}
        call_user = (call_user or orch.get("call_user") or settings.get("user_name") or "").strip()[:32]
        tone = tone if tone in (*prompts.TONES, "custom") else (orch.get("tone") or "friendly")
        pids = []
        for ref in projects or []:
            p = self.store.project(str(ref))
            if p and p["id"] not in pids:
                pids.append(p["id"])
        used = {b["color"] for b in self.store.bots()}
        fallback = next((c for c in PALETTE if c not in used), PALETTE[len(used) % len(PALETTE)])
        prompt = (system_prompt or "").strip() or prompts.persona_prompt(
            name=name, tone=tone, tone_custom=tone_custom, call_user=call_user, lang=lang, orchestrator=False,
            role=role.strip()[:300])
        bot = {"id": new_id("b"), "name": name, "color": clean_color(color, fallback), "initials": initials_of(name),
               "tone": tone, "tone_custom": tone_custom[:200], "call_user": call_user, "role": role.strip()[:300],
               "orchestrator": False, "projects": [], "system_prompt": prompt,
               "avatar": avatars.validate_choice(avatar if avatar is not None else avatars.default_face(
                   role, [b.get("avatar") for b in self.store.bots()]), self.store)}
        self.store.save_bot(bot)
        self.store.ensure_dm(bot)
        if pids:
            for pid in pids:
                self.set_owner(pid, bot["id"], by=by, quiet=True)
            bot = self.store.bot(bot["id"])
        self.act("bot", "act.bot_added", ref=bot["id"], who=self.who(by), name=name)
        self.bus.publish("bots.updated", {"bots": self.store.bots()})
        self.bus.publish("rooms.updated", {"rooms": self.store.rooms()})
        return bot

    def update_bot(self, bot_id: str, fields: dict) -> dict:
        bot = self.store.bot(bot_id)
        if not bot:
            raise LookupError("no such bot")
        if "name" in fields:
            name = clean_name(fields["name"])
            other = self.store.bot_by_name(name)
            if other and other["id"] != bot_id:
                raise ValueError(f"a bot named {name!r} already exists")
            bot["name"] = name
            if not fields.get("initials"):
                bot["initials"] = initials_of(name)
        if fields.get("initials"):
            bot["initials"] = str(fields["initials"]).strip()[:2].upper() or bot["initials"]
        if "color" in fields:
            bot["color"] = clean_color(fields["color"], bot["color"])
        if "avatar" in fields:
            bot["avatar"] = avatars.validate_choice(fields["avatar"], self.store)
        if "role" in fields and not bot.get("orchestrator"):
            bot["role"] = str(fields["role"]).strip()[:300]
        if "system_prompt" in fields:
            sp = str(fields["system_prompt"]).strip()
            if not sp:
                raise ValueError("the system prompt cannot be empty")
            bot["system_prompt"] = sp
        if "call_user" in fields:
            bot["call_user"] = str(fields["call_user"]).strip()[:32]
        if "model" in fields:
            m = str(fields["model"] or "")
            if m and m not in self.cfg["models"]:
                raise ValueError(f"unknown model {m!r}")
            bot["model"] = m or None
        new_projects = None
        if "projects" in fields and isinstance(fields["projects"], list) and not bot.get("orchestrator"):
            found = [p["id"] for p in (self.store.project(str(x)) for x in fields["projects"]) if p]
            new_projects = list(dict.fromkeys(found))
        if "project" in fields and not bot.get("orchestrator"):
            p = self.store.project(str(fields["project"] or ""))
            new_projects = [p["id"]] if p else []
        self.store.save_bot(bot)
        if new_projects is not None:
            for pid in bot.get("projects") or []:
                if pid not in new_projects:
                    self.set_owner(pid, None)
            for pid in new_projects:
                self.set_owner(pid, bot_id)
            bot = self.store.bot(bot_id)
        room = self.store.dm_room(bot_id)
        if room and room.get("name") != bot["name"]:
            room["name"] = bot["name"]
            self.store.save_room(room)
        self.bus.publish("bots.updated", {"bots": self.store.bots()})
        self.bus.publish("rooms.updated", {"rooms": self.store.rooms()})
        return bot

    def delete_bot(self, bot_id: str, confirmed: bool = False, by: str = "you") -> dict:
        """Remove a bot from the team (2026-11-16). Its running SnapCode and replies stop, its scheduled tasks and open
        cards go, its projects return to the lead, it leaves its groups and its own chat is hidden. Its memory, messages
        and the raw record stay, so recall still finds what it did."""
        bot = next((b for b in self.store.bots() if b["id"] == bot_id), None)
        if not bot:
            raise LookupError("no such bot")
        if bot.get("orchestrator"):
            raise ValueError("the lead bot cannot be deleted")
        if confirmed is not True:
            raise ValueError("confirm the deletion first")
        stopped = [s["id"] for s in self.store.sessions()
                   if s.get("started_by") == bot_id and s.get("status") in ("running", "queued")]
        for sid in stopped:
            self.sessions.stop(sid)
        tasks = [t["id"] for t in self.tasks.all() if t.get("bot") == bot_id]
        for tid in tasks:
            self.tasks.change(tid, "delete")
        self.triggers.remove_for_bot(bot_id)
        lead = self.store.orchestrator()
        for g in self.goals.for_bot(bot_id):          # its goals go to the lead, like its projects
            if lead:
                self.goals.update(g["id"], {"bot": lead["id"]}, by=by)
        self.release_projects(bot_id)
        with self.chat.answer_lock, self.store.lock:
            for p in self.store.projects():
                if bot_id in (p.get("shared_with") or []):
                    p["shared_with"] = [x for x in p["shared_with"] if x != bot_id]
                    self.store.save_project(p)
            for room in self.store.rooms():
                if bot_id not in (room.get("bots") or []):
                    continue
                self.chat.stop_bot(room["id"], bot_id)
                if room.get("kind") == "group" and len(room["bots"]) > 1:
                    room["bots"] = [x for x in room["bots"] if x != bot_id]
                else:                                   # its own chat, or a group it was alone in
                    room.update(deleted=now_iso(), pinned=False)
                self.store.save_room(room)
            for q in self.store.questions():
                pending = q.get("status") == "open" or (q.get("authorization") or {}).get("state") == "pending"
                if q.get("bot") == bot_id and pending:
                    q["status"] = "cancelled"
                    if q.get("authorization"):
                        q["authorization"]["state"] = "cancelled"
                    self.store.save_question(q)
                    self.bus.publish("question.updated", {"question": self.chat.question_view(q)})
            self.store.remove_bot(bot_id)
            self.archive.add("bot", json.dumps({**bot, "deleted": now_iso()}, ensure_ascii=False), bot=bot_id,
                             title=bot["name"], meta={"source_type": "user", "deleted": True})
        self.act("bot", "act.bot_removed", ref=bot_id, who=self.who(by), name=bot["name"])
        self.store.event("bot.delete", actor=by, where=bot_id, data={"stopped_sessions": stopped, "deleted_tasks": tasks})
        self.bus.publish("bots.updated", {"bots": self.store.bots()})
        self.bus.publish("rooms.updated", {"rooms": self.store.rooms()})
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        return {"deleted": bot_id, "stopped_sessions": len(stopped), "deleted_tasks": len(tasks)}

    def archive_bot(self, bot_id: str, confirmed: bool = False, by: str = "you") -> dict:
        """Archive a bot (2026-11-17; the user wanted archiving rather than deleting). It leaves the team for now: its
        running SnapCode and replies stop, its scheduled tasks pause, its projects go to the lead, it leaves its groups
        and its own chat is hidden. Nothing is deleted, and restore_bot puts all of it back."""
        bot = next((b for b in self.store.bots() if b["id"] == bot_id), None)
        if not bot:
            raise LookupError("no such bot")
        if bot.get("orchestrator"):
            raise ValueError("the lead bot cannot be archived")
        if confirmed is not True:
            raise ValueError("confirm archiving first")
        stopped = [s["id"] for s in self.store.sessions()
                   if s.get("started_by") == bot_id and s.get("status") in ("running", "queued")]
        for sid in stopped:
            self.sessions.stop(sid)
        paused = [t["id"] for t in self.tasks.all() if t.get("bot") == bot_id and t.get("status") == "active"]
        for tid in paused:
            self.tasks.change(tid, "pause")
        paused_triggers = [t["id"] for t in self.triggers.all() if t.get("bot") == bot_id and t.get("status") == "active"]
        for tid in paused_triggers:
            self.triggers.change(tid, "pause", by=by)
        owned = [p["id"] for p in self.store.projects() if p.get("bot") == bot_id]
        self.release_projects(bot_id)
        at = now_iso()
        shared, groups, hidden = [], [], []
        with self.chat.answer_lock, self.store.lock:
            for p in self.store.projects():
                if bot_id in (p.get("shared_with") or []):
                    p["shared_with"] = [x for x in p["shared_with"] if x != bot_id]
                    self.store.save_project(p)
                    shared.append(p["id"])
            for room in self.store.rooms():
                if bot_id not in (room.get("bots") or []):
                    continue
                self.chat.stop_bot(room["id"], bot_id)
                if room.get("kind") == "group" and len(room["bots"]) > 1:
                    room["bots"] = [x for x in room["bots"] if x != bot_id]
                    groups.append(room["id"])
                else:                                   # its own chat, or a group it was alone in
                    hidden.append({"id": room["id"], "pinned": bool(room.get("pinned"))})
                    room.update(deleted=at, pinned=False)
                self.store.save_room(room)
            for q in self.store.questions():
                pending = q.get("status") == "open" or (q.get("authorization") or {}).get("state") == "pending"
                if q.get("bot") == bot_id and pending:
                    q["status"] = "cancelled"
                    if q.get("authorization"):
                        q["authorization"]["state"] = "cancelled"
                    self.store.save_question(q)
                    self.bus.publish("question.updated", {"question": self.chat.question_view(q)})
            index = next((i for i, b in enumerate(self.store.bots()) if b["id"] == bot_id), 0)
            self.store.archive_bot(bot_id, {"at": at, "by": by, "index": index, "stopped_sessions": stopped,
                                            "paused_tasks": paused, "paused_triggers": paused_triggers,
                                            "projects": owned, "shared": shared,
                                            "groups": groups, "rooms": hidden})
        self.act("bot", "act.bot_archived", ref=bot_id, who=self.who(by), name=bot["name"])
        self.store.event("bot.archive", actor=by, where=bot_id, data={"stopped_sessions": stopped, "paused_tasks": paused})
        self._publish_team()
        return {"archived": bot_id, "stopped_sessions": len(stopped), "paused_tasks": len(paused)}

    def restore_bot(self, bot_id: str, by: str = "you") -> dict:
        """Bring an archived bot back (2026-11-17): its own chat, its groups, its projects and the tasks archiving paused.
        A one-time task whose time passed meanwhile stays paused, so an old wake-up does not fire at once."""
        with self.chat.answer_lock, self.store.lock:
            waiting = next((b for b in self.store.archived_bots() if b["id"] == bot_id), None)
            if waiting and self.store.bot_by_name(waiting["name"]):
                raise ValueError(f"a bot named {waiting['name']!r} is on the team now; rename one of them first")
            got = self.store.unarchive_bot(bot_id)
            if not got:
                raise LookupError("no archived bot with that id")
            bot, rec = got
            for rid in rec.get("groups") or []:
                room = self.store.room(rid)
                if room and room.get("kind") == "group" and bot_id not in room.get("bots", []):
                    room["bots"] = [*room["bots"], bot_id]
                    self.store.save_room(room)
            for hidden in rec.get("rooms") or []:
                room = next((r for r in self.store.rooms(include_deleted=True) if r["id"] == hidden["id"]), None)
                if room and room.get("deleted") == rec.get("at"):
                    room.pop("deleted", None)
                    room["pinned"] = bool(hidden.get("pinned"))
                    self.store.save_room(room)
            for pid in rec.get("shared") or []:
                p = self.store.project(pid)
                if p and p.get("bot") != bot_id and bot_id not in (p.get("shared_with") or []):
                    p["shared_with"] = [*(p.get("shared_with") or []), bot_id]
                    self.store.save_project(p)
            lead = self.store.orchestrator()
            for pid in rec.get("projects") or []:
                p = self.store.project(pid)
                if p and p.get("bot") in (None, (lead or {}).get("id")):     # nobody took it over meanwhile
                    self.set_owner(pid, bot_id, quiet=True)
        resumed = []
        now = dt.datetime.now().astimezone()
        for t in self.tasks.all():
            if t["id"] not in (rec.get("paused_tasks") or []) or t.get("status") != "paused":
                continue
            sch = t.get("schedule") or {}
            if sch.get("kind") == "once" and dt.datetime.fromisoformat(sch["at"]) <= now:
                continue
            self.tasks.change(t["id"], "resume")
            resumed.append(t["id"])
        for tid in rec.get("paused_triggers") or []:
            t = self.triggers.get(tid)
            if t and t.get("status") == "paused":
                self.triggers.change(tid, "resume", by=by)
        self.act("bot", "act.bot_restored", ref=bot_id, who=self.who(by), name=bot["name"])
        self.store.event("bot.restore", actor=by, where=bot_id, data={"resumed_tasks": resumed})
        self._publish_team()
        return {"restored": bot_id, "bot": self.store.bot(bot_id), "resumed_tasks": len(resumed)}

    def archived_bots_view(self) -> list[dict]:
        return [{**{k: b.get(k) for k in ("id", "name", "color", "initials", "avatar", "role")},
                 "archived_at": (b.get("archived") or {}).get("at")} for b in self.store.archived_bots()]

    def _publish_team(self) -> None:
        self.bus.publish("bots.updated", {"bots": self.store.bots(), "archived_bots": self.archived_bots_view()})
        self.bus.publish("rooms.updated", {"rooms": self.store.rooms()})
        self.bus.publish("projects.updated", {"projects": self.projects_view()})

    def start_fresh(self, room_id: str, bot_id: str | None = None, note: str = "", by: str = "you",
                    undo: bool = False) -> dict:
        """Start a chat afresh (2026-11-16), when the user wants a bot to keep only what matters now. The messages so
        far and the room summary stop going to the room's bots, and the bot's records of finished work stop going to
        it; `note` (what still matters) goes to them instead. Nothing is deleted: recall finds the old messages, and
        undo brings everything back."""
        from .background import RoomSummaries
        with self.store.lock:
            room = self.store.room(room_id)
            if not room:
                raise LookupError("no such room")
            team = {b["id"] for b in self.store.bots()}
            if undo:
                rec = room.get("fresh_start")
                if not rec:
                    raise ValueError("this chat was not started afresh")
                RoomSummaries.restore_before_fresh(self, room_id, rec["at"])
            else:
                if bot_id and bot_id not in (room.get("bots") or []) and bot_id in team:
                    raise ValueError("that bot is not in this chat")
                bots = [bot_id] if bot_id in team else [b for b in room.get("bots", []) if b in team]
                old = room.get("fresh_start")
                RoomSummaries.keep_before_fresh(self, room_id, old["at"] if old else None)
            who = self.who(by) if by in ("you", "user", "") else (self.store.bot(by) or {}).get("name", by)
            m = self.store.add_message(room_id, {"role": "system", "work_notice": True, "vars": {"who": who},
                                                 "key": "srv.fresh_undone" if undo else "srv.fresh_start",
                                                 "text": "This chat is no longer started afresh: earlier messages go to the bots again."
                                                 if undo else "This chat was started afresh: earlier messages no longer go to the bots "
                                                 "(they stay in the record).", "fresh_start": not undo},
                                       touch_room=False)
            room = self.store.room(room_id)
            if undo:
                room.pop("fresh_start", None)
            else:                                       # milliseconds: work that ended a moment before stays out
                at = dt.datetime.now().astimezone().isoformat(timespec="milliseconds")
                rec = {"at": at, "through": m["id"], "note": self.guard.clean((note or "").strip())[:4000],
                       "by": by, "bots": bots}
                room["fresh_start"] = rec
            self.store.save_room(room)
            for bid in rec.get("bots") or []:
                b = next((x for x in self.store.bots() if x["id"] == bid), None)
                if not b:
                    continue
                if undo:
                    if b.get("context_since") == rec["at"]:
                        b.pop("context_since", None)
                else:
                    b["context_since"] = rec["at"]
                self.store.save_bot(b)
        self.bus.publish("message.new", {"room": room_id, "message": m})
        self.store.event("room.fresh_start", actor=by, where=room_id, data={"undo": undo, "bots": rec.get("bots"),
                                                                            "note_chars": len(rec.get("note") or "")})
        self.archive.add("context", json.dumps({"fresh_start": rec, "undo": undo}, ensure_ascii=False), room=room_id,
                         title=room.get("name") or room_id, meta={"source_type": "user" if by in ("you", "user", "") else "bot"})
        self.bus.publish("rooms.updated", {"rooms": self.store.rooms()})
        self.bus.publish("bots.updated", {"bots": self.store.bots()})
        return rec

    def create_group(self, name: str, bot_ids: list) -> dict:
        bot_ids = self._group_members(bot_ids)
        bots = [self.store.bot(i) for i in bot_ids]
        if len(bots) < 1:
            raise ValueError("pick at least one bot")
        name = " ".join((name or "").split())[:40] or ", ".join(b["name"] for b in bots)[:40]
        room = self.store.save_room({"id": new_id("r"), "kind": "group", "name": name, "bots": [b["id"] for b in bots],
                                     "last_ts": now_iso(), "last_text": ""})
        self.bus.publish("rooms.updated", {"rooms": self.store.rooms()})
        return room

    def _group_members(self, ids) -> list[str]:
        if not isinstance(ids, list) or not ids or len(ids) > len(self.store.bots()):
            raise ValueError("pick at least one existing bot")
        if any(not isinstance(i, str) or not self.store.bot(i) for i in ids) or len(set(ids)) != len(ids):
            raise ValueError("invalid or duplicate bot")
        return ids

    def update_room(self, rid: str, changes: dict) -> dict:
        """Optional v3 fields; deletion hides a room but retains messages and originals."""
        with self.chat.answer_lock, self.store.lock:
            room = self.store.room(rid)
            if not room:
                raise LookupError("no such room")
            if set(changes) - {"name", "bots", "pinned", "action", "confirmed"}:
                raise ValueError("unknown room field")
            if "pinned" in changes and not isinstance(changes["pinned"], bool):
                raise ValueError("pinned must be true or false")
            deleting = changes.get("action") == "delete"
            if changes.get("action") not in (None, "delete"):
                raise ValueError("unknown room action")
            if room["kind"] != "group" and (deleting or "name" in changes or "bots" in changes):
                raise ValueError("edit the bot profile to rename a direct chat")
            if deleting and changes.get("confirmed") is not True:
                raise ValueError("confirm group deletion first")
            if "name" in changes:
                name = changes["name"]
                if not isinstance(name, str) or not name.strip() or len(name.strip()) > 40:
                    raise ValueError("group name must contain 1 to 40 characters")
                room["name"] = " ".join(name.split())
            previous_bots = set(room.get("bots", []))
            if "bots" in changes:
                room["bots"] = self._group_members(changes["bots"])
            members_changed = previous_bots != set(room.get("bots", []))
            removed_bots = previous_bots - set(room.get("bots", []))
            if deleting or members_changed:
                self.chat.stop(rid)
            if "pinned" in changes:
                room["pinned"] = changes["pinned"]
            if deleting:
                room.update(deleted=now_iso(), pinned=False)
            if deleting or removed_bots:
                for q in self.store.questions():
                    pending = (q.get("status") == "open" or
                               (q.get("authorization") or {}).get("state") == "pending")
                    if q.get("room") == rid and (deleting or q.get("bot") in removed_bots) and pending:
                        q["status"] = "cancelled"
                        if q.get("authorization"):
                            q["authorization"]["state"] = "cancelled"
                        self.store.save_question(q)
                        self.bus.publish("question.updated", {"question": self.chat.question_view(q)})
            room = self.store.save_room(room)
            self.archive.add("room", json.dumps(room, ensure_ascii=False), room=rid,
                             title=room["name"], meta={"source_type": "user", "deleted": deleting})
        self.bus.publish("rooms.updated", {"rooms": self.store.rooms()})
        return room

    # ------------------------------------------------------------ projects and dashboard

    def create_project(self, *, name: str, description: str = "", test_command: str = "", bot: str | None = None,
                       by: str = "you") -> dict:
        from .testparse import validate_test_command
        tests = validate_test_command(test_command)
        name = " ".join((name or "").split())[:60]
        if not name:
            raise ValueError("a project needs a name")
        if self.store.project(name):
            raise ValueError(f"a project named {name!r} already exists")
        slug = slugify(name)
        taken = {p["slug"] for p in self.store.projects()}
        base, n = slug, 2
        root = Path(self.cfg["projects_dir"])
        while slug in taken or (root / slug).exists():
            slug = f"{base}-{n}"
            n += 1
        folder = root / slug
        folder.mkdir(parents=True, exist_ok=False)
        desc = " ".join((description or "").split())[:600]
        # The brief goes into the Linux workspace: private values (the PC user's name, home folder) stay hidden there.
        commit = gitops.init_repo(folder, {"BRIEF.md": self.redactor.clean(brief_text(name, desc, tests, self.lang, ssh=self.cfg.get('codex', {}).get('backend') in ('ssh', 'wsl'))),
                                           "AGENTS.md": self.guard.clean(agents_text(name))})
        p = {"id": new_id("p"), "name": name, "slug": slug, "description": desc, "test_command": tests, "bot": bot,
             "git": bool(commit), "first_commit": commit}
        self.store.save_project(p)
        if bot:
            b = self.store.bot(bot)
            if b:
                self.set_owner(p["id"], b["id"], by=by)
                p = self.store.project(p["id"])
        self.act("project", "act.project_created", ref=p["id"], who=self.who(by), name=name)
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        return p

    def update_project(self, pid: str, fields: dict) -> dict:
        p = self.store.project(pid)
        if not p:
            raise LookupError("no such project")
        if "description" in fields:
            p["description"] = " ".join(str(fields["description"]).split())[:600]
        if "test_command" in fields:
            from .testparse import validate_test_command
            tc = validate_test_command(str(fields["test_command"]))
            p["test_command"] = tc
        owner = None
        if "bot" in fields:
            b = self.store.bot(str(fields["bot"] or ""))
            owner = b["id"] if b else ""
        self.store.save_project(p)
        if owner is not None and owner != (p.get("bot") or ""):
            self.set_owner(p["id"], owner or None)
            p = self.store.project(p["id"])
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        return p

    # ------------------------------------------------------------ who looks after which project

    def set_owner(self, pid: str, bot_id: str | None, by: str = "you", quiet: bool = False) -> dict:
        """Change this project's owner, retaining the bot's other projects."""
        with self.store.lock:
            p = self.store.project(pid)
            if not p:
                raise LookupError("no such project")
            lead = self.store.orchestrator()
            b = self.store.bot(bot_id) if bot_id else lead
            if bot_id and not b:
                raise LookupError("no such bot")
            moved = None
            for other in self.store.bots():
                if pid in (other.get("projects") or []) and (not b or other["id"] != b["id"]):
                    other["projects"] = [x for x in other["projects"] if x != pid]
                    self.store.save_bot(other)
            if b:
                b["projects"] = list(dict.fromkeys([*(b.get("projects") or []), pid]))
                self.store.save_bot(b)
            p["bot"] = b["id"] if b else (lead["id"] if lead else None)
            self.store.save_project(p)
        if moved and not quiet:
            self.act("bot", "act.project_moved", ref=b["id"], bot=b["name"], project=moved["name"])
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        self.bus.publish("bots.updated", {"bots": self.store.bots()})
        return {"project": p, "moved": moved}

    def release_projects(self, bot_id: str) -> None:
        """Return all of a teammate's projects to the lead without affecting anyone else's work."""
        with self.store.lock:
            b = self.store.bot(bot_id)
            if not b or b.get("orchestrator"):
                return
            for p in self.store.projects():
                if p.get("bot") == bot_id:
                    self.set_owner(p["id"], None)
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        self.bus.publish("bots.updated", {"bots": self.store.bots()})

    def share_project(self, pid: str, bot_id: str, *, allow: bool, actor: dict) -> dict:
        from .access import check_project
        with self.store.lock:
            check_project(self, actor, pid, manage=True)
            p = self.store.project(pid)
            if not self.store.bot(bot_id):
                raise LookupError("no such bot")
            shared = set(p.get("shared_with") or [])
            shared.add(bot_id) if allow else shared.discard(bot_id)
            p["shared_with"] = sorted(shared)
            self.store.save_project(p)
            self.store.event("project.share", actor=actor["id"], where=pid,
                             data={"bot": bot_id, "allow": allow})
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        return p

    def write_brief(self, pid: str, text: str, by: str = "you") -> dict:
        """Replace a project's BRIEF.md (in the project folder, committed on main when the project has git)."""
        p = self.store.project(pid)
        if not p:
            raise LookupError("no such project")
        text = self.redactor.clean((text or "").strip())
        if not text:
            raise ValueError("the brief is empty")
        folder = Path(self.cfg["projects_dir"]) / p["slug"]
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "BRIEF.md").write_text(text + "\n", encoding="utf-8-sig")      # a BOM: PowerShell 5.1 reads it right
        if p.get("git") and gitops.available():
            gitops.run(folder, "add", "BRIEF.md")
            if gitops.run(folder, "diff", "--cached", "--quiet").returncode != 0:
                gitops.run(folder, "commit", "-q", "-m", f"Update BRIEF.md ({by})")
        self.archive.add_doc(p, "BRIEF.md", text)
        from .temporal import digest
        p["brief_version"] = digest(text)
        self.store.save_project(p)
        self.act("project", "act.brief", ref=p["id"], who=self.who(by), project=p["name"])
        self.store.event("project.brief", actor=by, where=p["id"], data={"chars": len(text)})
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        return p

    def read_brief(self, pid: str) -> str:
        p = self.store.project(pid)
        if not p:
            raise LookupError("no such project")
        try:
            return (Path(self.cfg["projects_dir"]) / p["slug"] / "BRIEF.md").read_text(encoding="utf-8-sig")
        except OSError:
            return ""

    def assign_project(self, pid: str, bot_id: str, note: str = "", by: str = "you",
                       origin: str | None = None, source_room: str | None = None) -> dict:
        """Hand a project to a teammate: owner of the project, BRIEF in its context, a note in its chat, a reply."""
        p, b = self.store.project(pid), self.store.bot(bot_id)
        if not p or not b:
            raise LookupError("no such project or bot")
        self.set_owner(pid, b["id"], by=by)
        p, b = self.store.project(pid), self.store.bot(bot_id)
        room = self.store.ensure_dm(b)
        note = " ".join((note or "").split())[:600]
        vars = {"who": self.who(by), "project": p["name"]}
        text = self.t("srv.assign", **vars) + ("\n" + self.t("srv.assign.note", note=note) if note else "")
        msg = {"role": "system", "text": self.guard.clean(text), "assignment": p["id"], "key": "srv.assign", "vars": vars}
        if note:
            msg["note"] = self.guard.clean(note)
        m = self.store.add_message(room["id"], msg)
        self.bus.publish("message.new", {"room": room["id"], "message": m})
        self.bus.publish("room.updated", {"room": self.store.room(room["id"])})
        self.act("bot", "act.assigned", ref=b["id"], who=self.who(by), project=p["name"], bot=b["name"])
        self.store.event("project.assign", actor=by, where=p["id"], data={"bot": b["id"]})
        self.bus.publish("projects.updated", {"projects": self.projects_view()})
        self.bus.publish("bots.updated", {"bots": self.store.bots()})
        if origin:
            if source_room:
                self.chat.dialogue.register(origin, source_room)
            self.chat.dialogue.register(origin, room["id"])
        self.chat._enqueue(room["id"], b["id"], origin or m["id"], 2 if origin else 1)
        return {"project": p, "bot": b, "room": room}

    def update_dashboard(self, op: str, widgets, ids, by: str) -> dict:
        with self.store.lock:
            cur = self.store.dashboard()["widgets"]
            new = dashmod.apply(cur, op, widgets, ids)
            d = self.store.save_dashboard(new, by)
        self.act("dashboard", "act.dashboard", ref="dashboard", who=self.who(by))
        self.store.event("dashboard.update", actor=by, where="dashboard", data={"op": op, "widgets": [w["id"] for w in d["widgets"]]})
        self.bus.publish("dashboard.updated", {"dashboard": d})
        return d

    def tick_dashboard(self, wid: str, index: int, done: bool) -> dict:
        """The user ticks a checklist item on the board; the bot sees the state the next time it reads the board."""
        with self.store.lock:
            new = dashmod.toggle(self.store.dashboard()["widgets"], wid, index, done)
            d = self.store.save_dashboard(new, "you")
        self.store.event("dashboard.tick", actor="you", where="dashboard", data={"widget": wid, "item": index, "done": bool(done)})
        self.bus.publish("dashboard.updated", {"dashboard": d})
        return d

    def run_approval(self, q: dict, approved: bool) -> tuple[str, dict]:
        """Run an approved proposal. Returns the note for the room as (key, values) from the language files."""
        # Keep room changes ordered through the action, without holding the store lock
        # while invoking sessions, task scheduling or plugin code.
        with self.chat.answer_lock:
            return self._run_approval(q, approved)

    def _run_approval(self, q: dict, approved: bool) -> tuple[str, dict]:
        a = q.get("action") or {}
        try:
            self.ledger.consume_approval(q, approved)
        except ValueError:
            return "note.approval_invalid", {}
        if not approved:
            return "note.declined", {}
        try:
            proposer = (self.store.bot(a.get("bot") or "") or {}).get("name", "Bot")
            if a.get("type") in ("message_bot", "create_group"):
                b = self.store.bot(a["bot"])
                result = self.chat.message_bot(b, [a["to"]] if a["type"] == "message_bot" else a["bots"],
                    a["text"], room_id=a.get("room") or "", name=a.get("name") or "",
                    origin=a.get("origin"), source_room=a.get("source_room"), new_group=a["type"] == "create_group")
                return "note.bot_message", {"room": result["room"]}
            if a.get("type") == "share_project":
                p = self.share_project(a["project"], a["to"], allow=a["allow"], actor=self.store.bot(a["bot"]))
                return "note.project_shared", {"project": p["name"]}
            if a.get("type") == "start_session":
                p = self.store.project(a["project"])
                s = self.sessions.create(p, a["harness"], a["prompt"], title=a.get("title", ""), started_by=a.get("bot", "user"),
                                         room=q.get("room"), bot=a.get("bot"), required_files=a.get("required_files"), task_type=a.get("task_type"),
                                         from_session=a.get("from_session"), files=a.get("files"))
                return "note.session_started", {"title": s.get("title") or s["id"], "session": s["id"]}
            if a.get("type") == "send_to_session":
                s = self.store.session(a["session"]) or {}
                if 'test_command' in a:
                    self.update_project(s['project'], {'test_command': a['test_command']})
                self.sessions.send(a["session"], a["prompt"], requested_by=a.get("bot"), files=a.get("files"))
                return "note.sent", {"title": s.get("title") or a["session"], "session": a["session"]}
            if a.get("type") == "create_project":
                p = self.create_project(name=a["name"], description=a.get("description", ""),
                                        test_command=a.get("test_command", ""), bot=a.get("bot"), by=proposer)
                return "note.project_created", {"project": p["name"]}
            if a.get("type") == "update_dashboard":
                self.update_dashboard(a["op"], a.get("widgets"), a.get("ids"), by=proposer)
                return "note.dashboard", {}
            if a.get("type") == "write_brief":
                p = self.write_brief(a["project"], a.get("text", ""), by=proposer)
                return "note.brief", {"project": p["name"]}
            if a.get("type") == "assign_project":
                r = self.assign_project(a["project"], a["to"], note=a.get("note", ""), by=proposer,
                                        origin=a.get("origin"), source_room=q.get("room"))
                return "note.assigned", {"project": r["project"]["name"], "bot": r["bot"]["name"]}
            if a.get("type") == "write_memory":
                self.memory_write(a["bot"], a["text"], a.get("mode") or "append", scope=a.get("scope") or "self")
                return "note.memory", {}
            if a.get("type") == "plugin":
                from .plugins import PluginContext
                p = self.plugin_tools.get(a.get("tool"))
                if not p:
                    return "note.failed", {"error": "unknown tool"}
                bot = self.store.bot(a.get("bot") or "") or {"id": "", "name": "Bot"}
                out = p.run(PluginContext(app=self, bot=bot, room=self.store.room(q.get("room") or ""), session=None,
                                          folder=None, lang=self.lang, read_web=True), **(a.get("args") or {}))
                text = out if isinstance(out, str) else __import__("json").dumps(out, ensure_ascii=False)
                label = p.label.get(self.lang) or p.label.get("en") or a["tool"]
                return "note.plugin", {"tool": label, "result": text[:600]}
            if a.get("type") == "schedule_task":
                t = self.tasks.create(bot_id=a["bot"], title=a.get("title", ""), prompt=a.get("prompt", ""),
                                      schedule=a.get("schedule") or {}, by=proposer,
                                      only_changes=bool(a.get("only_changes")),
                                      skill=a.get("skill") or "")
                return "note.task_added", {"title": t["title"]}
            if a.get("type") == "create_trigger":
                from .auto_tools import approved
                return approved(self, a)
            if a.get("type") == "create_bot":
                b = self.create_bot(name=a["name"], role=a.get("role", ""), color=a.get("color", ""),
                                    projects=a.get("projects") or [], by=proposer)
                return "note.bot_added", {"name": b["name"]}
        except (ValueError, LookupError, TypeError) as e:
            return "note.failed", {"error": str(e)[:300]}
        return "note.failed", {"error": "unknown action"}

    # ------------------------------------------------------------ views for the phone

    def projects_view(self, sessions: list[dict] | None = None) -> list[dict]:
        from . import plan as planmod
        out = []
        by_proj: dict[str, list[dict]] = {}
        for s in (self.store.sessions() if sessions is None else sessions):
            by_proj.setdefault(s.get("project") or "", []).append(s)
        for p in self.store.projects():
            ss = by_proj.get(p["id"], [])
            open_ = [s for s in ss if s.get("status") not in ("idle",) and not s.get("merged")]
            out.append({**p, "sessions": len(ss), "running": sum(1 for s in ss if s["status"] in ("running", "queued")),
                        "last": ss[0]["updated"] if ss else p.get("created"),
                        "last_status": ss[0].get("status") if ss else None,
                        "progress": planmod.total([s.get("plan") for s in open_])})
        return out

    def inside_view(self, bot_id: str, room_id: str = "") -> dict:
        """A bot's inside screen (round 6): what it would see now, its project(s), its SnapCode, its tasks."""
        from .archive import Scope
        st = self.store
        b = st.bot(bot_id)
        if not b:
            raise LookupError("no such bot")
        room = st.room(room_id) if room_id else None
        if not room or b["id"] not in (room.get("bots") or []):
            room = st.dm_room(b["id"]) or st.ensure_dm(b)
        lang = st.settings().get("lang") or "en"
        _, report = self.chat.context.build(room, b, lang)
        view = {"sections": report.pop("sections", []), "history": report.pop("history_view", []), "report": report,
                "room": room["id"], "room_name": room.get("name"), "room_kind": room.get("kind"),
                "fresh_start": room.get("fresh_start"), "context_since": b.get("context_since")}
        from .access import looked_after
        mine = looked_after(self, b)
        projects = [p for p in self.projects_view() if b.get("orchestrator") or p["id"] in mine]
        ss = st.sessions()
        if b.get("orchestrator"):
            ss = [s for s in ss if s.get("status") in ("running", "queued", "waiting", "review", "failed")
                  or s.get("started_by") == b["id"] or s.get("bot") == b["id"]]
        else:
            ss = [s for s in ss if s.get("project") in mine]
        return {"bot": b["id"], "view": view, "projects": projects, "sessions": [self.sessions.summary(s) for s in ss[:8]],
                "tasks": [self.tasks.view(t) for t in self.tasks.for_bot(b["id"])],
                "archive": self.archive.stats(Scope.for_bot(self, b))}

    def usage_view(self) -> dict:
        u = self.store.usage()
        today = u["days"].get(dt.date.today().isoformat(), {})
        exp = self.models.spec(None).get("key_expires") or self.cfg["api"].get("key_expires")
        days_left = None
        if exp:
            try:
                days_left = (dt.date.fromisoformat(str(exp)) - dt.date.today()).days
            except ValueError:
                days_left = None
        # The last seven calendar days, days without calls as zero (a chart of one busy day still has seven bars).
        week = [((dt.date.today() - dt.timedelta(days=i)).isoformat(),) for i in range(6, -1, -1)]
        week = [(d, u["days"].get(d) or {"calls": 0, "input_tokens": 0, "output_tokens": 0, "errors": 0}) for (d,) in week]
        return {"today": today, "total": u["total"], "last_call": u.get("last_call"),
                "slots": {"in_use": self.slots.in_use(), "count": self.slots.count, "mine": self.slots.mine,
                          "waiting": self.slots.waiting, "shared": not str(self.cfg["slots"]["dir"]).startswith(self.cfg["data_dir"])},
                "key": {"set": self.llm.has_key(), "expires": exp, "days_left": days_left},
                "models": self.models.view(), "by_model": today.get("by_model") or {},
                "model": self.cfg["api"]["model"], "week": [{"day": d, **v} for d, v in week]}

    # The long texts, diff and plan steps of a session are read when its page opens (GET /api/sessions/<id>);
    # lists (Home, Dashboard, Projects, code panel) only need counts and short summaries.
    BRIEF_FIELDS = ("id", "project", "harness", "title", "status", "created", "started", "ended", "updated",
                    "tokens", "calls", "turns", "started_by", "bot", "room", "branch", "merged")
    BOOTSTRAP_RECENT_SESSIONS = 30
    BOOTSTRAP_ALWAYS_STATUSES = ("running", "queued", "waiting", "failed", "review")

    def session_brief(self, s: dict, project_name: str | None = None) -> dict:
        """A compact session summary for lists (Home, Dashboard, inbox, code panel): no plan steps, diff or long
        texts (those load on demand via GET /api/sessions/<id>). Finished briefs are cached until updated."""
        live = s.get("status") in ("running", "queued")
        sid = s.get("id")
        pl = s.get("plan") if isinstance(s.get("plan"), dict) else None
        plan_key = (pl.get("done"), pl.get("total"), pl.get("now")) if pl else None
        key = (s.get("updated"), s.get("status"), s.get("title"), s.get("merged"),
               len(s.get("changed_files") or []), project_name, plan_key)
        cache = self.__dict__.setdefault("_brief_cache", {})
        hit = cache.get(sid)
        if hit and hit[0] == key and not live:
            return dict(hit[1])
        elapsed = float(s.get("elapsed_s") or 0)
        if s.get("status") == "running" and s.get("started"):
            try:
                elapsed += (dt.datetime.now().astimezone() - dt.datetime.fromisoformat(s["started"])).total_seconds()
            except ValueError:
                pass
        out = {k: s.get(k) for k in self.BRIEF_FIELDS}
        out["stopping"] = bool(s.get("stopping")) and s.get("status") == "running"
        if project_name is None:
            project_name = (self.store.project(s.get("project") or "") or {}).get("name")
        out["project_name"] = project_name
        out["elapsed_s"] = round(elapsed, 1)
        out["changed_count"] = len(s.get("changed_files") or [])
        out["worktree"] = bool(s.get("worktree"))
        tests = s.get("tests")
        out["tests"] = {k: v for k, v in tests.items() if k != "output"} if isinstance(tests, dict) else tests
        err = s.get("error")
        out["error"] = self.sessions.display(sid, err) if err else None
        if pl and (pl.get("total") or pl.get("now")):
            now_txt = self.sessions.display(sid, pl.get("now")) if pl.get("now") else None
            out["plan"] = {"done": pl.get("done", 0), "total": pl.get("total", 0), **({"now": now_txt} if now_txt else {})}
            out["doing"] = now_txt if live else None
        else:
            out["plan"] = None
            out["doing"] = None
        with self.sessions.lock:
            out["screen_seq"] = self.sessions.screens.get(sid, (None, 0))[1]
        if not live:
            cache[sid] = (key, dict(out))
        return out

    def sessions_page(self, project_id: str | None = None, offset: int = 0, limit: int = 60) -> dict:
        """Paginated list of session briefs (for Project pages and Dashboard history load-more)."""
        st = self.store
        names = {p.get("id"): p.get("name") for p in st.projects()}
        all_s = st.sessions(project_id=project_id)
        total = len(all_s)
        off = max(0, int(offset or 0))
        lim = max(1, min(500, int(limit or 60)))
        page = all_s[off:off + lim]
        return {
            "sessions": [self.session_brief(s, names.get(s.get("project"))) for s in page],
            "total": total,
            "offset": off,
            "has_more": off + len(page) < total,
        }

    def watch_view(self) -> dict | None:
        """Settings > Advanced > Experiments. A failure here must not keep the app from opening."""
        try:
            return self.decision_watch.view()
        except Exception as e:  # noqa: BLE001
            self.log(f"decision watch view failed: {type(e).__name__}: {e}")
            return None

    def search_view(self) -> dict | None:
        """Settings > Web search. A failure here must not keep the app from opening."""
        try:
            return self.searcher.view() if hasattr(self.searcher, "view") else None
        except Exception as e:  # noqa: BLE001
            self.log(f"search view failed: {type(e).__name__}: {e}")
            return None

    def _bootstrap_sessions(self, all_sessions: list[dict], names: dict, limit: int | None = None) -> tuple[list[dict], int, bool]:
        """When limit is set (phone client), send active/attention sessions plus the newest `limit`; older ones load on demand.
        When limit is None (default), return compact briefs for all sessions."""
        if limit is None:
            briefs = [self.session_brief(s, names.get(s.get("project"))) for s in all_sessions]
            return briefs, len(all_sessions), False
        chosen: list[dict] = []
        seen: set[str] = set()
        for s in all_sessions:
            if s.get("status") in self.BOOTSTRAP_ALWAYS_STATUSES:
                chosen.append(s)
                seen.add(s["id"])
        for s in all_sessions[:max(1, int(limit))]:
            if s["id"] not in seen:
                chosen.append(s)
                seen.add(s["id"])
        chosen.sort(key=lambda s: s.get("created") or "", reverse=True)
        briefs = [self.session_brief(s, names.get(s.get("project"))) for s in chosen]
        return briefs, len(all_sessions), len(chosen) < len(all_sessions)

    def bootstrap(self, device: dict | None = None, *, session_limit: int | None = None) -> dict:
        st = self.store
        rooms = st.rooms()
        projects = st.projects()
        names = {p.get("id"): p.get("name") for p in projects}
        all_sessions = st.sessions()
        sessions, sessions_total, sessions_has_more = self._bootstrap_sessions(all_sessions, names, limit=session_limit)
        updates = None
        try:
            updates = self.updater.view() if getattr(self, "updater", None) else None
        except Exception:  # noqa: BLE001
            updates = None
        return {
            "version": self.version, "settings": st.settings(), "bots": st.bots(), "rooms": rooms,
            "former_bots": [{k: b.get(k) for k in ("id", "name", "color", "initials", "avatar")} for b in st.former_bots()],
            "archived_bots": self.archived_bots_view(),
            "busy_rooms": [r["id"] for r in rooms if self.chat.busy(r["id"])],
            "projects": self.projects_view(all_sessions),
            "sessions": sessions,
            "sessions_total": sessions_total,
            "sessions_has_more": sessions_has_more,
            "questions": [self.chat.question_view(q) for q in st.questions() if q.get("status") == "open"],
            "harnesses": self.sessions.harness_info(), "dashboard": st.dashboard(), "usage": self.usage_view(),
            "activity": st.recent_activity(25), "tasks": [self.tasks.view(t) for t in self.tasks.all()],
            "status": self.status(all_sessions), "background": self.background_view(),
            "tones": list(prompts.TONES) + ["custom"], "palette": PALETTE,
            "models": self.models.view(), "routing": self.cfg["routing"],
            "search": self.search_view(),
            "decision_watch": self.watch_view(),
            "tool_labels": {n: p.label for n, p in self.plugin_tools.items() if p.label},
            "push": {"public_key": self.push.public_key_b64(), "devices": len(self.push.subscriptions())},
            "device": {"id": (device or {}).get("id"), "label": (device or {}).get("label")},
            "spaces": self.spaces.list_view(),
            "auto": self.auto_view(),
            "updates": updates,
        }

    def auto_view(self) -> dict | None:
        """1.3: triggers, goals and suggestions for the phone. A failure here must not keep the app from opening."""
        try:
            from .auto_api import view
            return view(self)
        except Exception as e:  # noqa: BLE001
            self.log(f"auto view failed: {type(e).__name__}: {e}")
            return None
