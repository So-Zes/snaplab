"""Local stand-ins for the services Settings > Connectors talks to, for tests and for trying the UI by hand. Nothing
here reaches the Internet; every server listens on 127.0.0.1 (port 0 = a free one).

- FakeOAuthMCP: a remote MCP server with OAuth 2.1 (protected resource metadata, authorization server metadata, Dynamic
  Client Registration, PKCE S256, resource indicators, refresh tokens that rotate) and two tools.
- FakeIMAP and FakeSMTP: enough IMAP4rev1 and SMTP for imaplib and smtplib (LOGIN, SELECT, STATUS, LIST, UID SEARCH
  with a UTF-8 literal, UID FETCH, UID STORE, APPEND; EHLO, AUTH PLAIN, MAIL, RCPT, DATA).
- FakeCalDAV: principal and calendar home discovery, a calendar and a task list, REPORT, GET, PUT, DELETE, Basic auth.

    python tests/fake_connectors.py      # starts all of them and prints their addresses (Ctrl+C ends)
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import socketserver
import threading
import time
import urllib.parse
from email.utils import format_datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import datetime as dt


class _Quiet(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *a):
        pass

    def body(self) -> bytes:
        n = int(self.headers.get("Content-Length") or 0)
        return self.rfile.read(n) if n else b""

    def send(self, status: int, body=b"", ctype="application/json", headers=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body).encode()
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)


def _serve(handler_cls, owner) -> tuple[ThreadingHTTPServer, str]:
    cls = type("H", (handler_cls,), {"owner": owner})
    srv = ThreadingHTTPServer(("127.0.0.1", 0), cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, f"http://127.0.0.1:{srv.server_address[1]}"


# ------------------------------------------------------------------ OAuth MCP

class _MCPHandler(_Quiet):
    owner: "FakeOAuthMCP"

    def do_GET(self):
        o, path = self.owner, urllib.parse.urlsplit(self.path)
        o.requests.append(("GET", path.path))
        if path.path == "/.well-known/oauth-protected-resource/mcp" and o.prm:
            return self.send(200, {"resource": o.base + "/mcp", "authorization_servers": [o.issuer],
                                   "scopes_supported": ["read", "write"]})
        if path.path == "/.well-known/oauth-authorization-server/auth" or (
                path.path == "/.well-known/oauth-authorization-server" and o.origin_as):
            issuer = o.base if path.path.endswith("server") else o.issuer
            meta = {"issuer": issuer if not o.wrong_issuer else o.base + "/elsewhere",
                    "authorization_endpoint": o.base + "/auth/authorize", "token_endpoint": o.base + "/auth/token",
                    "scopes_supported": ["read", "write", "offline_access"],
                    "token_endpoint_auth_methods_supported": ["none", "client_secret_basic", "client_secret_post"]}
            if o.dcr:
                meta["registration_endpoint"] = o.base + "/auth/register"
            if o.s256:
                meta["code_challenge_methods_supported"] = ["S256"]
            if o.iss_param:
                meta["authorization_response_iss_parameter_supported"] = True
            return self.send(200, meta)
        if path.path == "/auth/authorize":
            q = dict(urllib.parse.parse_qsl(path.query))
            o.authorize_requests.append(q)
            client = o.clients.get(q.get("client_id"))
            if not client or q.get("redirect_uri") not in client["redirect_uris"]:
                return self.send(400, {"error": "invalid_client"})
            if q.get("code_challenge_method") != "S256" or not q.get("code_challenge"):
                return self.send(400, {"error": "invalid_request"})
            code = secrets.token_urlsafe(16)
            o.codes[code] = {**q, "used": False}
            back = {"code": code, "state": q.get("state", "")}
            if o.iss_param:
                back["iss"] = o.issuer
            if o.deny:
                back = {"error": "access_denied", "error_description": "The user said no", "state": q.get("state", "")}
            sep = "&" if "?" in q["redirect_uri"] else "?"
            return self.send(302, b"", "text/plain", {"Location": q["redirect_uri"] + sep + urllib.parse.urlencode(back)})
        return self.send(404, {"error": "not found"})

    def _client_auth(self, form: dict) -> dict | None:
        o = self.owner
        cid, secret = form.get("client_id"), form.get("client_secret")
        auth = self.headers.get("Authorization") or ""
        if auth.startswith("Basic "):
            raw = base64.b64decode(auth[6:]).decode()
            cid, secret = [urllib.parse.unquote(x) for x in raw.split(":", 1)]
            o.basic_auth_used = True
        client = o.clients.get(cid)
        if not client:
            return None
        if client.get("secret") and client["secret"] != secret:
            return None
        return client

    def do_POST(self):
        o, path = self.owner, urllib.parse.urlsplit(self.path).path
        raw = self.body()
        o.requests.append(("POST", path))
        if path == "/auth/register" and o.dcr:
            data = json.loads(raw)
            o.registrations.append(data)
            cid = "dyn-" + secrets.token_hex(4)
            o.clients[cid] = {"redirect_uris": data.get("redirect_uris") or [], "secret": None}
            return self.send(201, {"client_id": cid, "redirect_uris": data.get("redirect_uris"),
                                   "token_endpoint_auth_method": "none"})
        if path == "/auth/token":
            form = dict(urllib.parse.parse_qsl(raw.decode()))
            o.token_requests.append({k: v for k, v in form.items() if k not in ("code_verifier",)})
            client = self._client_auth(form)
            if not client:
                return self.send(401, {"error": "invalid_client"})
            if form.get("grant_type") == "authorization_code":
                grant = o.codes.get(form.get("code") or "")
                if not grant or grant["used"] or grant["redirect_uri"] != form.get("redirect_uri"):
                    return self.send(400, {"error": "invalid_grant"})
                challenge = base64.urlsafe_b64encode(hashlib.sha256(form.get("code_verifier", "").encode()).digest()).decode().rstrip("=")
                if challenge != grant["code_challenge"]:
                    return self.send(400, {"error": "invalid_grant", "error_description": "PKCE"})
                if form.get("resource") != grant.get("resource"):
                    return self.send(400, {"error": "invalid_target"})
                grant["used"] = True
                return self.send(200, o.issue(grant.get("scope", "")))
            if form.get("grant_type") == "refresh_token":
                old = o.refresh_tokens.pop(form.get("refresh_token") or "", None)
                if old is None or o.refuse_refresh:
                    return self.send(400, {"error": "invalid_grant"})
                o.refreshes += 1
                return self.send(200, o.issue(old))
            return self.send(400, {"error": "unsupported_grant_type"})
        if path == "/mcp":
            auth = self.headers.get("Authorization") or ""
            token = auth[7:] if auth.startswith("Bearer ") else ""
            info = o.access.get(token)
            if not o.open and (not info or info["expires"] < time.time()):
                hdr = f'Bearer resource_metadata="{o.base}/.well-known/oauth-protected-resource/mcp", scope="read"' if o.prm \
                    else 'Bearer realm="fake"'
                return self.send(401, {"error": "unauthorized"}, headers={"WWW-Authenticate": hdr})
            o.used_tokens.append(token)
            msg = json.loads(raw)
            if "id" not in msg:
                return self.send(202, b"", "text/plain")
            method = msg.get("method")
            if method == "initialize":
                result = {"protocolVersion": "2025-06-18", "capabilities": {"tools": {}},
                          "serverInfo": {"name": "fake", "version": "1"}, "instructions": "A fake service for tests."}
                return self.send(200, {"jsonrpc": "2.0", "id": msg["id"], "result": result}, headers={"Mcp-Session-Id": "s-1"})
            if method == "tools/list":
                tools = [{"name": "whoami", "description": "Who is signed in", "inputSchema": {"type": "object", "properties": {}}},
                         {"name": "echo", "description": "Echo", "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}}}]
                return self.send(200, {"jsonrpc": "2.0", "id": msg["id"], "result": {"tools": tools}})
            if method == "tools/call":
                name = msg["params"]["name"]
                text = f"signed in as {o.account}" if name == "whoami" else "echo: " + str((msg["params"].get("arguments") or {}).get("text"))
                return self.send(200, {"jsonrpc": "2.0", "id": msg["id"], "result": {"content": [{"type": "text", "text": text}]}})
            return self.send(200, {"jsonrpc": "2.0", "id": msg["id"], "error": {"code": -32601, "message": "no"}})
        return self.send(404, {"error": "not found"})


class FakeOAuthMCP:
    def __init__(self, *, dcr=True, prm=True, s256=True, iss_param=False, ttl=3600, wrong_issuer=False, open_=False,
                 origin_as=False):
        self.dcr, self.prm, self.s256, self.iss_param, self.ttl, self.wrong_issuer = dcr, prm, s256, iss_param, ttl, wrong_issuer
        self.open, self.origin_as = open_, origin_as
        self.clients: dict = {}
        self.codes: dict = {}
        self.access: dict = {}
        self.refresh_tokens: dict = {}
        self.registrations: list = []
        self.authorize_requests: list = []
        self.token_requests: list = []
        self.requests: list = []
        self.used_tokens: list = []
        self.refreshes = 0
        self.refuse_refresh = False
        self.deny = False
        self.basic_auth_used = False
        self.account = "sam@example.com"
        self.srv, self.base = _serve(_MCPHandler, self)
        self.issuer = self.base + "/auth"

    @property
    def url(self) -> str:
        return self.base + "/mcp"

    def preregister(self, client_id: str, secret: str | None, redirect_uris: list[str]) -> None:
        self.clients[client_id] = {"redirect_uris": list(redirect_uris), "secret": secret}

    def issue(self, scope: str) -> dict:
        access = "at-" + secrets.token_urlsafe(24)
        refresh = "rt-" + secrets.token_urlsafe(24)
        self.access[access] = {"expires": time.time() + self.ttl, "scope": scope}
        self.refresh_tokens[refresh] = scope
        return {"access_token": access, "token_type": "Bearer", "expires_in": self.ttl, "refresh_token": refresh,
                "scope": scope, "email": self.account}

    def expire_all(self) -> None:
        for v in self.access.values():
            v["expires"] = 0

    def close(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()


def follow_authorize(url: str) -> dict:
    """What a browser does after the user agrees: open the sign-in page and read where it sends the browser."""
    import urllib.error
    import urllib.request

    class NoRedirect(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **k):
            return None
    try:
        urllib.request.build_opener(NoRedirect()).open(url, timeout=10)
    except urllib.error.HTTPError as e:
        if e.code == 302:
            loc = e.headers["Location"]
            return {"location": loc, "params": dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(loc).query))}
        raise
    raise AssertionError("the sign-in page did not redirect")


# ------------------------------------------------------------------ IMAP and SMTP

class Message:
    def __init__(self, uid: int, raw: bytes, flags=None, folder="INBOX"):
        self.uid, self.raw, self.flags, self.folder = uid, raw, set(flags or []), folder

    def header(self) -> bytes:
        return self.raw.split(b"\r\n\r\n", 1)[0] + b"\r\n\r\n"

    def text(self) -> bytes:
        return self.raw.split(b"\r\n\r\n", 1)[1] if b"\r\n\r\n" in self.raw else b""


class _IMAPHandler(socketserver.StreamRequestHandler):
    owner: "FakeIMAP"

    def line(self, text: str) -> None:
        self.wfile.write(text.encode("utf-8") + b"\r\n")

    def read_command(self) -> tuple[str, list] | None:
        raw = self.rfile.readline()
        if not raw:
            return None
        literal = None
        m = re.search(rb"\{(\d+)\}\r\n$", raw)
        if m:
            self.line("+ go ahead")
            literal = self.rfile.read(int(m.group(1)))
            rest = self.rfile.readline()
            raw = raw[:m.start()] + b'"__LITERAL__"' + rest
        text = raw.decode("utf-8", "replace").rstrip("\r\n")
        parts = re.findall(r'"(?:[^"\\]|\\.)*"|\([^)]*\)|\[[^\]]*\]|\S+', text)
        return text, parts, literal

    def handle(self):
        o = self.owner
        self.line("* OK [CAPABILITY IMAP4rev1 AUTH=PLAIN] fake IMAP ready")
        selected = None
        while True:
            got = self.read_command()
            if got is None:
                return
            text, parts, literal = got
            if len(parts) < 2:
                continue
            tag, cmd, args = parts[0], parts[1].upper(), parts[2:]
            o.commands.append(text if "LOGIN" not in text.upper() else f"{tag} LOGIN ***")
            uid = False
            if cmd == "UID":
                uid, cmd, args = True, args[0].upper(), args[1:]
            unq = lambda s: s[1:-1].replace('\\"', '"').replace("\\\\", "\\") if s.startswith('"') else s  # noqa: E731
            if cmd == "CAPABILITY":
                self.line("* CAPABILITY IMAP4rev1 AUTH=PLAIN")
                self.line(f"{tag} OK done")
            elif cmd == "LOGIN":
                if unq(args[0]) == o.user and unq(args[1]) == o.password:
                    self.line(f"{tag} OK logged in")
                else:
                    self.line(f"{tag} NO [AUTHENTICATIONFAILED] wrong")
            elif cmd in ("SELECT", "EXAMINE"):
                name = unq(args[0])
                if name not in o.folders:
                    self.line(f"{tag} NO no such mailbox")
                    continue
                selected = name
                msgs = o.in_folder(name)
                self.line(f"* {len(msgs)} EXISTS")
                self.line(f"* OK [UIDVALIDITY {o.uidvalidity}] ok")
                self.line(f"* OK [UIDNEXT {o.next_uid}] ok")
                self.line(f"{tag} OK [{'READ-ONLY' if cmd == 'EXAMINE' else 'READ-WRITE'}] selected")
            elif cmd == "STATUS":
                name = unq(args[0])
                self.line(f'* STATUS "{name}" (UIDVALIDITY {o.uidvalidity} UIDNEXT {o.next_uid} MESSAGES {len(o.in_folder(name))})')
                self.line(f"{tag} OK done")
            elif cmd == "LIST":
                for name, flags in o.folders.items():
                    self.line(f'* LIST ({flags}) "/" "{name}"')
                self.line(f"{tag} OK done")
            elif cmd == "SEARCH" and uid:
                found = o.search(selected, args, literal)
                self.line("* SEARCH " + " ".join(str(m.uid) for m in found))
                self.line(f"{tag} OK done")
            elif cmd == "FETCH" and uid:
                want = " ".join(args[1:]).upper()
                for m in o.in_folder(selected):
                    if str(m.uid) not in args[0].split(","):
                        continue
                    seq = o.in_folder(selected).index(m) + 1
                    flags = " ".join(sorted(m.flags))
                    pieces = []
                    if "BODY.PEEK[HEADER]" in want:
                        pieces.append(("BODY[HEADER]", m.header()))
                    if "BODY.PEEK[TEXT]" in want:
                        pieces.append(("BODY[TEXT]<0>", m.text()[:16000]))
                    if "BODY.PEEK[]" in want:
                        pieces.append(("BODY[]", m.raw))
                    head = f"* {seq} FETCH (UID {m.uid} FLAGS ({flags})"
                    for i, (name, data) in enumerate(pieces):
                        self.wfile.write(f"{head if i == 0 else ''} {name} {{{len(data)}}}\r\n".encode())
                        self.wfile.write(data)
                    self.wfile.write(b")\r\n")
                self.line(f"{tag} OK done")
            elif cmd == "STORE" and uid:
                for m in o.in_folder(selected):
                    if str(m.uid) == args[0]:
                        m.flags.add("\\Seen")
                self.line(f"{tag} OK done")
            elif cmd == "APPEND":
                name = unq(args[0])
                flags = [f for f in (args[1].strip("()").split() if args[1].startswith("(") else [])]
                o.add(literal or b"", flags=flags, folder=name)
                self.line(f"{tag} OK appended")
            elif cmd == "LOGOUT":
                self.line("* BYE")
                self.line(f"{tag} OK bye")
                return
            else:
                self.line(f"{tag} OK {cmd.lower()}")


class FakeIMAP:
    def __init__(self, user="sam@example.com", password="app-pass-1234"):
        self.user, self.password = user, password
        self.uidvalidity, self.next_uid = 7, 1
        self.messages: list[Message] = []
        self.commands: list[str] = []
        self.folders = {"INBOX": "\\HasNoChildren", "Sent": "\\HasNoChildren \\Sent", "Drafts": "\\HasNoChildren \\Drafts",
                        "&kAFP4W4IMH8w4TD8MOs-": "\\HasNoChildren"}
        cls = type("IH", (_IMAPHandler,), {"owner": self})
        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), cls)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def in_folder(self, name):
        return [m for m in self.messages if m.folder == name]

    def add(self, raw: bytes, flags=None, folder="INBOX") -> Message:
        m = Message(self.next_uid, raw, flags, folder)
        self.next_uid += 1
        self.messages.append(m)
        return m

    def mail(self, *, sender="Ann <ann@example.org>", subject="Hello", body="Hi Sam", date=None, flags=None, charset="utf-8"):
        from email.message import EmailMessage
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = sender, self.user, subject
        msg["Date"] = format_datetime(date or dt.datetime.now(dt.timezone.utc))
        msg["Message-ID"] = f"<m{self.next_uid}@example.org>"
        msg.set_content(body, charset=charset)
        return self.add(msg.as_bytes().replace(b"\n", b"\r\n").replace(b"\r\r\n", b"\r\n"), flags)

    def search(self, folder, args, literal):
        msgs = self.in_folder(folder)
        out, i = [], 0
        crit = list(args)
        terms = []
        while i < len(crit):
            c = crit[i].upper()
            if c == "CHARSET":
                i += 2
                continue
            if c in ("FROM", "TO", "SUBJECT", "TEXT", "SINCE", "BEFORE"):
                value = crit[i + 1] if i + 1 < len(crit) else ""
                value = literal.decode() if value == '"__LITERAL__"' and literal is not None else value.strip('"')
                terms.append((c, value))
                i += 2
                continue
            if c == "UID":
                lo = int(crit[i + 1].split(":")[0])
                terms.append(("UIDFROM", lo))
                i += 2
                continue
            if c == "UNSEEN":
                terms.append(("UNSEEN", None))
            i += 1
        for m in msgs:
            from email import message_from_bytes, policy
            em = message_from_bytes(m.raw, policy=policy.default)
            ok = True
            for k, v in terms:
                if k == "UNSEEN":
                    ok &= "\\Seen" not in m.flags
                elif k == "UIDFROM":
                    ok &= m.uid >= v
                elif k == "FROM":
                    ok &= v.lower() in str(em["From"]).lower()
                elif k == "TO":
                    ok &= v.lower() in str(em["To"]).lower()
                elif k == "SUBJECT":
                    ok &= v.lower() in str(em["Subject"]).lower()
                elif k == "TEXT":
                    body = em.get_body(("plain",))
                    ok &= v.lower() in (str(em["Subject"]) + (body.get_content() if body else "")).lower()
            if ok:
                out.append(m)
        if not out and any(k == "UIDFROM" for k, _ in terms) and msgs:
            out = [msgs[-1]]          # like real servers: n:* always matches the last message
        return out

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class _SMTPHandler(socketserver.StreamRequestHandler):
    owner: "FakeSMTP"

    def line(self, text):
        self.wfile.write(text.encode() + b"\r\n")

    def handle(self):
        o = self.owner
        self.line("220 fake SMTP ready")
        sender, rcpt, authed = None, [], False
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            text = raw.decode("utf-8", "replace").rstrip("\r\n")
            cmd = text.split(" ", 1)[0].upper()
            if cmd in ("EHLO", "HELO"):
                self.line("250-fake")
                self.line("250 AUTH PLAIN")
            elif cmd == "AUTH":
                parts = text.split()
                blob = parts[2] if len(parts) > 2 else ""
                _, user, pw = base64.b64decode(blob).decode().split("\0")
                authed = user == o.user and pw == o.password
                self.line("235 ok" if authed else "535 wrong")
            elif cmd == "MAIL":
                if not authed:
                    self.line("530 auth first")
                    continue
                sender = re.search(r"<([^>]*)>", text).group(1)
                self.line("250 ok")
            elif cmd == "RCPT":
                rcpt.append(re.search(r"<([^>]*)>", text).group(1))
                self.line("250 ok")
            elif cmd == "DATA":
                self.line("354 go")
                data = b""
                while True:
                    chunk = self.rfile.readline()
                    if chunk in (b".\r\n", b""):
                        break
                    data += chunk
                o.sent.append({"from": sender, "to": list(rcpt), "data": data})
                rcpt = []
                self.line("250 queued")
            elif cmd == "QUIT":
                self.line("221 bye")
                return
            else:
                self.line("250 ok")


class FakeSMTP:
    def __init__(self, user="sam@example.com", password="app-pass-1234"):
        self.user, self.password = user, password
        self.sent: list = []
        cls = type("SH", (_SMTPHandler,), {"owner": self})
        self.srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), cls)
        self.srv.daemon_threads = True
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


# ------------------------------------------------------------------ CalDAV

class _DAVHandler(_Quiet):
    owner: "FakeCalDAV"

    def _authed(self) -> bool:
        want = "Basic " + base64.b64encode(f"{self.owner.user}:{self.owner.password}".encode()).decode()
        if self.headers.get("Authorization") != want:
            self.send(401, b"", "text/plain", {"WWW-Authenticate": 'Basic realm="fake"'})
            return False
        return True

    def ms(self, responses: list[str]) -> None:
        body = ('<?xml version="1.0"?><d:multistatus xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
                + "".join(responses) + "</d:multistatus>")
        self.send(207, body, "application/xml; charset=utf-8")

    def do_PROPFIND(self):
        o = self.owner
        self.body()
        if not self._authed():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path == "/":
            return self.send(301, b"", "text/plain", {"Location": "/dav/"})
        if path == "/dav/":
            return self.ms(['<d:response><d:href>/dav/</d:href><d:propstat><d:prop><d:current-user-principal>'
                            '<d:href>/dav/principals/sam/</d:href></d:current-user-principal></d:prop></d:propstat></d:response>'])
        if path == "/dav/principals/sam/":
            return self.ms(['<d:response><d:href>/dav/principals/sam/</d:href><d:propstat><d:prop><c:calendar-home-set>'
                            '<d:href>/dav/calendars/sam/</d:href></c:calendar-home-set></d:prop></d:propstat></d:response>'])
        if path == "/dav/calendars/sam/":
            cal = lambda href, name, comp: (  # noqa: E731
                f'<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:resourcetype><d:collection/><c:calendar/></d:resourcetype>'
                f'<d:displayname>{name}</d:displayname><c:supported-calendar-component-set><c:comp name="{comp}"/>'
                '</c:supported-calendar-component-set></d:prop></d:propstat></d:response>')
            return self.ms(['<d:response><d:href>/dav/calendars/sam/</d:href><d:propstat><d:prop><d:resourcetype><d:collection/>'
                            '</d:resourcetype></d:prop></d:propstat></d:response>',
                            cal("/dav/calendars/sam/work/", "Work", "VEVENT"), cal("/dav/calendars/sam/todo/", "Todo", "VTODO")])
        return self.send(404)

    def do_REPORT(self):
        o = self.owner
        o.reports.append(self.body().decode())
        if not self._authed():
            return
        path = urllib.parse.urlsplit(self.path).path
        out = []
        for href, (text, etag) in o.events.items():
            if href.startswith(path):
                data = text.replace("&", "&amp;").replace("<", "&lt;")
                out.append(f'<d:response><d:href>{href}</d:href><d:propstat><d:prop><d:getetag>"{etag}"</d:getetag>'
                           f'<c:calendar-data>{data}</c:calendar-data></d:prop></d:propstat></d:response>')
        self.ms(out)

    def do_GET(self):
        if not self._authed():
            return
        path = urllib.parse.urlsplit(self.path).path
        if path not in self.owner.events:
            return self.send(404)
        text, etag = self.owner.events[path]
        self.send(200, text, "text/calendar", {"ETag": f'"{etag}"'})

    def do_PUT(self):
        o = self.owner
        body = self.body().decode()
        if not self._authed():
            return
        path = urllib.parse.urlsplit(self.path).path
        if self.headers.get("If-None-Match") == "*" and path in o.events:
            return self.send(412)
        if self.headers.get("If-Match") and path in o.events and self.headers["If-Match"].strip('"') != o.events[path][1]:
            return self.send(412)
        o.events[path] = (body, secrets.token_hex(4))
        self.send(201 if self.headers.get("If-None-Match") else 204)

    def do_DELETE(self):
        if not self._authed():
            return
        path = urllib.parse.urlsplit(self.path).path
        existed = self.owner.events.pop(path, None)
        self.send(204 if existed else 404)


class FakeCalDAV:
    def __init__(self, user="sam", password="cal-pass-1234"):
        self.user, self.password = user, password
        self.events: dict = {}
        self.reports: list = []
        self.srv, self.base = _serve(_DAVHandler, self)

    def put_event(self, name: str, ics: str) -> str:
        href = f"/dav/calendars/sam/work/{name}.ics"
        self.events[href] = (ics, secrets.token_hex(4))
        return href

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class FakeICS:
    """A private iCal address."""

    def __init__(self, text: str):
        self.text = text
        owner = self

        class H(_Quiet):
            def do_GET(self):
                self.send(200, owner.text, "text/calendar")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.srv.daemon_threads = True
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.srv.server_address[1]}/private/basic.ics"

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


class AppMixin:
    """For unittest.TestCase: self.app (a test app with an in-memory credential store: self.saved) and cleanup."""

    def make_app(self, **over):
        import tempfile
        from unittest.mock import patch
        from helpers import fake_credentials, make_app, onboard
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # fake_credentials clears the environment; the tests still never download the recall model.
        creds = fake_credentials(env={"SNAPLAB_NO_MODEL_DOWNLOAD": "1"})
        creds.__enter__()
        self.addCleanup(creds.__exit__, None, None, None)
        self.saved = {}
        for name, fake in (("write_credential", lambda target, value: self.saved.__setitem__(target, value)),
                           ("read_credential", lambda target: self.saved.get(target)),
                           ("delete_credential", lambda target: self.saved.pop(target, None))):
            p = patch(f"snaplab.credentials.{name}", side_effect=fake)
            p.start()
            self.addCleanup(p.stop)
        self.app, self.llm, _ = make_app(tmp=self.temp.name, **over)
        self.addCleanup(self.app.archive.close)
        self.addCleanup(self.app.close_mcp)
        self.onboarded = onboard(self.app)
        return self.app

    def fake(self, cls, **kw):
        server = cls(**kw)
        self.addCleanup(server.close)
        return server


if __name__ == "__main__":
    mcp = FakeOAuthMCP()
    imap, smtp, dav = FakeIMAP(), FakeSMTP(), FakeCalDAV()
    imap.mail(subject="Welcome to the fake mailbox", body="This mail lives in tests/fake_connectors.py.")
    print("MCP with OAuth:", mcp.url)
    print(f"IMAP 127.0.0.1:{imap.port}  SMTP 127.0.0.1:{smtp.port}  user {imap.user}  password {imap.password}  security none")
    print(f"CalDAV {dav.base}/  user {dav.user}  password {dav.password}")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass
