"""Pin SearXNG to a commit: writes snaplab/searxng_pin.json, which SnapLab installs (snaplab/searxng.py).

    python tools/searxng_pin.py              # the newest commit of SearXNG's master branch
    python tools/searxng_pin.py <commit>     # a commit of your choice (40 hexadecimal characters)

Needs git. It fetches only that commit's object, downloads the same source tarball SnapLab downloads, and checks that
the tarball's files are exactly that commit's tree (the check SnapLab repeats on every install). It also writes
snaplab/searxng_lock/: every Python package SearXNG and Granian need, for every platform and Python from 3.10, with
the hashes PyPI publishes (`uv pip compile --universal --generate-hashes`; needs uv). SearXNG has no
releases: every commit of master is a version (2026.12.1+6438ff578). After pinning, try it before committing the pin:
`python tools/setup_searxng.py` installs and starts it on this computer, `--search "test"` searches through it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from snaplab import searxng  # noqa: E402

REPO = "https://github.com/searxng/searxng"
LOWEST_PYTHON = "3.10"


def lock(requirements: bytes, server: bytes) -> dict:
    """Write snaplab/searxng_lock/{requirements,server}.txt; return what the pin records about them."""
    import hashlib
    import shutil
    uv = shutil.which("uv")
    if not uv:
        raise SystemExit("uv is needed for the hash-checked package lists (https://docs.astral.sh/uv/)")
    m = re.search(r"(?m)^granian(?:\[[^\]]*\])?==([\w.]+)\s*$", server.decode("utf-8"))
    searxng.LOCK_DIR.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="searxng-lock-") as tmp:
        inputs = {"requirements": requirements, "server": f"granian=={m.group(1)}\n".encode() if m else b""}
        for key, text in inputs.items():
            src = Path(tmp) / f"{key}.in"
            src.write_bytes(text)
            out = Path(tmp) / f"{key}.txt"
            subprocess.run([uv, "pip", "compile", str(src), "--universal", "--python-version", LOWEST_PYTHON,
                            "--generate-hashes", "--no-header", "--no-annotate", "--quiet", "-o", str(out)], check=True)
            body = out.read_text(encoding="utf-8").replace("\r\n", "\n")
            head = (f"# SearXNG's Python packages ({key}) with the SHA-256 of every file PyPI publishes for them, for every\n"
                    f"# platform and Python >= {LOWEST_PYTHON}. Written by tools/searxng_pin.py; installed with\n"
                    "# pip install --require-hashes --no-deps (snaplab/searxng.py).\n")
            with open(searxng.LOCK_DIR / f"{key}.txt", "w", encoding="utf-8", newline="") as f:
                f.write(head + body)
    version = subprocess.run([uv, "--version"], capture_output=True, text=True).stdout.strip()
    return {"requirements_from": hashlib.sha256(requirements).hexdigest(),
            "server_from": hashlib.sha256(server).hexdigest(), "made_with": version}


def git(*args, cwd=None) -> bytes:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True).stdout


def version(commit_object: bytes, commit: str) -> str:
    """SearXNG's own version string: the committer's date and the short commit (searx/version.py)."""
    m = re.search(rb"^committer .* (\d+) ([+-])(\d\d)(\d\d)$", commit_object, re.M)
    if not m:
        raise SystemExit("the commit object has no committer line")
    offset = (int(m.group(3)) * 60 + int(m.group(4))) * (-1 if m.group(2) == b"-" else 1)
    when = dt.datetime.fromtimestamp(int(m.group(1)), dt.timezone(dt.timedelta(minutes=offset)))
    return f"{when.year}.{when.month}.{when.day}+{commit[:9]}"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("commit", nargs="?", help="a commit of searxng/searxng (default: the newest on master)")
    a = ap.parse_args()
    commit = a.commit or git("ls-remote", REPO, "refs/heads/master").split()[0].decode()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise SystemExit("give the full 40-character commit id")
    with tempfile.TemporaryDirectory(prefix="searxng-pin-") as tmp:
        git("init", "-q", cwd=tmp)
        git("fetch", "-q", "--depth", "1", "--filter=tree:0", REPO, commit, cwd=tmp)
        obj = git("cat-file", "commit", commit, cwd=tmp)
        tree = searxng.commit_tree(obj, commit)
        pin = {"repo": REPO, "commit": commit, "version": version(obj, commit),
               "checked": dt.date.today().isoformat(), "commit_object": obj.decode("utf-8")}
        tarball = Path(tmp) / "source.tar.gz"
        print(f"Downloading {REPO}/archive/{commit}.tar.gz")
        searxng._download(f"{REPO}/archive/{commit}.tar.gz", tarball)
        searxng.verify_source(tarball, {**pin, "tree": tree})
        size = tarball.stat().st_size
        # The full profile turns on every engine this version ships turned off (searxng.engines_off).
        with tarfile.open(tarball) as tf:
            files = {m.name.split("/", 1)[-1]: m for m in tf.getmembers()}
            member = files["searx/settings.yml"]
            pin["engines_off"] = searxng.engines_off(tf.extractfile(member).read().decode("utf-8"))
            # the hash-checked package lists, made from this commit's own requirements files
            pin["packages"] = lock(tf.extractfile(files["requirements.txt"]).read(),
                                   tf.extractfile(files["requirements-server.txt"]).read())
    with open(searxng.PIN_FILE, "w", encoding="utf-8", newline="") as f:
        f.write(json.dumps(pin, indent=1) + "\n")
    searxng.load_pin()                                  # the written pin checks out as SnapLab reads it
    print(f"Pinned SearXNG {pin['version']} ({commit}); the {size:,}-byte tarball holds exactly tree {tree}; "
          f"{len(pin['engines_off'])} engines it ships turned off are turned on by the full profile; "
          f"package lists with hashes in {searxng.LOCK_DIR.name}/ ({pin['packages']['made_with']}).")


if __name__ == "__main__":
    main()
