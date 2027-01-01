"""Finished SnapCode workspaces give their disk space back (1.3.8).

Every session works in its own full copy of the project, <project>/.worktrees/<session>, and the worker (WSL, or the
Linux/Mac account) keeps a second full copy in ~/jobs/<session>. Nothing ever removed either, so a daily task on a
2 GB project used about 4 GB more every day until the disk was full.

What is removed, once a day, from a finished session's copy:
- files that git has: tracked, and with exactly the same bytes as the session's branch (hashed here: "unchanged" in
  git status also covers files whose bytes differ through a filter, line endings or an equal size and time);
- caches that running again makes anew without a network (REMADE), where git ignores them.
What stays: the branch, the session's records and results, .snaplab/ (plan, knowledge), every other file git does not
have (.env, build output, node_modules, anything ignored), and every link. Nothing behind a link is touched.

A copy is left alone as a whole when the session is running, waiting for an answer, recent (config "workspace_tidy"),
or when git reports anything that is not committed, or anything here cannot be told for certain (examine()).

The files come back from the branch by themselves before the session's next turn, or before one of its files is read
(ensure()). Git's index marks the missing files skip-worktree, so a commit made meanwhile never records them as
deleted. The record of a tidied copy is data/sessions/<sid>.copy.json, written before the first file goes.

The worker's copy is cleared by the worker itself during a later turn (remote_worker.tidy_jobs): only when every file
in it that could have been sent home is at home with the same content.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import shutil
import stat
import threading
import time
from pathlib import Path

from . import gitops
from .gitops import long_path
from .store import now_iso

# days: how long after its last turn a finished copy stays whole; keep: this many newest copies of each project stay
# whole whatever their age; review_days: the same as days for work you have not marked reviewed yet; low_free_gb: with
# less than this free on the projects' drive, finished copies go oldest first without waiting for those days (0: never).
DEFAULTS = {"enabled": True, "days": 3, "keep": 2, "review_days": 14, "low_free_gb": 20}
FINISHED = ("done", "idle", "failed", "stopped")
# Folders that running again makes anew, also on a PC without internet. Removed only where git ignores them.
REMADE = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
# What the worker never sends home (remote_worker.CACHES).
CACHES = {"node_modules", ".venv", "venv", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
NOTE = "WHERE-ARE-MY-FILES.txt"
START_DELAY_S = 600          # not while SnapLab has just started (an update may still go back to the old version)
WORKER_JOBS = 10             # how many finished jobs one turn asks the worker to clear
WORKER_SEEDS = 4             # the newest jobs of a project: the worker copies files from them (remote.seed_sessions)
ROOM = 1_000_000_000         # bytes that must stay free after a copy is made
LOW_AGE_DAYS = 1 / 24        # on a disk that is nearly full a copy still stays whole for an hour after its turn
LOW_EVERY_S = 6 * 3600       # how often a nearly full disk is looked at again
PACK_LOOSE = 500_000_000     # bytes of loose git objects in a project from which they are packed


def _link(info) -> bool:
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & 0x400)


def size_text(n: float) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e8 else f"{n / 1e6:.0f} MB"


def need_room(path: Path, size: int, what: str) -> None:
    """Say so in plain words before a copy is started that the disk cannot hold (it would stop half way)."""
    here = Path(path)
    while not here.exists() and here != here.parent:
        here = here.parent
    free = shutil.disk_usage(here).free
    if free < size + ROOM:
        raise ValueError(f"not enough disk space {what}: it needs about {size_text(size + ROOM)}, and "
                         f"{size_text(free)} is free on {here.anchor or here}. Free some space and try again")


class _Folders:
    """Whether the folders on the way to a file are real folders (no symlink or junction), each looked at once."""

    def __init__(self, root: Path):
        self.root, self.known = str(root), {"": True}

    def real(self, rel: str) -> bool:
        if rel not in self.known:
            parent = rel.rpartition("/")[0]
            ok = self.real(parent)
            if ok:
                try:
                    info = os.lstat(long_path(os.path.join(self.root, *rel.split("/"))))
                    ok = stat.S_ISDIR(info.st_mode) and not _link(info)
                except OSError:
                    ok = False
            self.known[rel] = ok
        return self.known[rel]


def holds_git(path: str) -> bool:
    """Whether a git repository is anywhere in the folder (e.g. `pip install -e git+...`), or it cannot be told."""
    failed = []
    for _, dirs, files in os.walk(path, onerror=failed.append):
        if ".git" in dirs or ".git" in files or {"objects", "refs"} <= set(dirs) and "HEAD" in files:
            return True
    return bool(failed)


def remove_folder(path: str) -> int:
    """Remove a real folder and the files in it. Links stay, and with them the folders they are in."""
    freed = 0
    try:
        entries = list(os.scandir(path))
    except OSError:
        return 0
    for e in entries:
        try:
            info = os.lstat(e.path)
            if _link(info):
                continue
            if stat.S_ISDIR(info.st_mode):
                freed += remove_folder(e.path)
            else:
                _unlink(e.path, info)
                freed += info.st_size
        except OSError:
            continue
    try:
        os.rmdir(path)
    except OSError:
        pass
    return freed


def _unlink(path: str, info) -> None:
    try:
        os.unlink(path)
    except PermissionError:
        if os.name != "nt" or info.st_mode & stat.S_IWRITE:
            raise
        os.chmod(path, stat.S_IWRITE)
        os.unlink(path)


class WorkspaceTidy:
    def __init__(self, app):
        self.app = app
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self._started = time.monotonic()
        self._home: dict[tuple, dict | None] = {}
        self._low_at: float | None = None
        self._worker: threading.Thread | None = None
        self.stop = threading.Event()

    # ------------------------------------------------------------ settings and records

    def settings(self) -> dict:
        given = self.app.cfg.get("workspace_tidy")
        c = {**DEFAULTS, **(given if isinstance(given, dict) else {})}
        for k in ("days", "keep", "review_days", "low_free_gb"):
            try:
                c[k] = max(0, float(c[k]))
            except (TypeError, ValueError):
                c[k] = DEFAULTS[k]
        return c

    def _path(self, sid: str) -> Path:
        if not re.fullmatch(r"s-[0-9a-f]{8}", sid or ""):
            raise ValueError("bad session id")
        return self.app.store.path("sessions", f"{sid}.copy.json")

    def record(self, sid: str) -> dict | None:
        try:
            got = self.app.store.read_json(self._path(sid), None)
        except ValueError:
            return None
        return got if isinstance(got, dict) and "restored" not in got else None

    def _restored(self, sid: str) -> dict:
        """{"restored": when} for a copy whose files were brought back."""
        try:
            got = self.app.store.read_json(self._path(sid), None)
        except ValueError:
            return {}
        return {"ended": got["restored"]} if isinstance(got, dict) and got.get("restored") else {}

    @contextlib.contextmanager
    def lock(self, sid: str):
        """One at a time for each copy, also across processes: `snaplab.py workspaces --restore` runs beside SnapLab."""
        with self._guard:
            mine = self._locks.setdefault(sid, threading.Lock())
        with mine, open(self._path(sid).with_suffix(".lock"), "ab") as f:
            f.seek(0)
            if os.name == "nt":
                import msvcrt
                while True:
                    try:
                        msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                        break
                    except OSError:
                        time.sleep(0.1)
                try:
                    yield
                finally:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX)           # ends when the file is closed
                yield

    # ------------------------------------------------------------ which copies

    @staticmethod
    def _age_days(s: dict, now: dt.datetime) -> float | None:
        try:
            return (now - dt.datetime.fromisoformat(s.get("ended") or s.get("updated"))).total_seconds() / 86400
        except (TypeError, ValueError):
            return None

    def _in_use(self, sid: str) -> bool:
        """The session's turn is running, its live browser is open, or a server is registered from its folder."""
        sessions = getattr(self.app, "sessions", None)
        if sessions is not None and sid in sessions.controls:
            return True
        browsers = getattr(self.app, "browsers", None)
        if browsers is not None and browsers.peek(sid) is not None:
            return True
        servers = [self.app.cfg.get("mcp_servers"), self.app.store.read_json("mcp_servers.json", {})]
        return sid in json.dumps(servers, default=str)

    def why_not_yet(self, s: dict, rank: int, now: dt.datetime, low: bool = False) -> str:
        """'' when the session's state lets its copy be tidied. rank: 0 for the project's newest copy. low: the disk is
        nearly full."""
        c = self.settings()
        status = s.get("status")
        if status not in (*FINISHED, "review"):
            return "not finished"
        if s.get("stopping") or self._in_use(s["id"]):
            return "in use"
        if not low and rank < c["keep"]:
            return "one of the newest copies"
        age = self._age_days(s, now)
        if age is None:
            return "no end time"
        back = self._age_days(self._restored(s["id"]), now)
        if back is not None and back < (LOW_AGE_DAYS if low else c["days"]):
            return "brought back a short time ago"
        if age < (LOW_AGE_DAYS if low else c["review_days"] if status == "review" else c["days"]):
            return "recent"
        return ""

    def sessions(self, now: dt.datetime | None = None, low: bool = False) -> list[tuple[dict, Path, str]]:
        """Every session with its own copy still whole: (session, project folder, why it stays; '' = examine it)."""
        now = now or dt.datetime.now().astimezone()
        out = []
        for p in self.app.store.projects():
            if not p.get("slug"):
                continue
            project = Path(self.app.cfg["projects_dir"]) / p["slug"]
            ss = [s for s in self.app.store.sessions(p["id"]) if s.get("worktree") and s.get("branch")]
            ss.sort(key=lambda s: str(s.get("ended") or s.get("updated") or s.get("created") or ""), reverse=True)
            for rank, s in enumerate(ss):
                rec = self.record(s["id"])
                if rec is None or not rec.get("done"):       # not done: SnapLab ended in the middle of it
                    out.append((s, project, self.why_not_yet(s, rank, now, low)))
        return out

    # ------------------------------------------------------------ one copy

    def examine(self, s: dict, project: Path) -> tuple[str, dict]:
        """(why the copy must stay whole, or ''; what would go: {"files": {path: (size, mtime)}, "caches", "bytes"}).
        Reads only: git is told not to refresh its index."""
        sid, branch = s["id"], s["branch"]
        folder = Path(s["worktree"])
        try:
            if os.path.normcase(os.path.realpath(folder)) != os.path.normcase(
                    os.path.join(os.path.realpath(project), ".worktrees", sid)):
                return "not the session's own folder", {}
            if any(_link(os.lstat(x)) for x in (folder.parent, folder)):
                return "the folder is a link", {}
            if not (folder / ".git").is_file():
                return "not a git worktree", {}
        except OSError:
            return "no folder", {}
        git = lambda *a: gitops.run_ro(folder, *a)  # noqa: E731
        ref = git("symbolic-ref", "-q", "HEAD")
        if ref.returncode or ref.stdout.strip() != f"refs/heads/{branch}" or branch != f"snaplab/{sid}":
            return "another branch is checked out", {}
        private = git("rev-parse", "--path-format=absolute", "--git-dir")
        if private.returncode:
            return "git could not read it", {}
        for name in ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_LOG", "rebase-merge", "rebase-apply",
                     "index.lock", "locked"):
            if os.path.lexists(os.path.join(private.stdout.strip(), name)):
                return "git is in the middle of something", {}
        listed, tags = git("ls-files", "-s", "-z"), git("ls-files", "-v", "-z")
        if listed.returncode or tags.returncode:
            return "git could not read it", {}
        if any(r and not r.startswith("H ") for r in tags.stdout.split("\0")):
            return "git was told to overlook some files", {}       # skip-worktree, assume-unchanged, conflicts
        blobs, files, ids = set(), {}, {}
        folders = _Folders(folder)
        for r in listed.stdout.split("\0"):
            meta, _, path = r.partition("\t")
            if not path:
                continue
            mode, blob, stage = meta.split()
            if mode == "160000" or stage != "0":
                return "it holds another repository", {}           # only the link to it is in git, not its files
            blobs.add(blob)
            if mode == "120000":
                continue                                           # links stay where they are
            if not folders.real(path.rpartition("/")[0]):
                return "files are behind a link", {}
            try:
                info = os.lstat(long_path(folder / path))
            except OSError:
                return "changes that are not committed", {}
            if _link(info):
                continue
            files[path], ids[path] = (info.st_size, info.st_mtime_ns), blob
        state = git("status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignored=matching", "--no-renames")
        if state.returncode or state.stderr.strip():
            return "git could not read it", {}
        caches = []
        for r in state.stdout.split("\0"):
            if not r:
                continue
            path = r[3:].rstrip("/")
            if r[:2] != "!!":
                return "changes that are not committed", {}
            if path.rpartition("/")[2] in REMADE and folders.real(path) and not holds_git(long_path(folder / path)):
                caches.append(path)
        if not files:
            return "nothing to remove", {}
        if not gitops.has_objects(folder, blobs):
            return "git does not have every file", {}
        raw = gitops.raw_ids(folder, list(files))
        files = {path: was for path, was in files.items() if raw.get(path) == ids[path]}
        if not files:
            return "nothing to remove", {}
        return "", {"files": files, "caches": caches, "bytes": sum(v[0] for v in files.values())}

    def tidy(self, s: dict, project: Path) -> tuple[str, int]:
        """Give back one copy's space. Returns (why it stayed whole or '', bytes)."""
        sid = s["id"]
        self.ensure(sid)                    # only after SnapLab ended in the middle: whole again, then from the start
        with self.lock(sid):
            why, plan = self.examine(s, project)
            if why:
                return why, 0
            folder = Path(s["worktree"])
            sessions = self.app.sessions
            with sessions.lock:             # a turn that starts from here on waits in ensure() for this lock
                now = self.app.store.session(sid) or {}
                if self._in_use(sid) or any(now.get(k) != s.get(k) for k in ("status", "turns", "ended", "worktree")):
                    return "in use", 0
                rec = {"at": now_iso(), "commit": gitops.head(folder), "files": len(plan["files"]), "bytes": plan["bytes"]}
                self.app.store.write_json(self._path(sid), rec)
            note = folder / ".snaplab"
            if note.is_dir() and not _link(os.lstat(note)):
                (note / NOTE).write_text(
                    "SnapLab removed this finished session's project files to free disk space. They are all in git, on "
                    f"the branch {s['branch']}.\nThey come back by themselves when the session gets a new instruction. "
                    f"To bring them back now: python snaplab.py workspaces --restore {sid}\n", encoding="utf-8")
            if not gitops.mark_absent(folder, list(plan["files"]), True):
                gitops.mark_absent(folder, list(plan["files"]), False)
                self._path(sid).unlink(missing_ok=True)
                return "git could not read it", 0
            freed, folders, parents = 0, _Folders(folder), set()
            for path, was in plan["files"].items():
                try:
                    full = long_path(folder / path)
                    info = os.lstat(full)
                    if _link(info) or (info.st_size, info.st_mtime_ns) != was or not folders.real(path.rpartition("/")[0]):
                        continue            # changed since git looked at it
                    _unlink(full, info)
                    freed += info.st_size
                except OSError:
                    continue                # open in another program: it simply stays
                parent = path.rpartition("/")[0]
                while parent and parent not in parents:
                    parents.add(parent)
                    parent = parent.rpartition("/")[0]
            for path in plan["caches"]:
                if folders.real(path):
                    freed += remove_folder(long_path(folder / path))
            for parent in sorted(parents, key=len, reverse=True):
                try:
                    os.rmdir(long_path(folder / parent))
                except OSError:
                    pass                    # not empty
            self.app.store.write_json(self._path(sid), {**rec, "done": True})
            return "", freed

    def ensure(self, sid: str) -> bool:
        """Bring a tidied copy's files back from its branch. Files that are there are never overwritten. Raises
        ValueError with a plain reason when they cannot come back; the session then stays as it is."""
        if self.record(sid) is None:
            return False
        with self.lock(sid):
            rec = self.record(sid)
            if rec is None:
                return False
            s = self.app.store.session(sid) or {}
            project = self.app.store.project(s.get("project") or "") or {}
            if not s.get("worktree") or not project.get("slug"):
                raise ValueError("this session's files cannot be brought back: its project is gone")
            folder = Path(s["worktree"])
            if (folder / ".git").exists():             # only what is really missing: SnapLab may have ended half way
                size = gitops.blob_bytes(folder, [b for _, b in (gitops.missing_files(folder) or {}).values()])
            else:
                size = int(rec.get("bytes") or 0)
            if size:
                need_room(folder, size, "to bring this session's files back")
            why = gitops.restore_files(Path(self.app.cfg["projects_dir"]) / project["slug"], folder, s["branch"])
            if why:
                raise ValueError(f"this session's files could not be brought back from its branch {s['branch']}: {why}")
            if gitops.missing_files(folder) != {}:
                raise ValueError("this session's files did not all come back; try again")
            try:
                (folder / ".snaplab" / NOTE).unlink(missing_ok=True)
            except OSError:
                pass
            self.app.store.write_json(self._path(sid), {"restored": now_iso()})    # it stays whole for `days` again
            self.app.store.event("workspace.restored", actor="snaplab", where=sid, data={"files": rec.get("files")})
            return True

    # ------------------------------------------------------------ every day

    def is_due(self) -> bool:
        if not self.settings()["enabled"] or time.monotonic() - self._started < START_DELAY_S:
            return False
        if self._worker is not None and self._worker.is_alive():
            return False
        last = (self.app.store.read_json("workspace_tidy.json", {}) or {}).get("day")
        due = last != dt.date.today().isoformat() or (
            self.low() and (self._low_at is None or time.monotonic() - self._low_at >= LOW_EVERY_S))
        return due and gitops.available()

    def low(self) -> bool:
        """Whether the projects' drive is nearly full."""
        try:
            return shutil.disk_usage(self.app.cfg["projects_dir"]).free < self.settings()["low_free_gb"] * 1e9
        except OSError:
            return False

    def start(self) -> None:
        """run() in its own thread: the first time may take long, and other housekeeping must not wait for it."""
        def work():
            try:
                self.run()
            except Exception as e:  # noqa: BLE001
                self.app.log(f"workspace tidy: {e!r}")
        self._worker = threading.Thread(target=work, name="workspace-tidy", daemon=True)
        self._worker.start()

    def run(self) -> dict:
        """Tidy every copy that may be. What was done and why the others stay: data/workspace_tidy.json."""
        out = {"day": dt.date.today().isoformat(), "at": now_iso(), "tidied": [], "freed": 0, "kept": {}}
        self._tidy_all(self.sessions(), out)
        if self.low() and not self.stop.is_set():
            self._low_at = time.monotonic()
            early = [x for x in self.sessions(low=True) if not x[2]]
            early.sort(key=lambda x: str(x[0].get("ended") or x[0].get("updated") or ""))
            self._tidy_all(early, out, until_enough=True)
        if self.stop.is_set():
            return out
        out["packed"] = self.pack()
        self.app.store.write_json("workspace_tidy.json", out)
        if out["tidied"]:
            self.app.log(f"workspace tidy: {len(out['tidied'])} finished copies, {size_text(out['freed'])} freed")
            self.app.store.event("workspace.tidied", actor="snaplab", where="", data={"sessions": out["tidied"],
                                                                                       "bytes": out["freed"]})
        return out

    def pack(self) -> dict:
        """Pack the loose objects of projects that hold many bytes of them. A task that commits a large data file every
        day writes the whole file again each time, and git by itself packs only after some 6,700 objects: 17 versions
        of one 26 MB file took 170 MB loose and 10 MB packed. `repack -d` without -a removes only loose objects that
        are in a pack, so nothing leaves the repository. {project: loose bytes left}; what stays loose belongs to no
        branch, and is not tried again until as much again has come."""
        left = (self.app.store.read_json("workspace_tidy.json", {}) or {}).get("packed")
        left = dict(left) if isinstance(left, dict) else {}
        for p in self.app.store.projects():
            slug = p.get("slug")
            project = Path(self.app.cfg["projects_dir"]) / (slug or "")
            if self.stop.is_set():
                break
            try:
                if not slug or not gitops.is_repo(project) or any(
                        s.get("status") not in (*FINISHED, "review", "waiting") or self._in_use(s["id"])
                        for s in self.app.store.sessions(p["id"])):
                    continue
                loose = gitops.loose_bytes(project)
                if loose < PACK_LOOSE + int(left.get(slug) or 0) or shutil.disk_usage(project).free < loose + ROOM:
                    continue
                if gitops.pack_loose(project):
                    left[slug] = gitops.loose_bytes(project)
                    self.app.log(f"git objects of {slug} packed: {size_text(loose)} loose before, {size_text(left[slug])} now")
            except Exception as e:  # noqa: BLE001 - one project must not keep the others from being packed
                self.app.log(f"pack {slug}: {e!r}")
        return left

    def _tidy_all(self, rows, out: dict, until_enough: bool = False) -> None:
        for s, project, why in rows:
            if self.stop.is_set() or until_enough and not self.low():
                return
            freed = 0
            if not why:
                try:
                    why, freed = self.tidy(s, project)
                except Exception as e:  # noqa: BLE001 - one copy must not keep the others from being looked at
                    why = type(e).__name__
                    self.app.log(f"workspace tidy {s['id']}: {e!r}")
            if why:
                out["kept"][s["id"]] = why
            else:
                out["tidied"].append(s["id"])
                out["freed"] += freed
                out["kept"].pop(s["id"], None)

    def preview(self) -> list[dict]:
        """What run() would do, without changing anything."""
        rows = []
        for s, project, why in self.sessions(low=self.low()):
            plan = {}
            if not why and self.record(s["id"]):
                why = "begun, and finished next time"
            if not why:
                why, plan = self.examine(s, project)
            rows.append({"id": s["id"], "project": project.name, "status": s.get("status"), "ended": s.get("ended"),
                         "why": why, "bytes": plan.get("bytes", 0), "files": len(plan.get("files", ())),
                         "caches": plan.get("caches", [])})
        return rows

    # ------------------------------------------------------------ the worker's copies

    def worker_jobs(self, session: dict) -> list[dict]:
        """Finished jobs the worker may clear while it runs this session's turn: [{"sid", "files": {path: blob id}}].
        Only sessions whose copy here was tidied (so finished, committed and not recent), on the same worker."""
        if not self.settings()["enabled"]:
            return []
        from .harnesses.remote_worker import file_name
        where, out, seen = session.get("execution_backend"), [], {}
        ss = [s for s in self.app.store.sessions() if s.get("execution_backend") == where]
        ss.sort(key=lambda s: s.get("updated") or s.get("created") or "", reverse=True)
        for s in ss:
            n = seen[s.get("project")] = seen.get(s.get("project"), 0) + 1
            rec = self.record(s["id"])
            if n <= WORKER_SEEDS or s["id"] == session["id"] or not rec or not rec.get("done") or rec.get("worker") or self._in_use(s["id"]):
                continue
            files = self._home.get((s["id"], rec["at"]))
            if files is None:                          # hashed once, not at every turn until the worker has answered
                files = gitops.home_files(Path(s["worktree"]), s["branch"], CACHES)
                self._home[(s["id"], rec["at"])] = files
            if files is None:
                continue
            sendable = {}
            for path, blob in files.items():
                try:
                    sendable[file_name(path)] = blob
                except ValueError:
                    pass
            out.append({"sid": s["id"], "files": sendable})
            if len(out) >= WORKER_JOBS:
                break
        return out

    def worker_done(self, item: dict) -> None:
        """The worker's answer for one job: cleared, or why it kept it (asked again only after another turn)."""
        sid = str(item.get("sid") or "")
        if not self.record(sid):
            return
        with self.lock(sid):
            rec = self.record(sid)
            if rec is None:
                return
            kept = str(item.get("kept") or "")[:60]
            if kept == "busy":
                return
            self._home.pop((sid, rec.get("at")), None)
            rec["worker"] = {"at": now_iso(), **({"kept": kept} if kept else {"bytes": int(item.get("bytes") or 0)})}
            self.app.store.write_json(self._path(sid), rec)
