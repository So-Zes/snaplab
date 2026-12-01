"""OAuth 2.1 sign-in for remote MCP servers (MCP authorization spec, revisions 2025-11-25 and 2026-07-28), with the
standard library only.

What a Connect button does (connectors.py drives it):

1. discover(): POST `initialize` to the server without a token. A server that needs sign-in answers 401 with
   `WWW-Authenticate: Bearer resource_metadata="...", scope="..."`. SnapLab reads the Protected Resource Metadata
   (RFC 9728) from that address, or from `/.well-known/oauth-protected-resource/<path>` and then the root (also when
   the server answered 200: Google's servers accept `initialize` before sign-in). It takes the first authorization
   server and reads its metadata (RFC 8414 and OpenID Connect discovery, path-inserted first); a document whose
   `issuer` is not the one asked for is not used. A server without resource metadata (made for the 2025-03-26
   revision, such as Atlassian's v1) is looked up at its own origin. PKCE with S256 is required: a server whose
   metadata does not list it is refused, as the spec says.
2. register(): the client. A client ID the user pasted first; then a Client ID Metadata Document when the server
   supports one and config `connectors.client_metadata_url` names one (it must be on the public Internet); then
   Dynamic Client Registration (RFC 7591), one client per redirect address ("native" for this PC's loopback address,
   "web" for the tailnet's https address). Without any of these the user is asked for a client ID.
3. authorize_url(): an authorization request with PKCE (S256), `state`, `scope` (the 401's scope, else the
   server's scopes_supported, else none; plus offline_access when the server offers it) and `resource` (RFC 8707,
   the server's canonical address). The answer's `iss` is checked against the server (RFC 9207).
4. exchange() and refresh(): the token endpoint, with the same `resource`.

Tokens live in the OS credential store only (Windows Credential Manager holds at most 1280 characters per entry, so a
long token is split over several entries). They are added to the exit guard as soon as they are read or received,
so they never reach a log, a reply, the archive or the phone. Bearer is what mcp_client.MCPClient asks for the
Authorization header: it refreshes a token that is about to expire, refreshes once after a 401, and marks the
connection "needs sign-in" when that fails (connectors.py then shows "Sign in again"). A 403 insufficient_scope
records the scopes asked for, and the next sign-in asks for them together with the old ones.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import credentials
from .provider_protocol import open_request

HTTP_TIMEOUT_S = 60           # one discovery or token request (a guard against a server that never answers)
CHUNK = 1200                  # characters per credential entry (Windows: 2560 bytes of UTF-16)
EARLY_REFRESH_S = 60          # refresh a token this long before it expires


class OAuthError(ValueError):
    """A readable reason; never contains a token or a secret."""


# ------------------------------------------------------------------ small HTTP helpers

def _loopback(host: str | None) -> bool:
    return (host or "").lower() in ("127.0.0.1", "localhost", "::1", "[::1]")


def check_endpoint(url: str, what: str) -> str:
    """Authorization server addresses must be https (or http on this PC, for local test servers)."""
    u = urllib.parse.urlsplit(str(url or ""))
    if u.scheme == "https" or (u.scheme == "http" and _loopback(u.hostname)):
        return str(url)
    raise OAuthError(f"the {what} address must use https ({url!r} does not)")


def _request(url: str, *, data: bytes | None = None, headers: dict | None = None, method: str | None = None,
             timeout: float = HTTP_TIMEOUT_S):
    """(status, headers, body text). HTTP errors are answers too; network problems raise OAuthError."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": "SnapLab", **(headers or {})}, method=method)
    try:
        with open_request(req, timeout=timeout) as resp:
            return resp.status, resp.headers, resp.read(4_000_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        try:
            body = e.read(1_000_000).decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            body = ""
        return e.code, e.headers, body
    except (urllib.error.URLError, OSError, ValueError) as e:
        host = urllib.parse.urlsplit(url).netloc
        raise OAuthError(f"{host} is not reachable ({getattr(e, 'reason', e)})") from None


def _json(url: str, **kw) -> dict | None:
    status, _, body = _request(url, headers={"Accept": "application/json"}, **kw)
    if status != 200:
        return None
    try:
        data = json.loads(body)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def parse_www_authenticate(value: str | None) -> dict:
    """The parameters of a Bearer challenge: {"resource_metadata": ..., "scope": ..., "error": ...}."""
    out: dict = {}
    text = str(value or "")
    m = re.search(r"\bBearer\b(.*)", text, re.I | re.S)
    if not m:
        return out
    for key, quoted, bare in re.findall(r'([A-Za-z_][A-Za-z0-9_-]*)\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^\s,]+))', m.group(1)):
        out[key.lower()] = (quoted.replace('\\"', '"') if quoted or not bare else bare)
    return out


def canonical(url: str) -> str:
    """The MCP server's canonical address (RFC 8707 resource): lower-case scheme and host, no fragment, no
    trailing slash."""
    u = urllib.parse.urlsplit(str(url).strip())
    path = u.path.rstrip("/") if u.path not in ("", "/") else ""
    return urllib.parse.urlunsplit((u.scheme.lower(), u.netloc.lower(), path, u.query, ""))


# ------------------------------------------------------------------ discovery

def probe(mcp_url: str) -> dict:
    """POST initialize without a token. {"open": True} when the server answers without sign-in, else the 401
    challenge's parameters."""
    payload = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                          "params": {"protocolVersion": "2025-06-18", "capabilities": {},
                                     "clientInfo": {"name": "snaplab", "version": "connectors"}}}).encode()
    status, headers, _ = _request(mcp_url, data=payload, method="POST",
                                  headers={"Content-Type": "application/json",
                                           "Accept": "application/json, text/event-stream"})
    if status in (401, 403):
        return {"open": False, "status": status, **parse_www_authenticate(headers.get("WWW-Authenticate"))}
    if 200 <= status < 300:
        return {"open": True}
    if status == 405:           # some servers only take a session's POST after a GET; treat as needing discovery
        return {"open": False, "status": status}
    raise OAuthError(f"the server answered HTTP {status}")


def resource_metadata(mcp_url: str, challenge: dict) -> dict | None:
    """Protected Resource Metadata: the challenge's address, else the path-suffixed well-known address, else the
    root one."""
    u = urllib.parse.urlsplit(mcp_url)
    origin = f"{u.scheme}://{u.netloc}"
    tries = []
    if challenge.get("resource_metadata"):
        tries.append(challenge["resource_metadata"])
    path = u.path.rstrip("/")
    if path:
        tries.append(f"{origin}/.well-known/oauth-protected-resource{path}")
    tries.append(f"{origin}/.well-known/oauth-protected-resource")
    for url in tries:
        if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
            continue
        meta = _json(url)
        if meta and meta.get("authorization_servers"):
            res = meta.get("resource")
            if res and urllib.parse.urlsplit(str(res)).netloc.lower() != u.netloc.lower():
                raise OAuthError("the server's metadata names a different server as its resource; not signing in")
            return meta
    return None


def metadata_urls(issuer: str) -> list[str]:
    """RFC 8414 and OpenID Connect discovery addresses in the order the MCP spec gives."""
    u = urllib.parse.urlsplit(issuer.rstrip("/"))
    origin = f"{u.scheme}://{u.netloc}"
    path = u.path.rstrip("/")
    if path:
        return [f"{origin}/.well-known/oauth-authorization-server{path}",
                f"{origin}/.well-known/openid-configuration{path}",
                f"{origin}{path}/.well-known/openid-configuration"]
    return [f"{origin}/.well-known/oauth-authorization-server", f"{origin}/.well-known/openid-configuration"]


def same_issuer(a, b) -> bool:
    """Issuers compared as the spec wants, forgiving only a trailing slash (Google's resource metadata names
    "https://accounts.google.com/", its server metadata "https://accounts.google.com")."""
    return str(a or "").rstrip("/") == str(b or "").rstrip("/")


def server_metadata(issuer: str, *, strict: bool = True) -> dict | None:
    for url in metadata_urls(issuer):
        meta = _json(url)
        if meta and meta.get("authorization_endpoint") and meta.get("token_endpoint"):
            if strict and meta.get("issuer") and not same_issuer(meta["issuer"], issuer):
                continue            # a document for another issuer must not be used (2026-07-28)
            return meta
    return None


def discover(mcp_url: str, *, static: dict | None = None) -> dict:
    """Everything needed to sign in to one MCP server:
    {"open": bool, "resource": ..., "scope": ..., "as": {authorization server metadata}}.

    static: what the catalog (or the user) already knows, used when the server publishes no metadata:
    {"authorization_endpoint", "token_endpoint", "scopes": [...], "issuer"}."""
    check = urllib.parse.urlsplit(mcp_url)
    if check.scheme not in ("http", "https") or not check.netloc:
        raise OAuthError("enter the server's full https:// address")
    challenge = probe(mcp_url)
    prm = resource_metadata(mcp_url, challenge)
    if challenge.get("open") and not prm and not (static or {}).get("authorization_endpoint"):
        return {"open": True, "resource": canonical(mcp_url)}
    meta = None
    if prm:
        meta = server_metadata(str(prm["authorization_servers"][0]))
    if meta is None and static and static.get("authorization_endpoint"):
        meta = {k: static[k] for k in ("issuer", "authorization_endpoint", "token_endpoint", "registration_endpoint",
                                       "code_challenge_methods_supported", "token_endpoint_auth_methods_supported")
                if static.get(k)}
        meta.setdefault("code_challenge_methods_supported", ["S256"])
    if meta is None and not prm:
        # Servers made for the 2025-03-26 revision: the authorization server is the MCP server's own origin.
        meta = server_metadata(f"{check.scheme}://{check.netloc}")
    if meta is None:
        raise OAuthError("the server asks for sign-in but publishes no authorization server SnapLab can use")
    if "S256" not in (meta.get("code_challenge_methods_supported") or []):
        raise OAuthError("the server's sign-in does not support PKCE (S256), which MCP requires; not signing in")
    check_endpoint(meta["authorization_endpoint"], "sign-in")
    check_endpoint(meta["token_endpoint"], "token")
    if meta.get("registration_endpoint"):
        check_endpoint(meta["registration_endpoint"], "registration")
    scope = challenge.get("scope") or " ".join((prm or {}).get("scopes_supported") or []) \
        or " ".join((static or {}).get("scopes") or [])
    scope = scope.strip()
    if scope and "offline_access" in (meta.get("scopes_supported") or []) and "offline_access" not in scope.split():
        scope += " offline_access"           # asks for a refresh token where the server works that way
    resource = canonical(str((prm or {}).get("resource") or mcp_url))
    return {"open": False, "resource": resource, "scope": scope, "as": meta}


def union_scope(*scopes: str) -> str:
    out: list[str] = []
    for s in scopes:
        for word in str(s or "").split():
            if word not in out:
                out.append(word)
    return " ".join(out)


def check_issuer(meta: dict, params: dict) -> None:
    """RFC 9207: the authorization answer's `iss` must be the server we sent the user to."""
    iss = params.get("iss")
    if iss:
        if meta.get("issuer") and not same_issuer(iss, meta["issuer"]):
            raise OAuthError("the sign-in answer came from another server; not signing in")
    elif meta.get("authorization_response_iss_parameter_supported"):
        raise OAuthError("the sign-in answer did not say which server sent it; not signing in")


# ------------------------------------------------------------------ client registration

def register(meta: dict, redirect_uris: list[str], *, scope: str = "", client_metadata_url: str | None = None,
             software_version: str = "", native: bool = True) -> dict:
    """A client for this authorization server: {"client_id", "client_secret"?, "auth_method", "redirect_uris",
    "how"}. Raises OAuthError when the server needs a client the user registers."""
    if client_metadata_url and meta.get("client_id_metadata_document_supported"):
        return {"client_id": client_metadata_url, "auth_method": "none", "redirect_uris": list(redirect_uris),
                "how": "metadata_document"}
    endpoint = meta.get("registration_endpoint")
    if not endpoint:
        raise OAuthError("needs_client")
    body = {"client_name": "SnapLab", "redirect_uris": list(redirect_uris), "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none",
            "application_type": "native" if native else "web",
            "client_uri": "https://github.com/So-Zes/snaplab", "software_id": "snaplab",
            "software_version": software_version or "1"}
    if scope:
        body["scope"] = scope
    status, _, text = _request(endpoint, data=json.dumps(body).encode(), method="POST",
                               headers={"Content-Type": "application/json", "Accept": "application/json"})
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = {}
    if status not in (200, 201) or not isinstance(data, dict) or not data.get("client_id"):
        why = data.get("error_description") or data.get("error") if isinstance(data, dict) else ""
        raise OAuthError(f"the service did not register SnapLab (HTTP {status}{': ' + str(why)[:200] if why else ''})")
    method = data.get("token_endpoint_auth_method") or ("client_secret_basic" if data.get("client_secret") else "none")
    return {"client_id": str(data["client_id"]), "client_secret": data.get("client_secret") or None,
            "auth_method": method, "redirect_uris": list(data.get("redirect_uris") or redirect_uris), "how": "dynamic"}


# ------------------------------------------------------------------ PKCE and the authorization request

def pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).decode().rstrip("=")
    return verifier, challenge


def authorize_url(meta: dict, client_id: str, redirect_uri: str, *, state: str, challenge: str, scope: str = "",
                  resource: str = "", extra: dict | None = None) -> str:
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri, "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    if scope:
        q["scope"] = scope
    if resource:
        q["resource"] = resource
    q.update(extra or {})
    base = meta["authorization_endpoint"]
    return base + ("&" if "?" in base else "?") + urllib.parse.urlencode(q)


def _token_call(meta: dict, client: dict, form: dict) -> dict:
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    form = dict(form)
    secret = client.get("client_secret")
    if secret and client.get("auth_method") != "client_secret_post":
        pair = f"{urllib.parse.quote(client['client_id'], safe='')}:{urllib.parse.quote(secret, safe='')}"
        headers["Authorization"] = "Basic " + base64.b64encode(pair.encode()).decode()
    else:
        form["client_id"] = client["client_id"]
        if secret:
            form["client_secret"] = secret
    status, _, text = _request(meta["token_endpoint"], data=urllib.parse.urlencode(form).encode(), method="POST",
                               headers=headers)
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        data = dict(urllib.parse.parse_qsl(text))          # a few old servers answer form-encoded
    if status != 200 or not isinstance(data, dict) or not data.get("access_token"):
        code = data.get("error") if isinstance(data, dict) else None
        raise OAuthError(f"token request refused (HTTP {status}{', ' + str(code) if code else ''})")
    return data


def tokens_from(data: dict, old: dict | None = None) -> dict:
    out = {"access_token": str(data["access_token"]), "token_type": str(data.get("token_type") or "Bearer"),
           "refresh_token": data.get("refresh_token") or (old or {}).get("refresh_token"),
           "scope": data.get("scope") or (old or {}).get("scope") or "", "obtained": int(time.time())}
    try:
        expires = int(float(data.get("expires_in")))
    except (TypeError, ValueError):
        expires = 0
    out["expires_at"] = out["obtained"] + expires if expires > 0 else 0
    for key in ("id_token",):
        if data.get(key):
            out[key] = data[key]
    extra = {k: v for k, v in data.items() if k in ("workspace_name", "team", "user", "email", "account", "owner")}
    if extra:
        out["info"] = extra
    return out


def exchange(meta: dict, client: dict, *, code: str, verifier: str, redirect_uri: str, resource: str = "") -> dict:
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": redirect_uri, "code_verifier": verifier}
    if resource:
        form["resource"] = resource
    return tokens_from(_token_call(meta, client, form))


def refresh(meta: dict, client: dict, tokens: dict, *, resource: str = "") -> dict:
    if not tokens.get("refresh_token"):
        raise OAuthError("no refresh token")
    form = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"]}
    if resource:
        form["resource"] = resource
    return tokens_from(_token_call(meta, client, form), tokens)


def _jwt_claims(token: str) -> dict:
    parts = str(token or "").split(".")
    if len(parts) != 3:
        return {}
    try:
        raw = base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4))
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except (ValueError, TypeError):
        return {}


def account_of(tokens: dict) -> str:
    """Who signed in, for the Connectors list only (never checked, never sent anywhere)."""
    info = tokens.get("info") or {}
    for value in (info.get("email"), info.get("account"),
                  ((info.get("owner") or {}).get("user") or {}).get("person", {}).get("email")
                  if isinstance(info.get("owner"), dict) else None,
                  info.get("workspace_name"), (info.get("team") or {}).get("name") if isinstance(info.get("team"), dict) else None):
        if value:
            return str(value)[:120]
    for token in (tokens.get("id_token"), tokens.get("access_token")):
        claims = _jwt_claims(token)
        for key in ("email", "preferred_username", "upn", "name", "login"):
            if claims.get(key):
                return str(claims[key])[:120]
    return ""


# ------------------------------------------------------------------ token storage (OS credential store)

def save_secret(target: str, value: str | None) -> None:
    """A value of any length, split over target_0, target_1, ... (the first part starts with the count)."""
    old = _count(target)
    if not value:
        for i in range(old):
            credentials.delete_credential(f"{target}_{i}")
        return
    parts = [value[i:i + CHUNK] for i in range(0, len(value), CHUNK)] or [""]
    for i, part in enumerate(parts):
        credentials.write_credential(f"{target}_{i}", (f"{len(parts)}|" + part) if i == 0 else part)
    for i in range(len(parts), old):
        credentials.delete_credential(f"{target}_{i}")


def _count(target: str) -> int:
    first = credentials.read_credential(f"{target}_0")
    if not first or "|" not in first:
        return 1 if first else 0
    try:
        return max(1, int(first.split("|", 1)[0]))
    except ValueError:
        return 1


def load_secret(target: str) -> str | None:
    first = credentials.read_credential(f"{target}_0")
    if not first:
        return None
    count, _, head = first.partition("|")
    try:
        n = int(count)
    except ValueError:
        return first
    parts = [head]
    for i in range(1, n):
        part = credentials.read_credential(f"{target}_{i}")
        if part is None:
            return None
        parts.append(part)
    return "".join(parts)


def save_tokens(target: str, tokens: dict | None) -> None:
    save_secret(target, json.dumps(tokens, separators=(",", ":")) if tokens else None)


def load_tokens(target: str) -> dict | None:
    raw = load_secret(target)
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    return data if isinstance(data, dict) and data.get("access_token") else None


# ------------------------------------------------------------------ the Authorization header for MCPClient

class Bearer:
    """Gives mcp_client.MCPClient a fresh "Bearer ..." header. state() reads the connection's record (auth endpoints,
    client, token target) and on_status(status, reason) records "connected" or "needs_signin"; both come from
    connectors.py, so this class holds no file paths."""

    def __init__(self, name: str, state, on_status=None, guard=None, label: str = ""):
        self.name, self.state, self.on_status, self.guard = name, state, on_status, guard
        self.label = label or name
        self._tokens: dict | None = None
        self._lock = threading.Lock()

    def reset(self) -> None:
        """Forget the tokens held in memory (after a new sign-in or a disconnect)."""
        with self._lock:
            self._tokens = None

    def _protect(self, tokens: dict | None) -> None:
        if self.guard and tokens:
            for key in ("access_token", "refresh_token", "id_token"):
                if tokens.get(key):
                    self.guard.add(str(tokens[key]))

    def tokens(self) -> dict | None:
        if self._tokens is None:
            rec = self.state() or {}
            self._tokens = load_tokens(rec.get("token_target") or "") if rec.get("token_target") else None
            self._protect(self._tokens)
        return self._tokens

    def _refresh(self) -> bool:
        rec = self.state() or {}
        auth = rec.get("auth") or {}
        current = self.tokens()
        if not current or not current.get("refresh_token") or not auth.get("token_endpoint"):
            return False
        client = {"client_id": auth.get("client_id"), "auth_method": auth.get("auth_method") or "none",
                  "client_secret": load_secret(auth["client_secret_target"]) if auth.get("client_secret_target") else None}
        try:
            fresh = refresh({"token_endpoint": auth["token_endpoint"]}, client, current, resource=auth.get("resource") or "")
        except OAuthError:
            return False
        self._protect(fresh)
        save_tokens(rec["token_target"], fresh)
        self._tokens = fresh
        if self.on_status:
            self.on_status("connected", "")
        return True

    def header(self) -> str | None:
        with self._lock:
            tok = self.tokens()
            if not tok:
                return None
            if tok.get("expires_at") and tok["expires_at"] - EARLY_REFRESH_S < time.time() and tok.get("refresh_token"):
                self._refresh()
                tok = self._tokens or tok
            return f"Bearer {tok['access_token']}"

    def on_unauthorized(self, challenge: str | None = None) -> bool:
        """After a 401: refresh once. False (and "needs sign-in") when that is not possible."""
        with self._lock:
            info = parse_www_authenticate(challenge)
            if info.get("error") != "insufficient_scope" and self._refresh():
                return True
            if self.on_status:
                self.on_status("needs_signin", info.get("error") or "unauthorized", scope=info.get("scope") or "")
            return False

    def reauth_message(self) -> str:
        return (f"{self.label} needs the user to sign in again. Call request_connection with service "
                f"\"{self.name}\" to show them a Connect card, or ask them to open Settings > Connectors.")
