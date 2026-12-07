"""MCP servers added in Settings (phone or PC): kept in <data>/mcp_servers.json, merged with "mcp_servers" in
config.json. Secret environment values and tokens go to the OS credential store; the file only names them.

A server is tested before it is saved: SnapLab starts it (or connects to its URL) and lists its tools. Its tools then
reach chat bots (unless "chat" is off) and SnapCode sessions, Pi and Codex alike, through the snaplab_web bridge
(web_mcp.py), without a restart.

Accepted input:
- a command line ("npx -y @modelcontextprotocol/server-filesystem C:\\Users\\me\\Documents") with KEY=value lines,
- a URL (Streamable HTTP) with an optional token,
- the JSON most MCP servers document for Claude Desktop, Claude Code or Cursor: {"mcpServers": {"name": {...}}}.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from . import credentials
from .mcp_client import SERVER_RE, MCPError, make_client

FILE = "mcp_servers.json"
ENV_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
TEST_TIMEOUT_S = 120          # `npx -y` downloads the package on first use
SANDBOX_TEST_TIMEOUT_S = 900  # WSL worker start + pip/npm install inside it


def read(app) -> dict:
    data = app.store.read_json(FILE, {})
    return data if isinstance(data, dict) else {}


def merged(app) -> dict:
    """Servers from config.json, services connected in Settings > Connectors (connectors.py) and those added in
    Settings > MCP (Settings wins on a name clash)."""
    from . import connectors
    return {**(app.cfg.get("mcp_servers") or {}), **connectors.mcp_entries(app), **read(app)}


def secret(target: str) -> str | None:
    return credentials.read_credential(target)


SECRET_PARTS = {"TOKEN", "TOKENS", "KEY", "KEYS", "APIKEY", "SECRET", "SECRETS", "PASSWORD", "PASSWD", "PASS",
                "PASSPHRASE", "CREDENTIAL", "CREDENTIALS", "AUTH", "COOKIE", "BEARER", "PAT"}


def is_secret_name(key: str) -> bool:
    """An environment variable whose name says it holds a secret: a part such as TOKEN, KEY, SECRET or PASSWORD
    (GITHUB_TOKEN, OPENAI_API_KEY, DB_PASSWORD), or a name ending in one (APIKEY, CLIENTSECRET)."""
    name = str(key or "").upper()
    parts = [p for p in re.split(r"[^A-Z0-9]+", name) if p]
    return any(p in SECRET_PARTS for p in parts) or name.endswith(("TOKEN", "APIKEY", "SECRET", "PASSWORD"))


def secret_values(conf: dict) -> list[str]:
    """The values of a server that the exit guard must hide: its token and its secret environment values."""
    out = []
    if not isinstance(conf, dict):
        return out
    marked = set(conf.get("secret_env") or [])
    for key, target in (conf.get("env_secrets") or {}).items():
        if key in marked or is_secret_name(key):
            value = secret(target)
            if value:
                out.append(value)
    for key, value in (conf.get("env") or {}).items() if isinstance(conf.get("env"), dict) else ():
        if value and (key in marked or is_secret_name(key)):       # written in config.json
            out.append(str(value))
    if conf.get("bearer_secret"):
        value = secret(conf["bearer_secret"])
        if value:
            out.append(value)
    if conf.get("bearer_env") and os.environ.get(conf["bearer_env"]):
        out.append(os.environ[conf["bearer_env"]])
    return out


def normalize_name(raw: str) -> str:
    name = re.sub(r"[^a-z0-9]", "", str(raw or "").lower())
    name = re.sub(r"^[0-9]+", "", name)[:16]
    if not SERVER_RE.match(name):
        raise ValueError("Name the server with 2 to 16 letters or digits, starting with a letter.")
    return name


def split_command(text: str) -> tuple[str, list[str]]:
    """Split a command line the way people paste it on Windows: quotes group words, backslashes stay."""
    parts = [a if a else b for a, b in re.findall(r'"([^"]*)"|(\S+)', str(text or "").strip())]
    if not parts:
        raise ValueError("Enter the command that starts the server.")
    return parts[0], parts[1:]


def parse_env(value) -> dict:
    if isinstance(value, dict):
        items = value.items()
    else:
        items = []
        for line in str(value or "").splitlines():
            if not line.strip():
                continue
            if "=" not in line:
                raise ValueError("Write environment values as KEY=value, one per line.")
            key, val = line.split("=", 1)
            items.append((key.strip(), val.strip()))
    env = {}
    for key, val in items:
        if not ENV_RE.match(str(key)):
            raise ValueError(f"{key!r} is not a valid environment variable name.")
        env[str(key)] = str(val)
    return env


def from_json(text: str) -> list[tuple[str, dict]]:
    """[(name, spec)] from the usual client configuration JSON, or a single server object."""
    try:
        data = json.loads(text)
    except ValueError:
        raise ValueError("The JSON could not be read. Paste the whole block, including the outer braces.") from None
    if not isinstance(data, dict):
        raise ValueError("Paste a JSON object.")
    group = data.get("mcpServers") or data.get("mcp_servers") or data.get("servers")
    if isinstance(group, dict):
        items = list(group.items())
    elif "command" in data or "url" in data:
        items = [(data.get("name") or "server", data)]
    else:
        items = [(k, v) for k, v in data.items() if isinstance(v, dict) and ("command" in v or "url" in v)]
    if not items:
        raise ValueError("No server found. Look for a block with \"command\" or \"url\".")
    out = []
    for name, spec in items:
        if not isinstance(spec, dict):
            continue
        kind = str(spec.get("type") or spec.get("transport") or "").lower()
        if kind == "sse":
            raise ValueError(f"{name}: the old SSE transport is not supported. Use the server's streamable HTTP URL "
                             "or its command.")
        token = None
        headers = spec.get("headers")
        if headers is not None and not isinstance(headers, dict):
            # 2026-12-02: a list or a string here was a 500 (AttributeError)
            raise ValueError(f"{name}: \"headers\" must be an object such as {{\"Authorization\": \"Bearer ...\"}}.")
        auth = next((str(v) for k, v in (headers or {}).items() if str(k).lower() == "authorization"), "")
        if auth.lower().startswith("bearer "):
            token = auth[7:].strip()
        args = spec.get("args") or []
        if isinstance(args, str):                 # "args": "-y some-server" (one string instead of a list)
            first, rest = split_command(args) if args.strip() else ("", [])
            args = [first, *rest] if first else []
        elif not isinstance(args, list):
            raise ValueError(f"{name}: \"args\" must be a list of words.")
        out.append((name, {"command": spec.get("command"), "args": [str(a) for a in args],
                           "env": parse_env(spec.get("env") or {}), "url": spec.get("url"), "token": token}))
    return out


def _target(app, name: str, key: str) -> str:
    base = hashlib.sha256(str(Path(app.cfg["data_dir"]).resolve()).encode()).hexdigest()[:12]
    return f"SNAPLAB_MCP_{base}_{name}_{key}"[:200]


def tool_names(app, name: str) -> list[str]:
    return sorted(n for n, t in (getattr(app, "plugin_tools", None) or {}).items()
                  if (getattr(t, "mcp", None) or {}).get("server") == name)


def view(app) -> list[dict]:
    mine = read(app)
    errors = getattr(app, "mcp_errors", {}) or {}
    out = []
    for name, conf in merged(app).items():
        if not isinstance(conf, dict):
            continue
        source = "settings" if name in mine else "connector" if conf.get("connector") else "config"
        out.append({"name": name, "label": conf.get("label") or name, "source": source,
                    "kind": "command" if conf.get("command") else "url",
                    "command": " ".join([conf.get("command") or ""] + [str(a) for a in conf.get("args") or []]).strip(),
                    "url": conf.get("url"), "env_keys": sorted(set(conf.get("env") or {}) | set(conf.get("env_secrets") or {})),
                    "enabled": conf.get("enabled") is not False, "chat": conf.get("chat") is not False,
                    "tools": tool_names(app, name), "error": errors.get(name), "added_by": conf.get("added_by")})
    return out


def check(name: str, conf: dict, env: dict, token: str | None) -> list[dict]:
    """Start (or connect to) the server once and list its tools. Raises ValueError with a readable reason."""
    # In the WSL worker the first start also boots the worker and installs the packages there.
    probe = {**conf, "env": env, "timeout_s": SANDBOX_TEST_TIMEOUT_S if conf.get("sandbox") else TEST_TIMEOUT_S}
    probe.pop("env_secrets", None)
    client = make_client(name, probe)
    if token is not None and hasattr(client, "token"):
        client.token = token
    try:
        return client.list_tools()
    except MCPError as e:
        hint = ""
        old = re.search(r"Node\.js v(\d+)\.", str(e))
        if old and int(old.group(1)) < 20:
            hint = f" This server needs a newer Node.js (20 or later; this PC has {old.group(1)})."
        elif "could not start" in str(e) and conf.get("command") in ("npx", "node", "npm"):
            hint = " Install Node.js (nodejs.org) and try again."
        raise ValueError(f"The server did not answer: {e}{hint}") from None
    finally:
        client.close()


def add(app, name: str, *, command: str | None = None, args=None, url: str | None = None, env=None,
        token: str | None = None, label: str | None = None, chat: bool = True, replace: bool = False,
        secret_env=None, cwd: str | None = None, about: str | None = None, added_by: str | None = None,
        sandbox: str | None = None) -> dict:
    """secret_env: names of environment values the user marked as secret (besides names such as *_TOKEN, *_KEY).
    cwd: the folder a command runs in (a server a bot registered from a project, connector_tools.py); about: what
    bots are told it is for; added_by: the bot that registered it."""
    name = normalize_name(name)
    if name in merged(app) and not replace:
        raise ValueError(f"A server named {name} already exists. Remove it first or choose another name.")
    env = parse_env(env or {})
    conf: dict = {"label": (str(label).strip() or name)[:40] if label else name, "chat": bool(chat)}
    if cwd:
        conf["cwd"] = str(cwd)
    if about:
        conf["about"] = str(about).strip()[:600]
    if added_by:
        conf["added_by"] = str(added_by)
    if sandbox and command:
        conf["sandbox"] = sandbox            # "wsl": runs in the WSL worker (mcp_sandbox.py)
    if command:
        if args is None:
            command, args = split_command(command)
        conf.update(command=str(command), args=[str(a) for a in args])
    elif url:
        if not re.match(r"^https?://", str(url)):
            raise ValueError("The URL must start with http:// or https://.")
        conf["url"] = str(url).strip()
    else:
        raise ValueError("Enter a command or a URL.")
    tools = check(name, conf, env, token)
    # Only secrets go to the exit guard (never repeated in replies, logs or tool results): the token, values whose
    # name says they are secret, and values the user marked. Until 2026-12-02 every value of 8 characters or more did,
    # so an ordinary one (VAULT_PATH=C:\Users\me\Notes) was replaced everywhere by "[secret removed by SnapLab]".
    marked = [k for k in (secret_env or []) if k in env]
    if marked:
        conf["secret_env"] = marked
    for key, value in env.items():
        if key in marked or is_secret_name(key):
            app.guard.add(value)
    if token:
        app.guard.add(token)
    if env:
        conf["env_secrets"] = {}
        for key, value in env.items():
            target = _target(app, name, key)
            credentials.write_credential(target, value)
            conf["env_secrets"][key] = target
    if token:
        conf["bearer_secret"] = _target(app, name, "TOKEN")
        credentials.write_credential(conf["bearer_secret"], token)
    data = read(app)
    data[name] = conf
    app.store.write_json(FILE, data)
    # Only this server starts (the others keep running), with the test's patience: a second start of a slow
    # server (npx) within the short start-up wait would leave it without tools until it is tested again.
    app.reload_mcp(start_timeout_s=TEST_TIMEOUT_S, only=name)
    app.log(f"MCP server {name} added in Settings ({len(tools)} tools)")
    return {"server": name, "tools": [t.get("name") for t in tools], "servers": view(app)}


def add_json(app, text: str, chat: bool = True) -> dict:
    results = []
    for raw_name, spec in from_json(text):
        try:
            name = normalize_name(raw_name)
            if spec.get("command"):
                r = add(app, name, command=spec["command"], args=spec["args"], env=spec["env"], label=raw_name, chat=chat)
            else:
                r = add(app, name, url=spec.get("url"), token=spec.get("token"), label=raw_name, chat=chat)
            results.append({"name": name, "ok": True, "tools": r["tools"]})
        except ValueError as e:
            results.append({"name": str(raw_name), "ok": False, "error": str(e)})
    return {"results": results, "servers": view(app)}


def remove(app, name: str) -> dict:
    data = read(app)
    conf = data.pop(name, None)
    if conf is None:
        from . import connectors
        if name in connectors.read(app)["mcp"]:          # a service connected in Settings > Connectors
            connectors.disconnect(app, name)
            return {"servers": view(app)}
        raise ValueError("Only servers added in Settings can be removed here; others are in config.json.")
    for target in list((conf.get("env_secrets") or {}).values()) + [conf.get("bearer_secret")]:
        if target:
            credentials.delete_credential(target)
    app.store.write_json(FILE, data)
    app.reload_mcp(only=name)
    from .mcp_client import forget_cached
    forget_cached(app.cfg, name)
    app.log(f"MCP server {name} removed in Settings")
    return {"servers": view(app)}


def update(app, name: str, *, enabled=None, chat=None) -> dict:
    data = read(app)
    if name not in data:
        raise ValueError("Only servers added in Settings can be changed here; others are in config.json.")
    if enabled is not None:
        data[name]["enabled"] = bool(enabled)
    if chat is not None:
        data[name]["chat"] = bool(chat)
    app.store.write_json(FILE, data)
    app.reload_mcp(only=name)
    return {"servers": view(app)}


def retest(app, name: str) -> dict:
    """List the tools again (a server that was down at start, or one that changed)."""
    app.reload_mcp(start_timeout_s=TEST_TIMEOUT_S, only=name)
    return {"servers": view(app)}
