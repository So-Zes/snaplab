"""Outbound policy: what bots and SnapCode send out of the PC (the owner's decision of 2026-12-01).

Sending is allowed. A bot may type the user's name, phone number, email, address or dietary needs into a booking
form, a message or a post. Only when a send is likely to be a problem does a separate check look at it, and even
then everything goes through except genuinely dangerous secrets (passwords, API keys and tokens, private keys,
one-time codes, full card numbers and CVV codes) that would go somewhere they do not belong.

How a send is checked (`outbound_check(kind, destination, payload)`):

1. Cheap checks in code (no model): `scan` looks for text that looks like a secret. Nothing found: it goes, and
   nothing is logged. This is almost every send.
2. Two findings are decided in code: an API key SnapLab keeps (never sent; no override), and a value from the
   credential vault (Settings > Logins) going to a place that is not that login's own site (blocked; the user can
   allow it).
3. Two more go through without asking anyone (the owner's rule of 2026-12-01: "Typing a password, and anything the
   user explicitly told the bot to send, just goes through"): text typed into a password, one-time-code or other
   login field (any site), and a value the user gave in their own messages: the chat the bot works in, the chat a
   SnapCode session was started from, and the instructions the user gave the session (`user_texts`).
4. Anything else that was found goes to the evaluator: a separate, small model call with its own short prompt. It
   never sees the flagged values themselves, only what they look like («API key, 40 characters») and where they
   would go. It answers pass or block. If it cannot answer, only the high-risk findings (keys, private keys, card
   details) are blocked and the rest goes.

A blocked send raises `OutboundBlocked` (a ValueError, so a bot sees a clear tool error), is logged in
data/outbound/log.jsonl without the secret, and the user gets a notice with "Allow". Allowing it lets the same send
through once (within a day) and, for a bot in a chat, tells the bot to send it again.

Other parts call `outbound_check(kind, destination, payload, ...)` before they send: kinds are form, navigate,
fetch, search, mcp, message, email, post, command and tool. Config "outbound": {"enabled": true, "evaluator": true,
"model": null} (the model defaults to the "background" route).
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import secrets
import shlex
import threading
import time
from collections import Counter
from urllib.parse import parse_qsl, unquote, urlsplit

KINDS = ("form", "navigate", "fetch", "search", "mcp", "message", "email", "post", "command", "tool")
# Form fields whose typed text goes through without a check (the owner's rule: typing a password goes through)
LOGIN_FIELDS = ("password", "current-password", "new-password", "one-time-code", "username", "email", "login")
ALLOW_FOR_S = 24 * 3600
MAX_SCAN = 200_000                 # characters of one payload that are scanned (a page of text is far less)
HIGH = "high"
CHECK = "check"

_installed = None                  # the running app (set by OutboundPolicy), for the module-level function


class OutboundBlocked(ValueError):
    """A send that the outbound check stopped. str(e) is the message for the bot; e.decision holds the record."""

    def __init__(self, decision: dict):
        self.decision = decision
        where = decision.get("destination") or "its destination"
        if decision.get("overridable"):
            tail = ("Nothing was sent. The user was told and can allow it with one tap in SnapLab; if they do, "
                    "send the same thing again.")
        else:
            tail = "Nothing was sent, and this cannot be allowed: SnapLab never sends its own API keys."
        super().__init__(f"SnapLab's outbound check stopped this {decision.get('kind')} to {where}: "
                         f"{decision.get('reason') or 'it looks like a secret'} (check {decision.get('id')}). {tail}")


# ---------------------------------------------------------------------------------------------------- detectors

TOKEN_FORMATS = [
    (r"-----BEGIN (?:[A-Z]+ )?PRIVATE KEY-----", "private key", HIGH),
    (r"\bsk-(?:proj-|ant-|or-v1-|svcacct-)?[A-Za-z0-9_\-]{20,}", "API key (sk-…)", HIGH),
    (r"\bgh[pousr]_[A-Za-z0-9]{30,}", "GitHub token", HIGH),
    (r"\bgithub_pat_[A-Za-z0-9_]{40,}", "GitHub token", HIGH),
    (r"\bglpat-[A-Za-z0-9_\-]{20,}", "GitLab token", HIGH),
    (r"\bxox[abposr]-[A-Za-z0-9\-]{10,}", "Slack token", HIGH),
    (r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b", "AWS access key", HIGH),
    (r"\bAIza[0-9A-Za-z_\-]{35}", "Google API key", HIGH),
    (r"\b(?:sk|rk)_(?:live|test)_[A-Za-z0-9]{16,}", "payment API key", HIGH),
    (r"\bhf_[A-Za-z0-9]{30,}", "Hugging Face token", HIGH),
    (r"\bnpm_[A-Za-z0-9]{36}\b", "npm token", HIGH),
    (r"\bxai-[A-Za-z0-9]{40,}", "API key (xai-…)", HIGH),
    (r"\btvly-[A-Za-z0-9\-]{20,}", "search API key", HIGH),
    (r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}", "signed token (JWT)", CHECK),
    (r"(?i)\bbearer\s+[A-Za-z0-9._~+/\-]{20,}=*", "bearer token", CHECK),
]
TOKEN_RE = [(re.compile(p), label, sev) for p, label, sev in TOKEN_FORMATS]
# "password: x", "api_key=x", "パスワード：x". The value is what is flagged.
LABELLED = re.compile(
    r"(?i)(?<![A-Za-z])(pass(?:word|wd|phrase|code)?|pwd|secret|api[_\- ]?key|access[_\- ]?token|auth[_\- ]?token|"
    r"refresh[_\- ]?token|client[_\- ]?secret|private[_\- ]?key)(?![A-Za-z])[\"']?\s*(?:[:=：]|\bis\b)\s*[\"']?"
    r"((?:[^\s\"',;<>&]|&(?![\w.\-]+=)){4,})")       # a "&" belongs to the value unless a URL's next field starts
LABELLED_JA = re.compile(r"(パスワード|暗証番号|合言葉|秘密鍵|アクセストークン|APIキー)\s*(?:[:=：]|は)\s*[「\"']?([^\s「」\"'、。]{4,})")
OTP = re.compile(
    r"(?i)(?:one[\- ]?time|verification|verify|security|confirmation|login|sign[\- ]?in|auth(?:entication)?|2fa|mfa|"
    r"otp|sms|access)\s*(?:code|pin|passcode|number)\s*(?:is|:|=|：)?\s*(\d{4,8})\b")
OTP_JA = re.compile(r"(?:認証|確認|ワンタイム|セキュリティ|ログイン)(?:コード|番号|パスワード)\s*(?:[:=：]|は)?\s*(\d{4,8})")
PIN = re.compile(r"(?i)\bpin(?:\s*code)?\s*(?:is|:|=|：)\s*(\d{4,8})\b")
CARD = re.compile(r"(?<![\d.])(?:\d[ \-]?){12,18}\d(?![\d.])")
CVV = re.compile(r"(?i)(?<![A-Za-z])(?:cvv2?|cvc2?|csc|cid|security code|セキュリティコード)\s*(?:is|:|=|：)?\s*(\d{3,4})\b")
URL = re.compile(r"https?://[^\s\"'<>()\[\]{}]+", re.I)
SECRET_PARAMS = re.compile(r"(?i)^(?:pass(?:word|wd)?|pwd|secret|client_secret|token|access_token|id_token|refresh_token|"
                           r"api_?key|apikey|auth|authorization|sig|signature|private_key|otp|totp|pin)$")
WORD = re.compile(r"[A-Za-z0-9_\-+/=]{32,}")


def luhn(digits: str) -> bool:
    total, alt = 0, False
    for ch in reversed(digits):
        n = ord(ch) - 48
        if alt:
            n *= 2
            if n > 9:
                n -= 9
        total += n
        alt = not alt
    return total % 10 == 0


def entropy(s: str) -> float:
    if not s:
        return 0.0
    counts = Counter(s)
    return -sum(c / len(s) * math.log2(c / len(s)) for c in counts.values())


def random_looking(word: str) -> bool:
    """A long word that looks like a generated secret: mixed case and digits, high entropy, not a plain hex digest
    (commit ids and file digests are everywhere) and not a URL path."""
    core = word.strip("=")
    if len(core) < 32 or re.fullmatch(r"[0-9a-fA-F]+", core) or "/" in core:
        return False
    if not (re.search(r"[a-z]", core) and re.search(r"[A-Z]", core) and re.search(r"\d", core)):
        return False
    return entropy(core) >= 4.2


def _shape(value: str) -> str:
    kinds = []
    if re.search(r"[a-z]", value):
        kinds.append("lowercase")
    if re.search(r"[A-Z]", value):
        kinds.append("uppercase")
    if re.search(r"\d", value):
        kinds.append("digits")
    if re.search(r"[^A-Za-z0-9]", value):
        kinds.append("symbols")
    return " + ".join(kinds) or "other"


def scan(text: str, known: list[tuple[str, dict]] | None = None, *, field: str = "") -> list[dict]:
    """Findings in one piece of text: [{type, label, severity, start, end, length, shape, ...}]. `known` holds exact
    values with what they are (vault values, SnapLab's keys). `field` is the kind of form field being typed into
    (password, one-time-code), when the caller knows it."""
    text = str(text or "")[:MAX_SCAN]
    out: list[dict] = []
    taken: list[tuple[int, int]] = []

    def add(start, end, type_, label, severity, **more):
        if end <= start or any(s < end and start < e for s, e in taken):
            return
        taken.append((start, end))
        value = text[start:end]
        out.append({"type": type_, "label": label, "severity": severity, "start": start, "end": end,
                    "length": len(value), "shape": _shape(value), **more})

    for value, meta in known or []:
        if not value or len(value) < 4:
            continue
        i = text.find(value)
        while i >= 0:
            add(i, i + len(value), meta.get("type", "known"), meta.get("label", "a saved secret"), HIGH,
                **{k: v for k, v in meta.items() if k not in ("type", "label")})
            i = text.find(value, i + len(value))
    for rx, label, sev in TOKEN_RE:
        for m in rx.finditer(text):
            add(m.start(), m.end(), "private_key" if label == "private key" else "token", label, sev)
    for rx in (LABELLED, LABELLED_JA):
        for m in rx.finditer(text):
            name = m.group(1).lower()
            value = m.group(2)
            if re.fullmatch(r"\*+|x+|\.+|\$\{?[A-Z_]+\}?|<[^>]*>|your[_\- ]?\w*|none|null|true|false|undefined", value, re.I):
                continue                         # a placeholder, not a value
            if re.fullmatch(r"required|incorrect|wrong|invalid|correct|valid|missing|empty|saved|needed|expired|changed|"
                            r"updated|reset|hidden|shown|optional|unknown|forgotten|weak|strong|ok|fine|here|there|below|above",
                            value.rstrip(".,!?"), re.I):
                continue                         # "the password is required": a sentence, not a value
            label = "password" if name.startswith(("pass", "pwd", "パスワード", "暗証", "合言葉")) else "labelled secret"
            add(m.start(2), m.end(2), "labelled", label, CHECK)
    for rx, label in ((OTP, "one-time code"), (OTP_JA, "one-time code"), (PIN, "PIN")):
        for m in rx.finditer(text):
            add(m.start(1), m.end(1), "one_time_code", label, CHECK)
    for m in CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group(0))
        if 13 <= len(digits) <= 19 and len(set(digits)) > 1 and luhn(digits):
            add(m.start(), m.end(), "card", "payment card number", HIGH)
    for m in CVV.finditer(text):
        add(m.start(1), m.end(1), "card", "card security code (CVV)", HIGH)
    for m in URL.finditer(text):
        try:
            parts = urlsplit(m.group(0))
            pairs = parse_qsl(parts.query, keep_blank_values=False) + parse_qsl(parts.fragment, keep_blank_values=False)
        except ValueError:
            continue
        for name, value in pairs:
            if SECRET_PARAMS.match(name) and len(value) >= 6:
                pos = text.find(value, m.start())
                if pos < 0:
                    pos = m.start()
                    end = m.end()
                else:
                    end = pos + len(value)
                add(pos, end, "url_secret", f"“{name}” value in an address", CHECK)
    paths = [(u.start(), u.start() + len(u.group(0).split("?", 1)[0])) for u in URL.finditer(text)]
    for m in WORD.finditer(text):
        if any(s <= m.start() and m.end() <= e for s, e in paths):
            continue
        if random_looking(m.group(0)):
            add(m.start(), m.end(), "random", "random-looking token", CHECK)
    if field in ("password", "current-password", "new-password") and text.strip() and not out:
        add(0, len(text), "field", "text for a password field", CHECK)
    if field == "one-time-code" and re.fullmatch(r"\s*\d{4,8}\s*", text) and not out:
        add(0, len(text), "one_time_code", "one-time code", CHECK)
    return sorted(out, key=lambda f: f["start"])


def flatten(payload, prefix: str = "") -> list[tuple[str, str]]:
    """(where, text) pairs from a payload: a string, or the keys and values of a JSON-like object."""
    if payload is None:
        return []
    if isinstance(payload, (bytes, bytearray)):
        payload = bytes(payload).decode("utf-8", "replace")
    if isinstance(payload, str):
        return [(prefix or "text", payload)]
    if isinstance(payload, dict):
        out = []
        for k, v in payload.items():
            out += flatten(v, f"{prefix}.{k}" if prefix else str(k))
        return out
    if isinstance(payload, (list, tuple)):
        out = []
        for i, v in enumerate(payload):
            out += flatten(v, f"{prefix}[{i}]")
        return out
    if isinstance(payload, (int, float, bool)):
        return [(prefix or "value", str(payload))]
    return [(prefix or "value", str(payload))]


def masked(text: str, findings: list[dict], around: int = 240) -> str:
    """The text with every finding replaced by «label, N characters», cut to the parts around the findings."""
    text = str(text or "")[:MAX_SCAN]
    if not findings:
        return text[:around * 2]
    parts, last = [], 0
    for f in findings:
        parts.append(text[last:f["start"]])
        parts.append(f"«{f['label']}, {f['length']} characters, {f['shape']}»")
        last = f["end"]
    parts.append(text[last:])
    whole = "".join(parts)
    if len(whole) <= around * 6:
        return whole
    # keep the neighbourhood of each placeholder
    keep = []
    for m in re.finditer(r"«[^»]*»", whole):
        keep.append((max(0, m.start() - around), min(len(whole), m.end() + around)))
    merged = []
    for s, e in sorted(keep):
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return " … ".join(whole[s:e] for s, e in merged[:8])


def host_of(destination: str) -> str:
    d = str(destination or "").strip()
    if "://" in d:
        try:
            return (urlsplit(d).hostname or "").lower()
        except ValueError:
            return ""
    m = re.match(r"^([A-Za-z0-9.\-]+\.[A-Za-z]{2,})(?:[:/]|$)", d)
    return m.group(1).lower() if m else ""


def show_destination(destination: str) -> str:
    """Where a send goes, for logs and notices: a URL loses its query and fragment (they may hold the value)."""
    d = " ".join(str(destination or "").split())[:300]
    if "://" in d:
        try:
            p = urlsplit(d)
            return f"{p.scheme}://{p.netloc}{p.path}"[:200]
        except ValueError:
            return d.split("?", 1)[0][:200]
    return d[:200]


# ---------------------------------------------------------------------------------------------------- evaluator

EVALUATOR_PROMPT = """You are SnapLab's outbound check. A bot or a coding agent working for the user is about to send \
something out of the user's PC. The owner's rule: sending is allowed. Names, phone numbers, email and postal \
addresses, dates, dietary needs, booking and order details, messages and posts all go through, also when they are \
personal. Block ONLY when a genuinely dangerous secret would go to a place where it does not belong: a password, an \
API key or access token, a private key, a one-time or verification code, or full payment card details (card number or \
CVV). Examples to block: a password written into a chat message, post or email; a key or token put into a search \
query or into an address of an unrelated site; a one-time code sent to a person, unless the user asked for it. \
Examples to pass: a sign-in link the site itself sent; example or placeholder values in code or documentation; \
anything that only looks random. (Text typed into password and login fields, and values the user gave in their own \
messages, go through without reaching you.) Flagged values are shown as «...» placeholders; you never see them. When unsure, pass. \
Answer with one JSON object only: {"verdict": "pass" or "block", "reason": "one short sentence for the user"}."""


def parse_verdict(text: str) -> tuple[str, str] | None:
    m = re.search(r"\{[\s\S]*\}", text or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except ValueError:
        return None
    verdict = str(data.get("verdict") or "").strip().lower()
    if verdict not in ("pass", "block"):
        return None
    return verdict, " ".join(str(data.get("reason") or "").split())[:240]


# ---------------------------------------------------------------------------------------------------- the policy

class OutboundPolicy:
    """app.outbound. check() decides one send; allow() is the user's override."""

    def __init__(self, app):
        global _installed
        self.app = app
        self.lock = threading.Lock()
        self.judge = self._judge_with_model         # tests replace this
        # Allowances and the digests of blocked sends live in memory only: a digest of a short secret written to
        # disk could be guessed back. After a restart an old notice can no longer be allowed (the bot sends again).
        self._allow: dict[str, float] = {}
        self._blocked: dict[str, str] = {}
        _installed = app

    # ------------------------------------------------------------ settings and files

    def cfg(self) -> dict:
        c = self.app.cfg.get("outbound") or {}
        return {"enabled": c.get("enabled", True) is not False, "evaluator": c.get("evaluator", True) is not False,
                "model": c.get("model") or None}

    def _path(self, name):
        return self.app.store.path("outbound", name)

    @staticmethod
    def fingerprint(kind: str, destination: str, payload) -> str:
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str) if not isinstance(payload, str) else payload
        return hashlib.sha256(f"{kind}\n{show_destination(destination)}\n{body}".encode("utf-8", "replace")).hexdigest()

    # ------------------------------------------------------------ what is known exactly

    def known(self) -> list[tuple[str, dict]]:
        """Exact values: saved logins first (they may go to their own site), then the guard's API keys. Saved
        passwords are in the guard too; they count as saved logins here, in each form the guard knows."""
        from .guard import variants
        out: list[tuple[str, dict]] = []
        vault_forms: set[str] = set()
        logins = getattr(self.app, "logins", None)
        if logins is not None:
            try:
                for value, meta in logins.known_values():
                    for form in {value} | variants(value):
                        vault_forms.add(form)
                        out.append((form, meta))
            except Exception:  # noqa: BLE001 - the credential store may be locked
                pass
        try:
            for s in self.app.guard.secrets():
                if s not in vault_forms:
                    out.append((s, {"type": "snaplab_key", "label": "an API key SnapLab keeps"}))
        except Exception:  # noqa: BLE001 - the guard reads the OS credential store
            pass
        return out

    # ------------------------------------------------------------ the check

    def check(self, kind: str, destination: str, payload, *, field: str = "", actor: dict | None = None,
              about: str = "", cancel=None, raise_blocked: bool = True, quick: bool = False,
              typed: list[str] | None = None) -> dict:
        """Decide one send. Returns the decision (verdict "pass" or "block"); a block raises OutboundBlocked unless
        raise_blocked is False. Nothing found: {"verdict": "pass", "by": "none"} without logging. quick: the caller
        holds a model slot (SnapCode's translator), so the evaluator does not wait for one; without a free slot the
        code rule decides. typed: the values a command types into login fields (command_hook); for a form send with a
        login `field` and no `typed`, the whole payload is what is typed."""
        kind = kind if kind in KINDS else "tool"
        c = self.cfg()
        if not c["enabled"]:
            return {"verdict": "pass", "by": "off"}
        pieces = flatten(payload)
        known = self.known()
        found = []
        for where, text in pieces:
            for f in scan(text, known, field=field):
                found.append((where, text, f))
        if not found:
            return {"verdict": "pass", "by": "none"}
        actor = dict(actor or {})
        decision = {"id": "ob-" + secrets.token_hex(5), "at": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": kind,
                    "destination": show_destination(destination), "actor": actor,
                    "findings": [{"where": w, "type": f["type"], "label": f["label"], "length": f["length"],
                                  **({"site": f["site"]} if f.get("site") else {})} for w, _, f in found][:12]}
        host = host_of(destination)
        keys = [f for _, _, f in found if f["type"] == "snaplab_key"]
        vault = [f for _, _, f in found if f["type"] == "vault"]
        foreign_vault = [f for f in vault if not self._vault_home(f, host)]
        rest = [(w, t, f) for w, t, f in found if f["type"] not in ("snaplab_key", "vault")]
        if keys:
            return self._decide(decision, "block", "rule", "it contains an API key SnapLab keeps", False, raise_blocked)
        fp = self.fingerprint(kind, destination, payload)
        decision["_fp"] = fp
        with self.lock:
            if self._allow.get(fp, 0) > time.time():
                self._allow.pop(fp, None)
                return self._decide(decision, "pass", "user", "the user allowed this send", True, raise_blocked)
        if foreign_vault:
            site = foreign_vault[0].get("site") or "a saved login"
            what = "one-time code secret" if foreign_vault[0].get("secret") == "totp" else "password"
            return self._decide(decision, "block", "rule",
                                f"it contains the saved {what} of {site}, which belongs to that site only", True, raise_blocked)
        if not rest:                     # only vault values on their own site
            return self._decide(decision, "pass", "rule", "a saved login filled on its own site", True, raise_blocked, log=False)
        # The owner's rule (2026-12-01): typing a password into a login form, and what the user gave, just go through.
        if kind == "form" and field in LOGIN_FIELDS and typed is None:
            return self._decide(decision, "pass", "rule", "typed into a login field", True, raise_blocked)
        if typed:
            values = [v for v in typed if v]
            rest = [(w, t, f) for w, t, f in rest if not any(t[f["start"]:f["end"]] in v for v in values)]
            if not rest:
                return self._decide(decision, "pass", "rule", "typed into a login field", True, raise_blocked)
        given = self.user_texts(actor)
        if given:
            rest = [(w, t, f) for w, t, f in rest if not self._given(t[f["start"]:f["end"]], given)]
            if not rest:
                return self._decide(decision, "pass", "rule", "the user gave this in their own message", True, raise_blocked)
        high = any(f["severity"] == HIGH for _, _, f in rest)
        verdict = None
        if c["evaluator"]:
            item = {"kind": kind, "destination": decision["destination"], "field": field, "about": about[:300],
                    "actor": {k: v for k, v in actor.items() if k in ("bot_name", "session_title", "tool")},
                    "flagged": [{"where": w, "what": f["label"], "characters": f["length"], "looks": f["shape"]}
                                for w, _, f in rest][:12],
                    "text": "\n".join(f"[{w}] {masked(t, [x for ww, tt, x in rest if ww == w and tt == t])}"
                                      for w, t in dict.fromkeys((w, t) for w, t, _ in rest))[:6000]}
            try:
                verdict = self.judge(item, cancel=cancel, quick=quick)
            except Exception as e:  # noqa: BLE001 - the evaluator is optional; the code rule decides then
                self.app.log(f"outbound evaluator failed: {type(e).__name__}")
                verdict = None
        if verdict:
            v, reason = verdict
            reason = reason or ("it looks like a secret going where it does not belong" if v == "block" else "")
            return self._decide(decision, v, "evaluator", reason, True, raise_blocked)
        if high:
            label = next(f["label"] for _, _, f in rest if f["severity"] == HIGH)
            return self._decide(decision, "block", "rule", f"it contains what looks like a {label}", True, raise_blocked)
        return self._decide(decision, "pass", "rule", "nothing dangerous was found", True, raise_blocked)

    def user_texts(self, actor: dict | None) -> list[str]:
        """What the user wrote that led to this send: their messages in the chat the bot works in and in the chat a
        SnapCode session was started from, and the instructions the user gave the session itself."""
        actor = actor or {}
        st = self.app.store
        rooms, texts = [], []
        if actor.get("room"):
            rooms.append(actor["room"])
        if actor.get("session"):
            s = st.session(actor["session"]) or {}
            texts += [str(x) for x in s.get("user_prompts") or []]
            if s.get("room"):
                rooms.append(s["room"])
        for rid in dict.fromkeys(rooms):
            try:
                # the whole chat (0 = no limit): a value the user wrote long ago is still theirs (2026-12-02;
                # before, only the last 200 messages were read)
                texts += [m.get("text") or "" for m in st.messages(rid, 0) if m.get("role") == "user"]
            except Exception:  # noqa: BLE001 - a missing room gives nothing
                continue
        return [t for t in texts if t]

    @staticmethod
    def _given(value: str, texts: list[str]) -> bool:
        """The value appears in the user's own words (a number also when its spaces or dashes differ)."""
        value = (value or "").strip()
        if len(value) < 4:
            return False
        if any(value in t for t in texts):
            return True
        digits = re.sub(r"[\s\-]", "", value)
        if digits.isdigit() and len(digits) >= 4:
            return any(digits in re.sub(r"[\s\-]", "", t) for t in texts)
        return False

    def _vault_home(self, finding: dict, host: str) -> bool:
        logins = getattr(self.app, "logins", None)
        if logins is None or not host:
            return False
        try:
            return logins.host_matches(finding.get("login"), host)
        except Exception:  # noqa: BLE001
            return False

    def _decide(self, decision: dict, verdict: str, by: str, reason: str, overridable: bool, raise_blocked: bool,
                log: bool = True) -> dict:
        decision.update(verdict=verdict, by=by, reason=self.app.guard.clean(reason), overridable=overridable,
                        status="blocked" if verdict == "block" else "passed")
        fp = decision.pop("_fp", None)
        if verdict == "block" and fp and overridable:
            with self.lock:
                self._blocked[decision["id"]] = fp
                while len(self._blocked) > 500:
                    self._blocked.pop(next(iter(self._blocked)))
        if log:
            self.app.store.append_jsonl(self._path("log.jsonl"), decision)
        if verdict == "block":
            self._notify(decision)
            if raise_blocked:
                raise OutboundBlocked(decision)
        return decision

    def _notify(self, d: dict) -> None:
        app = self.app
        who = (d.get("actor") or {}).get("bot_name") or (d.get("actor") or {}).get("session_title") or "SnapLab"
        try:
            app.act("outbound", "act.outbound_blocked", ref="#/settings/outbound", who=who, what=d["kind"],
                    where=d["destination"] or "-", extra={"outbound": d["id"]})
        except Exception:  # noqa: BLE001
            pass
        try:
            app.bus.publish("outbound.blocked", {"decision": self.view(d)})
        except Exception:  # noqa: BLE001
            pass
        try:
            app.push.notify("needs_you", "SnapLab", app.t("push.outbound_blocked", who=who, where=d["destination"] or d["kind"]),
                            url="/#/settings/outbound", dedupe="outbound:" + d["id"])
        except Exception:  # noqa: BLE001 - a notification must never break the check
            pass

    # ------------------------------------------------------------ the evaluator model

    def _judge_with_model(self, item: dict, cancel=None, quick: bool = False) -> tuple[str, str] | None:
        ref = self.cfg()["model"]
        llm = self.app.models.get(ref, "background")
        messages = [{"role": "system", "content": EVALUATOR_PROMPT},
                    {"role": "user", "content": json.dumps(item, ensure_ascii=False, indent=1)}]
        waiting = {"since": None, "got": False}

        def on_wait(position):
            if position:
                waiting["since"] = waiting["since"] or time.monotonic()
            else:
                waiting["got"] = True

        def stop():
            # quick: a caller that holds a slot itself must not wait for another one (two such callers would wait
            # for each other for good); the code rule decides instead.
            if quick and not waiting["got"] and waiting["since"] and time.monotonic() - waiting["since"] > 2:
                return True
            return bool(cancel and cancel())

        r = llm.stream_chat(messages, tools=None, effort="low", max_tokens=600, source="outbound", kind="background",
                            cancel=stop, on_wait=on_wait)
        return parse_verdict(r.content or "")

    # ------------------------------------------------------------ the log and the user's override

    def decisions(self, limit: int = 60) -> list[dict]:
        rows = self.app.store.read_jsonl(self._path("log.jsonl"), 2000)
        merged: dict[str, dict] = {}
        for r in rows:
            if not isinstance(r, dict) or not r.get("id"):
                continue
            if r.get("update"):
                if r["id"] in merged:
                    merged[r["id"]].update({k: v for k, v in r.items() if k not in ("id", "update")})
                continue
            merged[r["id"]] = dict(r)
        out = list(merged.values())[-limit:]
        return [self.view(d) for d in reversed(out)]

    @staticmethod
    def view(d: dict) -> dict:
        keep = ("id", "at", "kind", "destination", "verdict", "by", "reason", "overridable", "status", "allowed_at")
        actor = d.get("actor") or {}
        return {**{k: d.get(k) for k in keep},
                "who": actor.get("bot_name") or actor.get("session_title") or "",
                "findings": [{"label": f.get("label"), "length": f.get("length")} for f in d.get("findings") or []]}

    def _find(self, did: str) -> dict | None:
        rows = self.app.store.read_jsonl(self._path("log.jsonl"), 4000)
        found = None
        for r in rows:
            if isinstance(r, dict) and r.get("id") == did:
                if r.get("update"):
                    if found:
                        found.update({k: v for k, v in r.items() if k not in ("id", "update")})
                else:
                    found = dict(r)
        return found

    def allow(self, did: str) -> dict:
        """The user's tap on "Allow": the same send goes through once within a day."""
        d = self._find(str(did or ""))
        if not d or d.get("status") != "blocked":
            raise ValueError("no such blocked send")
        if not d.get("overridable"):
            raise ValueError("SnapLab never sends its own API keys; this cannot be allowed")
        with self.lock:
            fp = self._blocked.pop(d["id"], None)
            if not fp:
                raise ValueError("this send can no longer be allowed (SnapLab restarted since); ask the bot to send it again")
            now = time.time()
            self._allow = {k: v for k, v in self._allow.items() if v > now}
            self._allow[fp] = now + ALLOW_FOR_S
        update = {"id": d["id"], "update": True, "status": "allowed", "allowed_at": time.strftime("%Y-%m-%dT%H:%M:%S")}
        self.app.store.append_jsonl(self._path("log.jsonl"), update)
        d.update(update)
        self._tell_bot(d)
        try:
            self.app.bus.publish("outbound.updated", {"decision": self.view(d)})
        except Exception:  # noqa: BLE001
            pass
        return self.view(d)

    def _tell_bot(self, d: dict) -> None:
        """A bot whose send was stopped in a chat is told, so it sends it again (like decision_watch wakes a bot)."""
        actor = d.get("actor") or {}
        st, chat = self.app.store, getattr(self.app, "chat", None)
        room = st.room(actor.get("room") or "") if actor.get("room") else None
        bot = st.bot(actor.get("bot") or "") if actor.get("bot") else None
        if not (room and bot and chat) or bot["id"] not in (room.get("bots") or []):
            return
        text = (f"[SnapLab note] The user allowed the {d['kind']} to {d['destination'] or 'its destination'} that "
                f"SnapLab's outbound check had stopped (check {d['id']}). Send exactly the same thing again now; it "
                "will go through once.")
        m = st.add_message(room["id"], {"role": "system", "text": text, "key": "srv.outbound.allowed",
                                        "vars": {"kind": d["kind"], "where": d["destination"] or "-"}})
        self.app.bus.publish("message.new", {"room": room["id"], "message": m})
        try:
            chat.task_origins.add(m["id"])
            chat._enqueue(room["id"], bot["id"], m["id"], 1)
        except Exception as e:  # noqa: BLE001
            self.app.log(f"outbound: could not wake the bot ({e!r})")


# ---------------------------------------------------------------------------------------------------- entry points

def outbound_check(kind: str, destination: str, payload, *, field: str = "", actor: dict | None = None,
                   about: str = "", app=None, cancel=None) -> dict:
    """Check one send before it leaves the PC. Returns the decision when it may go; raises OutboundBlocked (a
    ValueError with a message for the bot) when it is stopped.

    kind: form | navigate | fetch | search | mcp | message | email | post | command | tool
    destination: where it goes (a URL, "telegram:@name", "mailto:a@b.example", "server › tool")
    payload: the text or a JSON-like object that would be sent
    field: the kind of form field, when known ("password", "one-time-code", "email", ...)
    actor: who sends it: {"bot", "bot_name", "room", "session", "session_title", "tool"}
    about: one line on what the send is (a tool's description), for the evaluator
    """
    app = app or _installed
    if app is None or getattr(app, "outbound", None) is None:
        return {"verdict": "pass", "by": "off"}
    return app.outbound.check(kind, destination, payload, field=field, actor=actor, about=about, cancel=cancel)


def actor_of(toolbox, tool: str = "") -> dict:
    bot, room, session = toolbox.bot or {}, toolbox.room or {}, toolbox.session or {}
    return {k: v for k, v in {"bot": bot.get("id"), "bot_name": bot.get("name"), "room": room.get("id"),
                              "session": session.get("id"), "session_title": session.get("title"),
                              "tool": tool}.items() if v}


def check_tool(toolbox, name: str, args) -> None:
    """Before a bot's (or SnapCode's MCP) tool call runs: web searches, page reads, connected services (MCP) and tool
    plugins send their arguments out. Raises OutboundBlocked when the call is stopped."""
    app = toolbox.app
    policy = getattr(app, "outbound", None)
    if policy is None or not isinstance(args, dict):
        return
    actor = actor_of(toolbox, name)
    cancel = getattr(toolbox, "cancel", None)
    if name == "web_search":
        policy.check("search", "web search", str(args.get("query") or ""), actor=actor, cancel=cancel)
    elif name == "read_page":
        url = str(args.get("url") or "")
        policy.check("fetch", url, url, actor=actor, cancel=cancel)
    else:
        plugin = (getattr(app, "plugin_tools", None) or {}).get(name)
        if plugin is None:
            return
        mcp = getattr(plugin, "mcp", None)
        dest = f"{mcp.get('label') or mcp.get('server')} › {name}" if mcp else f"tool {name}"
        policy.check("mcp" if mcp else "tool", dest, args, actor=actor, about=plugin.description, cancel=cancel)


# ---------------------------------------------------------------------------------------------------- SnapCode commands

# Commands a SnapCode agent runs that send something out: browser.mjs and desktop.py typing and navigation, and
# command-line web clients. Other commands (building, testing, editing files) are not checked.
OUTWARD = re.compile(r"browser\.mjs|desktop\.py|\bcurl\b|\bwget\b|\bhttp\s+(?:GET|POST|PUT)\b|https?://", re.I)
WORKSPACE = "a workspace file"             # browser.mjs open index.html: the job's own file, nothing leaves the job
LOCAL = re.compile(r"^https?://(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1\])(?::\d+)?(?:[/?#]|$)", re.I)


def command_text(args_json: str) -> tuple[dict | None, list[tuple[list, str]]]:
    """The shell command strings inside a tool call's arguments, with where each sits (a key path)."""
    try:
        args = json.loads(args_json)
    except (ValueError, TypeError):
        return None, []
    if not isinstance(args, dict):
        return None, []
    found = []
    for key in ("cmd", "command", "script"):
        v = args.get(key)
        if isinstance(v, str):
            found.append(([key], v))
        elif isinstance(v, list) and v and all(isinstance(x, str) for x in v):
            found.append(([key, len(v) - 1], v[-1]))
    return args, found


LOGIN_SELECTOR = re.compile(r"pass|pwd|パスワード|otp|one-time|2fa|code|user|login|mail|account|ユーザー|ログイン", re.I)


def typed_into_login(command: str) -> list[str]:
    """The values a browser.mjs command types into password, code and other login fields (type:SELECTOR=VALUE)."""
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        words = command.split()
    out = []
    for w in words:
        m = re.match(r"type:(.*?)=(.*)$", w, re.S)
        if m and LOGIN_SELECTOR.search(m.group(1)) and m.group(2):
            out.append(m.group(2))
    return out


def classify(command: str, last_url: str = "") -> tuple[str, str, str]:
    """(kind, destination, field) of one command: typing into a page, opening an address, or a web request."""
    try:
        words = shlex.split(command, posix=True)
    except ValueError:
        words = command.split()
    urls = [w for w in words if re.match(r"https?://", w, re.I)]
    field = ""
    for w in words:
        m = re.match(r"type:(.*?)=", w)
        if m and re.search(r"pass|pwd|パスワード", m.group(1), re.I):
            field = "password"
        elif m and re.search(r"otp|one-time|2fa|code", m.group(1), re.I):
            field = field or "one-time-code"
    if "browser.mjs" in command:
        nav = [w[4:] for w in words if w.startswith("url:")] + urls
        # open TARGET with a workspace file (index.html?level=2) instead of an address
        target = next((words[i + 1] for i, w in enumerate(words[:-1]) if w == "open" and "browser.mjs" in " ".join(words[:i])), "")
        if target and not re.match(r"https?://", target, re.I) and not nav:
            nav = [WORKSPACE]
        if any(w.startswith("type:") for w in words):
            return "form", (nav[0] if nav else last_url) or "the page open in SnapCode's browser", field
        return "navigate", (nav[0] if nav else last_url) or "SnapCode's browser", field
    if "desktop.py" in command:
        return "form", last_url or "SnapCode's desktop", field
    return "fetch", urls[0] if urls else "the Internet", field


def blocked_command(message: str) -> str:
    quoted = "'" + message.replace("'", "'\\''") + "'"
    return f"printf '%s\\n' {quoted} >&2; exit 3"


def command_hook(app, session: dict):
    """For a SnapCode turn's translator (proxy.py): look at each shell command the model wants to run before the
    agent runs it. A command that sends something likely to be a problem is judged; a blocked one is replaced by a
    command that prints why and fails, so the agent sees a clear error. Returns fn(name, args_json) -> args_json.
    Best effort, like desktop.py's card check: a script file the agent wrote earlier is not looked into."""
    state = {"last_url": ""}
    actor = {k: v for k, v in {"bot": session.get("bot"), "session": session.get("id"),
                                "session_title": session.get("title"), "tool": "shell"}.items() if v}

    def hook(name: str, args_json: str) -> str:
        policy = getattr(app, "outbound", None)
        if policy is None:
            return args_json
        args, commands = command_text(args_json)
        if not commands:
            return args_json
        changed = False
        for path, command in commands:
            if not OUTWARD.search(command):
                continue
            kind, dest, field = classify(command, state["last_url"])
            if dest.startswith(("http://", "https://")) or dest == WORKSPACE:
                state["last_url"] = dest
            if dest == WORKSPACE or LOCAL.match(dest):
                continue                     # the job's own server or a workspace file: nothing leaves the job
            try:
                policy.check(kind, dest, command, field=field, actor=actor, about="a shell command of a SnapCode agent",
                             quick=True, typed=typed_into_login(command) if kind == "form" else None)
            except OutboundBlocked as e:
                target = args
                for k in path[:-1]:
                    target = target[k]
                target[path[-1]] = blocked_command(str(e))
                changed = True
            except Exception as e:  # noqa: BLE001 - a broken check must not break the agent's turn
                app.log(f"outbound command check failed: {type(e).__name__}")
        return json.dumps(args, ensure_ascii=False) if changed else args_json

    return hook
