"""First-run provider setup. Called only by a paired device on the local origin."""
from __future__ import annotations

import hashlib
import json
import secrets
import copy
import shutil
import time
import threading
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

from . import credentials
from .models import ModelRegistry, derive
from .presets import presets
from .provider_protocol import prepare, open_request
from .slots import Slots

_LOCK = threading.Lock()


class SetupError(ValueError):
    def __init__(self, code):
        super().__init__("Provider connection failed. Check the key, account and selected model.")
        self.error_code = code


def needed(app):
    # A lead bot means SnapLab is set up, also when settings.json was lost (store.Store._recover_settings)
    return bool(app.cfg.get("local_mode") and not app.store.path("provider.json").exists()
                and not app.store.settings().get("onboarded") and not app.store.orchestrator())


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def validate_fields(body):
    url = str(body.get("base_url") or "").strip().rstrip("/")
    model = str(body.get("model") or "").strip()
    key = str(body.get("key") or "").strip()
    try:
        u = urlsplit(url)
        port = u.port
    except ValueError:
        raise ValueError("Enter a valid API base URL.") from None
    if (u.scheme not in ("https", "http") or not u.hostname or u.username or u.password or u.query or u.fragment
            or any(ch.isspace() or ord(ch) < 32 for ch in url) or len(url) > 2048):
        raise ValueError("Enter an API base URL without a password, query or fragment.")
    if u.scheme == "http" and u.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError("Use HTTPS for a remote provider. HTTP is allowed only on this PC.")
    if not model or len(model) > 200 or any(ord(ch) < 32 for ch in model):
        raise ValueError("Enter the model name supplied by your provider.")
    if not key or len(key.encode("utf-16-le")) > 2560 or any(ord(ch) < 32 for ch in key):
        raise ValueError("Enter a valid API key.")
    # Credentials must never be persisted in the supposedly non-secret fields.
    if key in url or key in model:
        raise ValueError("Put the API key only in the API key field.")
    style = "chat_template_kwargs" if "qwen" in model.lower() else "none"
    return url, model, key, style


def check_connection(url, model, key, style, slots, spec=None, timeout=None):
    """One short request with the new key. timeout None (config api.timeout_s 0, the default) waits as long as the
    model takes: until 2026-12-02 a model slower than 30 s to answer failed the setup ("did not complete")."""
    body = {"model": model, "messages": [{"role": "user", "content": "Reply with OK."}],
            "max_tokens": 16, "stream": False}
    if style == "chat_template_kwargs":
        body["chat_template_kwargs"] = {"enable_thinking": False}
    body = prepare(body, spec or {"effort_style": style})
    req = urllib.request.Request(url + "/chat/completions", data=json.dumps(body).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "snaplab/0.1"})
    try:
        # No redirects: the Authorization header must never follow a provider to another host.
        with slots.acquire(kind="chat"), urllib.request.build_opener(NoRedirect()).open(req, timeout=timeout) as response:
            result = json.loads(response.read(65537))
        choices = result.get("choices") or []
        if not choices or not isinstance(choices[0].get("message"), dict):
            raise ValueError("shape")
    except urllib.error.HTTPError as exc:
        # Do not read or echo the response body; a server can echo the key.
        code = exc.code
        exc.close()
        from .llm import ApiError, error_code
        raise SetupError(error_code(ApiError(code, ""))) from None
    except Exception:
        raise ValueError("The API test did not complete. Check the URL and connection, then try again.") from None


def configure(app, body, *, add=False):
    with _LOCK:
        if not add and not needed(app):
            raise ValueError("Provider setup is already complete.")
        url, model, key, style = validate_fields(body)
        app.guard.add(key)
        preset = str(body.get("provider") or "custom")
        choices = presets(app.cfg)
        if preset not in choices:
            raise ValueError("Choose a supported provider.")
        # The same model hosted by another provider does not imply vLLM-specific fields.
        if preset != "snapscribe" and "provider" in body:
            style = "none"
        caps = submitted_capabilities(body, preset, model)
        spec = {"effort_style": style, "capabilities": caps, "context_limit": context_limit(body)}
        # Each registration owns its key and endpoint. It never updates another provider's URL.
        suffix = secrets.token_hex(4)
        pname = preset + "-" + suffix
        test_slots = app.slots if preset == "snapscribe" else Slots(Path(app.cfg["data_dir"]) / "locks" / pname, 2)
        from .config import wait_s
        wait = wait_s((app.cfg.get("api") or {}).get("timeout_s"))
        if "provider" in body:
            check_connection(url, model, key, style, test_slots, spec, timeout=wait)
        else:
            check_connection(url, model, key, style, test_slots, timeout=wait)
        # A per-installation target cannot overwrite a pre-existing provider credential.
        target = "SNAPLAB_" + hashlib.sha256(str(Path(app.cfg["data_dir"]).resolve()).encode()).hexdigest()[:16] + "_" + secrets.token_hex(4)
        credentials.write_credential(target, key)
        api = {**app.cfg["api"], "base_url": url, "model": model, "api_key_env": target, "effort_style": style,
               "context_limit": spec["context_limit"]}
        if add or "provider" in body:
            overlay = {"providers": copy.deepcopy(app.cfg["providers"]) if add else {},
                       "models": copy.deepcopy(app.cfg["models"]) if add else {},
                       "routing": copy.deepcopy(app.cfg["routing"]) if add else {}}
            overlay["providers"][pname] = {"base_url": url, "api_key_env": target, "kind": preset,
                "label": "Snapscribe" if preset == "snapscribe" else choices[preset]["label"],
                "slots": "shared" if preset == "snapscribe" else {"count": 2}}
            overlay["models"][pname] = {"provider": pname, "model": model,
                                       "label": choices[preset]["label"] if preset == "snapscribe" else model + " (" + choices[preset]["label"] + ")",
                                       **spec}
            if not add:
                overlay["api"] = api
                overlay["routing"] = {k: pname for k in ("default", "chat", "session", "codex", "background")}
            elif app.store.path("provider.json").exists():
                previous = app.store.read_json("provider.json", {})
                if "api" in previous:
                    overlay["api"] = previous["api"]
        else:
            overlay = {"api": api, "providers": {}, "models": {}, "routing": {}}
            derive(overlay)
        candidate = {**app.cfg, **overlay}
        registry = ModelRegistry(candidate, app.slots, app.redactor, app.usage)
        # Only allowlisted metadata is written. The submitted body is never serialized.
        saved = app.store.path("provider.json")
        if saved.exists():
            shutil.copy2(saved, saved.with_name("provider.json.bak-" + str(time.time_ns())))
        app.store.write_json("provider.json", overlay)
        from .migrate import mark_done
        mark_done(app.store)          # the one-time steps for older files never change what this version saved
        app.cfg.update(overlay)
        registry.cfg = app.cfg
        app.models = registry
        app.guard.extra_env = sorted(set(app.guard.extra_env) | set(app.models.key_envs()))
        # Recreate the translator with the new registry (and an automatically chosen local port).
        if app.translator and not add:
            app.translator.stop()
            app.translator = None
            app.start_translator()
        return {"configured": True}


def _persist(app, providers, models, routing):
    """Check and save a changed model list in provider.json, then use it at once. The "api" block is kept."""
    candidate = {**app.cfg, "providers": providers, "models": models, "routing": routing}
    registry = ModelRegistry(candidate, app.slots, app.redactor, app.usage)
    saved = app.store.path("provider.json")
    previous = app.store.read_json("provider.json", {}) if saved.exists() else {}
    if saved.exists():
        shutil.copy2(saved, saved.with_name("provider.json.bak-" + str(time.time_ns())))
    overlay = {"providers": providers, "models": models, "routing": routing}
    if "api" in previous:
        overlay["api"] = previous["api"]
    app.store.write_json("provider.json", overlay)
    from .migrate import mark_done
    mark_done(app.store)              # the one-time steps for older files never change what this version saved
    app.cfg.update(overlay)
    registry.cfg = app.cfg
    app.models = registry
    return {"models": registry.view(), "routing": app.cfg["routing"]}


ROLES = ("default", "chat", "session", "codex", "background")


def roles_for(app, name) -> tuple:
    """The jobs a model can do. An app on this PC (Claude Code, Codex CLI) runs its own loop, so it can talk, run a
    bot's session and do background work, but SnapCode needs an API it can call directly."""
    m = app.cfg["models"].get(name) or {}
    kind = (app.cfg["providers"].get(m.get("provider")) or {}).get("kind")
    if kind in ("claude_cli", "codex_cli"):
        return ("default", "chat", "session", "background")
    return ROLES


def set_default(app, name, role: str = ""):
    """Make a model the default. Without a role it takes every job it can do (talking, bots' sessions, background
    work and, for an API model, SnapCode), so an old model is no longer used anywhere and can be removed."""
    with _LOCK:
        if name not in app.cfg["models"]:
            raise LookupError("no such model")
        allowed = roles_for(app, name)
        if role:
            if role not in ROLES:
                raise ValueError("unknown job: " + role)
            if role not in allowed:
                raise ValueError("This model cannot do that job. SnapCode needs a model with an API key.")
            change = (role,)
        else:
            change = allowed
        routing = {**app.cfg["routing"], **{k: name for k in change}}
        return _persist(app, copy.deepcopy(app.cfg["providers"]), copy.deepcopy(app.cfg["models"]), routing)


def remove_model(app, name):
    """Remove a model added in Settings. Bots that used it go back to the default; an unused key is deleted."""
    with _LOCK:
        models = copy.deepcopy(app.cfg["models"])
        if name not in models:
            raise LookupError("no such model")
        uses = sorted(k for k, v in app.cfg["routing"].items() if v == name)
        if uses:
            raise ValueError("This model is a default (" + ", ".join(uses) + "). Make another model the default first.")
        added = (app.store.read_json("provider.json", {}) or {}).get("models") or {}
        if name not in added or name in (app.cfg.get("config_models") or ()):
            raise ValueError("This model comes from config.json. Remove it there.")
        pname = models.pop(name)["provider"]
        providers = copy.deepcopy(app.cfg["providers"])
        dropped_env = None
        if not any(m.get("provider") == pname for m in models.values()):
            dropped = providers.pop(pname, None) or {}
            env = dropped.get("api_key_env") or ""
            still_used = any(p.get("api_key_env") == env for p in providers.values()) or \
                (app.cfg.get("api") or {}).get("api_key_env") == env
            if env.startswith("SNAPLAB_") and not still_used:
                dropped_env = env
        result = _persist(app, providers, models, copy.deepcopy(app.cfg["routing"]))
        for bot in app.store.bots():
            if bot.get("model") == name:
                bot["model"] = None
                app.store.save_bot(bot)
        if dropped_env:
            try:
                credentials.delete_credential(dropped_env)
            except Exception:
                pass
        return result


def search_key(app, body):
    """Settings > Web search: test a Tavily or Brave Search key with one search, then keep it in this computer's
    credential store under TAVILY_API_KEY / BRAVE_API_KEY, the names websearch reads. "remove" deletes it again."""
    from .websearch import KEY_ENVS, SearchError, search_brave, search_tavily
    action = str(body.get("action") or "save")
    if action == "view":
        return {"search": app.searcher.view()}
    if action == "searxng":                      # install it (pinned commit, checked) when needed, else start it again
        sx = getattr(app.searcher, "searxng", None)
        if sx is None:
            raise ValueError("SearXNG is not available in this SnapLab.")
        sx.act()
        return {"search": app.searcher.view()}
    if action in ("searxng_profile", "rustxng_profile"):   # full / standard / clean; each starts again with it
        profile = str(body.get("profile") or "")
        sx, rx = getattr(app.searcher, "searxng", None), getattr(app.searcher, "rustxng", None)
        if sx is None and rx is None:
            raise ValueError("SearXNG is not available in this SnapLab.")
        for engine in (sx, rx):
            if engine is not None:
                engine.set_profile(profile)
        app.store.update_settings(searxng_profile=profile, rustxng_profile=profile)
        return {"search": app.searcher.view()}
    if action == "rustxng":                      # an earlier download only: start it again (RustXNG left GitHub)
        rx = getattr(app.searcher, "rustxng", None)
        if rx is None:
            raise ValueError("RustXNG is not available in this SnapLab.")
        rx.start_in_background()
        return {"search": app.searcher.view()}
    provider = str(body.get("provider") or "")
    if provider not in KEY_ENVS:
        raise ValueError("Choose Tavily or Brave Search.")
    if action == "remove":
        credentials.delete_credential(KEY_ENVS[provider])
        return {"search": app.searcher.view()}
    key = str(body.get("key") or "").strip()
    if not key or len(key) > 400 or any(c.isspace() for c in key):
        raise ValueError("Paste the API key.")
    app.guard.add(key)
    try:
        (search_tavily if provider == "tavily" else search_brave)("SnapLab connection test", 1, key)
    except SearchError as e:
        if e.kind != "limit":                    # a key that is at its limit for now is still a working key
            raise ValueError(e.message) from None
    credentials.write_credential(KEY_ENVS[provider], key)
    app.searcher.paused_until.pop(provider, None)
    return {"search": app.searcher.view()}


def context_limit(body):
    try:
        value = int(body.get("context_limit") or 32768)
    except (TypeError, ValueError):
        raise ValueError("Enter a context limit between 2048 and 2000000.") from None
    if not 2048 <= value <= 2000000:
        raise ValueError("Enter a context limit between 2048 and 2000000.")
    return value


def opencode_protocol(model, base_url=""):
    # Zen's GPT and Claude routes are not Chat Completions. Unknown families are
    # conservatively unavailable until their Chat Completions support is known.
    m = model.lower().split("/")[-1]
    if m.startswith(("gpt-", "o1", "o3", "o4", "grok-", "muse-")):
        return "responses"
    if m.startswith(("claude", "qwen")) or ("/go/" in base_url and m.startswith("minimax-")):
        return "messages"
    if m.startswith(("glm-", "kimi-", "minimax-", "big-pickle", "deepseek-", "mimo-", "longcat-", "hy3", "hy4", "space-bunny")):
        return "chat"
    return "unsupported"


def submitted_capabilities(body, preset, model):
    parameter = body.get("token_parameter") or "max_tokens"
    if parameter not in ("max_tokens", "max_completion_tokens", "none"):
        raise ValueError("Choose a supported output limit setting.")
    protocol = opencode_protocol(model, str(body.get("base_url") or "")) if preset == "opencode" else "chat"
    if protocol != "chat":
        raise ValueError("This OpenCode model requires Responses or Messages and is not supported here.")
    return {"protocol": protocol, "tools": body.get("tools", True) is True,
            "vision": body.get("vision", preset == "snapscribe") is True,
            "stream_usage": body.get("stream_usage", True) is True,
            "token_parameter": parameter, "reasoning_history": preset == "snapscribe" and "qwen" in model.lower()}


def discover(app, body):
    # The same URL checks apply to both catalog and probe; never reuse a saved key
    # with a URL supplied by the browser.
    url, _, key, _ = validate_fields({**body, "model": "catalog"})
    app.guard.add(key)
    req = urllib.request.Request(url + "/models", headers={"User-Agent": "snaplab/0.1", "Accept": "application/json"})
    req.add_unredirected_header("Authorization", "Bearer " + key)
    try:
        with open_request(req, timeout=20) as response:
            result = json.loads(response.read(2_000_001))
        rows = []
        for m in (result.get("data") or [])[:2000]:
            mid = m.get("id")
            if body.get("provider") == "gemini" and isinstance(mid, str) and mid.startswith("models/"):
                mid = mid[len("models/"):]          # Gemini lists "models/<id>"; chat takes the bare id
            if not isinstance(mid, str) or not mid or len(mid) > 200 or key in mid:
                continue
            protocol = opencode_protocol(mid, url) if body.get("provider") == "opencode" else "chat"
            params = m.get("supported_parameters")
            architecture = m.get("architecture") or {}
            rows.append({"id": mid, "supported": protocol == "chat", "protocol": protocol,
                         "context_limit": m.get("context_length") or 32768,
                         "tools": "tools" in params if isinstance(params, list) else True,
                         "vision": "image" in architecture.get("input_modalities", []),
                         "token_parameter": "max_tokens"})
        return {"models": app.guard.clean_obj(rows)}
    except Exception:
        raise ValueError("Model list is unavailable. Enter a Chat Completions model ID manually.") from None
