"""Mail for bots that works without registering anything: IMAP to list, search and read, SMTP to send, with an
app password (Gmail, iCloud, Fastmail, Yahoo and most other providers). Standard library only.

An account is set up in Settings > Connectors (connectors.py keeps its settings in data/connectors.json and its
password in the OS credential store). Bots use it through connector_tools.py (mail_search, mail_read, mail_send).
Reading uses BODY.PEEK, so a bot's reading never marks mail as read unless it asks to. Mail text is outside
material: the tools hand it to the model wrapped as untrusted data.
"""
from __future__ import annotations

import datetime as dt
import email
import email.policy
import email.utils
import imaplib
import re
import smtplib
import socket
import ssl
from email.header import decode_header, make_header
from email.message import EmailMessage
from html.parser import HTMLParser

TIMEOUT_S = 60                 # one IMAP or SMTP connection (a guard against a server that never answers)
SNIPPET_BYTES = 16000          # how much of a message the list reads for its first lines

# Ports and security of common providers. Each needs an app password (two-step sign-in first); see
# docs/connectors.md for where to make one.
PRESETS = {
    "gmail": {"label": "Gmail", "imap_host": "imap.gmail.com", "imap_port": 993, "imap_security": "ssl",
              "smtp_host": "smtp.gmail.com", "smtp_port": 465, "smtp_security": "ssl", "save_sent": False,
              "help": "https://support.google.com/accounts/answer/185833"},
    "icloud": {"label": "iCloud Mail", "imap_host": "imap.mail.me.com", "imap_port": 993, "imap_security": "ssl",
               "smtp_host": "smtp.mail.me.com", "smtp_port": 587, "smtp_security": "starttls", "save_sent": True,
               "help": "https://support.apple.com/en-us/102525"},
    "fastmail": {"label": "Fastmail", "imap_host": "imap.fastmail.com", "imap_port": 993, "imap_security": "ssl",
                 "smtp_host": "smtp.fastmail.com", "smtp_port": 465, "smtp_security": "ssl", "save_sent": True,
                 "help": "https://www.fastmail.help/hc/en-us/articles/1500000278342"},
    "yahoo": {"label": "Yahoo Mail", "imap_host": "imap.mail.yahoo.com", "imap_port": 993, "imap_security": "ssl",
              "smtp_host": "smtp.mail.yahoo.com", "smtp_port": 465, "smtp_security": "ssl", "save_sent": True,
              "help": "https://help.yahoo.com/kb/SLN4075.html"},
    "other": {"label": "Other (IMAP and SMTP)", "imap_port": 993, "imap_security": "ssl", "smtp_port": 465,
              "smtp_security": "ssl", "save_sent": True},
}
SECURITY = ("ssl", "starttls", "none")


class MailError(ValueError):
    """A readable reason (never the password)."""


def _loopback(host: str) -> bool:
    return str(host or "").lower() in ("127.0.0.1", "localhost", "::1")


def check_conf(conf: dict) -> dict:
    """Normalise an account's settings. Raises MailError with what to fix."""
    out = {}
    for side in ("imap", "smtp"):
        host = str(conf.get(f"{side}_host") or "").strip()
        if not host or not re.fullmatch(r"[A-Za-z0-9.\-:\[\]]+", host):
            raise MailError(f"enter the {side.upper()} server name")
        try:
            port = int(conf.get(f"{side}_port") or 0)
        except (TypeError, ValueError):
            port = 0
        if not 0 < port < 65536:
            raise MailError(f"the {side.upper()} port must be a number from 1 to 65535")
        sec = str(conf.get(f"{side}_security") or "ssl").lower()
        if sec not in SECURITY:
            raise MailError(f"{side.upper()} security must be ssl, starttls or none")
        if sec == "none" and not _loopback(host):
            # The password would cross the Internet unencrypted. A bridge on this PC (Proton Mail Bridge) is fine.
            raise MailError(f"{side.upper()} without encryption is only for a server on this PC; choose ssl or starttls")
        out.update({f"{side}_host": host, f"{side}_port": port, f"{side}_security": sec})
    user = str(conf.get("username") or "").strip()
    if not user:
        raise MailError("enter the user name (usually the email address)")
    address = str(conf.get("address") or user).strip()
    if "@" not in address:
        raise MailError("enter the email address to send from")
    out.update(username=user, address=address, name=str(conf.get("name") or "").strip()[:80],
               save_sent=bool(conf.get("save_sent", True)))
    return out


def _context(host: str) -> ssl.SSLContext:
    ctx = ssl.create_default_context()
    if _loopback(host):          # bridges on this PC use their own certificate
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    return ctx


def decode_words(value) -> str:
    if value is None:
        return ""
    try:
        return str(make_header(decode_header(str(value)))).strip()
    except (UnicodeError, LookupError, ValueError):
        return str(value).strip()


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "table", "section", "article", "blockquote"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.parts.append("\n")
        elif tag == "a":
            href = dict(attrs).get("href")
            if href and href.startswith(("http://", "https://")):
                self.parts.append("")
                self._href = href

    def handle_endtag(self, tag):
        if tag in ("script", "style", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.parts.append(data)


def html_to_text(html: str) -> str:
    p = _Text()
    try:
        p.feed(html or "")
        p.close()
    except Exception:  # noqa: BLE001 - broken HTML still gives what was read
        pass
    text = "".join(p.parts)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    return re.sub(r"\n\s*\n\s*\n+", "\n\n", text).strip()


def body_text(msg) -> tuple[str, list[dict]]:
    """(the readable text, attachments [{name, type, size}]) of a parsed message."""
    plain, html, files = [], [], []
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.is_multipart():
            continue
        ctype = part.get_content_type()
        name = part.get_filename()
        disp = str(part.get("Content-Disposition") or "").lower()
        try:
            raw = part.get_payload(decode=True) or b""
        except Exception:  # noqa: BLE001 - a cut or broken part
            raw = b""
        if name or disp.startswith("attachment"):
            files.append({"name": decode_words(name) or "(unnamed)", "type": ctype, "size": len(raw)})
            continue
        if ctype not in ("text/plain", "text/html"):
            continue
        charset = part.get_content_charset() or "utf-8"
        try:
            text = raw.decode(charset, "replace")
        except LookupError:
            text = raw.decode("utf-8", "replace")
        (plain if ctype == "text/plain" else html).append(text)
    text = "\n\n".join(t.strip() for t in plain if t.strip())
    if not text and html:
        text = "\n\n".join(html_to_text(h) for h in html)
    return text.replace("\r\n", "\n").strip(), files


def _fetch_parts(data) -> tuple[str, dict]:
    """imaplib FETCH answer for one message -> (the metadata text, {"HEADER": bytes, "TEXT": bytes, "": bytes, ...})."""
    meta, parts = [], {}
    for item in data or []:
        if isinstance(item, tuple) and len(item) >= 2:
            head = item[0].decode("latin-1", "replace") if isinstance(item[0], bytes) else str(item[0])
            meta.append(head)
            m = re.search(r"BODY\[([^\]]*)\](?:<\d+>)?\s*\{\d+\}\s*$", head)
            if m:
                parts[m.group(1).upper()] = item[1] if isinstance(item[1], bytes) else bytes(item[1] or b"")
        elif isinstance(item, bytes):
            meta.append(item.decode("latin-1", "replace"))
    return " ".join(meta), parts


def _uid_of(meta: str) -> int | None:
    m = re.search(r"\bUID (\d+)", meta)
    return int(m.group(1)) if m else None


def _flags_of(meta: str) -> list[str]:
    m = re.search(r"FLAGS \(([^)]*)\)", meta)
    return m.group(1).split() if m else []


def _imap_date(value: str) -> str:
    """An IMAP SEARCH date (1-Dec-2026) from an ISO date or date and time."""
    try:
        d = dt.date.fromisoformat(str(value)[:10])
    except ValueError:
        raise MailError("dates are YYYY-MM-DD (a time may follow)") from None
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{d.day}-{months[d.month - 1]}-{d.year}"


def _quote(value: str) -> str:
    return '"' + str(value).replace("\\", "\\\\").replace('"', '\\"') + '"'


def utf7_encode(name: str) -> str:
    """IMAP's modified UTF-7 (RFC 3501 5.1.3) for folder names with non-ASCII letters."""
    import base64
    out, wide = [], []

    def flush():
        if wide:
            raw = "".join(wide).encode("utf-16-be")
            out.append("&" + base64.b64encode(raw).decode().rstrip("=").replace("/", ",") + "-")
            wide.clear()
    for ch in name:
        if 0x20 <= ord(ch) <= 0x7e:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            wide.append(ch)
    flush()
    return "".join(out)


def utf7_decode(name: str) -> str:
    import base64

    def one(m):
        body = m.group(1)
        if not body:
            return "&"
        raw = body.replace(",", "/")
        try:
            return base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-16-be")
        except (ValueError, UnicodeError):
            return m.group(0)
    return re.sub(r"&([A-Za-z0-9+,]*)-", one, name)


def mailbox_arg(folder: str) -> str:
    """A folder name as an IMAP command argument: encoded when it has non-ASCII letters, quoted when needed."""
    name = folder if str(folder).isascii() else utf7_encode(folder)
    return name if re.fullmatch(r"[A-Za-z0-9_.\-/&+,]+", name) else _quote(name)


def summary(uid: int, header: bytes, text: bytes, flags: list[str], folder: str) -> dict:
    msg = email.message_from_bytes(header + b"\r\n" + (text or b""), policy=email.policy.compat32)
    body, files = body_text(msg)
    snippet = " ".join(body.split())[:300]
    date = msg.get("Date")
    try:
        when = email.utils.parsedate_to_datetime(date).isoformat() if date else ""
    except (TypeError, ValueError, IndexError):
        when = str(date or "")
    out = {"id": f"{folder}:{uid}", "uid": uid, "folder": folder, "date": when, "from": decode_words(msg.get("From")),
           "to": decode_words(msg.get("To")), "subject": decode_words(msg.get("Subject")), "snippet": snippet,
           "unread": "\\Seen" not in flags, "flagged": "\\Flagged" in flags}
    if msg.get("Cc"):
        out["cc"] = decode_words(msg.get("Cc"))
    if files or "multipart/mixed" in str(msg.get("Content-Type") or "").lower():
        out["attachments"] = [f["name"] for f in files] or True
    mid = msg.get("Message-ID")
    if mid:
        out["message_id"] = str(mid).strip()
    return out


def split_id(message_id: str, folder: str = "") -> tuple[str, int]:
    """"INBOX:123" (what mail_search returns) or a bare UID with a folder."""
    text = str(message_id or "").strip()
    if ":" in text:
        f, _, u = text.rpartition(":")
        folder = f or folder
    else:
        u = text
    if not u.isdigit():
        raise MailError("use the id mail_search returned, for example INBOX:123")
    return folder or "INBOX", int(u)


class Mailbox:
    def __init__(self, conf: dict, password: str, *, timeout: float = TIMEOUT_S):
        self.conf = conf
        self.password = password or ""
        self.timeout = timeout

    # ------------------------------------------------------------ IMAP

    def imap(self) -> imaplib.IMAP4:
        c = self.conf
        host, port, sec = c["imap_host"], int(c["imap_port"]), c.get("imap_security", "ssl")
        try:
            if sec == "ssl":
                conn = imaplib.IMAP4_SSL(host, port, ssl_context=_context(host), timeout=self.timeout)
            else:
                conn = imaplib.IMAP4(host, port, timeout=self.timeout)
                if sec == "starttls":
                    conn.starttls(ssl_context=_context(host))
        except (OSError, imaplib.IMAP4.error, ssl.SSLError) as e:
            raise MailError(f"could not reach the mail server {host}:{port} ({e})") from None
        try:
            conn.login(c["username"], self.password)
        except imaplib.IMAP4.error:
            try:
                conn.logout()
            except Exception:  # noqa: BLE001
                pass
            raise MailError("the mail server refused the user name or app password") from None
        return conn

    @staticmethod
    def _close(conn) -> None:
        try:
            conn.logout()
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def _select(conn, folder: str, readonly: bool = True) -> None:
        typ, data = conn.select(mailbox_arg(folder), readonly=readonly)
        if typ != "OK":
            raise MailError(f"there is no folder {folder!r} (mail_folders lists them)")

    def folders(self) -> list[dict]:
        conn = self.imap()
        try:
            typ, data = conn.list()
        finally:
            self._close(conn)
        out = []
        for raw in data or []:
            line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
            m = re.match(r'\((?P<flags>[^)]*)\)\s+(?:"[^"]*"|NIL)\s+(?P<name>.+)$', line)
            if not m:
                continue
            name = m.group("name").strip()
            if name.startswith('"') and name.endswith('"'):
                name = name[1:-1].replace('\\"', '"').replace("\\\\", "\\")
            special = [f for f in m.group("flags").split() if f in ("\\Sent", "\\Drafts", "\\Trash", "\\Junk", "\\Archive", "\\All", "\\Flagged")]
            if "\\Noselect" in m.group("flags"):
                continue
            item = {"name": name, **({"special": special[0][1:].lower()} if special else {})}
            if utf7_decode(name) != name:
                item["label"] = utf7_decode(name)
            out.append(item)
        return out

    def special_folder(self, kind: str, fallbacks: tuple[str, ...]) -> str | None:
        found = self.folders()
        for f in found:
            if f.get("special") == kind:
                return f["name"]
        names = {f["name"].lower(): f["name"] for f in found}
        for name in fallbacks:
            if name.lower() in names:
                return names[name.lower()]
        return None

    def status(self, folder: str = "INBOX") -> dict:
        """{"uidvalidity", "uidnext", "messages"} of a folder (for the new-mail check)."""
        conn = self.imap()
        try:
            typ, data = conn.status(mailbox_arg(folder), "(UIDVALIDITY UIDNEXT MESSAGES)")
        finally:
            self._close(conn)
        text = (data[0] or b"").decode("latin-1") if data else ""
        out = {}
        for key in ("UIDVALIDITY", "UIDNEXT", "MESSAGES"):
            m = re.search(key + r" (\d+)", text)
            if m:
                out[key.lower()] = int(m.group(1))
        return out

    def search(self, *, folder: str = "INBOX", query: str = "", sender: str = "", to: str = "", subject: str = "",
               since: str = "", before: str = "", unread: bool = False, after_uid: int | None = None,
               limit: int = 20) -> list[dict]:
        """Newest first."""
        ascii_terms, wide = [], []
        for key, value in (("TEXT", query), ("FROM", sender), ("TO", to), ("SUBJECT", subject)):
            if not value:
                continue
            (ascii_terms if str(value).isascii() else wide).append((key, str(value)))
        criteria = []
        if unread:
            criteria.append("UNSEEN")
        if since:
            criteria += ["SINCE", _imap_date(since)]
        if before:
            criteria += ["BEFORE", _imap_date(before)]
        if after_uid is not None:
            criteria += ["UID", f"{int(after_uid) + 1}:*"]
        for key, value in ascii_terms:
            criteria += [key, _quote(value)]
        conn = self.imap()
        try:
            self._select(conn, folder)
            if wide:
                # One non-ASCII term goes to the server as a UTF-8 literal (it must come last); the rest are checked here.
                key, value = wide[0]
                conn.literal = value.encode("utf-8")
                typ, data = conn.uid("SEARCH", "CHARSET", "UTF-8", *(criteria or ["ALL"]), key)
            else:
                typ, data = conn.uid("SEARCH", *(criteria or ["ALL"]))
            if typ != "OK":
                raise MailError("the mail server could not search")
            uids = sorted({int(x) for x in (data[0] or b"").split() if x.isdigit()}, reverse=True)
            if after_uid is not None:
                uids = [u for u in uids if u > int(after_uid)]
            out = []
            want = int(limit) if limit and int(limit) > 0 else len(uids)
            for uid in uids:
                if len(out) >= want:
                    break
                typ, data = conn.uid("FETCH", str(uid), f"(UID FLAGS BODY.PEEK[HEADER] BODY.PEEK[TEXT]<0.{SNIPPET_BYTES}>)")
                meta, parts = _fetch_parts(data)
                if "HEADER" not in parts:
                    continue
                item = summary(uid, parts["HEADER"], parts.get("TEXT", b""), _flags_of(meta), folder)
                if all(_has(item, key, value) for key, value in wide[1:]):
                    out.append(item)
            return out
        finally:
            self._close(conn)

    def read(self, message_id: str, *, folder: str = "", mark_read: bool = False) -> dict:
        folder, uid = split_id(message_id, folder)
        conn = self.imap()
        try:
            self._select(conn, folder, readonly=not mark_read)
            typ, data = conn.uid("FETCH", str(uid), "(UID FLAGS BODY.PEEK[])")
            meta, parts = _fetch_parts(data)
            raw = parts.get("")
            if raw is None:
                raise MailError(f"there is no message {folder}:{uid} (it may have been moved or deleted)")
            if mark_read:
                conn.uid("STORE", str(uid), "+FLAGS", "(\\Seen)")
        finally:
            self._close(conn)
        msg = email.message_from_bytes(raw, policy=email.policy.compat32)
        text, files = body_text(msg)
        head = summary(uid, raw.split(b"\r\n\r\n", 1)[0] if b"\r\n\r\n" in raw else raw[:4000], b"", _flags_of(meta), folder)
        head.pop("snippet", None)
        head.update(text=text, attachments=files)
        if msg.get("Reply-To"):
            head["reply_to"] = decode_words(msg.get("Reply-To"))
        return head

    def append(self, folder: str, msg: EmailMessage, flags: str) -> None:
        conn = self.imap()
        try:
            typ, _ = conn.append(mailbox_arg(folder), flags, imaplib.Time2Internaldate(dt.datetime.now().astimezone()),
                                 msg.as_bytes(policy=email.policy.SMTP))
            if typ != "OK":
                raise MailError(f"could not save the message in {folder}")
        finally:
            self._close(conn)

    # ------------------------------------------------------------ writing

    def compose(self, *, to, subject: str = "", body: str = "", cc=(), bcc=(), reply_to: str = "") -> EmailMessage:
        """A message from this account. reply_to: the id of a message to answer (In-Reply-To and References)."""
        c = self.conf
        msg = EmailMessage(policy=email.policy.SMTP)
        msg["From"] = email.utils.formataddr((c.get("name") or "", c["address"]))
        rcpt = _addresses(to)
        if not rcpt and not reply_to:
            raise MailError("say who the mail goes to")
        if reply_to:
            original = self.read(reply_to)
            if not rcpt:
                rcpt = _addresses(original.get("reply_to") or original.get("from"))
            if not subject:
                old = original.get("subject") or ""
                subject = old if old.lower().startswith("re:") else f"Re: {old}"
            if original.get("message_id"):
                msg["In-Reply-To"] = original["message_id"]
                msg["References"] = original["message_id"]
        msg["To"] = ", ".join(rcpt)
        if _addresses(cc):
            msg["Cc"] = ", ".join(_addresses(cc))
        msg["Subject"] = subject or ""
        msg["Date"] = email.utils.formatdate(localtime=True)
        msg["Message-ID"] = email.utils.make_msgid(domain=c["address"].rsplit("@", 1)[-1])
        msg.set_content(body or "")
        msg._snaplab_bcc = _addresses(bcc)            # never written into the headers
        return msg

    def send(self, msg: EmailMessage) -> dict:
        c = self.conf
        host, port, sec = c["smtp_host"], int(c["smtp_port"]), c.get("smtp_security", "ssl")
        rcpt = _addresses(msg.get_all("To") or []) + _addresses(msg.get_all("Cc") or []) + list(getattr(msg, "_snaplab_bcc", []))
        try:
            if sec == "ssl":
                server = smtplib.SMTP_SSL(host, port, context=_context(host), timeout=self.timeout)
            else:
                server = smtplib.SMTP(host, port, timeout=self.timeout)
            with server:
                server.ehlo()
                if sec == "starttls":
                    server.starttls(context=_context(host))
                    server.ehlo()
                try:
                    server.login(c["username"], self.password)
                except smtplib.SMTPAuthenticationError:
                    raise MailError("the mail server refused the user name or app password for sending") from None
                refused = server.send_message(msg, to_addrs=rcpt)
        except MailError:
            raise
        except (OSError, smtplib.SMTPException, ssl.SSLError, socket.timeout) as e:
            raise MailError(f"the mail was not sent ({e})") from None
        if c.get("save_sent"):
            try:
                folder = self.special_folder("sent", ("Sent", "Sent Messages", "Sent Items", "INBOX.Sent"))
                if folder:
                    self.append(folder, msg, "(\\Seen)")
            except MailError:
                pass                     # sent is sent; a missing copy is not worth an error
        return {"sent": True, "to": rcpt, "refused": sorted(refused or {}), "message_id": msg["Message-ID"]}

    def save_draft(self, msg: EmailMessage) -> dict:
        folder = self.special_folder("drafts", ("Drafts", "Draft", "INBOX.Drafts", "[Gmail]/Drafts")) or "Drafts"
        self.append(folder, msg, "(\\Draft \\Seen)")
        return {"draft": True, "folder": folder, "message_id": msg["Message-ID"]}

    def check(self) -> dict:
        """Sign in to both servers once (Settings > Connectors tests an account before saving it)."""
        conn = self.imap()
        try:
            typ, data = conn.select("INBOX", readonly=True)
            count = int((data[0] or b"0").decode() or 0) if typ == "OK" and data and data[0] else 0
        finally:
            self._close(conn)
        c = self.conf
        try:
            if c["smtp_security"] == "ssl":
                server = smtplib.SMTP_SSL(c["smtp_host"], int(c["smtp_port"]), context=_context(c["smtp_host"]), timeout=self.timeout)
            else:
                server = smtplib.SMTP(c["smtp_host"], int(c["smtp_port"]), timeout=self.timeout)
            with server:
                server.ehlo()
                if c["smtp_security"] == "starttls":
                    server.starttls(context=_context(c["smtp_host"]))
                    server.ehlo()
                server.login(c["username"], self.password)
        except smtplib.SMTPAuthenticationError:
            raise MailError("the sending server (SMTP) refused the user name or app password") from None
        except (OSError, smtplib.SMTPException, ssl.SSLError) as e:
            raise MailError(f"could not reach the sending server {c['smtp_host']}:{c['smtp_port']} ({e})") from None
        return {"inbox": count}


def _has(item: dict, key: str, value: str) -> bool:
    field = {"FROM": "from", "TO": "to", "SUBJECT": "subject"}.get(key)
    hay = item.get(field) or "" if field else " ".join((item.get("subject") or "", item.get("from") or "", item.get("snippet") or ""))
    return value.lower() in hay.lower()


def _addresses(value) -> list[str]:
    if not value:
        return []
    items = value if isinstance(value, (list, tuple)) else [value]
    out = []
    for name, addr in email.utils.getaddresses([str(v) for v in items]):
        if addr and "@" in addr:
            out.append(email.utils.formataddr((name, addr)) if name else addr)
    return out
