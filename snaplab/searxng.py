"""SearXNG on this computer: the last web search source (github.com/searxng/searxng, AGPL-3.0), since 2026-12-01.

Why: RustXNG (a Rust rewrite of SearXNG) was the last source until then, but its GitHub organisation
(github.com/RustXNG, before that sahenjp/RustXNG) was removed in November 2026, so a new installation could no longer
download it. SearXNG is the project RustXNG rewrote; it is actively maintained and runs from its Python source. A
RustXNG that an earlier SnapLab already downloaded keeps working (rustxng.py) and is used only while SearXNG is not
ready.

Where it runs
- Linux (x86-64 and ARM64, a Raspberry Pi with a 64-bit system included) and macOS: in a Python environment of its
  own under ~/.snaplab/searxng/<commit>/, started by SnapLab as the user.
- Windows: SearXNG runs only on Linux-like systems (its code imports `pwd`; its documented installs are a container,
  a script and a manual install, all for Linux). It runs in a small WSL distribution of its own, "SnapLab-Search"
  (the Ubuntu 24.04 base image, checked by SHA-256; no Windows drives, no Windows programs), as the unprivileged
  account `searxng`, with a standalone CPython (python-build-standalone, checked by SHA-256) instead of Ubuntu's
  packages, so nothing depends on Ubuntu's package mirrors. WSL forwards its 127.0.0.1 port to the PC's 127.0.0.1, as
  for the SnapCode workspace's SSH. The SnapCode workspace (SnapLab-Worker) itself is not used: it is started per
  job, stopped after it, and reaches the internet only through SnapLab's relay.
Either way it listens on 127.0.0.1:29484 only (search.searxng.port moves it).

What is installed: the source of one pinned commit (searxng_pin.json) as a tarball from GitHub. It is checked against
the commit hash: the pin holds the commit object, whose SHA-1 must be the commit id, and the git tree hash recomputed
from the downloaded files must be the tree that commit names. Then the Python packages at the versions its
requirements.txt pins (from PyPI), and Granian, the server SearXNG's own container uses (without it, SearXNG's
built-in server). Since 1.3.2 (So, 2026-12-02) every package file is checked by SHA-256 too: snaplab/searxng_lock/
holds the full package lists with every dependency, its version and the hashes PyPI publishes for it, for every
platform and Python from 3.10 (tools/searxng_pin.py writes them with `uv pip compile --universal --generate-hashes`),
and pip installs them with --require-hashes --no-deps. The pin records the SHA-256 of the requirements files the
lists were made from; when the source's files differ (a pin without new lists), the old unchecked install is used and
the log says so. Settings: JSON output on, the limiter and bot detection off (SnapLab is its only client), a random
secret_key, image proxy off, and contact_url (Wikipedia, Wikidata and OpenStreetMap need contact details in the
User-Agent; search.searxng.contact_url sets your own). The profile (Settings > Web search) chooses the engines:
- full (default): every engine SearXNG has. Its own defaults plus the about 180 it ships turned off (Google, Bing,
  Brave, Yahoo, Yandex, Baidu, Naver, Qwant and the rest, in every category), listed in the pin as "engines_off"
  (2026-12-02, So: "remove every SearXNG restriction"). Engines SearXNG marks inactive (broken or needing a key)
  are not loaded by SearXNG itself. Some sites' terms may forbid automated access.
- standard: the engines SearXNG turns on by itself (DuckDuckGo, Wikipedia, Wikidata and specialist sources).
- clean: only sources with a public API for programs (Wikipedia, Wikidata, GitHub, Stack Overflow, arXiv and others).

When SnapLab starts and SearXNG is missing or older than the pin, it is installed in the background (Settings > Web
search can also do it); then it is started on every start, or the one that already answers is used. Updating:
`python tools/searxng_pin.py` writes a new pin; the next start installs that commit next to the running one, switches
to it and removes the old one. search.searxng: {"enabled": false} turns it off; {"url": "http://host:port"} uses a
SearXNG you run yourself (Docker or another computer; it must allow format=json) and installs nothing.
"""
from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import tarfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PORT = 29484
PIN_FILE = Path(__file__).with_name("searxng_pin.json")
LOCK_DIR = Path(__file__).with_name("searxng_lock")    # the hash-checked package lists (1.3.2)
PROFILES = ("full", "standard", "clean")
FULL_EXTRA = ("google", "bing", "yahoo", "qwant")      # the full profile of a pin without "engines_off" (before 1.3.1)
MAX_WAIT_S = 6.0                                       # the longest one search waits for its engines
CLEAN = ("wikipedia", "wikidata", "github", "stackoverflow", "arxiv", "openalex", "crossref", "hackernews")
NO_WINDOW = 0x08000000
# Wikipedia, Wikidata and OpenStreetMap require contact details in the User-Agent (Wikimedia's User-Agent policy);
# SearXNG does not load those engines without general.contact_url. search.searxng.contact_url sets your own.
CONTACT = "https://github.com/So-Zes/snaplab"
DISTRO = "SnapLab-Search"
# The Ubuntu base image the Windows distribution starts from (the same release as the SnapCode workspace).
UBUNTU = "https://cdimage.ubuntu.com/ubuntu-base/releases/24.04/release/"
UBUNTU_IMAGES = {
    "amd64": ("ubuntu-base-24.04.5-base-amd64.tar.gz", "e77b6f10c2590cef872b33ee9f635a0e3fd1f57fb074c0e52b5c7f56147a0c86"),
    "arm64": ("ubuntu-base-24.04.5-base-arm64.tar.gz", "a91d5a93010193712d346d761372b7c9db6dfcf093893161c64ca107f05914f2"),
}
# Python for the Windows distribution: a standalone CPython from python-build-standalone (SHA-256 from its SHA256SUMS).
PYTHON_BUILD = "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/"
PYTHON_BUILDS = {
    "amd64": ("cpython-3.13.18+20261124-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz",
              "b56ceb4fc1d8f0c49b7bd4dc91cd176bad7b86a88b9fc509bae6b10b3ee36692"),
    "arm64": ("cpython-3.13.18+20261124-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz",
              "300d388cef58ff23f101e1a41512dc51db9adae136b138c61af9ae1b1d9703a7"),
}
WSL_CONF = """[automount]
enabled=false
mountFsTab=false
[interop]
enabled=false
appendWindowsPath=false
[network]
generateResolvConf=true
[user]
default=root
"""
# Only these parts of the source are needed to run it.
KEEP = ("searx/", "requirements.txt", "requirements-server.txt", "LICENSE")
LIMITER_TOML = """# Written by SnapLab (snaplab/searxng.py). The limiter is off (server.limiter: false); if it is turned on,
# requests from this computer still pass.
[botdetection.ip_lists]
pass_ip = ["127.0.0.0/8", "::1"]
"""


class SearXNGError(Exception):
    pass


# ------------------------------------------------------------------ the pin and its check

def load_pin(path: Path = PIN_FILE) -> dict:
    """The pinned commit. The commit object's SHA-1 must be the commit id; its tree is what the download must hold."""
    pin = json.loads(Path(path).read_text(encoding="utf-8"))
    pin["tree"] = commit_tree(pin["commit_object"].encode("utf-8"), pin["commit"])
    return pin


def commit_tree(commit_object: bytes, commit: str) -> str:
    if hashlib.sha1(b"commit %d\0" % len(commit_object) + commit_object).hexdigest() != commit:
        raise SearXNGError("the pinned commit object does not hash to the pinned commit")
    m = re.match(rb"tree ([0-9a-f]{40})\n", commit_object)
    if not m:
        raise SearXNGError("the pinned commit object names no tree")
    return m.group(1).decode()


def _blob(data: bytes) -> bytes:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).digest()


def tree_of_tar(fileobj) -> tuple[str, str | None]:
    """(git tree hash, the commit id in the archive's pax header) of a `git archive` tarball, recomputed from its
    files: regular files (100644 / 100755) and symbolic links (120000); directories follow from the paths."""
    root: dict = {}
    with tarfile.open(fileobj=fileobj, mode="r:*", encoding="utf-8", errors="surrogateescape") as tar:
        comment = tar.pax_headers.get("comment")
        for m in tar:
            parts = m.name.split("/")[1:]                # the first part is the archive's top folder
            if not parts or parts == [""] or m.isdir():
                continue
            if m.issym():
                mode, sha = b"120000", _blob(m.linkname.encode("utf-8", "surrogateescape"))
            elif m.isfile():
                mode, sha = (b"100755" if m.mode & 0o111 else b"100644"), _blob(tar.extractfile(m).read())
            else:
                raise SearXNGError(f"unexpected entry in the archive: {m.name}")
            node = root
            for p in parts[:-1]:
                node = node.setdefault(p, {})
                if not isinstance(node, dict):
                    raise SearXNGError(f"unexpected entry in the archive: {m.name}")
            node[parts[-1]] = (mode, sha)

    def tree(node: dict) -> bytes:
        rows = []
        for name, v in node.items():
            raw = name.encode("utf-8", "surrogateescape")
            if isinstance(v, dict):
                rows.append((raw + b"/", b"40000 " + raw + b"\0" + tree(v)))
            else:
                rows.append((raw, v[0] + b" " + raw + b"\0" + v[1]))
        body = b"".join(r for _, r in sorted(rows))
        return hashlib.sha1(b"tree %d\0" % len(body) + body).digest()
    return tree(root).hex(), comment


def verify_source(path: Path, pin: dict) -> None:
    with open(path, "rb") as f:
        tree, comment = tree_of_tar(f)
    if tree != pin["tree"] or (comment and comment != pin["commit"]):
        raise SearXNGError("the downloaded SearXNG source is not the pinned commit; it was deleted")


def source_tar(path: Path, pin: dict) -> bytes:
    """The parts of the checked source SearXNG needs to run, as one plain tar, with searx/version_frozen.py added
    (SearXNG asks git for its version otherwise)."""
    out = io.BytesIO()
    with tarfile.open(path, "r:*", encoding="utf-8", errors="surrogateescape") as src, \
            tarfile.open(fileobj=out, mode="w", format=tarfile.PAX_FORMAT) as dst:
        for m in src:
            rel = m.name.split("/", 1)[1] if "/" in m.name else ""
            if not rel or not rel.startswith(KEEP) or not m.isfile() or ".." in rel.split("/"):
                continue
            info = tarfile.TarInfo(rel)
            info.size, info.mode, info.mtime = m.size, 0o755 if m.mode & 0o111 else 0o644, m.mtime
            dst.addfile(info, src.extractfile(m))
        frozen = version_frozen(pin).encode()
        info = tarfile.TarInfo("searx/version_frozen.py")
        info.size, info.mode, info.mtime = len(frozen), 0o644, int(time.time())
        dst.addfile(info, io.BytesIO(frozen))
    return out.getvalue()


def version_frozen(pin: dict) -> str:
    v = pin["version"]
    return (f"VERSION_STRING = {v!r}\nVERSION_TAG = {v!r}\nDOCKER_TAG = {v.replace('+', '-')!r}\n"
            f"GIT_URL = {pin['repo']!r}\nGIT_BRANCH = 'master'\n")


# ------------------------------------------------------------------ settings

def engines_off(settings_yml: str) -> list[str]:
    """The engines a SearXNG settings.yml ships turned off (disabled: true) that SearXNG still loads (not inactive).
    Read line by line from its fixed layout ("  - name: x" and "    disabled: true" under it), so no YAML library."""
    out, name, flags = [], None, set()

    def done():
        if name and "disabled" in flags and "inactive" not in flags:
            out.append(name)

    inside = False
    for line in settings_yml.splitlines():
        if not inside:
            inside = line.rstrip() == "engines:"
            continue
        if line and not line.startswith((" ", "#")):          # the next top-level key ends the list
            break
        m = re.match(r"^  - name: *(.+?) *$", line)
        if m:
            done()
            name, flags = m.group(1).strip("'\""), set()
            continue
        m = re.match(r"^    (disabled|inactive): *(true|True|yes) *$", line)
        if m and name:
            flags.add(m.group(1))
    done()
    return out


def pin_engines_off() -> list[str]:
    try:
        names = json.loads(PIN_FILE.read_text(encoding="utf-8")).get("engines_off")
    except (OSError, ValueError):
        names = None
    return [str(n) for n in names] if isinstance(names, list) and names else list(FULL_EXTRA)


def instance_name(profile: str, contact: str = CONTACT) -> str:
    """The name SnapLab gives SearXNG: the profile and a short fingerprint of its settings (all but the port and the
    secret). A running SearXNG is reused only under this name, so one started with older settings (1.3.0's four extra
    engines, a SnapLab update ago) is started again with the new ones."""
    return _settings(profile, 0, "", contact)["general"]["instance_name"]


def settings_text(profile: str, port: int, secret: str, contact: str = CONTACT) -> str:
    """settings.yml as JSON (YAML reads JSON), merged by SearXNG with its own defaults."""
    return ("# Written by SnapLab (snaplab/searxng.py) from the profile chosen in Settings > Web search; changes here\n"
            "# are replaced when the profile changes. Reference: https://docs.searxng.org/admin/settings/\n"
            + json.dumps(_settings(profile, port, secret, contact), indent=2) + "\n")


def _settings(profile: str, port: int, secret: str, contact: str) -> dict:
    wiki = {"name": "wikipedia", "display_type": ["infobox", "list"]}
    cfg: dict = {
        "use_default_settings": True,
        "general": {"instance_name": "", "enable_metrics": False, "contact_url": contact},
        "search": {"safe_search": 0, "autocomplete": "", "formats": ["html", "json"]},
        "server": {"bind_address": "127.0.0.1", "port": port, "secret_key": secret, "limiter": False,
                   "public_instance": False, "image_proxy": False, "method": "GET"},
        "valkey": {"url": False},
        # A search waits for its slowest engine. Some engines set 20 s for themselves; with every engine on, each
        # search then took 20 s (2026-12-02). max_request_timeout keeps the wait where it was before (6 s): what
        # a slow engine has not answered by then is left out of that search.
        "outgoing": {"request_timeout": 5.0, "max_request_timeout": MAX_WAIT_S},
    }
    if profile == "full":
        cfg["engines"] = [wiki] + [{"name": n, "disabled": False} for n in pin_engines_off() if n != "wikipedia"]
    elif profile == "clean":
        cfg["use_default_settings"] = {"engines": {"keep_only": list(CLEAN)}}
        cfg["engines"] = [{**wiki, "disabled": False}, {"name": "wikidata", "display_type": ["infobox", "list"]}] + [
            {"name": n, "disabled": False, "categories": ["general"]} for n in CLEAN[2:]]
    else:
        cfg["engines"] = [wiki]
    same = json.loads(json.dumps(cfg))
    same["server"].pop("port"), same["server"].pop("secret_key")
    fp = hashlib.sha256(json.dumps(same, sort_keys=True).encode()).hexdigest()[:8]
    cfg["general"]["instance_name"] = f"SnapLab SearXNG ({profile} {fp})"
    return cfg


# ------------------------------------------------------------------ helpers

def home() -> Path:
    return Path(os.environ.get("SNAPLAB_SEARXNG_HOME") or Path.home() / ".snaplab" / "searxng")


def _machine() -> str:
    try:
        import platform
        return platform.machine().lower()
    except Exception:  # noqa: BLE001 - platform reads the registry on Windows; never let that break Settings
        return (os.environ.get("PROCESSOR_ARCHITECTURE") or "").lower()


def where() -> tuple[str | None, str]:
    """("wsl" | "host" | None, why not: "32bit" or the platform)."""
    m = _machine()
    if sys.platform == "win32":
        return ("wsl", "") if m in ("amd64", "x86_64", "arm64", "aarch64") else (None, f"Windows {m}")
    if sys.maxsize <= 2 ** 32 or m in ("armv7l", "armv6l", "i386", "i686"):
        # 32-bit Raspberry Pi OS also on a Pi 4 or 5 (uname says aarch64 there): SearXNG's packages need 64-bit.
        return None, "32bit"
    if sys.platform.startswith("linux") or sys.platform == "darwin":
        return "host", ""
    return None, f"{sys.platform} {m}"


def http_get(url: str, timeout: float = 5.0) -> tuple[int, bytes]:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "SnapLab", "X-Real-IP": "127.0.0.1"})
        with opener.open(req, timeout=timeout) as r:
            return r.status, r.read(2_000_000)
    except urllib.error.HTTPError as e:
        return e.code, b""
    except (OSError, urllib.error.URLError, ValueError):
        return 0, b""


def healthy(url: str, timeout: float = 2.0) -> bool:
    status, body = http_get(url.rstrip("/") + "/healthz", timeout)
    return status == 200 and body.strip() == b"OK"


def running_config(url: str) -> dict | None:
    """What a running SearXNG says about itself (/config): its version, name and engines."""
    status, body = http_get(url.rstrip("/") + "/config")
    if status != 200:
        return None
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


@contextlib.contextmanager
def file_lock(path: Path):
    """One installer at a time on this computer (two SnapLab installations share the same SearXNG)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as f:
        if os.name == "nt":
            import msvcrt
            f.seek(0)
            while True:
                try:
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.5)
            try:
                yield
            finally:
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(f.fileno(), fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)


def _note(log, line: str) -> None:
    if log is not None:
        log.write(("\n# " + line + "\n").encode())
        log.flush()


def _tail(text: str, limit: int = 400) -> str:
    lines = [ln for ln in (text or "").strip().splitlines() if ln.strip()]
    return " | ".join(lines[-3:])[-limit:]


def _download(url: str, target: Path, sha256: str | None = None) -> None:
    part = target.with_name(target.name + ".part")
    h = hashlib.sha256()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "SnapLab"})
        with urllib.request.urlopen(req, timeout=60) as r, open(part, "wb") as f:
            while chunk := r.read(1 << 20):
                h.update(chunk)
                f.write(chunk)
    except (OSError, urllib.error.URLError) as e:
        part.unlink(missing_ok=True)
        raise SearXNGError(f"download failed: {getattr(e, 'reason', e)}") from None
    if sha256 and h.hexdigest() != sha256:
        part.unlink(missing_ok=True)
        raise SearXNGError(f"{target.name} did not match its SHA-256; it was deleted")
    os.replace(part, target)


def _minimal_env(extra: dict) -> dict:
    """SearXNG gets no secrets from SnapLab's environment, only what it needs (and the proxy, if one is set)."""
    keep = {"PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME", "SSL_CERT_FILE", "SSL_CERT_DIR"}
    env = {k: v for k, v in os.environ.items() if k in keep or k.lower() in ("http_proxy", "https_proxy", "no_proxy", "all_proxy")}
    env.update(extra)
    return env


# ------------------------------------------------------------------ where it runs

class _Host:
    """Linux and macOS: a Python environment per commit under home(), run as the user."""
    kind = "host"

    def __init__(self, base: Path):
        self.base = base

    def folder(self, commit: str) -> Path:
        return self.base / commit[:12]

    def install(self, commit: str, source: bytes, log, step) -> bool:
        """Returns whether Granian could be installed (otherwise SearXNG's own server is used)."""
        d = self.folder(commit)
        if (d / ".ready").is_file():
            return (d / "granian.ok").is_file()
        step("source")
        shutil.rmtree(d, ignore_errors=True)
        src = d / "src"
        src.mkdir(parents=True)
        with tarfile.open(fileobj=io.BytesIO(source), mode="r:") as tar:
            for m in tar:
                target = (src / m.name).resolve()
                if not m.isfile() or src.resolve() not in target.parents:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with tar.extractfile(m) as fsrc, open(target, "wb") as fdst:
                    shutil.copyfileobj(fsrc, fdst)
        step("packages")
        py = d / "venv" / "bin" / "python"
        self._run([sys.executable, "-m", "venv", str(d / "venv")], log, "could not make a Python environment "
                  "(on Debian or Ubuntu: sudo apt install python3-venv)")
        pip = [str(py), "-m", "pip", "install", "--disable-pip-version-check", "--no-input"]
        locks = locked_requirements(source)
        if locks["requirements"]:
            (src / "requirements-locked.txt").write_bytes(locks["requirements"])
            self._run([*pip, *PIP_LOCKED, "-r", str(src / "requirements-locked.txt")], log,
                      "could not install SearXNG's Python packages (checked by SHA-256)")
            (d / "hashes.ok").write_text("requirements\n", encoding="utf-8")
        else:
            _note(log, "no hash-checked package list for this SearXNG source; installing from its requirements.txt")
            self._run([*pip, "-r", str(src / "requirements.txt")], log, "could not install SearXNG's Python packages")
        granian = granian_requirement_text(source)
        if granian and locks["server"]:
            (src / "server-locked.txt").write_bytes(locks["server"])
            ok = self._run([*pip, *PIP_LOCKED, "-r", str(src / "server-locked.txt")], log, None)
        else:
            ok = bool(granian) and self._run([*pip, granian], log, None)
        if ok:
            (d / "granian.ok").write_text(granian + "\n", encoding="utf-8")
        (d / ".ready").write_text(commit + "\n", encoding="utf-8")
        return ok

    @staticmethod
    def _run(cmd, log, failure: str | None) -> bool:
        log.write(("\n$ " + " ".join(cmd) + "\n").encode())
        log.flush()
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        log.write(r.stdout)
        log.flush()
        if r.returncode and failure:
            raise SearXNGError(f"{failure}: {_tail(r.stdout.decode('utf-8', 'replace'))}")
        return r.returncode == 0

    def write_settings(self, text: str) -> None:
        etc = self.base / "etc"
        etc.mkdir(parents=True, exist_ok=True)
        for name, body in (("settings.yml", text), ("limiter.toml", LIMITER_TOML)):
            p = etc / name
            p.write_text(body, encoding="utf-8")
            p.chmod(0o600)

    def start(self, commit: str, port: int, log) -> None:
        d = self.folder(commit)
        src, py = d / "src", d / "venv" / "bin" / "python"
        tmp = self.base / "tmp"
        tmp.mkdir(parents=True, exist_ok=True)
        env = _minimal_env({"SEARXNG_SETTINGS_PATH": str(self.base / "etc" / "settings.yml"), "PYTHONPATH": str(src),
                            "TMPDIR": str(tmp), "SEARXNG_PORT": str(port), "SEARXNG_BIND_ADDRESS": "127.0.0.1"})
        if (d / "granian.ok").is_file():
            cmd = [str(py), "-m", "granian", "--interface", "wsgi", "--host", "127.0.0.1", "--port", str(port),
                   "--workers", "1", "--blocking-threads", "4", "--no-ws", "searx.webapp:app"]
        else:
            cmd = [str(py), "-m", "searx.webapp"]
        subprocess.Popen(cmd, cwd=str(src), env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         close_fds=True, start_new_session=True)

    def stop(self) -> None:
        """End every SearXNG started from these environments (all commits), nothing else."""
        pattern = re.escape(str(self.base)) + "/[0-9a-f]{12}/venv/bin/python"
        try:
            if subprocess.run(["pkill", "-f", pattern], capture_output=True).returncode:
                return                                   # none was running
            end = time.time() + 15
            while time.time() < end and subprocess.run(["pgrep", "-f", pattern], capture_output=True).returncode == 0:
                time.sleep(0.3)
            subprocess.run(["pkill", "-KILL", "-f", pattern], capture_output=True)
        except OSError:
            pass                                         # no pkill here: a new start reports the busy port

    def prune(self, keep: str) -> None:
        for p in self.base.iterdir():
            if p.is_dir() and re.fullmatch(r"[0-9a-f]{12}", p.name) and p.name != keep[:12]:
                shutil.rmtree(p, ignore_errors=True)

    def remove(self) -> None:
        self.stop()


class _Wsl:
    """Windows: SearXNG in its own WSL distribution, as the unprivileged account searxng."""
    kind = "wsl"

    def __init__(self, base: Path):
        self.base = base
        self.distro = os.environ.get("SNAPLAB_SEARXNG_DISTRO") or DISTRO

    @staticmethod
    def _decode(raw: bytes) -> str:
        return raw.decode("utf-16-le" if b"\x00" in raw else "utf-8", "replace").strip()

    def wsl(self, *args, data: bytes | None = None, log=None) -> tuple[int, str]:
        r = subprocess.run(["wsl.exe", *args], input=data, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           stdin=None if data is not None else subprocess.DEVNULL, creationflags=NO_WINDOW)
        if log is not None:
            log.write(("\n$ wsl " + " ".join(args[:8]) + "\n").encode())
            log.write(r.stdout)
            log.flush()
        return r.returncode, self._decode(r.stdout)

    def root(self, script: str, *args, data: bytes | None = None, log=None) -> tuple[int, str]:
        return self.wsl("-d", self.distro, "-u", "root", "--cd", "/", "--exec", "/bin/sh", "-c", script, "sh", *args,
                        data=data, log=log)

    def registered(self) -> bool:
        code, out = self.wsl("--list", "--quiet")
        return code == 0 and self.distro in [ln.strip().strip("\x00") for ln in out.splitlines()]

    def folder(self, commit: str) -> str:
        return "/opt/searxng/" + commit[:12]

    def install(self, commit: str, source: bytes, log, step) -> bool:
        code, out = self.wsl("--status")
        if code:
            raise SearXNGError("WSL is not available on this PC (SnapLab's installer turns it on): " + _tail(out))
        if not self.registered():
            step("system")
            self._import(log)
        step("system")
        code, out = self.root(
            "set -eu\n"
            "id searxng >/dev/null 2>&1 || useradd --system --create-home --home-dir /var/lib/searxng --shell /bin/sh searxng\n"
            "passwd -l searxng >/dev/null\n"
            "install -d -m 755 /opt/searxng\ninstall -d -m 750 -g searxng /etc/searxng\n"
            "install -d -m 700 -o searxng -g searxng /var/lib/searxng/tmp\n", log=log)
        if code:
            raise SearXNGError("could not prepare the Linux environment for SearXNG: " + _tail(out))
        python = self._python(log)
        d = self.folder(commit)
        code, out = self.root('cat "$1/.ready"', d)
        if code == 0 and out.strip() == python:
            return self.root('test -f "$1/granian.ok"', d)[0] == 0
        step("source")
        code, out = self.root('set -eu; rm -rf "$1"; mkdir -p "$1/src"; tar -x --no-same-owner -C "$1/src"', d,
                              data=source, log=log)
        if code:
            raise SearXNGError("could not unpack SearXNG in WSL: " + _tail(out))
        step("packages")
        locks = locked_requirements(source)
        pip = '"$1/venv/bin/python" -m pip install --disable-pip-version-check --no-input --no-cache-dir '
        if locks["requirements"]:
            code, out = self.root('cat > "$1/src/requirements-locked.txt"', d, data=locks["requirements"], log=log)
            if not code:
                code, out = self.root('set -eu; "$2/bin/python3" -m venv "$1/venv"; ' + pip + " ".join(PIP_LOCKED)
                                      + ' -r "$1/src/requirements-locked.txt"; echo requirements > "$1/hashes.ok"',
                                      d, python, log=log)
        else:
            _note(log, "no hash-checked package list for this SearXNG source; installing from its requirements.txt")
            code, out = self.root('set -eu; "$2/bin/python3" -m venv "$1/venv"; ' + pip + '-r "$1/src/requirements.txt"',
                                  d, python, log=log)
        if code:
            raise SearXNGError("could not install SearXNG's Python packages: " + _tail(out))
        granian = granian_requirement_text(source)
        if granian and locks["server"]:
            ok = (self.root('cat > "$1/src/server-locked.txt"', d, data=locks["server"], log=log)[0] == 0
                  and self.root(pip + " ".join(PIP_LOCKED) + ' -r "$1/src/server-locked.txt" && echo "$2" > "$1/granian.ok"',
                                d, granian, log=log)[0] == 0)
        else:
            ok = bool(granian) and self.root(pip + '"$2" && echo "$2" > "$1/granian.ok"', d, granian, log=log)[0] == 0
        # The base image has no CA certificates (nothing is installed with apt): TLS uses certifi's, from the venv.
        run_sh = ("#!/bin/sh\n# SearXNG for SnapLab (snaplab/searxng.py), run as the searxng account; the port is $1.\n"
                  "set -eu\nd=/opt/searxng/$(cat /opt/searxng/current)\n"
                  "ca=$(echo \"$d\"/venv/lib/python3*/site-packages/certifi/cacert.pem)\n"
                  "export SEARXNG_SETTINGS_PATH=/etc/searxng/settings.yml PYTHONPATH=\"$d/src\" SSL_CERT_FILE=\"$ca\" "
                  "TMPDIR=/var/lib/searxng/tmp HOME=/var/lib/searxng SEARXNG_PORT=\"$1\" SEARXNG_BIND_ADDRESS=127.0.0.1\n"
                  "cd \"$d/src\"\n"
                  "if [ -f \"$d/granian.ok\" ]; then\n"
                  "  exec \"$d/venv/bin/python\" -m granian --interface wsgi --host 127.0.0.1 --port \"$1\" --workers 1 "
                  "--blocking-threads 4 --no-ws searx.webapp:app\nfi\n"
                  "exec \"$d/venv/bin/python\" -m searx.webapp\n")
        code, out = self.root('set -eu; cat > /opt/searxng/run.sh; chmod 755 /opt/searxng/run.sh; echo "$2" > "$1/.ready"',
                              d, python, data=run_sh.encode(), log=log)
        if code:
            raise SearXNGError("could not finish the SearXNG installation in WSL: " + _tail(out))
        return ok

    def _python(self, log) -> str:
        """A standalone CPython (python-build-standalone, the build uv uses) in /opt/searxng/<name>: Ubuntu's package
        mirrors are not needed (2026-12-01: archive.ubuntu.com did not answer from a 5G home connection while GitHub
        and PyPI did). Returns its folder."""
        arch = "arm64" if _machine() in ("arm64", "aarch64") else "amd64"
        name, digest = PYTHON_BUILDS[arch]
        folder = "/opt/searxng/" + name.split("-install_only")[0].replace("+", "-")
        if self.root('test -x "$1/bin/python3"', folder)[0] == 0:
            return folder
        dl = self.base / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        archive = dl / name
        try:
            if not archive.is_file():
                _download(PYTHON_BUILD + urllib.parse.quote(name), archive, digest)
            code, out = self.root('set -eu; rm -rf "$1.part"; mkdir -p "$1.part"; '
                                  'tar -xz --no-same-owner --strip-components=1 -C "$1.part"; '
                                  'rm -rf "$1"; mv "$1.part" "$1"; "$1/bin/python3" -V', folder,
                                  data=archive.read_bytes(), log=log)
            if code:
                raise SearXNGError("could not unpack Python in WSL: " + _tail(out))
        finally:
            archive.unlink(missing_ok=True)
        return folder

    def _import(self, log) -> None:
        arch = "arm64" if _machine() in ("arm64", "aarch64") else "amd64"
        name, digest = UBUNTU_IMAGES[arch]
        dl = self.base / "downloads"
        dl.mkdir(parents=True, exist_ok=True)
        image, prepared = dl / name, dl / "prepared.tar"
        if not image.is_file():
            _download(UBUNTU + name, image, digest)
        try:
            with tarfile.open(image, "r:gz") as src, tarfile.open(prepared, "w") as dst:
                for member in src:
                    if member.name.lstrip("./") == "etc/wsl.conf":
                        continue
                    dst.addfile(member, src.extractfile(member) if member.isfile() else None)
                conf = WSL_CONF.encode()
                info = tarfile.TarInfo("etc/wsl.conf")
                info.size, info.mode = len(conf), 0o644
                dst.addfile(info, io.BytesIO(conf))
            target = self.base / "wsl"
            target.mkdir(parents=True, exist_ok=True)
            code, out = self.wsl("--import", self.distro, str(target), str(prepared), "--version", "2", log=log)
            if code:
                raise SearXNGError("WSL could not import SearXNG's Linux environment: " + _tail(out))
        finally:
            prepared.unlink(missing_ok=True)
            image.unlink(missing_ok=True)

    def write_settings(self, text: str) -> None:
        for name, body in (("settings.yml", text), ("limiter.toml", LIMITER_TOML)):
            code, out = self.root('set -eu; umask 027; cat > "/etc/searxng/$1.new"; chgrp searxng "/etc/searxng/$1.new"; '
                                  'mv "/etc/searxng/$1.new" "/etc/searxng/$1"', name, data=body.encode())
            if code:
                raise SearXNGError("could not write SearXNG's settings: " + _tail(out))

    def use(self, commit: str) -> None:
        code, out = self.root('set -eu; echo "$1" > /opt/searxng/current.new; mv /opt/searxng/current.new /opt/searxng/current',
                              commit[:12])
        if code:
            raise SearXNGError("could not switch SearXNG's version: " + _tail(out))

    def start(self, commit: str, port: int, log) -> None:
        subprocess.Popen(["wsl.exe", "-d", self.distro, "-u", "searxng", "--cd", "/", "--exec", "/bin/sh",
                          "/opt/searxng/run.sh", str(port)], stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                         close_fds=True, creationflags=NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)

    def stop(self) -> None:
        """The distribution holds nothing but SearXNG: stopping it stops SearXNG."""
        self.wsl("--terminate", self.distro)

    def prune(self, keep: str) -> None:
        """Remove older SearXNG versions and a Python they no longer use."""
        self.root('cd /opt/searxng; py=$(cat "$1/.ready"); for d in */; do d=${d%/}; case "$d" in "$1") ;; '
                  'cpython-*) [ "/opt/searxng/$d" = "$py" ] || rm -rf "$d" ;; *) [ ${#d} -eq 12 ] && rm -rf "$d" ;; '
                  'esac; done', keep[:12])

    def remove(self) -> None:
        self.stop()
        self.wsl("--unregister", self.distro)


def locked_requirements(source: bytes, pin_path: Path | None = None) -> dict:
    """{"requirements": bytes or None, "server": bytes or None}: the hash-checked package lists for this source, when
    the pin says they were made from the source's own requirements.txt and requirements-server.txt."""
    try:
        packages = json.loads(Path(pin_path or PIN_FILE).read_text(encoding="utf-8")).get("packages") or {}
    except (OSError, ValueError, AttributeError):
        packages = {}
    out: dict = {}
    with tarfile.open(fileobj=io.BytesIO(source), mode="r:") as tar:
        for key, member in (("requirements", "requirements.txt"), ("server", "requirements-server.txt")):
            try:
                data = tar.extractfile(member).read()
            except (KeyError, AttributeError):
                data = None
            lock = LOCK_DIR / f"{key}.txt"
            want = packages.get(f"{key}_from") if isinstance(packages, dict) else None
            out[key] = (lock.read_bytes() if data is not None and want and lock.is_file()
                        and hashlib.sha256(data).hexdigest() == want else None)
    return out


PIP_LOCKED = ("--require-hashes", "--no-deps")          # every file checked; the list already holds every dependency


def granian_requirement_text(source: bytes) -> str | None:
    with tarfile.open(fileobj=io.BytesIO(source), mode="r:") as tar:
        try:
            text = tar.extractfile("requirements-server.txt").read().decode("utf-8")
        except (KeyError, AttributeError):
            return None
    m = re.search(r"(?m)^granian==([\w.]+)\s*$", text)
    return f"granian=={m.group(1)}" if m else None


# ------------------------------------------------------------------ the SearXNG of one SnapLab

class SearXNG:
    """Install, start and report SearXNG for one SnapLab."""

    def __init__(self, cfg: dict | None = None, pin: dict | None = None):
        self.cfg = cfg if isinstance(cfg, dict) else {}
        self.enabled = self.cfg.get("enabled", True) is not False
        self.external = bool(self.cfg.get("url"))
        try:
            self.port = int(self.cfg.get("port") or PORT)
        except (TypeError, ValueError):
            self.port = PORT
        self.url = str(self.cfg.get("url") or f"http://127.0.0.1:{self.port}").rstrip("/")
        self.profile = self.cfg.get("profile") if self.cfg.get("profile") in PROFILES else "full"
        self.contact = str(self.cfg.get("contact_url") or CONTACT)
        self.state = "absent"          # absent | installing | starting | ready | error | off | unsupported
        self.step = ""                 # while installing: system | source | packages | start
        self.error = ""
        self.ready = False
        self.lock = threading.Lock()                  # one install at a time
        self.starting = threading.Lock()              # one start at a time (a profile chosen twice quickly)
        self.revived = float("-inf")
        self._pin = pin
        kind, self.reason = where()
        self.backend = None if self.external or kind is None else (_Wsl(home()) if kind == "wsl" else _Host(home()))

    # ------------------------------------------------------------------ state
    @property
    def pin(self) -> dict:
        if self._pin is None:
            self._pin = load_pin()
        return self._pin

    def record(self) -> dict:
        try:
            data = json.loads((home() / "installed.json").read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def installed(self) -> bool:
        return bool(self.record().get("commit"))

    def current(self) -> bool:
        try:
            return self.record().get("commit") == self.pin["commit"]
        except (OSError, ValueError, KeyError, SearXNGError):
            return False

    def supported(self) -> bool:
        return self.external or self.backend is not None

    def view(self) -> dict:
        state = "off" if not self.enabled else "unsupported" if not self.supported() else self.state
        rec = self.record()
        try:
            version = self.pin["version"]
        except (OSError, ValueError, KeyError, SearXNGError) as e:
            version, state, self.error = "", "error", f"the SearXNG pin cannot be read: {e}"
        return {"state": state, "error": self.error, "step": self.step, "version": version,
                "installed_version": rec.get("version") or "", "supported": self.supported(), "reason": self.reason,
                "installed": self.external or bool(rec.get("commit")), "url": self.url, "profile": self.profile,
                "profiles": list(PROFILES), "where": "external" if self.external else getattr(self.backend, "kind", None),
                "distro": getattr(self.backend, "distro", None)}

    def usable(self) -> bool:
        return self.enabled and self.ready

    def note(self) -> str | None:
        """What the bot is told about results from here (nothing for the full profile)."""
        if self.external or self.profile == "full":
            return None
        if self.profile == "clean":
            return ("SearXNG (clean profile) asked only sources with a public API (Wikipedia, GitHub, arXiv and others); "
                    "it finds few current pages")
        return "SearXNG (standard profile) asked DuckDuckGo and Wikipedia only; it finds fewer current pages"

    def secret(self) -> str:
        p = home() / "secret_key"
        try:
            value = p.read_text(encoding="ascii").strip()
            if re.fullmatch(r"[0-9a-f]{64}", value):
                return value
        except OSError:
            pass
        p.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_hex(32)
        p.write_text(value + "\n", encoding="ascii")
        if os.name != "nt":
            p.chmod(0o600)
        return value

    def expected_name(self) -> str:
        return instance_name(self.profile, self.contact)

    # ------------------------------------------------------------------ start
    def start(self, wait_s: float | None = None, restart: bool = False) -> bool:
        """Use a SearXNG that already answers (with this version and profile), otherwise start the installed one;
        restart=True (Settings' "Restart SearXNG") starts it again either way. Never downloads."""
        with self.starting:
            return self._start(wait_s, restart)

    def _start(self, wait_s: float | None, restart: bool) -> bool:
        if not self.enabled:
            self.state = "off"
            return False
        if self.external:
            ok = healthy(self.url, 5)
            self.ready, self.state = ok, "ready" if ok else "error"
            self.error = "" if ok else f"no SearXNG answers at {self.url}"
            return ok
        if self.backend is None:
            self.ready, self.state = False, "unsupported"
            return False
        rec = self.record()
        if not restart and healthy(self.url):
            cfg = running_config(self.url) or {}
            if cfg.get("instance_name") == self.expected_name() and cfg.get("version") == rec.get("version"):
                self.ready, self.state, self.error, self.step = True, "ready", "", ""
                return True
            # another profile or version: it is stopped below and started again
        if not rec.get("commit"):
            self.ready, self.state = False, "absent"
            return False
        self.state, self.step, self.error = "starting", "start", ""
        try:
            self.backend.write_settings(settings_text(self.profile, self.port, self.secret(), self.contact))
            self.backend.stop()                        # one that hangs or still starts would hold the port
            log_path = home() / "searxng.log"
            log_path.parent.mkdir(parents=True, exist_ok=True)
            with open(log_path, "ab") as log:
                self.backend.start(rec["commit"], self.port, log)
        except (OSError, SearXNGError) as e:
            self.ready, self.state, self.step, self.error = False, "error", "", f"could not start: {e}"
            return False
        end = time.time() + (wait_s if wait_s is not None else 180 if self.backend.kind == "wsl" else 90)
        while time.time() < end:
            if healthy(self.url):
                self.ready, self.state, self.step, self.error = True, "ready", "", ""
                return True
            time.sleep(0.5)
        self.ready, self.state, self.step = False, "error", ""
        self.error = f"started but did not answer; see {log_path}"
        return False

    def start_in_background(self, restart: bool = False) -> None:
        if self.state not in ("installing", "starting"):
            self.state = "starting" if self.installed() or self.external else self.state
        threading.Thread(target=self.start, kwargs={"restart": restart}, daemon=True, name="searxng-start").start()

    def revive(self, every_s: float = 0) -> None:
        """A search found it gone (the PC slept, WSL was shut down) or it failed to start earlier: start it again in
        the background, one start at a time (and, after a failure, not more often than every_s)."""
        self.ready = False
        if time.monotonic() - self.revived < every_s:
            return
        if self.enabled and self.state not in ("installing", "starting") and (self.external or self.installed()):
            self.revived = time.monotonic()
            self.start_in_background()

    def set_profile(self, profile: str) -> None:
        if profile not in PROFILES:
            raise ValueError("Choose full, standard or clean.")
        self.profile = profile
        if self.installed() and not self.external and self.state != "installing":
            self.ready = False
            self.start_in_background()

    def ensure_in_background(self) -> None:
        """At SnapLab's start: install SearXNG when it is missing or older than the pin, otherwise start it."""
        if not self.enabled:
            self.state = "off"
            return
        if not self.supported():
            self.state = "unsupported"
            return
        if self.external or self.current():
            self.start_in_background()
        else:
            self.install_in_background()

    def act(self) -> None:
        """Settings' button: install when missing, old or failed; otherwise start it again."""
        if self.external or (self.current() and self.state not in ("error", "absent")):
            self.ready = False
            self.start_in_background(restart=not self.external)
        else:
            self.install_in_background()

    # ------------------------------------------------------------------ install
    def install(self) -> bool:
        """Download the pinned source, check it against the commit, install it with its packages, then start it."""
        if self.external:
            return self.start()
        if self.backend is None:
            self.state = "unsupported"
            return False
        if not self.lock.acquire(blocking=False):
            return False
        try:
            self.enabled = True
            self.state, self.error = "installing", ""
            self._set_step("source")
            try:
                pin = self.pin
            except (OSError, ValueError, KeyError, SearXNGError) as e:
                self.state, self.step, self.error = "error", "", f"the SearXNG pin cannot be read: {e}"
                return False
            base = home()
            base.mkdir(parents=True, exist_ok=True)
            with file_lock(base / "install.lock"), open(base / "install.log", "ab") as log:
                log.write(f"\n== {time.strftime('%Y-%m-%d %H:%M:%S')} SearXNG {pin['version']} ({pin['commit']})\n".encode())
                dl = base / "downloads"
                dl.mkdir(parents=True, exist_ok=True)
                tarball = dl / f"searxng-{pin['commit'][:12]}.tar.gz"
                try:
                    if not tarball.is_file():
                        _download(f"{pin['repo']}/archive/{pin['commit']}.tar.gz", tarball)
                    try:
                        verify_source(tarball, pin)
                    except (SearXNGError, tarfile.TarError, OSError) as e:
                        tarball.unlink(missing_ok=True)
                        raise SearXNGError(str(e) if isinstance(e, SearXNGError) else
                                           f"the downloaded SearXNG source could not be read ({e}); it was deleted") from None
                    source = source_tar(tarball, pin)
                    granian = self.backend.install(pin["commit"], source, log, self._set_step)
                    if self.backend.kind == "wsl":
                        self.backend.use(pin["commit"])
                    (base / "installed.json").write_text(json.dumps(
                        {"commit": pin["commit"], "version": pin["version"], "repo": pin["repo"], "server":
                         "granian" if granian else "searx.webapp", "where": self.backend.kind,
                         "license": "AGPL-3.0-or-later", "installed": time.strftime("%Y-%m-%dT%H:%M:%S")}, indent=1),
                        encoding="utf-8")
                    tarball.unlink(missing_ok=True)
                except SearXNGError as e:
                    self.state, self.step, self.error = "error", "", str(e)
                    log.write(f"failed: {e}\n".encode())
                    return False
                except (OSError, subprocess.SubprocessError, tarfile.TarError) as e:
                    self.state, self.step, self.error = "error", "", f"installation failed: {e}"
                    log.write(f"failed: {e}\n".encode())
                    return False
            ok = self.start()
            if ok:
                try:
                    self.backend.prune(pin["commit"])
                except (OSError, subprocess.SubprocessError):
                    pass
            return ok
        finally:
            self.lock.release()

    def _set_step(self, step: str) -> None:
        self.step = step

    def install_in_background(self) -> None:
        if self.lock.locked():
            return
        self.state, self.error, self.step = "installing", "", "source"
        threading.Thread(target=self.install, daemon=True, name="searxng-install").start()

    def remove(self) -> None:
        """tools/setup_searxng.py --remove: stop it and delete what was installed (on Windows, its distribution)."""
        if self.backend is not None:
            self.backend.remove()
        shutil.rmtree(home(), ignore_errors=True)
        self.ready, self.state = False, "absent"
