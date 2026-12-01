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


class PrintLinkTest(unittest.TestCase):
    def test_a_computer_without_a_screen_gets_the_link_and_the_ssh_forward(self):
        from tools import launch
        with tempfile.TemporaryDirectory() as tmp:
            data = Path(tmp) / "data"
            data.mkdir()
            running = {"instance": hashlib.sha256(str(data.resolve()).encode()).hexdigest()}
            out = io.StringIO()
            with patch.object(launch, "probe", return_value=running), patch.object(launch, "choose_port", return_value=18575), \
                    patch.object(launch.webbrowser, "open", side_effect=AssertionError("no browser here")), redirect_stdout(out):
                result = launch.launch(data, 18575, print_link=True)
        text = out.getvalue()
        self.assertIn(result["url"], text)
        self.assertRegex(result["url"], r"^http://127\.0\.0\.1:18575/local#.{20,}")
        self.assertIn("ssh -L 18575:127.0.0.1:18575 ", text)

    def test_installer_prints_the_link_when_there_is_no_display_and_keeps_snaplab_on(self):
        text = (ROOT / "install.sh").read_text(encoding="utf-8")
        self.assertIn('[ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then browser="--print-link"', text)
        self.assertIn("enable-linger", text)
        self.assertIn("SNAPLAB_LINGER", text)


class RustXNGArchTest(unittest.TestCase):
    def test_64_bit_arm_linux_has_a_release(self):
        with patch.object(rustxng.sys, "platform", "linux"), patch.object(rustxng, "_machine", return_value="aarch64"):
            self.assertEqual(rustxng.asset(), rustxng.ASSETS[("linux", "aarch64")])

    def test_32_bit_system_on_a_64_bit_kernel_has_none(self):
        with patch.object(rustxng.sys, "platform", "linux"), patch.object(rustxng, "_machine", return_value="aarch64"), \
                patch.object(rustxng.sys, "maxsize", 2 ** 31 - 1):
            self.assertIsNone(rustxng.asset())


class SetupScriptTest(unittest.TestCase):
    def test_chrome_comes_from_google_on_x86_64_and_arm64(self):
        text = (ROOT / "tools" / "setup_linux_worker.sh").read_text(encoding="utf-8")
        self.assertIn("google-chrome-stable_current_$arch.deb", text)
        self.assertRegex(text, r"amd64\|arm64\)\s+echo 'Installing Google Chrome")

    @unittest.skipUnless(SH, "needs sh")
    def test_worker_memory_leaves_room_for_snaplab_on_small_boards(self):
        line = next(l for l in (ROOT / "tools" / "setup_worker.sh").read_text(encoding="utf-8").splitlines()
                    if l.startswith("max_mb="))
        sized = {}
        for total in (1950, 3950, 7950, 15950):
            out = subprocess.run([SH, "-c", f"total_mb={total}; {line}; echo $max_mb"], capture_output=True, text=True)
            sized[total] = int(out.stdout.strip())
        self.assertEqual(sized, {1950: 975, 3950: 2414, 7950: 6414, 15950: 14414})

    @unittest.skipUnless(SH, "needs sh")
    def test_raspberry_pi_memory_controller_is_turned_on_for_the_next_start(self):
        lines = (ROOT / "tools" / "setup_linux_worker.sh").read_text(encoding="utf-8").splitlines()
        start = next(i for i, l in enumerate(lines) if l.startswith("if ! grep -qw memory /sys/fs/cgroup/cgroup.controllers"))
        end = next(i for i in range(start, len(lines)) if lines[i] == "fi")
        block = "\n".join(lines[start:end + 1])
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp).as_posix()
            for name, text in (("controllers", "cpuset cpu io pids\n"),
                               ("proc-cmdline", "coherent_pool=1M cgroup_disable=memory console=tty1 root=PARTUUID=1-02\n")):
                Path(tmp, name).write_text(text, encoding="utf-8", newline="\n")
            Path(tmp, "firmware").mkdir()
            Path(tmp, "firmware", "cmdline.txt").write_text("console=tty1 root=PARTUUID=1-02 rootwait\n",
                                                            encoding="utf-8", newline="\n")
            block = (block.replace("/sys/fs/cgroup/cgroup.controllers", f"{t}/controllers")
                     .replace("/proc/cmdline", f"{t}/proc-cmdline").replace("/boot/", f"{t}/"))
            for _ in range(2):          # a second run adds nothing
                out = subprocess.run([SH, "-c", block], capture_output=True, text=True)
                self.assertIn("Restart this computer once", out.stdout)
            self.assertEqual(Path(tmp, "firmware", "cmdline.txt").read_text(encoding="utf-8"),
                             "console=tty1 root=PARTUUID=1-02 rootwait cgroup_enable=memory\n")
            self.assertTrue(Path(tmp, "firmware", "cmdline.txt.before-snaplab").is_file())


if __name__ == "__main__":
    unittest.main()
