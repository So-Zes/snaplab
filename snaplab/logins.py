"""Saved logins (Settings > Logins): a bot or SnapCode signs in to a site without the model ever seeing the password.

The user saves a site's login once: a name, the addresses it is used on, the user name, the password and optionally
the secret of an authenticator app (TOTP). The password and the TOTP secret go to the OS credential store
(credentials.py: Windows Credential Manager, macOS Keychain or Secret Service); data/logins.json keeps the rest.

When a bot (`fill_login` tool), SnapCode (the snaplab_web MCP tool `fill_login`) or the user (the browser panel's
"Fill login") asks to log in, SnapLab reads the secret here, on the PC, and types it straight into the page through
the browser panel's DevTools connection (browser_live: SSH -> the job's live.sock -> Chrome). It goes into the page
only when the page's address matches the login's addresses. Nothing of it goes to a model, a prompt, a tool result,
an event, a log, the archive, qwen_log or the usage records: the caller only learns "filled the login for <site> as
<user name>". The user name is shown (it is not a secret, and the bot needs to know which account it uses).
One-time codes are made here from the TOTP secret (RFC 6238) and typed the same way.

Every saved password and TOTP secret is also added to the exit guard (guard.py), so even if an agent read the field
back from the page, the value is replaced before anything is stored or sent to a model.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import struct
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from . import credentials

FILE = "logins.json"
MAX_SECRET = 1000
FIND_JS = r"""(() => {
  const vis = (e) => { if (!e || e.disabled || e.readOnly) return false; const r = e.getBoundingClientRect();
    if (r.width < 2 || r.height < 2) return false; const s = getComputedStyle(e);
    return s.visibility !== 'hidden' && s.display !== 'none' && s.opacity !== '0'; };
  document.querySelectorAll('[data-snaplab-fill]').forEach((e) => e.removeAttribute('data-snaplab-fill'));
  const all = [...document.querySelectorAll('input')].filter(vis);
  const info = (e) => [e.name, e.id, e.placeholder, e.getAttribute('aria-label'), e.autocomplete,
    e.labels && e.labels[0] ? e.labels[0].innerText : ''].join(' ').toLowerCase();
  const textish = all.filter((e) => ['text', 'email', 'tel', 'number', ''].includes((e.getAttribute('type') || '').toLowerCase()));
  const pw = all.filter((e) => e.type === 'password');
  const pass = pw.find((e) => (e.autocomplete || '').includes('current-password'))
    || pw.find((e) => !(e.autocomplete || '').includes('new-password')) || pw[0] || null;
  const notOtp = /postal|zip|promo|coupon|country|area|郵便|クーポン/;
  const otpRe = /one-time-code|\botp\b|totp|2fa|mfa|verif|passcode|security code|auth.?code|\bcode\b|認証|確認コード|ワンタイム|セキュリティコード/;
  const otp = textish.find((e) => e.autocomplete === 'one-time-code')
    || textish.find((e) => otpRe.test(info(e)) && !notOtp.test(info(e))) || null;
  const scope = pass && pass.form ? [...pass.form.querySelectorAll('input')].filter(vis) : all;
  const cands = scope.filter((e) => textish.includes(e) && e !== otp);
  const userRe = /user|login|e-?mail|mail|account|identifier|signin|ユーザー|メール|アカウント|ログイン|\bid\b/;
  let user = cands.find((e) => /username|email/.test(e.autocomplete || '')) || cands.find((e) => e.type === 'email')
    || cands.find((e) => userRe.test(info(e))) || null;
  if (!user && pass) { const i = all.indexOf(pass); for (let j = i - 1; j >= 0; j--) if (textish.includes(all[j]) && all[j] !== otp) { user = all[j]; break; } }
  if (!user && !pass && !otp && cands.length === 1) user = cands[0];
  const out = {url: location.href, user: !!user, pass: !!pass, otp: !!otp,
               otp_exact: !!(otp && otp.autocomplete === 'one-time-code'),
               new_password: !!(pass && (pass.autocomplete || '').includes('new-password'))};
  if (user) user.setAttribute('data-snaplab-fill', 'user');
  if (pass) pass.setAttribute('data-snaplab-fill', 'pass');
  if (otp) otp.setAttribute('data-snaplab-fill', 'otp');
  return out; })()"""
FOCUS_JS = """((k) => { const e = document.querySelector('[data-snaplab-fill="' + k + '"]'); if (!e) return false;
  e.scrollIntoView({block: 'center'}); e.focus(); if (e.select) e.select(); return document.activeElement === e; })(%r)"""
LENGTH_JS = """((k) => { const e = document.querySelector('[data-snaplab-fill="' + k + '"]'); return e ? String(e.value || '').length : -1; })(%r)"""
CLEAN_JS = """(() => { document.querySelectorAll('[data-snaplab-fill]').forEach((e) => e.removeAttribute('data-snaplab-fill')); return true; })()"""


class LoginError(ValueError):
    pass


# ---------------------------------------------------------------------------------------------------- TOTP

def totp_secret(text: str) -> str:
    """A base32 TOTP secret from what the user pasted: the secret itself (spaces allowed) or an otpauth:// address."""
    raw = str(text or "").strip()
    if raw.lower().startswith("otpauth://"):
        try:
            q = parse_qs(urlsplit(raw).query)
        except ValueError:
            raise LoginError("the otpauth address could not be read") from None
        raw = (q.get("secret") or [""])[0]
        if not raw:
            raise LoginError("the otpauth address has no secret in it")
    raw = re.sub(r"[\s\-]", "", unquote(raw)).upper().rstrip("=")
    if not raw:
        return ""
    if not re.fullmatch(r"[A-Z2-7]+", raw) or len(raw) < 16:
        raise LoginError("the authenticator secret should be the base32 code (letters A-Z and digits 2-7) or an otpauth:// address")
    try:
        base64.b32decode(raw + "=" * (-len(raw) % 8))
    except (ValueError, base64.binascii.Error):
        raise LoginError("the authenticator secret is not valid base32") from None
    return raw


def totp(secret: str, at: float | None = None, digits: int = 6, period: int = 30) -> str:
    """RFC 6238 (SHA-1, 6 digits, 30 seconds: what authenticator apps use for nearly every site)."""
    key = base64.b32decode(secret + "=" * (-len(secret) % 8))
    counter = int((time.time() if at is None else at) // period)
    digest = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    code = (struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


# ---------------------------------------------------------------------------------------------------- addresses

def clean_patterns(value) -> list[str]:
    items = value if isinstance(value, list) else re.split(r"[\s,]+", str(value or ""))
    out = []
    for item in items:
        p = str(item or "").strip()
        if not p:
            continue
        if len(p) > 300 or any(ord(c) < 33 for c in p):
            raise LoginError("an address is too long or has spaces in it")
        if "://" in p:
            scheme = p.split("://", 1)[0].lower()
            if scheme not in ("https", "http"):
                raise LoginError("addresses start with https:// (or http://)")
            host = (urlsplit(p.replace("*", "x")).hostname or "")
            if not host:
                raise LoginError(f"{p} has no host name")
        else:
            p = p.lower().lstrip(".")
            if not re.fullmatch(r"(\*\.)?[a-z0-9\-]+(\.[a-z0-9\-]+)*(:\d+)?", p):
                raise LoginError(f"{p} is not a host name such as example.com")
        if p not in out:
            out.append(p)
    if not out:
        raise LoginError("add at least one address, for example example.com")
    return out[:20]


def _local(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def pattern_matches(pattern: str, url: str) -> bool:
    """example.com: that host and its subdomains, over https (http only for localhost). A full address: that
    address and everything under it (a * stands for any text)."""
    try:
        u = urlsplit(str(url or ""))
    except ValueError:
        return False
    host = (u.hostname or "").lower()
    if u.scheme not in ("https", "http") or not host:
        return False
    if "://" in pattern:
        rx = "^" + re.escape(pattern).replace(r"\*", ".*")
        return bool(re.match(rx, url, re.I))
    if u.scheme == "http" and not _local(host):
        return False
    pat = pattern
    port = None
    if re.search(r":\d+$", pat):
        pat, port = pat.rsplit(":", 1)
    if port and str(u.port or "") != port:
        return False
    pat = pat[2:] if pat.startswith("*.") else pat
    return host == pat or host.endswith("." + pat)


def host_pattern_matches(pattern: str, host: str) -> bool:
    host = (host or "").lower()
    if "://" in pattern:
        try:
            ph = (urlsplit(pattern.replace("*", "x")).hostname or "").lower()
        except ValueError:
            return False
        return host == ph
    pat = pattern.rsplit(":", 1)[0] if re.search(r":\d+$", pattern) else pattern
    pat = pat[2:] if pat.startswith("*.") else pat
    return host == pat or host.endswith("." + pat)


def start_url(rec: dict) -> str:
    if rec.get("login_url"):
        return rec["login_url"]
    first = (rec.get("patterns") or [""])[0]
    if "://" in first:
        return first.split("*", 1)[0]
    host = first[2:] if first.startswith("*.") else first
    return ("http://" if _local(host.split(":")[0]) else "https://") + host + "/"


# ---------------------------------------------------------------------------------------------------- the store

class Logins:
    """app.logins: the saved logins and the fill."""

    def __init__(self, app):
        self.app = app
        self.lock = threading.RLock()
        self._known: list[tuple[str, dict]] | None = None
        try:
            self._guard_all()
        except Exception as e:  # noqa: BLE001 - the credential store may be locked; fills will say so
            app.log(f"logins: could not read the credential store ({type(e).__name__})")

    # ------------------------------------------------------------ files and secrets

    def _rows(self) -> list[dict]:
        return [r for r in self.app.store.read_json(FILE, []) if isinstance(r, dict) and r.get("id")]

    def _save_rows(self, rows: list[dict]) -> None:
        self.app.store.write_json(FILE, rows)
        self._known = None
        try:
            self.app.bus.publish("logins.updated", {"logins": [self.view(r) for r in rows]})
        except Exception:  # noqa: BLE001
            pass

    @staticmethod
    def target(lid: str, which: str) -> str:
        return f"SnapLab login {lid} {which}"

    def secret(self, rec: dict, which: str) -> str | None:
        return credentials.read_credential(self.target(rec["id"], which))

    def _guard_all(self) -> None:
        for rec in self._rows():
            for which in ("password", "totp"):
                value = self.secret(rec, which)
                if value:
                    self.app.guard.add(value)

    def known_values(self) -> list[tuple[str, dict]]:
        """Exact saved values for the outbound check (outbound.py), with the login they belong to."""
        with self.lock:
            if self._known is None:
                out = []
                for rec in self._rows():
                    for which in ("password", "totp"):
                        value = self.secret(rec, which)
                        if value and len(value) >= 4:
                            out.append((value, {"type": "vault", "label": f"the saved {'password' if which == 'password' else 'authenticator secret'} of {rec['site']}",
                                                "login": rec["id"], "site": rec["site"], "secret": which}))
                self._known = out
            return list(self._known)

    def host_matches(self, lid: str | None, host: str) -> bool:
        rec = next((r for r in self._rows() if r["id"] == lid), None)
        return bool(rec and any(host_pattern_matches(p, host) for p in rec.get("patterns") or []))

    # ------------------------------------------------------------ for the screens

    @staticmethod
    def view(rec: dict) -> dict:
        return {"id": rec["id"], "site": rec.get("site", ""), "patterns": rec.get("patterns") or [],
                "username": rec.get("username", ""), "login_url": rec.get("login_url", ""),
                "has_password": bool(rec.get("has_password")), "has_totp": bool(rec.get("has_totp")),
                "updated": rec.get("updated"), "used": rec.get("used")}

    def list(self) -> list[dict]:
        return [self.view(r) for r in self._rows()]

    def save(self, data: dict) -> dict:
        """Add or change a login. The password and TOTP fields may be left empty when changing (they are kept);
        clear_totp removes the authenticator secret."""
        if not isinstance(data, dict):
            raise LoginError("invalid login")
        site = " ".join(str(data.get("site") or "").split())[:80]
        if not site:
            raise LoginError("give the login a name, for example the site's name")
        patterns = clean_patterns(data.get("patterns") or data.get("url"))
        username = str(data.get("username") or "").strip()[:200]
        login_url = str(data.get("login_url") or "").strip()[:500]
        if login_url and not re.match(r"^https?://", login_url, re.I):
            raise LoginError("the login page address starts with https://")
        if login_url and not any(pattern_matches(p, login_url) for p in patterns):
            raise LoginError("the login page address must be one of the login's addresses")
        password = data.get("password")
        password = str(password) if isinstance(password, str) else ""
        if len(password) > MAX_SECRET or any(c in password for c in "\r\n\0"):
            raise LoginError("the password is too long or has line breaks")
        secret = totp_secret(data.get("totp") or "") if data.get("totp") else ""
        with self.lock:
            rows = self._rows()
            lid = str(data.get("id") or "")
            rec = next((r for r in rows if r["id"] == lid), None) if lid else None
            if lid and rec is None:
                raise LoginError("no such login")
            if any(r["site"].lower() == site.lower() and r is not rec for r in rows):
                raise LoginError(f"a login named {site} already exists")
            if rec is None:
                if not password:
                    raise LoginError("enter the password")
                rec = {"id": "lg-" + secrets.token_hex(4), "created": _now()}
                rows.append(rec)
            if password:
                credentials.write_credential(self.target(rec["id"], "password"), password)
                self.app.guard.add(password)
                rec["has_password"] = True
            if secret:
                credentials.write_credential(self.target(rec["id"], "totp"), secret)
                self.app.guard.add(secret)
                rec["has_totp"] = True
            elif data.get("clear_totp") is True and rec.get("has_totp"):
                credentials.delete_credential(self.target(rec["id"], "totp"))
                rec["has_totp"] = False
            rec.update(site=site, patterns=patterns, username=username, login_url=login_url, updated=_now())
            self._save_rows(rows)
        self.app.store.event("login.saved", actor="user", where=rec["id"], data={"site": site})
        return self.view(rec)

    def remove(self, lid: str) -> None:
        with self.lock:
            rows = self._rows()
            rec = next((r for r in rows if r["id"] == lid), None)
            if not rec:
                raise LoginError("no such login")
            for which in ("password", "totp"):
                credentials.delete_credential(self.target(lid, which))
            self._save_rows([r for r in rows if r["id"] != lid])
        self.app.store.event("login.removed", actor="user", where=lid, data={"site": rec.get("site")})

    def find(self, ref: str) -> dict:
        """A login by id, by name, or by an address one of its patterns covers."""
        ref = str(ref or "").strip()
        rows = self._rows()
        if not ref:
            raise LoginError(self.missing())
        low = ref.lower()
        rec = next((r for r in rows if r["id"] == ref or r["site"].lower() == low), None)
        if rec is None:
            url = ref if "://" in ref else "https://" + ref.split("/")[0]
            rec = next((r for r in rows if any(pattern_matches(p, url) for p in r.get("patterns") or [])), None)
        if rec is None:
            rec = next((r for r in rows if low in r["site"].lower()), None)
        if rec is None:
            raise LoginError(self.missing(ref))
        return rec

    def missing(self, ref: str = "") -> str:
        rows = self._rows()
        names = ", ".join(f"{r['site']} ({', '.join(r.get('patterns') or [])})" for r in rows[:40])
        head = f"there is no saved login for {ref!r}" if ref else "say which site"
        if not rows:
            return head + ". The user has not saved any logins yet (Settings > Logins); ask them to add one there."
        return f"{head}. Saved logins: {names}."

    def matching(self, url: str) -> list[dict]:
        return [self.view(r) for r in self._rows() if any(pattern_matches(p, url) for p in r.get("patterns") or [])]

    def test_code(self, lid: str) -> dict:
        """The current authenticator code, for the user to compare with their app in Settings (never for a bot)."""
        rec = next((r for r in self._rows() if r["id"] == lid), None)
        if not rec or not rec.get("has_totp"):
            raise LoginError("this login has no authenticator secret")
        secret = self.secret(rec, "totp")
        if not secret:
            raise LoginError("the authenticator secret is missing from the credential store")
        return {"code": totp(secret), "left": 30 - int(time.time()) % 30}

    # ------------------------------------------------------------ the fill

    def fill(self, sid: str, ref: str, *, by: dict, submit: bool = False, what: str = "auto",
             from_panel: bool = False) -> dict:
        """Type a saved login into a session's browser. by: who asked ({"kind": "bot"|"snapcode"|"user", "name", ...}).
        Returns what was filled, never a secret. The page must be on one of the login's addresses; when it is not,
        the login page is opened first."""
        from .browser_live import BrowserError
        if what not in ("auto", "username", "password", "totp"):
            raise LoginError("what must be auto, username, password or totp")
        rec = self.find(ref)
        lb = self.app.browsers.get(sid)
        try:
            with lb.borrow():
                with lb.lock:
                    holder, mode = lb.holder, lb.mode
                if from_panel and holder != "user":
                    raise LoginError("take over the browser first")
                if not from_panel and mode == "turn" and holder == "user":
                    raise LoginError("the user is using this browser now; try again after they hand it back")
                result = self._fill_page(lb, rec, submit=submit, what=what)
        except BrowserError as e:
            raise LoginError(str(e)) from None
        with self.lock:
            rows = self._rows()
            for r in rows:
                if r["id"] == rec["id"]:
                    r["used"] = _now()
            self.app.store.write_json(FILE, rows)
        who = by.get("name") or by.get("kind") or "SnapLab"
        self.app.store.event("login.fill", actor=by.get("id") or by.get("kind") or "user", where=sid,
                             data={"login": rec["id"], "site": rec["site"], "filled": result["filled"],
                                   "navigated": result["navigated"], "submitted": result["submitted"]})
        try:
            session = self.app.store.session(sid) or {}
            self.app.act("login", "act.login_filled", ref=f"#/browser/{sid}", who=who, site=rec["site"],
                         session=session.get("title") or sid)
        except Exception:  # noqa: BLE001
            pass
        return {"site": rec["site"], "username": rec.get("username", ""), **result}

    def _fill_page(self, lb, rec: dict, *, submit: bool, what: str) -> dict:
        from .browser_live import BrowserError
        session = lb.session
        url = str(lb.evaluate("location.href", session) or "")
        navigated = False
        if not any(pattern_matches(p, url) for p in rec.get("patterns") or []):
            target = start_url(rec)
            if not any(pattern_matches(p, target) for p in rec.get("patterns") or []):
                raise LoginError(f"the page is not on {rec['site']} ({', '.join(rec.get('patterns') or [])})")
            r = lb.cmd("Page.navigate", {"url": target}, session, 30)
            if r.get("errorText"):
                raise LoginError("could not open the login page: " + str(r["errorText"])[:120])
            navigated = True
            end = time.monotonic() + 30
            while time.monotonic() < end:
                time.sleep(0.4)
                try:
                    if lb.evaluate("document.readyState", session, 5) == "complete":
                        break
                except BrowserError:
                    continue
            url = str(lb.evaluate("location.href", session) or "")
            if not any(pattern_matches(p, url) for p in rec.get("patterns") or []):
                raise LoginError(f"the login page went to another site; nothing was filled")
        found = lb.evaluate(FIND_JS, session) or {}
        if not isinstance(found, dict):
            found = {}
        # the address is checked again where the fields are: a page can move between the two checks
        if not any(pattern_matches(p, str(found.get("url") or "")) for p in rec.get("patterns") or []):
            raise LoginError("the page left the site before the fields were found; nothing was filled")
        plan = []
        if found.get("user") and what in ("auto", "username") and rec.get("username"):
            plan.append(("user", "username"))
        if found.get("pass") and what in ("auto", "password") and rec.get("has_password"):
            if found.get("new_password") and what == "auto":
                pass                                   # a sign-up or change form: not filled unless asked for
            else:
                plan.append(("pass", "password"))
        if found.get("otp") and rec.get("has_totp") and (what == "totp" or (what == "auto" and (not found.get("pass") or found.get("otp_exact")))):
            plan.append(("otp", "totp"))
        if not plan:
            lb.evaluate(CLEAN_JS, session)
            fields = [k for k in ("user", "pass", "otp") if found.get(k)]
            raise LoginError("no login field to fill on this page" + (f" (found: {', '.join(fields)})" if fields else "")
                             + "; open the login form first, or say what to fill (username, password or totp)")
        filled = []
        try:
            for mark, which in plan:
                if which == "username":
                    value = rec["username"]
                elif which == "password":
                    value = self.secret(rec, "password")
                else:
                    seed = self.secret(rec, "totp")
                    value = totp(seed) if seed else None
                if not value:
                    raise LoginError(f"the saved {which} is missing from the credential store")
                if not lb.evaluate(FOCUS_JS % mark, session):
                    raise LoginError(f"the {which} field could not take the focus")
                lb.cmd("Input.insertText", {"text": value}, session)
                n = lb.evaluate(LENGTH_JS % mark, session)
                filled.append({"field": which, "ok": n == len(value)})
                value = None
            submitted = False
            if submit:
                lb.cmd("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter",
                                                  "windowsVirtualKeyCode": 13, "text": "\r", "unmodifiedText": "\r"}, session)
                lb.cmd("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter",
                                                  "windowsVirtualKeyCode": 13}, session)
                submitted = True
        finally:
            try:
                lb.evaluate(CLEAN_JS, session)
            except BrowserError:
                pass
        return {"filled": filled, "navigated": navigated, "submitted": submitted}


def fill_message(result: dict) -> str:
    """What a bot or SnapCode is told after a fill: never a secret."""
    names = {"username": "the user name", "password": "the password", "totp": "a one-time code"}
    parts = [names[f["field"]] + ("" if f["ok"] else " (the field may have changed it; look at the page)") for f in result["filled"]]
    who = f" as {result['username']}" if result.get("username") else ""
    lines = [f"Filled the saved login for {result['site']}{who}: " + ", ".join(parts) + "."]
    if result.get("navigated"):
        lines.append("The login page was opened first.")
    lines.append("The form was submitted (Enter)." if result.get("submitted") else
                 "The form was not submitted; press the sign-in button or Enter.")
    lines.append("You never see the password or the code; do not ask for them. Look at the page to continue.")
    return " ".join(lines)


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")
