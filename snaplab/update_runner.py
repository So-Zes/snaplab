"""Applies one SnapLab update, checks that the new version starts, and goes back to the old version when it does not.

The running SnapLab (snaplab/updater.py) prepares a plan (data/updates/plan.json), copies this file to
data/updates/runner.py and starts that copy as its own process, outside whatever runs SnapLab (the systemd service, the
LaunchAgent, the Windows sign-in entry), so stopping SnapLab does not stop the update. It uses the standard library only,
so the copy keeps working while git changes the app folder under it.

Steps (each one is written to data/updates/progress.json and data/logs/update.log):
1. stop:     the old SnapLab stops (data/stop, the same request as `snaplab.py stop`); a process that stays is ended
2. switch:   git moves the app folder to the release (a fast-forward of main, or a checkout of the tag)
3. packages: when requirements.txt changed, pip installs it into the same Python environment
4. start:    the new version starts the way the service starts SnapLab, held (deploy.py), so it leaves the data alone
5. check:    /healthz answers with the new version, and still does a few seconds later
6. release:  the hold ends; the new version writes cut-off replies again and tells cut-off SnapCode sessions to go on
A failure after step 2 goes back: the old commit, the old packages, start, check, release (rollback).
7. worker:   when the SnapCode workspace needs the new version's setup, it runs in the background afterwards
The outcome is data/updates/result.json, which SnapLab reads and shows (Settings > Updates, a card, a notification).

The shared helpers (versions, repository addresses, git) are imported by snaplab/updater.py too.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

NO_WINDOW = 0x08000000
NEW_GROUP = 0x00000200
BREAKAWAY = 0x01000000
VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)$")
# Git must never wait for a password or open a sign-in window (Git Credential Manager on Windows): the official
# repository is public, so a prompt would only mean that the address is wrong.
GIT_ENV = {"GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never", "GIT_ASKPASS": "", "SSH_ASKPASS": "",
           "GIT_SSH_COMMAND": "ssh -oBatchMode=yes", "LC_ALL": "C"}


# ------------------------------------------------------------------ versions and addresses

def parse_version(text) -> tuple[int, int, int] | None:
    """'v1.3.0' or '1.3.0' -> (1, 3, 0). Pre-releases ('1.3.0-rc1') and anything else -> None."""
    m = VERSION_RE.match(str(text or "").strip())
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else None


def newer(candidate, current) -> bool:
    a, b = parse_version(candidate), parse_version(current)
    return bool(a and b and a > b)


def repo_key(url: str) -> str:
    """One spelling for one repository: https://github.com/So-Zes/snaplab(.git), git@github.com:So-Zes/snaplab.git and
    ssh://git@github.com/So-Zes/snaplab -> 'github.com/so-zes/snaplab'. A local folder (a test) -> its resolved path."""
    u = str(url or "").strip()
    if not u:
        return ""
    m = re.match(r"^(?:[a-z+]+://)?(?:[^@/]+@)?([A-Za-z0-9.-]+\.[A-Za-z]{2,})(?::\d+)?[:/]+(.+?)(?:\.git)?/*$", u)
    if m and not re.match(r"^[A-Za-z]:[\\/]", u):
        return (m.group(1) + "/" + m.group(2)).lower()
    path = u[len("file://"):] if u.startswith("file://") else u
    try:
        return os.path.normcase(str(Path(path).resolve()))
    except OSError:
        return os.path.normcase(path)


def same_repo(a: str, b: str) -> bool:
    return bool(repo_key(a)) and repo_key(a) == repo_key(b)


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


# ------------------------------------------------------------------ git

def find_git() -> str | None:
    found = shutil.which("git")
    if found:
        return found
    if os.name == "nt":
        for base in (os.environ.get("ProgramFiles"), os.environ.get("ProgramW6432"), os.environ.get("LOCALAPPDATA")):
            for rel in (("Git", "cmd", "git.exe"), ("Programs", "Git", "cmd", "git.exe")):
                if base and (Path(base).joinpath(*rel)).is_file():
                    return str(Path(base).joinpath(*rel))
    return None


def git(root, *args, exe: str | None = None, timeout: float = 120) -> subprocess.CompletedProcess:
    """git -C root args..., text output, never a window or a prompt. Raises OSError when git is missing."""
    exe = exe or find_git()
    if not exe:
        raise OSError("git was not found")
    env = {**os.environ, **GIT_ENV}
    return subprocess.run([exe, "-c", "credential.helper=", "-c", "core.askPass=", "-c", "advice.detachedHead=false",
                           "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
                          timeout=timeout, env=env, stdin=subprocess.DEVNULL,
                          creationflags=NO_WINDOW if os.name == "nt" else 0)


def git_out(root, *args, exe=None, timeout: float = 120) -> str:
    p = git(root, *args, exe=exe, timeout=timeout)
    if p.returncode != 0:
        raise RuntimeError(tail(p.stderr or p.stdout) or f"git {args[0]} failed")
    return p.stdout.strip()


def tail(text: str, n: int = 400) -> str:
    lines = [x.strip() for x in str(text or "").strip().splitlines() if x.strip()]
    return " | ".join(lines[-3:])[-n:]


def version_at(root, commit: str, exe=None) -> str | None:
    """The VERSION written in snaplab/__init__.py at that commit."""
    try:
        text = git_out(root, "show", f"{commit}:snaplab/__init__.py", exe=exe)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'^VERSION\s*=\s*["\']([^"\']+)["\']', text, re.M)
    return m.group(1) if m else None


# ------------------------------------------------------------------ processes

def alive(pid) -> bool:
    try:
        pid = int(pid)
    except (TypeError, ValueError):
        return False
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes
        k = ctypes.windll.kernel32
        h = k.OpenProcess(0x00100000 | 0x1000, False, pid)        # SYNCHRONIZE | PROCESS_QUERY_LIMITED_INFORMATION
        if not h:
            return False
        try:
            return k.WaitForSingleObject(h, 0) == 0x102              # WAIT_TIMEOUT: still running
        finally:
            k.CloseHandle(h)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:                                                          # a finished child of ours that nobody waited for
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == 0
    except ChildProcessError:
        return True


def end_process(pid) -> None:
    """End one process. Not its tree: on Windows this runner is a child of the SnapLab that started it, and
    `taskkill /T` would end the runner too. The MCP servers SnapLab started end when their input closes."""
    if not alive(pid) or int(pid) == os.getpid():
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(int(pid)), "/F"], capture_output=True, creationflags=NO_WINDOW)
        for _ in range(50):
            if not alive(pid):
                return
            time.sleep(0.1)
        return
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.kill(int(pid), sig)
        except OSError:
            return
        for _ in range(50):
            if not alive(pid):
                return
            time.sleep(0.1)


def health(url: str, timeout: float = 3) -> dict | None:
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            data = json.loads(r.read(4096))
            return data if isinstance(data, dict) else None
    except Exception:  # noqa: BLE001 - not answering is the answer
        return None


# ------------------------------------------------------------------ the update

class Runner:
    """One update. `plan` is the dict snaplab/updater.py wrote; the hooks are for tests."""

    def __init__(self, plan: dict, *, sleep=time.sleep, clock=time.time):
        self.plan = plan
        self.root = Path(plan["root"])
        self.data = Path(plan["data_dir"])
        self.dir = self.data / "updates"
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.data / "logs").mkdir(parents=True, exist_ok=True)
        self.log_path = self.data / "logs" / "update.log"
        self.sleep, self.clock = sleep, clock
        self.began = time.time()
        self.exe = plan.get("git") or find_git()
        self.child = None                    # the server process this runner started (respawn)
        self.restarted = False               # a version was started by this runner
        self.result: dict = {"id": plan["id"], "ok": False, "from": plan["from"]["version"], "to": plan["to"]["version"],
                             "now": plan["from"]["version"], "by": plan.get("by") or "", "started": now_iso(),
                             "reason": None, "detail": "", "rolled_back": False, "worker": None}

    # ---- records
    def log(self, line: str) -> None:
        try:
            with open(self.log_path, "a", encoding="utf-8") as f:
                f.write(f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} [{self.plan['id']}] {line}\n")
        except OSError:
            pass

    def step(self, name: str, **extra) -> None:
        self.log("step " + name)
        write_json(self.dir / "progress.json", {"id": self.plan["id"], "step": name, "from": self.plan["from"]["version"],
                                                "to": self.plan["to"]["version"], "at": now_iso(), "pid": os.getpid(), **extra})

    def finish(self) -> dict:
        self.result["finished"] = now_iso()
        write_json(self.dir / "result.json", self.result)
        try:
            (self.dir / "progress.json").unlink()
        except OSError:
            pass
        self.log("result " + json.dumps({k: self.result[k] for k in ("ok", "now", "reason", "rolled_back")}))
        return self.result

    # ---- the deploy hold (deploy.py)
    def hold(self, on: bool) -> None:
        write_json(self.data / "deploy.json", {"hold": on, "resume": True, "written": self.clock(), "by": "updater"})

    # ---- git
    def head(self) -> str:
        return git_out(self.root, "rev-parse", "HEAD", exe=self.exe)

    def switch(self) -> None:
        to = self.plan["to"]
        if to.get("ff") and self.plan["from"].get("branch"):
            out = git(self.root, "merge", "--ff-only", "--quiet", to["commit"], exe=self.exe, timeout=300)
        else:
            out = git(self.root, "checkout", "--quiet", "--detach", to["commit"], exe=self.exe, timeout=300)
        if out.returncode != 0 or self.head() != to["commit"]:
            raise Failure("switch_failed", tail(out.stderr or out.stdout))

    def switch_back(self) -> None:
        frm, to = self.plan["from"], self.plan["to"]
        if self.head() == frm["commit"]:
            return
        branch = frm.get("branch")
        if branch and to.get("ff"):
            out = git(self.root, "reset", "--keep", frm["commit"], exe=self.exe, timeout=300)
        elif branch:
            out = git(self.root, "checkout", "--quiet", branch, exe=self.exe, timeout=300)
        else:
            out = git(self.root, "checkout", "--quiet", "--detach", frm["commit"], exe=self.exe, timeout=300)
        if out.returncode != 0 or self.head() != frm["commit"]:
            raise Failure("rollback_failed", tail(out.stderr or out.stdout))

    # ---- packages
    def python(self) -> str:
        py = self.plan.get("python") or sys.executable
        if py.lower().endswith("pythonw.exe") and Path(py[:-len("pythonw.exe")] + "python.exe").is_file():
            py = py[:-len("pythonw.exe")] + "python.exe"
        return py

    def packages(self) -> None:
        if not self.plan.get("requirements_changed"):
            return
        self.step("packages")
        # The new version's tools/pip_install.py (1.3.3 and later) first gets ready what pip cannot fetch ready-made
        # here: OpenSSL for cryptography on an Intel Mac, which can take 20 minutes on an older Mac.
        helper = self.root / "tools" / "pip_install.py"
        pip = [self.python(), str(helper)] if helper.is_file() else [self.python(), "-m", "pip", "install"]
        for name, needed in (("requirements.txt", True), ("requirements-optional.txt", False)):
            if not (self.root / name).is_file():
                continue
            out = run([*pip, "--disable-pip-version-check", "-r", name], cwd=self.root,
                      timeout=3600 if helper.is_file() else 1800)
            self.log(f"pip {name}: exit {out.returncode} {tail(out.stdout + out.stderr)}")
            if out.returncode != 0 and needed:
                raise Failure("packages_failed", tail(out.stdout + out.stderr))

    # ---- stop and start, the way the service does it
    def answers(self, version: str | None = None, timeout: float = 1.5) -> bool:
        # A short wait: on Windows a refused connection to 127.0.0.1 takes the whole timeout (2 s with 3).
        h = health(self.plan["health"]["url"], timeout)
        if not h or h.get("app") != "snaplab":
            return False
        want = self.plan["health"].get("instance")
        if want and h.get("instance") != want:
            return False
        return version is None or h.get("version") == version

    def server_pid(self):
        """The SnapLab process to stop: the one that asked for this update, or one this update started (the new
        version wrote server.json after the runner began, or it is the runner's own child). An older server.json
        could name a process that has nothing to do with SnapLab any more, so it is never used to end one."""
        if self.child is not None and self.child.poll() is None:
            return self.child.pid
        f = self.data / "server.json"
        try:
            if f.stat().st_mtime >= self.began - 1:
                return json.loads(f.read_text(encoding="utf-8")).get("pid")
        except (OSError, ValueError, AttributeError):
            pass
        old = self.plan.get("server_pid")
        return old if old and not self.restarted else None

    def stop(self) -> None:
        r = self.plan["restart"]
        pid = self.server_pid()
        up = self.answers(timeout=3)
        if up or (pid and alive(pid)):
            (self.data / "stop").write_text("stop", encoding="utf-8")
            end = self.clock() + float(self.plan["health"].get("stop_timeout_s") or 60)
            while up and self.clock() < end:
                self.sleep(0.5)
                up = self.answers()
        if up:
            self.log("the server did not stop by itself; ending it")
            if r["method"] == "systemd":
                run(["systemctl", "--user", "stop", r["unit"]], timeout=120)
            elif pid:
                end_process(pid)
        # Python may wait for a thread (a reply in a long model call) after the server closed its port. Give it the
        # same 15 s as `snaplab.py up` does, then end it, so it neither writes after the new version started nor keeps
        # files of the Python environment open while pip replaces them (Windows).
        end = self.clock() + 20
        while pid and alive(pid) and self.clock() < end:
            self.sleep(0.5)
        if pid and alive(pid):
            self.log(f"process {pid} is still there; ending it")
            if r["method"] == "systemd":
                run(["systemctl", "--user", "stop", r["unit"]], timeout=120)
            end_process(pid)
        try:
            (self.data / "stop").unlink()
        except OSError:
            pass
        if self.answers():
            raise Failure("stop_failed", "SnapLab kept answering after it was asked to stop")

    def start(self) -> None:
        r = self.plan["restart"]
        method = r["method"]
        self.restarted = True                        # from here on the old server's pid means nothing
        self.log(f"starting with {method}")
        if method == "systemd":
            out = run(["systemctl", "--user", "restart", r["unit"]], timeout=120)
        elif method == "launchd":
            out = run(["launchctl", "kickstart", "-k", f"gui/{r['uid']}/{r['label']}"], timeout=120)
        elif method == "task":
            out = run(["schtasks", "/Run", "/TN", r["task"]], timeout=120)
        else:
            out = None
            self.child = spawn(r["argv"], cwd=r.get("cwd") or str(self.root), log=self.data / "logs" / "update-start.log")
        if out is not None and out.returncode != 0:
            self.log(f"{method} start: exit {out.returncode} {tail(out.stdout + out.stderr)}")

    def wait_started(self, version: str) -> bool:
        h = self.plan["health"]
        end = self.clock() + float(h.get("start_timeout_s") or 240)
        while self.clock() < end:
            if self.child is not None and self.child.poll() is not None:
                self.log(f"the new process ended with exit code {self.child.returncode}")
                return False
            if self.answers(version, timeout=3):
                # still there a little later: a version that answers once and then falls over has not started
                self.sleep(float(h.get("stable_s", 8)))
                if self.answers(version, timeout=3):
                    return True
            self.sleep(1)
        return False

    # ---- the whole update
    def run(self) -> dict:
        plan = self.plan
        to, frm = plan["to"], plan["from"]
        self.log(f"update {frm['version']} -> {to['version']} ({to['tag']} {to['commit'][:12]}) by {plan.get('by')}, "
                 f"restart {plan['restart']['method']}")
        switched = False
        try:
            self.step("stop")
            self.stop()
            self.step("switch")
            self.switch()
            switched = True
            self.packages()
            self.step("start")
            self.hold(True)
            self.start()
            self.step("check")
            if not self.wait_started(to["version"]):
                raise Failure("not_started", "")
            self.hold(False)
            self.result.update(ok=True, now=to["version"])
            self.log(f"{to['version']} started")
        except Failure as e:
            self.result.update(reason=e.code, detail=e.detail)
            self.log(f"failed: {e.code} {e.detail}")
            self.back(switched)
        except Exception as e:  # noqa: BLE001 - whatever happened, try to leave the old version running
            self.result.update(reason="error", detail=repr(e)[:300])
            self.log(f"failed: {e!r}")
            self.back(switched)
        needs = self.worker_needed() if self.result["ok"] else None
        if needs:
            self.result["worker"] = "running"
        self.finish()
        if needs:
            self.refresh_worker(needs)
            self.finish()
        return self.result

    def back(self, switched: bool) -> None:
        """Go back to the version that ran before, and start it again."""
        frm = self.plan["from"]
        self.step("rollback")
        try:
            if self.child is not None and self.child.poll() is None:
                end_process(self.child.pid)
            self.stop()
            if switched:
                self.switch_back()
                if self.plan.get("requirements_changed"):
                    try:
                        self.packages()
                    except Failure as e:
                        self.log(f"old packages: {e.detail}")
                self.result["rolled_back"] = True
            self.hold(True)
            self.start()
            if self.wait_started(frm["version"]):
                self.hold(False)
                self.result["now"] = frm["version"]
                self.log(f"{frm['version']} runs again")
            else:
                self.hold(False)
                self.result.update(now=None, down=True)
                self.log(f"{frm['version']} did not start again either")
        except Failure as e:
            self.hold(False)
            self.result.update(now=None, down=True, rollback_error=e.code, rollback_detail=e.detail)
            self.log(f"going back failed: {e.code} {e.detail}")
        except Exception as e:  # noqa: BLE001
            self.hold(False)
            self.result.update(now=None, down=True, rollback_error="error", rollback_detail=repr(e)[:300])
            self.log(f"going back failed: {e!r}")

    # ---- the SnapCode workspace
    def worker_needed(self) -> dict | None:
        w = self.plan.get("worker") or {}
        kind = w.get("kind")
        if kind == "wsl":
            # The same test SnapLab uses for "the workspace needs a new setup" (harnesses/wsl.py ready(): the version in
            # ready.json is the digest of the files the workspace runs), asked of the new version's code.
            code = ("import json,sys; sys.path.insert(0, sys.argv[1]); from snaplab.harnesses import wsl; "
                    "d = wsl.directory(); r = d / 'ready.json'; "
                    "rec = json.loads(r.read_text(encoding='utf-8')) if r.is_file() else None; "
                    "print(json.dumps({'setup': (d / 'setup-result.json').is_file(), "
                    "'stale': bool(rec) and rec.get('version') != wsl.version()}))")
            out = run([self.python(), "-c", code, str(self.root)], cwd=self.root, timeout=120)
            try:
                state = json.loads(out.stdout.strip().splitlines()[-1])
            except (ValueError, IndexError):
                self.log(f"workspace check: {tail(out.stdout + out.stderr)}")
                return None
            return {"kind": "wsl"} if state.get("setup") and state.get("stale") else None
        if kind in ("linux", "mac") and w.get("changed") and Path(w.get("ready") or "").is_file():
            return {"kind": kind, "identity_pub": w.get("identity_pub")}
        return None

    def refresh_worker(self, needs: dict) -> None:
        self.step("worker")
        kind = needs["kind"]
        if kind == "wsl":
            cmd = [self.python(), "-u", str(self.root / "tools" / "setup_wsl.py"), "--resume"]
        elif kind == "mac":
            cmd = ["sh", str(self.root / "tools" / "setup_mac_worker.sh")]
        else:
            if run(["sudo", "-n", "true"], timeout=30).returncode != 0:
                # The Linux workspace's setup needs the administrator password, which SnapLab never has.
                self.result.update(worker="needs_you", worker_command="SNAPLAB_WORKER=yes sh ~/.snaplab/app/install.sh")
                self.log("the workspace needs its new setup; it asks for sudo, so the user runs it")
                return
            cmd = ["sudo", "-n", "sh", str(self.root / "tools" / "setup_linux_worker.sh"), str(needs.get("identity_pub"))]
        out = run(cmd, cwd=self.root, timeout=5400)
        self.log(f"workspace setup: exit {out.returncode} {tail(out.stdout + out.stderr)}")
        self.result["worker"] = "done" if out.returncode == 0 else "failed"
        if out.returncode != 0:
            self.result["worker_detail"] = tail(out.stdout + out.stderr)


class Failure(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(code)
        self.code, self.detail = code, detail or ""


def run(cmd, cwd=None, timeout: float | None = 600) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=timeout, stdin=subprocess.DEVNULL, env={**os.environ, **GIT_ENV},
                              creationflags=NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError) as e:
        return subprocess.CompletedProcess(cmd, 127, "", repr(e))


def spawn(argv, cwd=None, log: Path | None = None) -> subprocess.Popen:
    """Start a process that outlives this one (the restarted server)."""
    out = open(log, "ab") if log else subprocess.DEVNULL
    kw = {"cwd": cwd, "stdin": subprocess.DEVNULL, "stdout": out, "stderr": out}
    try:
        if os.name == "nt":
            try:
                return subprocess.Popen(argv, creationflags=NO_WINDOW | NEW_GROUP | BREAKAWAY, **kw)
            except OSError:              # a job that does not allow breaking away
                return subprocess.Popen(argv, creationflags=NO_WINDOW | NEW_GROUP, **kw)
        return subprocess.Popen(argv, start_new_session=True, **kw)
    finally:
        if log:
            out.close()


LOCK_STALE_S = 4 * 3600          # a runner never takes this long (the workspace setup is the longest part)


def lock_owner(lock: Path) -> int | None:
    """The pid of the runner that holds data/updates/runner.lock, or None. A lock left by a runner that ended without
    cleaning up (the PC was switched off) is not held, even when Windows has given its pid to another process."""
    try:
        if time.time() - lock.stat().st_mtime > LOCK_STALE_S:
            return None
        pid = int(lock.read_text(encoding="utf-8").strip() or 0)
    except (OSError, ValueError):
        return None
    return pid if pid and alive(pid) else None


def write_json(path: Path, data) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else ""


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print("usage: runner.py <plan.json>")
        return 2
    plan = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    lock = Path(plan["data_dir"]) / "updates" / "runner.lock"
    try:
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        if lock_owner(lock):
            return 3                      # another update is running
        lock.unlink(missing_ok=True)
        fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    os.write(fd, str(os.getpid()).encode())
    os.close(fd)
    try:
        result = Runner(plan).run()
    finally:
        lock.unlink(missing_ok=True)
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(main())
