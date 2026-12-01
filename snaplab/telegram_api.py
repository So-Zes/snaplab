"""Telegram Bot API client for the Telegram channel (telegram.py), standard library only.

Only outgoing HTTPS requests from this PC: long polling (getUpdates) needs no webhook, no open port and no public
address, so it works behind NAT and Tailscale. The bot token is part of every request address, so no address or raw
error text is ever logged or shown: errors carry Telegram's own description with the token removed.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import secrets
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.telegram.org"
TOKEN_RE = r"^\d{3,20}:[A-Za-z0-9_-]{30,80}$"          # the form @BotFather gives


class TelegramError(Exception):
    """A refused request (code = Telegram's error_code or the HTTP status) or a network problem (network=True)."""

    def __init__(self, code: int, description: str, *, retry_after: float | None = None, network: bool = False):
        super().__init__(f"{code}: {description}")
        self.code = int(code or 0)
        self.description = description or ""
        self.retry_after = retry_after
        self.network = network

    @property
    def parse_error(self) -> bool:
        """Telegram could not read the formatting (HTML) of a message."""
        return self.code == 400 and ("parse" in self.description.lower() or "entit" in self.description.lower())


def loopback(base: str) -> bool:
    host = urllib.parse.urlsplit(base).hostname or ""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_base(base: str) -> str:
    """The API address: Telegram's own, or (for tests and a local Bot API server) one on this PC. The token goes in
    every request, so a plain-http address elsewhere is refused."""
    base = (base or API).rstrip("/")
    scheme = urllib.parse.urlsplit(base).scheme
    if scheme == "https" or (scheme == "http" and loopback(base)):
        return base
    raise ValueError("telegram.api_base must be an https address (or http on this PC)")


def multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    """multipart/form-data: fields as text (objects as JSON), files as (name, bytes, mime)."""
    boundary = "snaplab" + secrets.token_hex(16)
    out = bytearray()

    def quoted(v: str) -> str:
        return str(v).replace("\\", "\\\\").replace('"', '\\"').replace("\r", " ").replace("\n", " ")
    for k, v in (fields or {}).items():
        if v is None:
            continue
        value = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{quoted(k)}"\r\n\r\n').encode()
        out += value.encode("utf-8") + b"\r\n"
    for k, (name, data, mime) in (files or {}).items():
        out += (f'--{boundary}\r\nContent-Disposition: form-data; name="{quoted(k)}"; filename="{quoted(name)}"\r\n'
                f"Content-Type: {mime or 'application/octet-stream'}\r\n\r\n").encode("utf-8")
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


class TelegramAPI:
    def __init__(self, token: str, base: str = API):
        self._token = token
        self.base = check_base(base)
        # A Bot API server on this PC (tests) is reached directly, never through a proxy from the environment.
        self._opener = (urllib.request.build_opener(urllib.request.ProxyHandler({})) if loopback(self.base)
                        else urllib.request.build_opener())

    def _clean(self, text) -> str:
        return str(text or "").replace(self._token, "***")[:300]

    def _open(self, req, timeout: float) -> bytes:
        try:
            with self._opener.open(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            try:
                raw = e.read()
            except OSError:
                raw = b""
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                data = {}
            params = data.get("parameters") or {}
            raise TelegramError(data.get("error_code") or e.code, self._clean(data.get("description") or e.reason),
                                retry_after=params.get("retry_after")) from None
        except (urllib.error.URLError, OSError, http.client.HTTPException, ValueError) as e:
            reason = getattr(e, "reason", None) or e
            raise TelegramError(0, self._clean(f"{type(e).__name__}: {reason}"), network=True) from None

    def call(self, method: str, params: dict | None = None, *, files: dict | None = None, timeout: float = 60):
        """One Bot API method. Returns its result; raises TelegramError."""
        if files:
            body, ctype = multipart(params or {}, files)
        else:
            body = json.dumps({k: v for k, v in (params or {}).items() if v is not None}, ensure_ascii=False).encode("utf-8")
            ctype = "application/json"
        req = urllib.request.Request(f"{self.base}/bot{self._token}/{method}", data=body, method="POST",
                                     headers={"Content-Type": ctype, "User-Agent": "snaplab"})
        raw = self._open(req, timeout)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise TelegramError(0, "Telegram's answer could not be read", network=True) from None
        if not data.get("ok"):
            params_ = data.get("parameters") or {}
            raise TelegramError(data.get("error_code") or 0, self._clean(data.get("description")),
                                retry_after=params_.get("retry_after"))
        return data.get("result")

    def download(self, file_path: str, timeout: float = 300) -> bytes:
        """A file a user sent (its file_path from getFile)."""
        path = urllib.parse.quote(str(file_path or ""), safe="/._-")
        if not path or ".." in path.split("/"):
            raise TelegramError(400, "invalid file path")
        req = urllib.request.Request(f"{self.base}/file/bot{self._token}/{path}", headers={"User-Agent": "snaplab"})
        return self._open(req, timeout)
