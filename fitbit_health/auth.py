"""OAuth 2.0 loopback flow with PKCE + token storage/refresh."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.parse
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable

from .config import TOKEN_PATH, Settings
from .transport import Transport, urllib_transport

AUTH_URI = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URI = "https://oauth2.googleapis.com/token"
EXPIRY_SKEW_S = 60


class AuthError(RuntimeError):
    pass


class ReauthRequired(AuthError):
    """Refresh token missing/expired/revoked — run `python3 -m fitbit_health login`."""


# ---------- PKCE & URL ----------


def make_pkce_pair() -> tuple[str, str]:
    verifier = secrets.token_urlsafe(64)[:96]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def build_auth_url(
    client_id: str, redirect_uri: str, scopes: list[str], state: str, code_challenge: str
) -> str:
    params = {
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": " ".join(scopes),
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    return AUTH_URI + "?" + urllib.parse.urlencode(params)


# ---------- token store ----------


def save_token(token: dict[str, Any], path: Path = TOKEN_PATH) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(token, fh, indent=2)
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def load_token(path: Path = TOKEN_PATH) -> dict[str, Any] | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None


def _post_form(transport: Transport, form: dict[str, str]) -> tuple[int, Any]:
    body = urllib.parse.urlencode(form).encode("ascii")
    headers = {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"}
    return transport("POST", TOKEN_URI, headers, body)


def _stamp(payload: dict[str, Any], now: float, previous: dict[str, Any] | None) -> dict[str, Any]:
    access = payload.get("access_token")
    if not isinstance(access, str) or not access:
        raise AuthError("Token response missing access_token")
    token = dict(previous or {})
    token["access_token"] = access
    token["expires_at"] = now + float(payload.get("expires_in", 3600))
    token["scope"] = payload.get("scope", token.get("scope", ""))
    if payload.get("refresh_token"):
        token["refresh_token"] = payload["refresh_token"]
        if payload.get("refresh_token_expires_in"):
            token["refresh_expires_at"] = now + float(payload["refresh_token_expires_in"])
    return token


def exchange_code(
    settings: Settings, code: str, verifier: str, transport: Transport, now: float
) -> dict[str, Any]:
    status, payload = _post_form(
        transport,
        {
            "code": code,
            "client_id": settings.client_id,
            "client_secret": settings.client_secret,
            "redirect_uri": settings.redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        },
    )
    if status != 200 or not isinstance(payload, dict):
        raise AuthError(f"Code exchange failed ({status}): {_err(payload)}")
    token = _stamp(payload, now, None)
    if "refresh_token" not in token:
        raise AuthError("No refresh_token returned; revoke app access and log in again.")
    return token


def refresh_token(
    settings: Settings, token: dict[str, Any], transport: Transport, now: float
) -> dict[str, Any]:
    rt = token.get("refresh_token")
    if not rt:
        raise ReauthRequired("No refresh token stored. Run: python3 -m fitbit_health login")
    status, payload = _post_form(
        transport,
        {
            "client_id": settings.client_id,
            "client_secret": settings.client_secret,
            "refresh_token": rt,
            "grant_type": "refresh_token",
        },
    )
    if status == 400 and isinstance(payload, dict) and payload.get("error") == "invalid_grant":
        raise ReauthRequired(
            "Refresh token expired or revoked (Testing-mode tokens last 7 days). "
            "Run: python3 -m fitbit_health login"
        )
    if status != 200 or not isinstance(payload, dict):
        raise AuthError(f"Token refresh failed ({status}): {_err(payload)}")
    return _stamp(payload, now, token)


def _err(payload: Any) -> str:
    if isinstance(payload, dict):
        return str(payload.get("error_description") or payload.get("error") or payload)[:300]
    return str(payload)[:300]


class TokenProvider:
    def __init__(
        self,
        settings: Settings,
        transport: Transport = urllib_transport,
        path: Path = TOKEN_PATH,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.settings, self.transport, self.path, self.clock = settings, transport, path, clock
        self._token = load_token(path)

    def access_token(self, force_refresh: bool = False) -> str:
        if self._token is None:
            raise ReauthRequired("Not logged in. Run: python3 -m fitbit_health login")
        now = self.clock()
        if force_refresh or now >= float(self._token.get("expires_at", 0)) - EXPIRY_SKEW_S:
            self._token = refresh_token(self.settings, self._token, self.transport, now)
            save_token(self._token, self.path)
        return self._token["access_token"]


# ---------- loopback flow ----------

_PAGE = (
    "<html><head><meta charset='utf-8'></head><body style='font-family:sans-serif;padding:2rem'>"
    "<h2>{title}</h2><p>{msg}</p></body></html>"
)


def run_loopback_flow(
    settings: Settings,
    scopes: list[str],
    transport: Transport = urllib_transport,
    open_browser: bool = True,
    timeout_s: int = 300,
) -> dict[str, Any]:
    state = secrets.token_urlsafe(24)
    verifier, challenge = make_pkce_pair()
    url = build_auth_url(settings.client_id, settings.redirect_uri, scopes, state, challenge)
    result: dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            parsed = urllib.parse.urlparse(self.path)
            if parsed.path != "/callback":
                self.send_response(404)
                self.end_headers()
                return
            qs = urllib.parse.parse_qs(parsed.query)
            result.update({k: v[0] for k, v in qs.items()})
            ok = "code" in result and result.get("state") == state
            title = "เชื่อมต่อสำเร็จ ✅" if ok else "เชื่อมต่อไม่สำเร็จ ❌"
            msg = "ปิดหน้านี้แล้วกลับไปที่ Antigravity ได้เลย" if ok else result.get("error", "")
            body = _PAGE.format(title=title, msg=msg).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args: Any) -> None:  # silence access logs (may contain code)
            return

    server = HTTPServer(("127.0.0.1", settings.redirect_port), Handler)
    server.timeout = 5
    print("เปิด URL นี้ในเบราว์เซอร์ (ถ้าไม่เปิดอัตโนมัติ):\n" + url, flush=True)
    if open_browser:
        webbrowser.open(url)
    deadline = time.time() + timeout_s
    try:
        while "code" not in result and "error" not in result and time.time() < deadline:
            server.handle_request()
    finally:
        server.server_close()

    if "error" in result:
        raise AuthError(f"Authorization denied: {result['error']}")
    if "code" not in result:
        raise AuthError("Timed out waiting for OAuth callback")
    if result.get("state") != state:
        raise AuthError("State mismatch — possible CSRF; aborting")
    token = exchange_code(settings, result["code"], verifier, transport, time.time())
    save_token(token)
    return token
