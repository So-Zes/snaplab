"""Settings: built-in defaults, overlaid by config.json (git-ignored), overlaid by a few environment variables.

Nothing personal lives in the code. Machine-specific values (paths, tailnet name, lock folder) come from
config.json or are detected at run time (for example the public URL from `tailscale status`).
"""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent      # the repository folder
WEB = ROOT / "web"

def limit(value) -> float:
    """A configured cap: 0, empty or missing means no limit (math.inf). SnapLab is for long-running work, so caps
    that end work are off by default; only guards against hangs and machine damage keep a value."""
    try:
        value = float(value or 0)
    except (TypeError, ValueError):
        return float("inf")
    return value if value > 0 else float("inf")


def wait_s(value) -> float | None:
    """A configured wait in seconds for a socket or a subprocess: 0, empty or missing means no time limit (None).
    Such waits end when the work is stopped, not by the clock."""
    v = limit(value)
    return None if v == float("inf") else v


DEFAULTS: dict = {
    "listen_host": "127.0.0.1",
    "listen_port": 18445,
    "tailscale_https_port": 8445,
    "public_url": None,              # detected from tailscale when empty
    "data_dir": "data",              # relative to the repository folder, or absolute
    "projects_dir": None,            # default: <data_dir>/projects
    "api": {
        "base_url": "https://api.example.com/v1",
        "model": "configure-model",
        "api_key_env": "SNAPLAB_API_KEY",
        "context_limit": 131072,
        "key_expires": None,         # "YYYY-MM-DD" if your key has an end date
        "chat_effort": "low",        # talking: low (the first call of a turn)
        "after_tools_effort": "medium",   # once a turn has called a tool, the next calls think more (measured: low
                                          # kept working after the task was done in 3 of 5 tasks, medium in 0)
        "desktop_effort": "low",
        "work_max_tokens": 0,        # 0 = the provider decides how long a SnapCode model reply may be
        "work_effort": "medium",     # sessions and research: medium
        "timeout_s": 0,              # a model request: 0 = no time limit (Stop ends it)
        # The provider's Cloudflare front blocks the default Python user agent, so we name ourselves.
        "user_agent": "snaplab/0.1",
    },
    "slots": {
        "dir": None,                 # default: <data_dir>/locks. Point it at a shared folder to share the limit with other tools.
        "count": 2,
        "session_max": 0,            # 0 = session work may use every slot (set a number to keep some for chats)
        "background_max": 1,         # room summaries and the memory tidy: at most this many (they always wait last)
    },
    # data/qwen_log: a local record of model replies for troubleshooting (qwen_log.py). Days older than keep_days are
    # removed (0 = keep every day); enabled false writes nothing.
    "qwen_log": {"enabled": True, "keep_days": 30},
    "proxy": {"port": 18432},
    # searxng: installed and started by SnapLab (searxng.py; "port", or "url" for one you run yourself).
    # rustxng: only a copy an earlier SnapLab downloaded (its source left GitHub in November 2026).
    "search": {"provider": "auto", "cooldown_minutes": 30, "searxng": {"enabled": True}, "rustxng": {"enabled": True}},
    # Experimental: a decision model watches quiet work and wakes a bot (decision_watch.py; on by default since
    # 1.1.6, idle until OPENROUTER_API_KEY is set; the switch is in Settings > Experiments).
    "decision_watch": {"enabled": True},
    "push": {"subject": "mailto:snaplab@example.com"},
    # Caps that end long work are 0 = no limit (see limit()): tool steps and reply tokens per bot turn, model calls
    # and minutes per SnapCode turn, a test run, a quiet Codex, continuations a bot makes on its own.
    "chat": {"history_messages": 24, "max_steps": 0, "max_tokens": 0},
    "sessions": {"max_steps": 0, "max_api_calls": 0, "codex_timeout_min": 0, "test_timeout_s": 0,
                 "idle_timeout_s": 0, "auto_continue": 0},
    # Finished SnapCode copies give their disk space back after `days` (`review_days` while not marked reviewed); the
    # newest `keep` copies of each project stay whole. With less than `low_free_gb` free they go sooner.
    # The branches stay (workspace_tidy.py). enabled false: never.
    "workspace_tidy": {"enabled": True, "days": 3, "keep": 2, "review_days": 14, "low_free_gb": 20},
    "require_tailscale_user": True,
    "local_mode": False,            # explicitly enabled by the first-run launcher; legacy installs keep their gate
    "owner_login": None,             # detected from tailscale when empty
    "tailscale_exe": None,
    "manage_tailscale_serve": True,
    "harness_plugins": [],
    "tool_dirs": None,               # folders with tool plugins; None = plugins/tools and <data>/plugins/tools
    "mcp_servers": {},               # external MCP servers whose tools bots may use (see snaplab/mcp_client.py)
    "task_name": "SnapLab",
    # Providers and models (see snaplab/models.py and docs/extending.md). Empty = derived from "api" above.
    "providers": {},
    "models": {},
    "routing": {},
    "sse_seconds": 900,
    "memory_chars": 0,               # a bot's long-term memory; 0 = no size limit
    "user_note_chars": 0,            # data/shared/user.md, what every bot knows about the user; 0 = no size limit
    # Background upkeep that calls the model (see snaplab/background.py); it always waits behind chats.
    "summary": {"enabled": True, "every_messages": 20, "recent_tokens": 6000, "max_tokens": 1000, "min_recent": 6,
                "effort": "low", "input_tokens": 9000},
    "memory_tidy": {"enabled": True, "hour": 3, "every_days": 1, "min_chars": 1200, "effort": "low"},
    # What a bot sees per call (context.py).
    # Measured with the Snapscribe model (2026-11-01): first token after ~2.6 s at 16K, ~6 s at 32K, ~12 s at 64K for a new
    # context; quality held to 64K. Chats and rooms stop at 32K; background sessions may use up to 64K.
    "context": {"target_tokens": 16000, "summarize_tokens": 24000, "max_tokens": 32000, "session_max_tokens": 64000,
                # memory_tokens, user_tokens, summary_tokens, brief_tokens and recent_tokens are sized from each
                # model's window when not set here (context.budgets).
                "message_tokens": 900, "history_messages": 40},
    "context_builder": None,         # "module:Class" to replace the default context builder
    # Proposal cards: which bot actions wait for the user's approval ("always" | "after_web" | "never")
    "approvals": {},                 # Explicit overrides only; every action defaults to "never" (tools.py).
    "max_bots": None,                # no limit; set a number to cap how many bots may exist
    "rooms": {"default_responder": "all"},  # all members can choose to speak or stay silent
    "bot_conversations": {"max_consecutive": 0, "max_hourly": 0},   # 0 = no limit
    # Spaces' apps may load and connect to https addresses (the owner's decision of 2026-12-01; false turns it off).
    # They keep their own opaque origin either way, so SnapLab's cookie and API stay out of reach.
    "spaces": {"web": True},
    "codex": {"read_paths": [], "backend": "local",
              "remote": {"host": None, "user": "snaplab", "ssh_exe": "ssh", "ssh_port": 22,
                         "codex_bin": ".local/bin/codex"}},
    # Exit guard: besides the API key, environment variables whose values must never leave SnapLab
    "guard": {"secret_env": []},     # extra folders the Codex sandbox may read (the Python install is added automatically)
}


def _merge(base: dict, over: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if k.startswith("_"):
            continue
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def config_path() -> Path:
    env = os.environ.get("SNAPLAB_CONFIG")
    return Path(env) if env else ROOT / "config.json"


def load(path: Path | None = None, overrides: dict | None = None) -> dict:
    """Return the effective settings. SNAPLAB_DATA overrides data_dir (handy for tests and trial runs)."""
    p = Path(path) if path else config_path()
    data = {}
    if p.exists():
        # utf-8-sig: a file saved with a BOM (PowerShell 5.1 Out-File, some editors) still starts (2026-12-02)
        data = json.loads(p.read_text(encoding="utf-8-sig"))
    defaults = DEFAULTS
    # Existing pre-installer configurations may omit the old api fields. Preserve their
    # previous effective values; new/no-config and explicit local installs use neutral defaults.
    if p.exists() and not data.get("local_mode") and not (overrides or {}).get("local_mode"):
        from .presets import snapscribe
        preset = snapscribe(data)
        defaults = _merge(DEFAULTS, {"api": {"base_url": preset["base_url"],
            "model": preset["model"], "api_key_env": "SNAPSCRIBE_API_KEY"}, "slots": {"count": 3}})
    cfg = _merge(defaults, data)
    cfg = _merge(cfg, overrides or {})
    cfg["_legacy_api_names"] = defaults is not DEFAULTS
    if (cfg["_legacy_api_names"] and "context_limit" not in (data.get("api") or {})
            and "context_limit" not in ((overrides or {}).get("api") or {})
            and str(cfg["api"].get("base_url") or "").rstrip("/") == preset["base_url"].rstrip("/")):
        cfg["api"]["context_limit"] = preset["context_limit"]   # Snapscribe v1.2's window (1.3.6), unless config.json names one
    if os.environ.get("SNAPLAB_DATA"):
        cfg["data_dir"] = os.environ["SNAPLAB_DATA"]
    if os.environ.get("SNAPLAB_PORT"):
        cfg["listen_port"] = int(os.environ["SNAPLAB_PORT"])
    data_dir = Path(cfg["data_dir"])
    if not data_dir.is_absolute():
        data_dir = ROOT / data_dir
    cfg["data_dir"] = str(data_dir.resolve())
    proj = cfg.get("projects_dir")
    cfg["projects_dir"] = str(Path(proj).resolve()) if proj else str(data_dir.resolve() / "projects")
    slots_dir = cfg["slots"].get("dir")
    cfg["slots"]["dir"] = str(Path(slots_dir).resolve()) if slots_dir else str(data_dir.resolve() / "locks")
    cfg["slots"]["count"] = max(1, int(cfg["slots"].get("count") or 2))
    provider_file = data_dir.resolve() / "provider.json"
    added: set = set()
    if provider_file.exists():
        overlay = json.loads(provider_file.read_text(encoding="utf-8-sig"))
        added = set((overlay.get("models") or {}) if isinstance(overlay, dict) else {}) - set(cfg.get("models") or {})
        cfg = _merge(cfg, overlay)
    if cfg.get("local_mode"):
        cfg["public_url"] = f"http://127.0.0.1:{cfg['listen_port']}"
        cfg["require_tailscale_user"] = False
        cfg["manage_tailscale_serve"] = False
        cfg["proxy"]["port"] = 0   # choose a free translator port for this local instance
    from .models import derive
    derive(cfg)
    # Models from config.json and the defaults (Settings can remove only the ones added there, in provider.json).
    cfg["config_models"] = sorted(set(cfg.get("models") or {}) - added)
    return cfg
