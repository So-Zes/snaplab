"""Install, start, check or remove the SearXNG that SnapLab uses for web search (snaplab/searxng.py), in the foreground.

    python tools/setup_searxng.py                     # install the pinned version (or update to it) and start it
    python tools/setup_searxng.py --profile clean     # the same with another profile (full, standard, clean)
    python tools/setup_searxng.py --search "query"    # also search through it once and print what came back
    python tools/setup_searxng.py --stop              # stop it
    python tools/setup_searxng.py --remove            # stop it and delete it (on Windows, its WSL distribution)

SnapLab does the same by itself, in the background, when it starts. This is for doing it by hand and watching each
step (a Raspberry Pi over SSH, a new pin). SnapLab starts it again with the profile chosen in Settings > Web search.
SNAPLAB_SEARXNG_HOME, SNAPLAB_SEARXNG_DISTRO (Windows) and --port give a test a separate copy.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from snaplab import searxng, websearch  # noqa: E402

STEPS = {"system": "Preparing its Linux environment in WSL", "source": "Downloading and checking the source",
         "packages": "Installing its Python packages", "start": "Starting it"}


class Shown(searxng.SearXNG):
    def _set_step(self, step):
        if step != self.step:
            print(f"- {STEPS.get(step, step)}", flush=True)
        super()._set_step(step)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--profile", choices=searxng.PROFILES, default="full")
    ap.add_argument("--port", type=int, default=searxng.PORT)
    ap.add_argument("--search", metavar="QUERY")
    ap.add_argument("--stop", action="store_true")
    ap.add_argument("--remove", action="store_true")
    a = ap.parse_args()
    sx = Shown({"profile": a.profile, "port": a.port})
    if not sx.supported():
        raise SystemExit("SearXNG needs a 64-bit system." if sx.reason == "32bit" else f"SearXNG does not run on {sx.reason}.")
    if a.remove or a.stop:
        sx.remove() if a.remove else sx.backend.stop()
        print("SearXNG was removed." if a.remove else "SearXNG was stopped.")
        return
    pin = sx.pin
    print(f"SearXNG {pin['version']} ({pin['commit']}), profile {a.profile}, "
          f"{'in the WSL distribution ' + sx.backend.distro if sx.backend.kind == 'wsl' else 'in ' + str(searxng.home())}")
    started = time.monotonic()
    ok = sx.install()
    if not ok:
        raise SystemExit(f"SearXNG is not running: {sx.error or sx.state}. The log is in {searxng.home()}.")
    print(f"Ready at {sx.url} after {time.monotonic() - started:.0f} s.")
    if a.search:
        out = websearch.search_searxng(a.search, 5, sx.url)
        print(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
