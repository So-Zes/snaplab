"""Pin SearXNG to a commit: writes snaplab/searxng_pin.json, which SnapLab installs (snaplab/searxng.py).

    python tools/searxng_pin.py              # the newest commit of SearXNG's master branch
    python tools/searxng_pin.py <commit>     # a commit of your choice (40 hexadecimal characters)

Needs git. It fetches only that commit's object, downloads the same source tarball SnapLab downloads, and checks that
the tarball's files are exactly that commit's tree (the check SnapLab repeats on every install). SearXNG has no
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
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from snaplab import searxng  # noqa: E402

REPO = "https://github.com/searxng/searxng"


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
    with open(searxng.PIN_FILE, "w", encoding="utf-8", newline="") as f:
        f.write(json.dumps(pin, indent=1) + "\n")
    searxng.load_pin()                                  # the written pin checks out as SnapLab reads it
    print(f"Pinned SearXNG {pin['version']} ({commit}); the {size:,}-byte tarball holds exactly tree {tree}.")


if __name__ == "__main__":
    main()
