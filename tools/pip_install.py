"""pip install, after getting ready what pip cannot fetch ready-made on this computer.

install.sh runs it for requirements.txt and requirements-optional.txt, and the updater (snaplab/update_runner.py) when
a new version changes them. Run it with the app's own Python; the arguments are pip install's:

    .venv/bin/python tools/pip_install.py --disable-pip-version-check -r requirements.txt

Standard library only (pip's own copies of truststore and certifi for the download).

cryptography on an Intel Mac (reported by Richard on 2026-12-02 from a MacBook Pro with macOS 13.7.8 and python.org's
Python 3.13): since cryptography 49 (June 2026) PyPI has wheels for Apple silicon only, so pip builds the newest
cryptography from its source. Rust comes by itself (maturin, cryptography's build backend, fetches it with puccinialin
when there is no cargo), but OpenSSL's headers and libraries do not, and the build stops in openssl-sys ("Could not
find directory of OpenSSL installation"). Falling back to 48.0.1, the last version with an Intel wheel, is not an
option: it has known advisories (GHSA-jwv3-5hgf-82ww and others, fixed in 49).

So when the newest cryptography has no wheel for this computer and none is installed yet, this script first builds
OpenSSL (OPENSSL below: a pinned release whose SHA-256 is checked) as static libraries into the environment,
.venv/openssl-<version>, and pip builds cryptography against it (OPENSSL_DIR, OPENSSL_STATIC=1). The result needs
nothing outside the environment at run time. It needs a C compiler, make and perl: on a Mac, Apple's Command Line
Tools, which Git on a Mac needs anyway. It happens once; about 10 to 20 minutes on an older Mac. Computers with a
wheel (Windows, Linux, Apple silicon) are not affected. --build-cryptography does the same on any Linux or Mac,
whether or not a wheel exists (to check this script, or to use the OpenSSL built here).
"""
from __future__ import annotations

import hashlib
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
from pathlib import Path

# OpenSSL's long-term release 3.5 (supported until April 2030). When a new 3.5.x is out, change the three values:
# the SHA-256 is the one in the .sha256 file next to the release on GitHub and on openssl.org (both checked).
OPENSSL = {
    "version": "3.5.10",
    "url": "https://github.com/openssl/openssl/releases/download/openssl-3.5.10/openssl-3.5.10.tar.gz",
    "sha256": "809c73022dfbda5dc7c6c6908cb838d59cbbace61c02f4e6b5cbf0b3c456ca03",
}
COMPLETE = ".snaplab-complete"   # written last into the OpenSSL folder; a folder without it is built again


class BuildError(Exception):
    pass


def say(line: str) -> None:
    print(line, flush=True)


def pip(*args: str, env: dict | None = None, capture: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-m", "pip", *args], env=env, text=True,
                          capture_output=capture, stdin=subprocess.DEVNULL)


def has_module(name: str) -> bool:
    return subprocess.run([sys.executable, "-c", f"import {name}"], capture_output=True).returncode == 0


def newest_version(name: str) -> str | None:
    """The newest release pip can choose here, wheel or source (pip index versions; its first line is
    'cryptography (51.0.0)')."""
    out = pip("index", "versions", "--disable-pip-version-check", name)
    m = re.match(rf"\s*{re.escape(name)} \(([^)\s]+)\)", out.stdout or "")
    return m.group(1) if out.returncode == 0 and m else None


def has_wheel(name: str, version: str) -> bool:
    out = pip("install", "--dry-run", "--quiet", "--disable-pip-version-check", "--no-deps", "--ignore-installed",
              "--only-binary=:all:", f"{name}=={version}")
    return out.returncode == 0


def cryptography_to_build() -> str | None:
    """The cryptography version pip would have to build from source here, or None (Windows, a wheel exists,
    cryptography is installed already, or pip could not say)."""
    if os.name == "nt" or has_module("cryptography"):
        return None
    newest = newest_version("cryptography")
    if not newest or has_wheel("cryptography", newest):
        return None
    return newest


def deployment_target() -> str | None:
    """macOS only: the version the build is made for, the Mac's own (13.0 on Ventura), unless it is set already."""
    if sys.platform != "darwin":
        return None
    if os.environ.get("MACOSX_DEPLOYMENT_TARGET"):
        return os.environ["MACOSX_DEPLOYMENT_TARGET"]
    release = platform.mac_ver()[0]
    return f"{release.split('.')[0]}.0" if release else None


def configure_target() -> list[str]:
    """OpenSSL's name for this Mac (Python on an Intel Mac may be universal2, so it is said rather than guessed);
    elsewhere Configure finds it itself."""
    if sys.platform != "darwin":
        return []
    return ["darwin64-arm64-cc"] if platform.machine() == "arm64" else ["darwin64-x86_64-cc"]


def tls_context():
    """A certificate check that works with python.org's Python on a Mac before its 'Install Certificates.command'
    ran: the system's own (truststore), else certifi's bundle; both come with pip."""
    import ssl
    for name in ("truststore", "pip._vendor.truststore"):
        try:
            return __import__(name, fromlist=["SSLContext"]).SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        except Exception:  # noqa: BLE001 - not there, or too old for this Python: try the next way
            continue
    ctx = ssl.create_default_context()
    for name in ("certifi", "pip._vendor.certifi"):
        try:
            ctx.load_verify_locations(cafile=__import__(name, fromlist=["where"]).where())
            break
        except Exception:  # noqa: BLE001
            continue
    return ctx


def download(url: str, sha256: str, dest: Path) -> None:
    h = hashlib.sha256()
    with urllib.request.urlopen(url, timeout=120, context=tls_context()) as r, open(dest, "wb") as f:
        for block in iter(lambda: r.read(1 << 20), b""):
            h.update(block)
            f.write(block)
    if h.hexdigest() != sha256:
        dest.unlink(missing_ok=True)
        raise BuildError(f"{url} did not match its SHA-256 (got {h.hexdigest()}), so it was not used")


def build_tools_missing() -> list[str]:
    missing = [t for t in ("make", "perl") if not shutil.which(t)]
    if not (shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")):
        missing.append("a C compiler")
    if sys.platform == "darwin" and subprocess.run(["xcode-select", "-p"], capture_output=True).returncode != 0:
        missing.append("Apple's Command Line Tools")   # /usr/bin/make and cc are only stand-ins without them
    return missing


def run_step(cmd: list[str], cwd: Path, env: dict, what: str) -> None:
    out = subprocess.run(cmd, cwd=cwd, env=env, text=True, capture_output=True, stdin=subprocess.DEVNULL)
    if out.returncode != 0:
        tail = "\n".join((out.stdout + out.stderr).strip().splitlines()[-15:])
        raise BuildError(f"{what} stopped (exit {out.returncode}):\n{tail}")


def build_openssl(prefix: Path, spec: dict = OPENSSL) -> Path:
    """Static OpenSSL in prefix (lib/libssl.a, lib/libcrypto.a, include/openssl). Kept for the next build of
    cryptography; a folder from a build that stopped is made again."""
    done = prefix / COMPLETE
    if done.is_file() and done.read_text().strip() == spec["sha256"]:
        return prefix
    missing = build_tools_missing()
    if missing:
        hint = " Install them with: xcode-select --install" if sys.platform == "darwin" else ""
        raise BuildError(f"building OpenSSL needs {', '.join(missing)}, which this computer does not have.{hint}")
    shutil.rmtree(prefix, ignore_errors=True)
    env = dict(os.environ)
    target = deployment_target()
    if target:
        env["MACOSX_DEPLOYMENT_TARGET"] = target
    jobs = str(max(1, os.cpu_count() or 1))
    with tempfile.TemporaryDirectory(prefix="snaplab-openssl-") as tmp:
        work = Path(tmp)
        archive = work / f"openssl-{spec['version']}.tar.gz"
        say(f"Downloading OpenSSL {spec['version']} and checking its SHA-256.")
        download(spec["url"], spec["sha256"], archive)
        with tarfile.open(archive) as t:
            if hasattr(tarfile, "data_filter"):
                t.extractall(work, filter="data")
            else:  # Python 3.11 before 3.11.4
                t.extractall(work)
        src = work / f"openssl-{spec['version']}"
        say(f"Building OpenSSL {spec['version']} into {prefix} (static libraries only; several minutes).")
        run_step(["perl", "Configure", *configure_target(), "no-shared", "no-tests", f"--prefix={prefix}",
                  f"--openssldir={prefix / 'ssl'}", "--libdir=lib"], src, env, "OpenSSL's Configure")
        run_step(["make", f"-j{jobs}"], src, env, "Building OpenSSL")
        run_step(["make", "install_sw"], src, env, "Installing OpenSSL")
    if not (prefix / "lib" / "libcrypto.a").is_file() or not (prefix / "include" / "openssl" / "ssl.h").is_file():
        raise BuildError(f"OpenSSL's build left no lib/libcrypto.a or include/openssl/ssl.h in {prefix}")
    done.write_text(spec["sha256"] + "\n")
    return prefix


def build_env(prefix: Path) -> dict:
    """What pip needs to build cryptography against the OpenSSL in prefix (read by openssl-sys)."""
    env = {**os.environ, "OPENSSL_DIR": str(prefix), "OPENSSL_STATIC": "1"}
    target = deployment_target()
    if target:
        env["MACOSX_DEPLOYMENT_TARGET"] = target
    return env


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    force = "--build-cryptography" in args
    args = [a for a in args if a != "--build-cryptography"]
    env = None
    version = None if force else cryptography_to_build()
    if force or version:
        if force:
            args = ["--no-binary=cryptography", *args]
            say(f"Building cryptography from its source with OpenSSL {OPENSSL['version']} (--build-cryptography).")
        else:
            say(f"PyPI has no ready-made cryptography {version} for this computer ({platform.system()} "
                f"{platform.machine()}), so it is built here with OpenSSL {OPENSSL['version']}: once, about 10 to 20 "
                "minutes on an older computer.")
        try:
            env = build_env(build_openssl(Path(sys.prefix) / f"openssl-{OPENSSL['version']}"))
        except (BuildError, OSError) as e:
            say(f"Could not prepare OpenSSL for cryptography: {e}")
            return 1
    out = pip("install", *args, env=env, capture=False)
    if out.returncode != 0 and env is not None:
        say("cryptography could not be built. The lines above say why; the OpenSSL it used is in "
            f"{env['OPENSSL_DIR']}.")
    return out.returncode


if __name__ == "__main__":
    sys.exit(main())
