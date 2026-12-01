"""Connectors, part 1: OAuth sign-in for remote MCP servers against a local fake service (no Internet).

Discovery, Dynamic Client Registration, PKCE, resource indicators, tokens in the credential store only, tools without a
restart, refresh before expiry and after a 401, "needs sign-in" when refresh fails, a pasted client ID, the phone's
redirect address, refused servers (no PKCE, wrong issuer, wrong iss) and disconnecting."""
import json
import unittest
from unittest.mock import patch

import helpers  # noqa: F401 - puts the repository on sys.path
from fake_connectors import AppMixin, FakeOAuthMCP, follow_authorize
from snaplab import connectors, mcp_oauth
from snaplab.guard import MARK
from snaplab.plugins import PluginContext


class OAuthUnitTest(unittest.TestCase):
    def test_challenge_metadata_addresses_and_canonical_resource(self):
        info = mcp_oauth.parse_www_authenticate('Bearer error="insufficient_scope", scope="files:read files:write", '
                                                'resource_metadata="https://mcp.example.com/.well-known/oauth-protected-resource"')
        self.assertEqual(info["scope"], "files:read files:write")
        self.assertEqual(info["error"], "insufficient_scope")
        self.assertEqual(mcp_oauth.metadata_urls("https://auth.example.com/tenant1"), [
            "https://auth.example.com/.well-known/oauth-authorization-server/tenant1",
            "https://auth.example.com/.well-known/openid-configuration/tenant1",
            "https://auth.example.com/tenant1/.well-known/openid-configuration"])
        self.assertEqual(mcp_oauth.metadata_urls("https://auth.example.com"), [
            "https://auth.example.com/.well-known/oauth-authorization-server",
            "https://auth.example.com/.well-known/openid-configuration"])
        self.assertEqual(mcp_oauth.canonical("HTTPS://MCP.Example.com/mcp/"), "https://mcp.example.com/mcp")
        self.assertTrue(mcp_oauth.same_issuer("https://accounts.google.com/", "https://accounts.google.com"))
        self.assertEqual(mcp_oauth.union_scope("a b", "b c", ""), "a b c")
        with self.assertRaises(mcp_oauth.OAuthError):
            mcp_oauth.check_endpoint("http://auth.example.com/token", "token")
        mcp_oauth.check_endpoint("http://127.0.0.1:9/token", "token")

    def test_pkce_pair_is_s256(self):
        import base64
        import hashlib
        verifier, challenge = mcp_oauth.pkce_pair()
        self.assertTrue(43 <= len(verifier) <= 128)
        self.assertEqual(challenge, base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("="))

    def test_account_from_token_answer_or_jwt(self):
        self.assertEqual(mcp_oauth.account_of({"info": {"email": "a@b.c"}}), "a@b.c")
        import base64
        claims = base64.urlsafe_b64encode(json.dumps({"preferred_username": "sam"}).encode()).decode().rstrip("=")
        self.assertEqual(mcp_oauth.account_of({"access_token": f"x.{claims}.y"}), "sam")
        self.assertEqual(mcp_oauth.account_of({"access_token": "opaque"}), "")


class ConnectFlowTest(AppMixin, unittest.TestCase):
    def setUp(self):
        self.make_app()
        self.svc = self.fake(FakeOAuthMCP)

    def connect(self, **kw):
        started = connectors.start(self.app, url=self.svc.url, label="Fake", **kw)
        back = follow_authorize(started["url"])
        return started, back, connectors.finish(self.app, back["params"])

    def test_one_click_connect_gives_tools_without_restart_and_keeps_tokens_out_of_files(self):
        started, back, done = self.connect()
        q = self.svc.authorize_requests[0]
        # PKCE S256, resource indicator, the 401's scope plus offline_access, the loopback redirect address.
        self.assertEqual(q["code_challenge_method"], "S256")
        self.assertEqual(q["resource"], self.svc.url)
        self.assertEqual(q["scope"], "read offline_access")
        self.assertEqual(q["redirect_uri"], connectors.redirect_uri(self.app))
        self.assertEqual(self.svc.registrations[0]["application_type"], "web")      # this test app has an https address
        self.assertEqual(self.svc.token_requests[0]["resource"], self.svc.url)
        name = done["name"]
        self.assertEqual(sorted(done["tools"]), [f"{name}_echo", f"{name}_whoami"])
        self.assertEqual(done["account"], "sam@example.com")
        # The tool works through the stored token.
        ctx = PluginContext(app=self.app, bot={}, room=None, session=None, folder=None, lang="en", read_web=False)
        self.assertEqual(self.app.plugin_tools[f"{name}_whoami"].run(ctx), "signed in as sam@example.com")
        token = self.svc.used_tokens[-1]
        # The token is in the credential store only, and the guard hides it everywhere.
        files = "".join(p.read_text(encoding="utf-8") for p in self.app.store.path().rglob("*.json"))
        self.assertNotIn(token, files)
        self.assertTrue(any(token in v for v in self.saved.values()))
        self.assertEqual(self.app.guard.clean(f"x {token} y"), f"x {MARK} y")
        # The MCP list shows it as a connector; the tool cache holds its tools.
        from snaplab import mcp_admin
        row = next(v for v in mcp_admin.view(self.app) if v["name"] == name)
        self.assertEqual(row["source"], "connector")
        cache = json.loads(self.app.store.path("mcp_tools.json").read_text(encoding="utf-8"))
        self.assertIn(name, cache)
        # The Settings view: connected, account, no secret.
        view = connectors.view(self.app)
        self.assertEqual(view["custom"][0]["status"], "connected")
        self.assertNotIn(token, json.dumps(view))

    def test_redirect_address_follows_where_the_user_is(self):
        self.app.cfg["local_mode"] = True
        self.app.cfg["listen_port"] = 18531
        self.assertEqual(connectors.redirect_uri(self.app), "http://127.0.0.1:18531/connectors/callback")
        with patch.object(type(self.app.phone), "url", return_value="https://pc.tailnet.ts.net:8445"):
            self.assertEqual(connectors.redirect_uri(self.app, via_phone=True), "https://pc.tailnet.ts.net:8445/connectors/callback")
        started = connectors.start(self.app, url=self.svc.url)
        self.assertEqual(self.svc.registrations[-1]["application_type"], "native")
        self.assertEqual(started["redirect_uri"], "http://127.0.0.1:18531/connectors/callback")
        self.app.cfg["connectors"] = {"redirect_base": "https://snaplab.example.org"}
        self.assertEqual(connectors.redirect_uri(self.app), "https://snaplab.example.org/connectors/callback")

    def test_reconnect_reuses_the_registration(self):
        self.connect()
        self.connect()
        self.assertEqual(len(self.svc.registrations), 1)

    def test_expired_token_is_refreshed_before_use_and_after_a_401(self):
        _, _, done = self.connect()
        name = done["name"]
        b = connectors.bearer(self.app, name)
        tok = b.tokens()
        tok["expires_at"] = 1            # SnapLab's own clock says it has expired: refresh first
        first = self.svc.used_tokens[-1]
        ctx = PluginContext(app=self.app, bot={}, room=None, session=None, folder=None, lang="en", read_web=False)
        self.app.plugin_tools[f"{name}_echo"].run(ctx, text="a")
        self.assertEqual(self.svc.refreshes, 1)
        self.assertNotEqual(self.svc.used_tokens[-1], first)
        # The server forgets the token early: 401, one refresh, the call goes through.
        self.svc.expire_all()
        self.assertEqual(self.app.plugin_tools[f"{name}_echo"].run(ctx, text="b"), "echo: b")
        self.assertEqual(self.svc.refreshes, 2)
        # The rotated refresh token was saved (the old one no longer works).
        stored = mcp_oauth.load_tokens(connectors.read(self.app)["mcp"][name]["token_target"])
        self.assertIn(stored["refresh_token"], self.svc.refresh_tokens)

    def test_refresh_refused_means_sign_in_again(self):
        _, _, done = self.connect()
        name = done["name"]
        self.svc.refuse_refresh = True
        self.svc.expire_all()
        ctx = PluginContext(app=self.app, bot={}, room=None, session=None, folder=None, lang="en", read_web=False)
        with self.assertRaises(ValueError) as caught:
            self.app.plugin_tools[f"{name}_echo"].run(ctx, text="x")
        self.assertIn("request_connection", str(caught.exception))
        rec = connectors.read(self.app)["mcp"][name]
        self.assertEqual(rec["status"], "needs_signin")
        self.assertIn("Waiting for the user to sign in again", connectors.prompt_block(self.app))
        # Signing in again makes it work.
        self.svc.refuse_refresh = False
        self.connect()
        self.assertEqual(connectors.read(self.app)["mcp"][name]["status"], "connected")
        self.assertEqual(self.app.plugin_tools[f"{name}_echo"].run(ctx, text="y"), "echo: y")

    def test_disconnect_removes_tools_tokens_and_cache(self):
        _, _, done = self.connect()
        name = done["name"]
        connectors.disconnect(self.app, name)
        self.assertFalse(any(n.startswith(name + "_") for n in self.app.plugin_tools))
        cache = json.loads(self.app.store.path("mcp_tools.json").read_text(encoding="utf-8"))
        self.assertNotIn(name, cache)
        self.assertFalse(any("tokens" in k for k in self.saved))

    def test_denied_sign_in_and_reused_state(self):
        self.svc.deny = True
        started = connectors.start(self.app, url=self.svc.url)
        back = follow_authorize(started["url"])
        with self.assertRaises(ValueError) as caught:
            connectors.finish(self.app, back["params"])
        self.assertIn("The user said no", str(caught.exception))
        with self.assertRaises(ValueError):
            connectors.finish(self.app, back["params"])          # a state works once

    def test_pasted_address_finishes_the_sign_in(self):
        started = connectors.start(self.app, url=self.svc.url)
        back = follow_authorize(started["url"])
        done = connectors.finish_pasted(self.app, back["location"])
        self.assertTrue(done["tools"])

    def test_phone_sign_in_uses_the_tailnet_address_and_its_own_client(self):
        with patch.object(type(self.app.phone), "url", return_value="https://pc.tailnet.ts.net:8445"):
            started = connectors.start(self.app, url=self.svc.url, via_phone=True)
        self.assertEqual(started["redirect_uri"], "https://pc.tailnet.ts.net:8445/connectors/callback")
        self.assertEqual(self.svc.registrations[-1]["application_type"], "web")
        self.assertEqual(self.svc.registrations[-1]["redirect_uris"], ["https://pc.tailnet.ts.net:8445/connectors/callback"])
        # A service that refuses the tailnet address: the phone asks for this PC's address and pastes the last one.
        self.app.cfg["local_mode"] = True
        with patch.object(type(self.app.phone), "url", return_value="https://pc.tailnet.ts.net:8445"):
            out = connectors.api_post(self.app, {"action": "connect", "service": self.svc.url, "url": self.svc.url,
                                                 "pc_redirect": True}, via_phone=True)
        self.assertTrue(out["redirect_uri"].startswith("http://127.0.0.1:"))
        done = connectors.api_post(self.app, {"action": "finish", "url": follow_authorize(out["url"])["location"]}, via_phone=True)
        self.assertTrue(done["tools"])

    def test_service_without_registration_needs_a_pasted_client(self):
        svc = self.fake(FakeOAuthMCP, dcr=False)
        with self.assertRaises(connectors.NeedsClient):
            connectors.start(self.app, url=svc.url)
        redirect = connectors.redirect_uri(self.app)
        svc.preregister("my-app", "my-secret-value-123", [redirect])
        started = connectors.start(self.app, url=svc.url, client_id="my-app", client_secret="my-secret-value-123")
        done = connectors.finish(self.app, follow_authorize(started["url"])["params"])
        self.assertTrue(done["tools"])
        self.assertTrue(svc.basic_auth_used)
        self.assertNotIn("my-secret-value-123", self.app.store.path(connectors.FILE).read_text(encoding="utf-8"))
        self.assertEqual(self.app.guard.clean("my-secret-value-123"), MARK)

    def test_refused_servers(self):
        no_pkce = self.fake(FakeOAuthMCP, s256=False)
        with self.assertRaises(ValueError) as caught:
            connectors.start(self.app, url=no_pkce.url)
        self.assertIn("PKCE", str(caught.exception))
        wrong = self.fake(FakeOAuthMCP, wrong_issuer=True)
        with self.assertRaises(ValueError):
            connectors.start(self.app, url=wrong.url)
        iss = self.fake(FakeOAuthMCP, iss_param=True)
        started = connectors.start(self.app, url=iss.url)
        params = follow_authorize(started["url"])["params"]
        params["iss"] = "https://evil.example.com"
        with self.assertRaises(ValueError):
            connectors.finish(self.app, params)

    def test_server_without_resource_metadata_uses_its_origin(self):
        svc = self.fake(FakeOAuthMCP, prm=False)
        # The 2025-03-26 shape: the authorization server sits at the MCP server's origin. The fake publishes its metadata
        # under /auth only, so SnapLab finds none there and says so instead of guessing.
        with self.assertRaises(ValueError) as caught:
            connectors.start(self.app, url=svc.url)
        self.assertIn("publishes no authorization server", str(caught.exception))
        # Atlassian's v1 server works this way: no resource metadata, the authorization server at the origin.
        legacy = self.fake(FakeOAuthMCP, prm=False, origin_as=True)
        started = connectors.start(self.app, url=legacy.url)
        self.assertNotIn("scope=", started["url"])                 # no scope named anywhere: none is asked for
        done = connectors.finish(self.app, follow_authorize(started["url"])["params"])
        self.assertTrue(done["tools"])

    def test_open_server_connects_without_sign_in(self):
        svc = self.fake(FakeOAuthMCP, open_=True, prm=False)
        result = connectors.start(self.app, url=svc.url, label="Open")
        self.assertTrue(result["done"])
        self.assertTrue(result["tools"])
        self.assertNotIn("token_target", connectors.read(self.app)["mcp"][result["name"]])

    def test_long_tokens_are_split_in_the_credential_store(self):
        mcp_oauth.save_secret("T", "x" * 3000)
        self.assertGreaterEqual(len([k for k in self.saved if k.startswith("T_")]), 3)
        self.assertEqual(mcp_oauth.load_secret("T"), "x" * 3000)
        mcp_oauth.save_secret("T", "short")
        self.assertEqual([k for k in self.saved if k.startswith("T_")], ["T_0"])
        self.assertEqual(mcp_oauth.load_secret("T"), "short")
        mcp_oauth.save_secret("T", None)
        self.assertFalse([k for k in self.saved if k.startswith("T_")])

    def test_catalog_service_needing_a_client_says_so(self):
        with self.assertRaises(connectors.NeedsClient):
            connectors.start(self.app, "gmail")
        view = connectors.view(self.app)
        gmail = next(e for e in view["catalog"] if e["id"] == "gmail")
        self.assertEqual((gmail["auth"], gmail["provider"], gmail["client_saved"]), ("client", "google", False))
        connectors.save_client(self.app, "gcalendar", "123.apps.googleusercontent.com", "GOCSPX-secret-value")
        view = connectors.view(self.app)
        # One Google client serves Gmail, Calendar and Drive.
        self.assertTrue(all(e["client_saved"] for e in view["catalog"] if e["provider"] == "google"))


if __name__ == "__main__":
    unittest.main()
