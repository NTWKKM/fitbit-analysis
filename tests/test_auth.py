import json
import os
import stat
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from fitbit_health.auth import (
    ReauthRequired,
    TokenProvider,
    build_auth_url,
    exchange_code,
    make_pkce_pair,
    refresh_token,
    save_token,
)
from fitbit_health.config import Settings

SETTINGS = Settings("cid.apps.googleusercontent.com", "test-secret", 8765, "Asia/Bangkok")


class FakeTransport:
    def __init__(self, *responses):
        self.responses, self.calls = list(responses), []

    def __call__(self, method, url, headers, body):
        self.calls.append((method, url, headers, body))
        return self.responses.pop(0)


class AuthUrlTest(unittest.TestCase):
    def test_url_has_pkce_state_offline(self):
        v, c = make_pkce_pair()
        self.assertGreaterEqual(len(v), 43)
        url = build_auth_url(SETTINGS.client_id, SETTINGS.redirect_uri, ["s1", "s2"], "st", c)
        q = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        self.assertEqual(q["code_challenge_method"], ["S256"])
        self.assertEqual(q["access_type"], ["offline"])
        self.assertEqual(q["state"], ["st"])
        self.assertEqual(q["scope"], ["s1 s2"])
        self.assertEqual(q["redirect_uri"], ["http://localhost:8765/callback"])


class TokenTest(unittest.TestCase):
    def test_exchange_stamps_expiry_and_sends_verifier(self):
        t = FakeTransport(
            (
                200,
                {
                    "access_token": "a",
                    "expires_in": 3599,
                    "refresh_token": "r",
                    "refresh_token_expires_in": 604799,
                },
            )
        )
        tok = exchange_code(SETTINGS, "code", "verif", t, now=1000.0)
        self.assertEqual(tok["expires_at"], 4599.0)
        self.assertEqual(tok["refresh_expires_at"], 605799.0)
        form = urllib.parse.parse_qs(t.calls[0][3].decode())
        self.assertEqual(form["code_verifier"], ["verif"])

    def test_refresh_keeps_old_refresh_token(self):
        t = FakeTransport((200, {"access_token": "new", "expires_in": 3600}))
        tok = refresh_token(SETTINGS, {"access_token": "old", "refresh_token": "r"}, t, now=0)
        self.assertEqual(tok["access_token"], "new")
        self.assertEqual(tok["refresh_token"], "r")

    def test_invalid_grant_requires_reauth(self):
        t = FakeTransport((400, {"error": "invalid_grant"}))
        with self.assertRaises(ReauthRequired):
            refresh_token(SETTINGS, {"refresh_token": "r"}, t, now=0)

    def test_provider_refreshes_when_expired_and_persists_0600(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s" / "token.json"
            save_token({"access_token": "old", "refresh_token": "r", "expires_at": 100}, p)
            t = FakeTransport((200, {"access_token": "fresh", "expires_in": 3600}))
            prov = TokenProvider(SETTINGS, t, p, clock=lambda: 1000.0)
            self.assertEqual(prov.access_token(), "fresh")
            self.assertEqual(prov.access_token(), "fresh")  # cached, no second call
            self.assertEqual(len(t.calls), 1)
            self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
            self.assertEqual(json.loads(p.read_text())["access_token"], "fresh")

    def test_provider_without_token(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(ReauthRequired):
                TokenProvider(SETTINGS, FakeTransport(), Path(d) / "none.json").access_token()


if __name__ == "__main__":
    unittest.main()
