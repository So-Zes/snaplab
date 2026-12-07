"""MCP servers a bot adds run inside the WSL worker (1.3.5).

Until 1.3.4 a bot's `mcp_server(action="add", command=...)` started the program on this PC with SnapLab's own rights,
outside the isolation that keeps bots away from the home network, the tailnet and the PC. Now the program runs in the
same isolation as a SnapCode job: the server's files are copied to ~/mcp/<name> on the worker, its packages are
installed there, and it talks JSON-RPC through SSH. Its internet goes through this PC's public-address check, as a
job's does.

Where there is no WSL worker (macOS, Linux, or Windows without the WSL workspace set up), a command a bot gives would
run on this PC, so it needs the user's Approve on a card, exactly like where=this_pc (connector_tools.mcp_server).
Servers the user adds in Settings or config.json keep running on this PC as before.
"""
from __future__ import annotations

import base64
import ipaddress
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
from urllib.parse import urlsplit

from .mcp_client import MCPError, StdioMCPClient

# Folders that are rebuilt on the worker (and would only slow the copy down).
SKIP_DIRS = {"node_modules", ".venv", ".venv-host", ".git", "__pycache__", ".snaplab", ".mypy_cache", ".pytest_cache"}


def server_files(folder: Path) -> dict[str, str]:
    """The server's own files, path -> base64, without installed packages or links."""
    out = {}
    folder = Path(folder)
    for here, dirs, names in os.walk(folder, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and not Path(here, d).is_symlink())
        for name in sorted(names):
            p = Path(here, name)
            if p.is_symlink() or not p.is_file():
                continue
            out[p.relative_to(folder).as_posix()] = base64.b64encode(p.read_bytes()).decode("ascii")
    return out


def has_worker() -> bool:
    """A WSL worker exists on this PC (set up, also when it waits for setup_wsl.py --resume after an update).
    Without one, a bot's command server has no isolated place to run and needs the user's approval."""
    try:
        from .harnesses import wsl
        return wsl.state() in ("ready", "stale")
    except Exception:  # noqa: BLE001 - no WSL on this system
        return False


class SandboxMCPClient(StdioMCPClient):
    """A stdio MCP server in the WSL worker. Keeps the worker running while the server runs."""

    def __init__(self, app, name: str, command: str, args=(), *, env: dict | None = None, cwd: str | None = None,
                 timeout_s: float | None = 0):
        super().__init__(name, command, args, env=env, cwd=cwd, timeout_s=timeout_s)
        self.app = app
        self._parts = None                   # (worker context, translator) of the running program
        self._sent = False                   # files go once per SnapLab start; packages stay on the worker

    def _cleanup(self) -> None:
        parts, self._parts = self._parts, None
        if not parts:
            return
        ctx, proxy = parts
        try:
            proxy.stop()
        except Exception:  # noqa: BLE001
            pass
        try:
            ctx.__exit__(None, None, None)
        except Exception:  # noqa: BLE001
            pass

    def _start(self) -> None:
        from .harnesses import wsl
        from .harnesses.remote import ssh_command
        from .harnesses.wsl_network import connect_public
        from .proxy import Translator
        self._cleanup()
        if not wsl.ready():
            raise MCPError(f"{self.name} runs in the WSL worker, which is not ready "
                           "(python tools/setup_wsl.py --resume)")
        ctx = wsl.worker()
        cfg = ctx.__enter__()
        token = secrets.token_urlsafe(32)
        try:
            self.app.guard.add(token)

            def no_model(_requested):
                raise ValueError("an MCP server has no model access")
            proxy = Translator(port=0, api_cfg=self.app.cfg["api"], slots=self.app.slots, key_fn=lambda: None,
                               token=token, log_path=self.app.store.path("logs", "proxy.log"),
                               redactor=self.app.redactor, resolve=no_model, restore_paths=False)
            addresses = cfg.get("host_addresses", [])
            proxy.egress = lambda host, port: connect_public(host, port, addresses, reject_self=True)
            if not proxy.start():
                raise MCPError(f"{self.name}: could not start its internet relay")
        except BaseException:
            ctx.__exit__(None, None, None)
            raise
        self._parts = (ctx, proxy)
        remote_port = 30000 + secrets.randbelow(30000)
        request = {"sid": "mcp-" + self.name, "mode": "mcp", "name": self.name, "token": token,
                   "command": [self.command, *self.args], "env": self.env, "relay_port": remote_port,
                   "host_addresses": cfg.get("host_addresses", [])}
        if self.cwd and not self._sent:
            request["files"] = server_files(Path(self.cwd))
        env = {k: v for k, v in os.environ.items() if k.upper() in
               {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "USERPROFILE", "HOME", "TEMP", "TMP", "PROGRAMDATA"}}
        try:
            self.proc = subprocess.Popen(ssh_command(cfg, proxy.port, remote_port), stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env,
                                         creationflags=0x08000000 if os.name == "nt" else 0)
            self.proc.stdin.write((json.dumps(request) + "\n").encode("utf-8"))
            self.proc.stdin.flush()
        except OSError as e:
            self._cleanup()
            raise MCPError(f"{self.name} could not start in the WSL worker ({e})") from None
        self._sent = True
        self.ready = False
        threading.Thread(target=self._read_out, args=(self.proc,), daemon=True, name=f"mcp-{self.name}").start()
        threading.Thread(target=self._read_err, args=(self.proc,), daemon=True).start()
        threading.Thread(target=self._watch, args=(self.proc,), daemon=True).start()

    def _watch(self, proc) -> None:
        proc.wait()
        if self.proc is proc or self.proc is None:
            self._cleanup()

    def close(self) -> None:
        super().close()
        self._cleanup()


# ---------------------------------------------------------------- addresses that need the user's approval

def _private(ip: str) -> bool:
    a = ipaddress.ip_address(ip.split("%")[0])
    if isinstance(a, ipaddress.IPv6Address) and a.ipv4_mapped:
        a = a.ipv4_mapped
    return (a.is_private or a.is_loopback or a.is_link_local or a.is_reserved or a.is_multicast
            or a.is_unspecified or a in ipaddress.ip_network("100.64.0.0/10")
            or (isinstance(a, ipaddress.IPv6Address) and a in ipaddress.ip_network("fd7a:115c:a1e0::/48")))


def inside_url(url: str) -> str:
    """Why this address points into the home (this PC, the LAN or the tailnet), or "" for a public one."""
    parts = urlsplit(url)
    host = (parts.hostname or "").rstrip(".").lower()
    if not host:
        return "it has no host name"
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".ts.net") or host.endswith(".local") \
            or host.endswith(".lan") or host.endswith(".home.arpa") or "." not in host:
        return f"{host} is a name inside the home network or the tailnet"
    try:
        if _private(host):
            return f"{host} is an address inside the home network, the tailnet or this PC"
        return ""
    except ValueError:
        pass
    try:
        found = {i[4][0] for i in socket.getaddrinfo(host, parts.port or 443, proto=socket.IPPROTO_TCP)}
    except OSError:
        return ""                            # unknown name: connecting fails anyway
    inside = sorted(ip for ip in found if _private(ip))
    return f"{host} leads to {inside[0]}, inside the home network, the tailnet or this PC" if inside else ""
