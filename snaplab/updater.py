"""Automatic updates from the official SnapLab releases (1.3).

What it does
- Looks for a newer release once at start and then every `updates.check_hours` (config.json, 6 by default): GitHub's
  public releases API (`releases/latest` of So-Zes/snaplab, with an ETag, so an unchanged answer costs nothing), or,
  when the API cannot be reached, `git ls-remote --tags` of the same repository. Versions are compared as x.y.z.
- Installs it the way the user chose (Settings > Updates; settings.json "updates_mode"):
  "ask" (the default since 1.3.6): the Update button at the top right and a notification; it installs when the user
  presses Update now (So, 2026-12-11: public users get updates through the button, not installed silently).
  "auto" (the default up to 1.3.5): in the background when SnapLab is quiet (no reply being written, no SnapCode turn
  running) at two looks in a row, and only then: work that is going on is never stopped for an update (1.3.1; 1.3.0
  also installed at night after a day without a quiet moment). Until then the app shows an Update button at the top
  right. "off": no looking by itself; Check now still works.
  A mode the user chose in Settings > Updates is kept; only the default changed.
- Before anything is downloaded or stopped, the free disk space is checked (need_free): an update that would not fit is
  refused in plain words. The copies of the settings are kept for the newest KEEP_BACKUPS updates.
- Applying: only an app folder that is a git clone of the official repository (its origin is the expected address), on
  main or on a release tag, without changed tracked files and without commits of its own. The tag is fetched from the
  official address, its snaplab/__init__.py must name the version, and config.json and the small JSON files of the
  data folder are copied to data/backup/update-<from>-<to>-<time>/. Then snaplab/update_runner.py (copied to
  data/updates/runner.py) runs as its own process: stop, switch, packages, start held, check /healthz, release the
  hold, or go back to the old version (see that file). Its result (data/updates/result.json) is shown here and sent
  as a notification.

State: data/updates/state.json (the last check, the ETag, the release seen, versions that did not start).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import VERSION
from .config import ROOT, config_path
from . import update_runner as ur

OFFICIAL_REPO = "https://github.com/So-Zes/snaplab.git"
OFFICIAL_API = "https://api.github.com/repos/So-Zes/snaplab/releases/latest"
OFFICIAL_PAGE = "https://github.com/So-Zes/snaplab/releases"
MODES = ("auto", "ask", "off")
DEFAULT_MODE = "ask"               # 1.3.6: was "auto"
DEFAULTS = {"check_hours": 6, "repo": OFFICIAL_REPO, "api": OFFICIAL_API,
            "quiet_looks": 2, "tick_s": 60, "start_timeout_s": 240, "mode": DEFAULT_MODE}
NOTES_MAX = 20000                  # release notes kept for the screen (the release body)
KEEP_BACKUPS = 5                   # data/backup/update-*: the newest this many stay
NEED_FREE = 1_000_000_000          # bytes that must be free to start an update
NEED_FREE_PACKAGES = 3_000_000_000  # the same when the Python packages change too
SMALL_JSON = 2_000_000             # data/*.json files up to this size are copied before an update
WORKER_SCRIPTS = ("tools/setup_worker.sh", "tools/setup_linux_worker.sh", "tools/setup_mac_worker.sh")


class Refused(Exception):
    """This copy cannot be updated now; `code` says why (shown in the user's language)."""

    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail or ""


def should_install(*, quiet_looks: int, need_looks: int) -> str | None:
    """The automatic mode's rule. "quiet": SnapLab was quiet at need_looks looks in a row. None: wait, however long
    (2026-12-02, So: install it in the background while SnapLab is not working; the Update button at the top right
    is there meanwhile)."""
    if quiet_looks >= max(1, need_looks):
        return "quiet"
    return None


class Updater:
    def __init__(self, app, *, urlopen=None, spawn=None, clock=time.time, root: Path | None = None,
                 version: str | None = None):
        self.app = app
        self.version = version or VERSION              # the running version (a test gives its own)
        self.root = Path(root or ROOT)
        self.dir = app.store.path("updates")
        self.dir.mkdir(parents=True, exist_ok=True)
        self.urlopen = urlopen or urllib.request.urlopen
        self.spawn = spawn or self._spawn
        self.clock = clock
        self.lock = threading.RLock()
        self.stop_ev = threading.Event()
        self.thread = None
        self.quiet_looks = 0
        self.preparing: dict | None = None            # {"to", "step"} while this process prepares an update
        self._copy = None                              # (time, copy_state()) for the screens

    # ------------------------------------------------------------------ settings and state
    @property
    def cfg(self) -> dict:
        return {**DEFAULTS, **(self.app.cfg.get("updates") or {})}

    def mode(self) -> str:
        m = self.app.store.settings().get("updates_mode") or self.cfg.get("mode")
        return m if m in MODES else DEFAULT_MODE

    def set_mode(self, mode: str) -> dict:
        if mode not in MODES:
            raise ValueError("mode must be auto, ask or off")
        self.app.store.update_settings(updates_mode=mode)
        if mode != "auto":
            self._save(waiting_since=None)
        self.publish()
        return self.view()

    def state(self) -> dict:
        try:
            s = json.loads((self.dir / "state.json").read_text(encoding="utf-8"))
            return s if isinstance(s, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, **changes) -> dict:
        with self.lock:
            s = self.state()
            s.update(changes)
            ur.write_json(self.dir / "state.json", s)
            return s

    def official(self) -> bool:
        return ur.same_repo(self.cfg["repo"], OFFICIAL_REPO)

    # ------------------------------------------------------------------ looking for a release
    def check(self, manual: bool = False) -> dict:
        """Ask for the newest release. Never raises: a failure is kept as `error` and the last answer stays."""
        s = self.state()
        latest, etag, source, error = s.get("latest"), s.get("etag"), None, None
        try:
            got = self._from_api(etag)
            if got is None:                                   # 304: nothing new since the last answer
                source = "api"
            else:
                latest, etag, source = got[0], got[1], "api"
        except Exception as e:  # noqa: BLE001 - the API refused (rate limit) or is unreachable: ask git instead
            self.app.log(f"updates: releases API: {str(e)[:200]}")
            try:
                tag = self._from_git()
                if tag:
                    same = latest and latest.get("tag") == tag
                    latest = latest if same else {"version": tag.lstrip("v"), "tag": tag, "name": "", "notes": "",
                                                  "url": f"{OFFICIAL_PAGE}/tag/{tag}" if self.official() else "",
                                                  "published": None}
                    source = "git"
            except Exception as e2:  # noqa: BLE001
                error = "unreachable"
                self.app.log(f"updates: git ls-remote: {str(e2)[:200]}")
        changes = {"checked": ur.now_iso(), "checked_ts": self.clock(), "error": error}
        if source:
            changes.update(latest=latest, etag=etag, source=source)
        self._save(**changes)
        self.publish()
        return self.view()

    def _from_api(self, etag: str | None):
        req = urllib.request.Request(self.cfg["api"], headers={
            "Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": f"SnapLab/{VERSION} (updater)", **({"If-None-Match": etag} if etag else {})})
        try:
            with self.urlopen(req, timeout=20) as r:
                data = json.loads(r.read(4_000_000).decode("utf-8"))
                new_etag = r.headers.get("ETag") if getattr(r, "headers", None) else None
        except urllib.error.HTTPError as e:
            if e.code == 304:
                return None
            raise
        if not isinstance(data, dict) or data.get("draft") or data.get("prerelease"):
            raise ValueError("no published release")
        tag = str(data.get("tag_name") or "")
        if not ur.parse_version(tag):
            raise ValueError(f"release tag {tag!r} is not a version")
        url = str(data.get("html_url") or "")
        return ({"version": tag.lstrip("v"), "tag": tag, "name": str(data.get("name") or "")[:200],
                 "notes": str(data.get("body") or "")[:NOTES_MAX],
                 "url": url if url.startswith("https://github.com/") else "",
                 "published": data.get("published_at")}, new_etag)

    def _from_git(self) -> str | None:
        out = ur.git(self.root, "ls-remote", "--tags", "--refs", self.cfg["repo"], timeout=60)
        if out.returncode != 0:
            raise RuntimeError(ur.tail(out.stderr) or "git ls-remote failed")
        tags = [line.split("refs/tags/", 1)[1] for line in out.stdout.splitlines() if "refs/tags/" in line]
        tags = [t for t in tags if ur.parse_version(t)]
        return max(tags, key=ur.parse_version) if tags else None

    def latest(self) -> dict | None:
        return self.state().get("latest")

    def available(self) -> dict | None:
        """The newer release, or None."""
        lt = self.latest()
        return lt if lt and ur.newer(lt.get("version"), self.version) else None

    # ------------------------------------------------------------------ can this copy be updated?
    def copy_state(self, fresh: bool = False) -> tuple[bool, str | None, dict]:
        """(ok, why not, details). Never changes anything. Screens ask often, so an answer is kept for a few seconds."""
        cached = self._copy
        if not fresh and cached and self.clock() - cached[0] < 5:
            return cached[1]
        out = self._copy_state()
        self._copy = (self.clock(), out)
        return out

    def _copy_state(self) -> tuple[bool, str | None, dict]:
        info: dict = {}
        exe = ur.find_git()
        if not exe:
            return False, "no_git", info
        if not (self.root / ".git").exists():
            return False, "not_git", info
        try:
            origin = ur.git_out(self.root, "remote", "get-url", "origin", exe=exe)
        except (RuntimeError, OSError, subprocess.SubprocessError):
            origin = ""
        info["origin"] = origin
        if not ur.same_repo(origin, self.cfg["repo"]):
            return False, "not_official", info
        try:
            branch = ur.git(self.root, "symbolic-ref", "-q", "--short", "HEAD", exe=exe).stdout.strip()
            info["branch"] = branch or None
            if branch and branch != "main":
                return False, "branch", info
            if not branch:
                tag = ur.git(self.root, "describe", "--tags", "--exact-match", "HEAD", exe=exe).stdout.strip()
                if not ur.parse_version(tag):
                    return False, "detached", info
                info["tag"] = tag
            status = ur.git(self.root, "status", "--porcelain", "--untracked-files=no", exe=exe)
            if status.returncode != 0:
                raise RuntimeError(ur.tail(status.stderr))
        except (RuntimeError, OSError, subprocess.SubprocessError) as e:
            info["detail"] = str(e)[:200]
            return False, "git_error", info
        changed = [line[3:] for line in status.stdout.splitlines() if len(line) > 3]
        if changed:
            info["changed"] = changed[:20]
            return False, "local_edits", info
        return True, None, info

    def quiet(self) -> bool:
        """No reply is being written and no SnapCode session is running or about to run."""
        if getattr(self.app.chat, "live", None):
            return False
        return not any(s.get("status") in ("running", "queued") for s in self.app.store.sessions())

    # ------------------------------------------------------------------ what the screens show
    def busy(self) -> dict | None:
        """The update in progress: the runner's step, or this process preparing one."""
        pid = ur.lock_owner(self.dir / "runner.lock")
        if pid:
            try:
                p = json.loads((self.dir / "progress.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                p = {}
            return {"step": p.get("step") or "start", "to": p.get("to"), "from": p.get("from")}
        prep = self.preparing
        if not prep:
            return None
        if prep.get("plan"):
            # Handed to the runner: done once its result is there, or given up when it never started.
            try:
                done = json.loads((self.dir / "result.json").read_text(encoding="utf-8")).get("id") == prep["plan"]
            except (OSError, ValueError, AttributeError):
                done = False
            if done or time.monotonic() - prep.get("at", 0) > 120:
                self.preparing = None
                return None
        return {k: prep.get(k) for k in ("step", "to", "from")}

    def view(self) -> dict:
        s = self.state()
        lt = s.get("latest")
        ok, why, info = self.copy_state()
        avail = self.available()
        return {
            "current": self.version, "latest": lt, "available": bool(avail), "mode": self.mode(),
            "checked": s.get("checked"), "error": s.get("error"), "source": s.get("source"),
            "installable": ok, "why_not": why, "changed": info.get("changed") or [], "branch": info.get("branch"),
            "busy": self.busy(), "last_result": s.get("last_result"), "result_seen": bool(s.get("result_seen")),
            "skipped": s.get("skipped") or [], "dismissed": s.get("dismissed"),
            "waiting_since": s.get("waiting_since"), "page": OFFICIAL_PAGE if self.official() else "",
            "refused": s.get("refused"),
        }

    def publish(self) -> None:
        try:
            self.app.bus.publish("updates.updated", {"updates": self.view()})
        except Exception:  # noqa: BLE001 - a screen update must never break the updater
            pass

    # ------------------------------------------------------------------ the result of the runner
    def pick_result(self, notify: bool = True) -> dict | None:
        """Read data/updates/result.json once per update (and again when the workspace part ends)."""
        try:
            res = json.loads((self.dir / "result.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(res, dict) or not res.get("id"):
            return None
        s = self.state()
        key = f"{res['id']}:{res.get('worker')}"
        if s.get("result_key") == key:
            return None
        first = (s.get("last_result") or {}).get("id") != res["id"]
        changes: dict = {"last_result": res, "result_key": key}
        if first:
            changes["result_seen"] = False
            if not res.get("ok"):
                if res.get("rolled_back") or res.get("reason") == "not_started":
                    changes["skipped"] = sorted(set(s.get("skipped") or []) | {res.get("to")})
            else:
                changes["waiting_since"] = None
        self._save(**changes)
        self.app.log(f"updates: result {json.dumps({k: res.get(k) for k in ('ok', 'from', 'to', 'now', 'reason', 'worker')})}")
        if notify and first:
            self._notify_result(res)
        self.publish()
        return res

    def _notify_result(self, res: dict) -> None:
        t = self.app.t
        if res.get("ok"):
            self.app.push.notify("review", t("push.update.done.title", version=res.get("to")),
                                 t("push.update.done.body"), url="/#/settings/updates", tag="snaplab-update")
            self.app.act("update", "act.update.done", version=res.get("to"))
        else:
            self.app.push.notify("failed", t("push.update.kept.title", version=res.get("from")),
                                 t("push.update.kept.body", version=res.get("to")), url="/#/settings/updates",
                                 tag="snaplab-update")
            self.app.act("update", "act.update.kept", version=res.get("from"), new=res.get("to"))

    # ------------------------------------------------------------------ the loop
    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return

        def loop():
            # A look every tick_s; the runner's result (written moments after this version started) every few seconds.
            first, last = True, 0.0
            while not self.stop_ev.is_set():
                try:
                    if first or time.monotonic() - last >= max(1.0, float(self.cfg.get("tick_s") or 60)):
                        last = time.monotonic()
                        self.tick(first=first)
                        first = False
                    else:
                        self.pick_result()
                except Exception as e:  # noqa: BLE001 - the loop must keep going
                    self.app.log(f"updates: {e!r}")
                    first = False
                self.stop_ev.wait(5)
        self.thread = threading.Thread(target=loop, daemon=True, name="updates")
        self.thread.start()

    def tick(self, first: bool = False) -> str | None:
        """One look: pick up a result, check when due, and install or ask as the mode says. Returns what it did."""
        self.pick_result()
        mode = self.mode()
        if mode == "off" or not self.official_copy():
            return None
        s = self.state()
        due = float(s.get("checked_ts") or 0) + float(self.cfg["check_hours"]) * 3600
        if first or self.clock() >= due:
            self.check()
            s = self.state()
        avail = self.available()
        if not avail or self.busy():
            self.quiet_looks = 0
            return None
        if mode == "ask":
            # Asked once per version, and only when Update would work (a developer's branch is not asked about).
            if s.get("asked") != avail["version"] and self.copy_state(fresh=True)[0]:
                self._save(asked=avail["version"])
                t = self.app.t
                self.app.push.notify("needs_you", t("push.update.ready.title", version=avail["version"]),
                                     t("push.update.ready.body"), url="/#/settings/updates", tag="snaplab-update",
                                     actions=[{"action": "update", "title": t("push.update.action")}])
                self.publish()
                return "asked"
            return None
        if avail["version"] in (s.get("skipped") or []):
            return None                 # it did not start here; Update now can still try it
        ok, why, _ = self.copy_state(fresh=True)
        if not ok:
            return None
        if not s.get("waiting_since"):
            s = self._save(waiting_since=self.clock())
        self.quiet_looks = self.quiet_looks + 1 if self.quiet() else 0
        when = should_install(quiet_looks=self.quiet_looks, need_looks=int(self.cfg["quiet_looks"]))
        if when:
            self.quiet_looks = 0
            self.apply(by="auto")
            return when
        return None

    def official_copy(self) -> bool:
        """Looking by itself only makes sense for a clone of the repository updates come from."""
        if not (self.root / ".git").exists() or not ur.find_git():
            return False
        try:
            return ur.same_repo(ur.git_out(self.root, "remote", "get-url", "origin"), self.cfg["repo"])
        except (RuntimeError, OSError, subprocess.SubprocessError):
            return False

    # ------------------------------------------------------------------ applying
    def apply(self, by: str = "you", wait: bool = False) -> dict:
        """Start the update to the newest release in the background (the runner finishes it)."""
        with self.lock:
            if self.busy():
                raise LookupError("an update is already running")
            avail = self.available()
            if not avail:
                raise ValueError("no newer version")
            self.preparing = {"step": "prepare", "to": avail["version"], "from": self.version}
        self.publish()

        def go():
            try:
                plan = self.prepare(avail, by)
                self.preparing = {"step": "stop", "to": avail["version"], "from": self.version, "plan": plan["id"],
                                  "at": time.monotonic()}
                self._save(refused=None, waiting_since=None)
                self.publish()
                self.spawn(plan)
            except Refused as e:
                self.app.log(f"updates: not applied: {e.code} {e.detail}")
                self._save(refused={"code": e.code, "detail": e.detail[:300], "version": avail["version"],
                                    "at": ur.now_iso()})
                self.preparing = None
                self.publish()
            except Exception as e:  # noqa: BLE001
                self.app.log(f"updates: not applied: {e!r}")
                self._save(refused={"code": "error", "detail": repr(e)[:300], "version": avail["version"],
                                    "at": ur.now_iso()})
                self.preparing = None
                self.publish()
        if wait:
            go()
        else:
            threading.Thread(target=go, daemon=True, name="update-prepare").start()
        return self.view()

    def prepare(self, release: dict, by: str) -> dict:
        """Fetch and verify the release, copy the settings, and write the runner's plan. Changes no app file."""
        ok, why, info = self.copy_state(fresh=True)
        if not ok:
            raise Refused(why, ", ".join(info.get("changed") or []) or info.get("origin") or info.get("branch") or "")
        self.need_free(NEED_FREE)                  # before anything is downloaded
        exe = ur.find_git()
        tag = release["tag"]
        repo = self.cfg["repo"]
        # From the official address itself (not whatever "origin" says), into refs/tags/<tag>, replacing a local tag
        # of the same name.
        out = ur.git(self.root, "fetch", "--no-tags", "--quiet", repo, f"+refs/tags/{tag}:refs/tags/{tag}",
                     "+refs/heads/main:refs/remotes/origin/main", exe=exe, timeout=900)
        if out.returncode != 0:
            raise Refused("fetch_failed", ur.tail(out.stderr))
        try:
            commit = ur.git_out(self.root, "rev-parse", f"refs/tags/{tag}^{{commit}}", exe=exe)
            head = ur.git_out(self.root, "rev-parse", "HEAD", exe=exe)
        except RuntimeError as e:
            raise Refused("verify_failed", str(e)) from None
        if ur.version_at(self.root, commit, exe) != release["version"]:
            raise Refused("verify_failed", f"{tag} does not contain version {release['version']}")
        # Commits of the user's own (on top of the official history) are kept: such a copy is not switched.
        own = ur.git(self.root, "rev-list", "--count", "HEAD", "--not", commit, "refs/remotes/origin/main", "--tags", exe=exe)
        if own.returncode != 0:
            own = ur.git(self.root, "rev-list", "--count", "HEAD", "--not", commit, "--tags", exe=exe)
        if own.returncode != 0:
            raise Refused("git_error", ur.tail(own.stderr))
        if own.stdout.strip() != "0":
            raise Refused("local_commits", own.stdout.strip())
        branch = info.get("branch")
        ff = bool(branch) and ur.git(self.root, "merge-base", "--is-ancestor", head, commit, exe=exe).returncode == 0
        changed = lambda *paths: ur.git(self.root, "diff", "--quiet", head, commit, "--", *paths,  # noqa: E731
                                        exe=exe).returncode != 0
        packages = changed("requirements.txt", "requirements-optional.txt")
        if packages:
            self.need_free(NEED_FREE_PACKAGES, Path(sys.prefix))
        backup = self.backup(self.version, release["version"])
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        plan = {
            "id": f"u-{stamp}-{hashlib.sha256(commit.encode()).hexdigest()[:6]}", "by": by,
            "root": str(self.root), "data_dir": str(self.app.store.dir), "python": sys.executable, "git": exe,
            "repo": repo, "server_pid": self.server_pid(), "backup": str(backup),
            "from": {"version": self.version, "commit": head, "branch": branch},
            "to": {"version": release["version"], "tag": tag, "commit": commit, "ff": ff},
            "requirements_changed": packages,
            "health": self.health_target(),
            "restart": self.restart_method(),
            "worker": self.worker_info(changed(*WORKER_SCRIPTS)),
        }
        ur.write_json(self.dir / "plan.json", plan)
        shutil.copyfile(Path(ur.__file__), self.dir / "runner.py")
        self.app.log(f"updates: {self.version} -> {release['version']} ({by}); restart {plan['restart']['method']}; "
                     f"backup {backup}")
        return plan

    def server_pid(self) -> int:
        """The server process the runner stops: the pid serve_forever wrote in server.json (this process)."""
        try:
            return int(self.app.store.read_json("server.json", {}).get("pid") or os.getpid())
        except (TypeError, ValueError, AttributeError):
            return os.getpid()

    def backup(self, old: str, new: str) -> Path:
        """config.json (or the installation's local-config.json) and the data folder's small JSON files."""
        stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
        dest = self.app.store.path("backup", f"update-{old}-to-{new}-{stamp}")
        dest.mkdir(parents=True, exist_ok=True)
        for src in {config_path(), self.root / "config.json"}:
            if src.is_file() and src.parent != self.app.store.dir:
                shutil.copy2(src, dest / ("app-" + src.name))
        for f in self.app.store.dir.glob("*.json"):
            if f.name not in ("server.json", "deploy.json") and f.is_file() and f.stat().st_size <= SMALL_JSON:
                shutil.copy2(f, dest / f.name)
        self.prune_backups(dest)
        return dest

    def prune_backups(self, newest: Path) -> None:
        """Keep the newest KEEP_BACKUPS copies that updates made. Anything else in data/backup stays."""
        made = []
        for d in newest.parent.glob("update-*-to-*"):
            m = re.fullmatch(r"update-.+-to-.+-(\d{8}-\d{6})", d.name)
            if m and d != newest and d.is_dir() and not d.is_symlink() and not getattr(d.lstat(), "st_file_attributes", 0) & 0x400:
                made.append((m[1], d))
        for _, d in sorted(made, key=lambda x: x[0], reverse=True)[KEEP_BACKUPS - 1:]:
            shutil.rmtree(d, ignore_errors=True)

    def need_free(self, need: int, *more: Path) -> None:
        """Refuse the update while nothing has changed yet, instead of running out of disk space half way."""
        for where in (self.root, self.app.store.dir, *more):
            free = shutil.disk_usage(where).free
            if free < need:
                raise Refused("disk_full", f"{free / 1e9:.1f} GB free on {where.anchor}, {need / 1e9:.0f} GB needed")

    def health_target(self) -> dict:
        c = self.app.cfg
        target = {"url": f"http://{c.get('listen_host') or '127.0.0.1'}:{c.get('listen_port')}/healthz",
                  "instance": None, "start_timeout_s": float(self.cfg["start_timeout_s"]), "stop_timeout_s": 60,
                  "stable_s": 8}
        if c.get("local_mode"):
            target["instance"] = hashlib.sha256(str(Path(c["data_dir"]).resolve()).encode()).hexdigest()
        return target

    def restart_method(self) -> dict:
        """How this SnapLab was started, so the new version starts the same way."""
        if sys.platform == "darwin":
            label = os.environ.get("XPC_SERVICE_NAME") or ""
            if label and label != "0" and not label.startswith("application."):
                return {"method": "launchd", "label": label, "uid": os.getuid()}
        elif os.name != "nt":
            unit = systemd_unit()
            if unit:
                return {"method": "systemd", "unit": unit}
        elif not self.app.cfg.get("local_mode") and sys.argv[1:2] == ["up"] and task_registered(self.app.cfg):
            return {"method": "task", "task": self.app.cfg.get("task_name") or "SnapLab"}
        script = Path(sys.argv[0]).resolve() if sys.argv and sys.argv[0] else self.root / "snaplab.py"
        return {"method": "respawn", "argv": [sys.executable, str(script), *sys.argv[1:]], "cwd": str(self.root)}

    def worker_info(self, scripts_changed: bool) -> dict:
        backend = ((self.app.cfg.get("codex") or {}).get("backend") or "")
        if os.name == "nt":
            return {"kind": "wsl"} if backend == "wsl" else {}
        kind = "mac" if sys.platform == "darwin" else "linux"
        folder = Path.home() / ".snaplab" / f"{kind}-worker"
        if backend != "ssh":
            return {}
        return {"kind": kind, "changed": scripts_changed, "ready": str(folder / "ready.json"),
                "identity_pub": str(folder / "identity.pub")}

    def _spawn(self, plan: dict) -> None:
        """Start data/updates/runner.py outside the service that runs SnapLab."""
        runner = str(self.dir / "runner.py")
        argv = [sys.executable, "-I", runner, str(self.dir / "plan.json")]
        if plan["restart"]["method"] == "systemd" and shutil.which("systemd-run"):
            # A process started by the service is ended with it; a transient unit of its own is not.
            env = [f"--setenv={k}={v}" for k, v in os.environ.items()
                   if k in ("PATH", "HOME", "LANG") or k.startswith("SNAPLAB_")]
            cmd = ["systemd-run", "--user", "--collect", "--quiet", f"--unit=snaplab-update-{plan['id'][2:]}", *env, *argv]
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
            if out.returncode == 0:
                return
            self.app.log(f"updates: systemd-run: {ur.tail(out.stderr)}")
        ur.spawn(argv, cwd=str(self.dir), log=self.app.store.path("logs", "update-runner.log"))

    def dismiss(self) -> dict:
        """Hide the Home card: the result card, or "ready to install" for this version (ask mode)."""
        s = self.state()
        changes = {"result_seen": True}
        avail = self.available()
        if avail and (not s.get("last_result") or s.get("result_seen")):
            changes["dismissed"] = avail["version"]
        self._save(**changes)
        self.publish()
        return self.view()

    # ------------------------------------------------------------------ web API
    def api(self, body: dict) -> dict:
        action = str(body.get("action") or "")
        if action == "check":
            return {"updates": self.check(manual=True)}
        if action == "apply":
            return {"updates": self.apply(by="push" if body.get("from") == "push" else "you")}
        if action == "mode":
            return {"updates": self.set_mode(str(body.get("mode") or ""))}
        if action == "dismiss":
            return {"updates": self.dismiss()}
        raise ValueError("unknown action")


def systemd_unit() -> str | None:
    """The systemd user service this process is the main process of (install.sh: snaplab.service), or None."""
    if not os.environ.get("INVOCATION_ID"):
        return None
    try:
        lines = Path("/proc/self/cgroup").read_text(encoding="utf-8").splitlines()
    except OSError:
        return None
    for line in lines:
        name = line.rsplit("/", 1)[-1].strip()
        if name.endswith(".service") and not name.startswith("user@"):
            return name
    return None


def task_registered(cfg: dict) -> bool:
    try:
        return subprocess.run(["schtasks", "/Query", "/TN", cfg.get("task_name") or "SnapLab"], capture_output=True,
                              timeout=20, creationflags=ur.NO_WINDOW).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False
