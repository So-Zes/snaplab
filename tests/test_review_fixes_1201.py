"""Fixes from the hands-on review of the 1.3 candidate (2026-12-01, docs/CHANGELOG.md "Review fixes"): refusals the
screens say in the user's language, connector descriptions in every language, the goal check-in's title, trigger
failures in plain words and the certificate check of pages SnapLab reads.
The HTTP part runs a server in this process on a port from 18590-18599 (never the production ports)."""
import json
import socket
import ssl
import threading
import unittest
import urllib.error
import urllib.request

from helpers import OWNER, make_app, onboard

from snaplab import i18n, server, websearch
from snaplab.connector_catalog import CATALOG
from snaplab.triggers import error_kind

LANGS = ("en", "ja", "ru")


def strings(lang: str) -> dict:
    i18n.languages()
    return i18n._cache["strings"][lang]


def free_port() -> int:
    for port in range(18590, 18600):
        with socket.socket() as s:
            try:
                s.bind(("127.0.0.1", port))
                return port
            except OSError:
                continue
    raise unittest.SkipTest("no free port in 18590-18599")


class CodedRefusalsOverHttpTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app, _, _ = make_app(lambda m, t, e: {"content": "On it."})
        cls.lead = onboard(cls.app, lang="ja")["bot"]
        cls.port = free_port()
        cls.app.public_url = f"http://127.0.0.1:{cls.port}"
        cls.srv = server.make_server(cls.app, "127.0.0.1", cls.port)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        token, _ = cls.app.auth.new_pairing("test phone")
        cls.cookie = None
        cls.cookie = cls.req("POST", "/api/pair", {"token": token}, cookie=False)[2].get("Set-Cookie", "").split(";")[0]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()
        cls.app.archive.close()

    @classmethod
    def req(cls, method, path, body=None, *, cookie=True, lang=None):
        headers = {"Tailscale-User-Login": OWNER}
        if cookie and cls.cookie:
            headers["Cookie"] = cls.cookie
        if lang:
            headers["X-SnapLab-Language"] = lang
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers.update({"Content-Type": "application/json", "X-SnapLab": "1"})
        rq = urllib.request.Request(f"http://127.0.0.1:{cls.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(rq, timeout=10) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            return e.code, e.read(), dict(e.headers)

    def test_a_bad_trigger_address_comes_with_a_code(self):
        status, raw, _ = self.req("POST", "/api/triggers", {"bot": self.lead["id"], "title": "Watch", "prompt": "Tell me",
                                                            "source": {"kind": "web", "url": "example.com"}})
        out = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertEqual(out["error_code"], "trigger.url")
        self.assertIn("http", out["error"])                     # the English sentence stays for bots and logs
        status, raw, _ = self.req("POST", "/api/triggers", {"bot": self.lead["id"], "title": "Watch", "prompt": "",
                                                            "source": {"kind": "webhook"}})
        self.assertEqual(json.loads(raw)["error_code"], "trigger.prompt")

    def test_a_bad_telegram_token_comes_with_a_code(self):
        status, raw, _ = self.req("POST", "/api/telegram", {"action": "token", "token": "123456:INVALID_TOKEN_TEST"})
        out = json.loads(raw)
        self.assertEqual(status, 400)
        self.assertEqual(out["error_code"], "telegram.token_format")

    def test_russian_keeps_the_code(self):
        status, raw, _ = self.req("POST", "/api/telegram", {"action": "token", "token": "nope"}, lang="ru")
        out = json.loads(raw)
        self.assertEqual(out["error_code"], "telegram.token_format")     # was replaced by the English sentence
        self.assertEqual(out["error"], i18n.text("ru", "err.request"))

    def test_every_code_has_a_sentence_in_every_language(self):
        import re
        from pathlib import Path
        root = Path(__file__).resolve().parents[1] / "snaplab"
        codes = set()
        for f in root.glob("*.py"):
            codes |= set(re.findall(r'CodedError\(\s*"([a-z_.]+)"', f.read_text(encoding="utf-8")))
        self.assertTrue({"trigger.url", "telegram.token_format"} <= codes, codes)
        for lang in LANGS:
            for code in codes:
                self.assertIn("err.req." + code, strings(lang), f"{lang}: err.req.{code}")


class StringsTest(unittest.TestCase):
    def test_every_connector_has_a_description_in_every_language(self):
        for lang in LANGS:
            for e in CATALOG:
                self.assertIn("connectors.about." + e["id"], strings(lang), f"{lang}: {e['id']}")
            for key in ("connectors.preset.mail.other", "connectors.preset.calendar.other", "connectors.preset.calendar.ics"):
                self.assertIn(key, strings(lang))

    def test_the_check_in_is_named_in_the_users_language(self):
        app, _, _ = make_app(lambda m, t, e: {"content": "Noted."})
        self.addCleanup(app.archive.close)
        lead = onboard(app, lang="ja")["bot"]
        g = app.goals.create(title="週末の箱根旅行の準備をする", bot_id=lead["id"], steps=[{"text": "宿を確かめる"}], by=lead["name"])
        g = app.goals.set_checkin(g["id"], {"kind": "daily", "time": "19:00"})
        title = app.tasks.get(g["checkin_task"])["title"]
        self.assertEqual(title, "目標の確認：週末の箱根旅行の準備をする")
        self.assertNotIn("Check in", title)

    def test_trigger_failures_have_a_plain_kind(self):
        cases = {
            "could not connect: [SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: unable to get local issuer "
            "certificate (_ssl.c:1006)": "cert",
            "could not verify the site's certificate: x": "cert",
            "nosuch.example was not found: no such site, or the name could not be looked up": "dns",
            "the address answered HTTP 503": "http",
            "could not connect: timed out": "timeout",
            "could not connect: [WinError 10061] No connection could be made": "network",
            "the address did not return a readable RSS or Atom feed (x)": "feed",
            "something new": "other",
        }
        for text, kind in cases.items():
            self.assertEqual(error_kind(text)[0], kind, text)
        self.assertEqual(error_kind("the address answered HTTP 404")[1], {"status": "404"})
        for lang in LANGS:
            for kind in set(cases.values()) | {"private", "redirects", "rate", "bot_gone"}:
                self.assertIn("trigger.fail." + kind, strings(lang), f"{lang}: {kind}")


class CertificateCheckTest(unittest.TestCase):
    def test_pages_are_read_with_verification_on(self):
        ctx = websearch.tls_context()
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        https = [h for h in websearch._opener.handlers if isinstance(h, websearch._SafeHTTPSHandler)]
        self.assertEqual(len(https), 1)
        self.assertIsNotNone(https[0]._context, "the shared certificate check is used, not Python's bare default")


if __name__ == "__main__":
    unittest.main()
