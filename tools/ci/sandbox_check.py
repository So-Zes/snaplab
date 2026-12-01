"""Run as the worker account by tools/ci/worker-checks.sh: Chrome must start inside a SnapCode job's sandbox.

The job folder (argument, relative to the home folder) holds the helpers in .snaplab/, as a real turn has them.
The command is built by the same remote_worker functions a turn uses: Bubblewrap, in a systemd scope with the
job's memory limit.
"""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

home = Path.home()
job = home / sys.argv[1]
spec = importlib.util.spec_from_file_location("remote_worker", job / ".snaplab" / "remote_worker.py")
worker = importlib.util.module_from_spec(spec)
spec.loader.exec_module(worker)
(job / "index.html").write_text(
    "<!doctype html><title>sandbox</title><canvas id=c></canvas>"
    "<script>document.title += ' ' + (document.getElementById('c').getContext('webgl') ? 'webgl' : 'no-webgl')</script>",
    encoding="utf-8")
script = ("node .snaplab/browser.mjs open index.html eval:document.title --no-shot; "
          "status=$?; node .snaplab/browser.mjs stop >/dev/null 2>&1; exit $status")
env = {"HOME": str(home), "PATH": f"{home}/.local/bin:/usr/local/bin:/usr/bin:/bin", "LANG": "C.UTF-8",
       "XDG_RUNTIME_DIR": f"/run/user/{os.getuid()}", "DBUS_SESSION_BUS_ADDRESS": f"unix:path=/run/user/{os.getuid()}/bus"}
command = worker.limited_command(worker.isolated_command(["/bin/sh", "-c", script], job, home, job / "config"))
result = subprocess.run(command, cwd=job, env=env, capture_output=True, text=True)
print(result.stdout[-1500:])
if result.stderr.strip():
    print(result.stderr[-1500:], file=sys.stderr)
sys.exit(0 if result.returncode == 0 and '"sandbox webgl"' in result.stdout else 1)
