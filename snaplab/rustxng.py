"""RustXNG that an earlier SnapLab downloaded: kept working, no longer installed (2026-12-01).

RustXNG (a Rust rewrite of SearXNG, AGPL-3.0) was SnapLab's last web search source from 1.1.0 (2026-11-21). Its source
disappeared in November 2026: the GitHub organisation github.com/RustXNG (before that sahenjp/RustXNG), its releases
and the release manifest answer 404, and a mirror notes "upstream repo removed". A new installation could not get it,
so SearXNG (searxng.py) replaced it. A copy already in ~/.snaplab/rustxng/<version>/ is kept as a backup on 127.0.0.1
(port 29483); nothing is downloaded any more. Its profile (full, standard, clean) follows the one chosen in
Settings > Web search. search.rustxng.enabled = false turns it off.

When it runs (1.3.2, So 2026-12-02: start RustXNG only while SearXNG cannot be used): while SearXNG is on, RustXNG
waits ("standby") and is not started with SnapLab. A search that finds SearXNG not ready starts it (wake), and the
next search that finds SearXNG ready again stops the one SnapLab started (rest). Without SearXNG (turned off, as in
So's own SnapLab) or with RustXNG chosen as the only source, it starts with SnapLab as before.
"""
from __future__ import annotations

import json
import os
import platform
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

VERSION = "v0.32.0"
PORT = 29483
# The release files an earlier SnapLab downloaded (from the release's release-manifest.json, checked 2026-11-21);
# kept only to find that copy on this computer.
ASSETS = {
    ("win32", "amd64"): ("rustxng-v0.32.0-x86_64-pc-windows-msvc.exe",
                         "58ee07c420f5d3787024210c1e2fedc8685b6593ae9d8cfadf56db632950eca1"),
    ("linux", "x86_64"): ("rustxng-v0.32.0-x86_64-unknown-linux-gnu",
                          "b19d2fbea16a1b182823edad000518391d435a1a9cca8d182ec61a6df38a484e"),
    ("linux", "aarch64"): ("rustxng-v0.32.0-aarch64-unknown-linux-gnu",
                           "e86adb048c99c8873513227eb8481b932e813082c579063a12b1f34cc82b5a26"),
    ("darwin", "arm64"): ("rustxng-v0.32.0-aarch64-apple-darwin",
                          "266dbf2ee7275ba5f6d847d636720d8d0d9e3399489c2388ef96ff28107feeb5"),
    ("darwin", "x86_64"): ("rustxng-v0.32.0-x86_64-apple-darwin",
                           "c354bed4b0ebcefca907e1119c5f30c63ce7d2a7b97f672cf19f2ad5a9003558"),
}
NO_WINDOW = 0x08000000
PROFILES = ("full", "standard", "clean")
FULL_ONLY = {"naver", "yahoo", "yahoo japan", "keenable", "fynd"}


def _machine() -> str:
    try:
        return platform.machine().lower()
    except Exception:  # noqa: BLE001 - platform reads the registry on Windows; never let that break Settings
        return (os.environ.get("PROCESSOR_ARCHITECTURE") or "").lower()


def asset() -> tuple[str, str] | None:
    machine = _machine()
    if sys.platform == "linux" and machine == "aarch64" and sys.maxsize <= 2 ** 32:
        # A 32-bit system on a 64-bit kernel (32-bit Raspberry Pi OS on a Pi 4 or 5): uname says aarch64, but the
        # 64-bit program would not find its libraries.
        return None
    return ASSETS.get((sys.platform, machine))


def home() -> Path:
    return Path(os.environ.get("SNAPLAB_RUSTXNG_HOME") or Path.home() / ".snaplab" / "rustxng")


def exe_path() -> Path | None:
    a = asset()
    return home() / VERSION / ("rustxng.exe" if sys.platform == "win32" else "rustxng") if a else None


def installed() -> bool:
    p = exe_path()
    return bool(p and p.is_file())


def running_profile(url: str) -> str | None:
    """The profile a running RustXNG uses, judged from its engines (its /config does not name the profile)."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url.rstrip("/") + "/config", timeout=5) as r:
            names = {str(e.get("name") or "").lower() for e in json.loads(r.read().decode("utf-8")).get("engines") or []
                     if e.get("enabled", True)}
    except (OSError, urllib.error.URLError, ValueError, AttributeError):
        return None
    return "full" if names & FULL_ONLY else "standard" if "mwmbl" in names else "clean"


def stop_on_port(port: str) -> None:
    """End the RustXNG that listens on this port (one SnapLab started, possibly with another profile)."""
    if os.name == "nt":
        script = ("Get-CimInstance Win32_Process -Filter \"Name='rustxng.exe'\" | Where-Object { $_.CommandLine -match "
                  f"'--port {int(port)}( |$)' }} | ForEach-Object {{ Stop-Process -Id $_.ProcessId -Force }}")
        subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                       timeout=60, creationflags=NO_WINDOW)
    else:
        subprocess.run(["pkill", "-f", f"rustxng.*--port {int(port)}"], capture_output=True, timeout=30)


def healthy(url: str, timeout: float = 2.0) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url.rstrip("/") + "/healthz", timeout=timeout) as r:
            return r.status == 200
    except (OSError, urllib.error.URLError, ValueError):
        return False


class RustXNG:
    """Start and report a RustXNG that is already on this computer, for one SnapLab."""

    def __init__(self, cfg: dict):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.url = str(self.cfg.get("url") or f"http://127.0.0.1:{PORT}").rstrip("/")
        self.enabled = self.cfg.get("enabled", True) is not False
        self.profile = self.cfg.get("profile") if self.cfg.get("profile") in PROFILES else "full"
        self.state = "absent"          # absent | standby | starting | ready | error | off
        self.error = ""
        self.ready = False
        self.lock = threading.Lock()
        self.started_here = False      # this SnapLab started the process (so it may stop it again)
        self.tried = 0.0               # when wake() last tried to start it

    def view(self) -> dict:
        return {"state": "off" if not self.enabled else self.state, "error": self.error, "version": VERSION,
                "supported": asset() is not None, "installed": installed(), "url": self.url, "profile": self.profile,
                "profiles": list(PROFILES)}

    def usable(self) -> bool:
        return self.enabled and self.ready

    # ------------------------------------------------------------------ start
    def start(self, wait_s: float = 20.0) -> bool:
        """Use a RustXNG that already answers on the URL, otherwise start the installed one. Never downloads."""
        if not self.enabled:
            self.state = "off"
            return False
        port = self.url.rsplit(":", 1)[-1].split("/")[0]
        if healthy(self.url):
            if running_profile(self.url) in (self.profile, None) or not installed():
                self.ready, self.state, self.error = True, "ready", ""
                return True
            stop_on_port(port)                       # running with another profile: start it again with this one
            end = time.time() + 15
            while healthy(self.url) and time.time() < end:
                time.sleep(0.3)
        exe = exe_path()
        if not exe or not exe.is_file():
            self.ready, self.state = False, "absent"
            return False
        self.state = "starting"
        log = open(home() / "rustxng.log", "ab")
        kw = {"creationflags": NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
        try:
            subprocess.Popen([str(exe), "--profile", self.profile, "--bind", "127.0.0.1", "--port", port],
                             cwd=str(exe.parent), stdin=subprocess.DEVNULL, stdout=log, stderr=log, close_fds=True, **kw)
            self.started_here = True
        except OSError as e:
            self.ready, self.state, self.error = False, "error", f"could not start: {e}"
            return False
        finally:
            log.close()
        end = time.time() + wait_s
        while time.time() < end:
            if healthy(self.url):
                self.ready, self.state, self.error = True, "ready", ""
                return True
            time.sleep(0.4)
        self.ready, self.state, self.error = False, "error", "started but did not answer; see ~/.snaplab/rustxng/rustxng.log"
        return False

    def set_profile(self, profile: str) -> None:
        if profile not in PROFILES:
            raise ValueError("Choose full, standard or clean.")
        self.profile = profile
        if installed() and self.state != "standby":          # a backup that waits is started later, with this profile
            self.state, self.error = "starting", ""
            self.start_in_background()

    def ensure_in_background(self, standby: bool = False) -> None:
        """At SnapLab's start: start a RustXNG that an earlier SnapLab downloaded, or with standby (SearXNG is on) only
        mark it as waiting. Nothing is downloaded."""
        if self.enabled and asset() is not None and installed():
            if standby and not healthy(self.url):
                self.state, self.error = "standby", ""
            else:
                self.start_in_background()

    def wake(self, every_s: float = 120.0, wait_s: float = 10.0) -> bool:
        """SearXNG cannot answer: start the backup now (a search waits for it). One that failed is tried again only
        after every_s."""
        if not self.enabled or self.ready or not installed() or self.state == "starting":
            return self.ready
        if self.state == "error" and time.time() - self.tried < every_s:
            return False
        with self.lock:
            if self.ready:
                return True
            self.tried = time.time()
            return self.start(wait_s=wait_s)

    def rest(self) -> None:
        """SearXNG answers again: stop the backup this SnapLab started; it waits again."""
        if not self.started_here or not self.ready:
            return
        self.ready, self.started_here, self.state = False, False, "standby"
        port = self.url.rsplit(":", 1)[-1].split("/")[0]
        threading.Thread(target=stop_on_port, args=(port,), daemon=True, name="rustxng-stop").start()

    def start_in_background(self) -> None:
        threading.Thread(target=self.start, daemon=True, name="rustxng-start").start()
