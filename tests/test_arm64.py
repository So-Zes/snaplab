"""ARM64 and Raspberry Pi pieces that can be checked on any OS: the browser in the job sandbox, the one-use link on a
computer without a screen, RustXNG on a 32-bit system, and the memory sizing and boot switch in the setup scripts."""
import hashlib
import io
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

from snaplab import rustxng
from snaplab.harnesses import remote_worker

ROOT = Path(__file__).resolve().parents[1]
SH = shutil.which("sh")


def binds(cmd):
    return [cmd[i + 1].replace("\\", "/") for i, a in enumerate(cmd) if a == "--ro-bind"]


class SandboxBrowserTest(unittest.TestCase):
    """/usr/local/bin/chromium links to /opt/google/chrome/chrome, which a job saw only on the WSL worker."""

    def command(self, wsl):
        real = Path.exists
        chrome = lambda p: str(p).replace("\\", "/") == "/opt/google/chrome" or real(p)
        env = {k: v for k, v in os.environ.items() if k != "SNAPLAB_WSL"}
        if wsl:
            env["SNAPLAB_WSL"] = "1"
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, env, clear=True), \
                patch.object(remote_worker.Path, "exists", chrome):
            root = Path(tmp)
            return remote_worker.isolated_command(["true"], root / "job", root / "home", root / "config")

    def test_linux_jobs_see_google_chrome_read_only(self):
        self.assertIn("/opt/google/chrome", binds(self.command(wsl=False)))

    def test_the_wsl_command_is_unchanged(self):
        # wsl_runtime.py binds /opt/google/chrome itself, in its stricter sandbox.
        self.assertNotIn("/opt/google/chrome", binds(self.command(wsl=True)))


if __name__ == "__main__":
    unittest.main()
