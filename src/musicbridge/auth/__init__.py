"""Guided OAuth flows.

Every flow is non-blocking-by-default: it prints (and optionally opens) a URL that
the user confirms in their browser, then polls or waits for the callback. Nothing
requires the user to hand a password to musicbridge.
"""

from __future__ import annotations

import base64
import hashlib
import http.server
import secrets
import socket
import threading
import time
import urllib.parse
import webbrowser
from dataclasses import dataclass, field
from typing import Callable

from ..config import (
    SPOTIFY_REDIRECT_PATH,
    Config,
    credential_path,
    google_device_url,
    google_token_url,
    read_json,
    spotify_accounts_base,
    write_private_json,
)

SPOTIFY_AUTH_PATH = "/authorize"
SPOTIFY_TOKEN_PATH = "/api/token"
YOUTUBE_SCOPE = "https://www.googleapis.com/auth/youtube"


def spotify_authorize_endpoint() -> str:
    return f"{spotify_accounts_base()}{SPOTIFY_AUTH_PATH}"


def spotify_token_endpoint() -> str:
    return f"{spotify_accounts_base()}{SPOTIFY_TOKEN_PATH}"

_SUCCESS_HTML = """<!doctype html><html><head><meta charset="utf-8"><title>musicbridge</title>
<style>body{{font:16px/1.5 system-ui,sans-serif;margin:4rem auto;max-width:34rem;padding:0 1rem}}
code{{background:#eee;padding:.1rem .3rem;border-radius:3px}}</style></head>
<body><h1>{title}</h1><p>{body}</p><p>You can close this tab and return to the terminal.</p></body></html>"""


class AuthError(RuntimeError):
    pass


def open_browser(url: str) -> bool:
    try:
        return webbrowser.open(url, new=2)
    except Exception:  # pragma: no cover - headless environments
        return False


# --------------------------------------------------------------------------- #
# Loopback redirect capture (Spotify authorization-code + PKCE)
# --------------------------------------------------------------------------- #
@dataclass
class LoopbackCapture:
    """Minimal one-shot HTTP server that captures an OAuth redirect on 127.0.0.1."""

    port: int
    path: str = SPOTIFY_REDIRECT_PATH
    timeout: float = 300.0
    _result: dict[str, str] = field(default_factory=dict, repr=False)
    _error: str | None = field(default=None, repr=False)
    _ready: threading.Event = field(default_factory=threading.Event, repr=False)
    _done: threading.Event = field(default_factory=threading.Event, repr=False)

    def _handler(self) -> type[http.server.BaseHTTPRequestHandler]:
        capture = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path != capture.path:
                    self.send_response(404)
                    self.end_headers()
                    self.wfile.write(b"not found")
                    return
                params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                if "error" in params:
                    capture._error = params.get("error_description") or params["error"]
                    title, body = "Authorization denied", capture._error
                else:
                    capture._result = params
                    title, body = "musicbridge connected", "Authorization received."
                payload = _SUCCESS_HTML.format(title=title, body=body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                capture._done.set()

            def log_message(self, *args) -> None:  # silence request logging
                return

        return Handler

    def start(self) -> "LoopbackCapture":
        self._server = http.server.HTTPServer(("127.0.0.1", self.port), self._handler())
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        self._ready.set()
        return self

    def wait(self) -> dict[str, str]:
        if not self._ready.wait(5):
            raise AuthError("loopback server failed to start")
        if not self._done.wait(self.timeout):
            raise AuthError(
                f"timed out after {self.timeout:.0f}s waiting for the browser callback on "
                f"http://127.0.0.1:{self.port}{self.path}"
            )
        if self._error:
            raise AuthError(self._error)
        return self._result

    def close(self) -> None:
        server = getattr(self, "_server", None)
        if server is not None:
            server.shutdown()
            server.server_close()

    def __enter__(self) -> "LoopbackCapture":
        return self.start()

    def __exit__(self, *exc) -> None:
        self.close()


def port_available(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


# --------------------------------------------------------------------------- #
# Spotify: authorization code + PKCE (no client secret required)
# --------------------------------------------------------------------------- #
def _pkce_pair() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(64)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    return verifier, challenge


def spotify_authorize_url(cfg: Config, state: str, verifier: str) -> str:
    from ..config import SPOTIFY_SCOPES

    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "client_id": cfg.spotify_client_id or "",
        "response_type": "code",
        "redirect_uri": cfg.spotify_redirect_uri,
        "scope": " ".join(SPOTIFY_SCOPES),
        "state": state,
        "code_challenge_method": "S256",
        "code_challenge": challenge,
        "show_dialog": "false",
    }
    return f"{spotify_authorize_endpoint()}?{urllib.parse.urlencode(params)}"


def spotify_exchange_code(
    cfg: Config, code: str, verifier: str, *, client: "object | None" = None
) -> dict:
    import httpx

    data = {
        "grant_type": "authorization_code",
        "code": code,
        "redirect_uri": cfg.spotify_redirect_uri,
        "client_id": cfg.spotify_client_id,
        "code_verifier": verifier,
    }
    http = client or httpx
    response = http.post(spotify_token_endpoint(), data=data, timeout=30)  # type: ignore[attr-defined]
    if response.status_code >= 400:
        raise AuthError(f"Spotify token exchange failed ({response.status_code}): {response.text[:300]}")
    payload = response.json()
    payload["obtained_at"] = int(time.time())
    return payload


def spotify_refresh(cfg: Config, refresh_token: str, *, client: "object | None" = None) -> dict:
    import httpx

    http = client or httpx
    response = http.post(
        spotify_token_endpoint(),
        data={
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": cfg.spotify_client_id,
        },
        timeout=30,
    )  # type: ignore[attr-defined]
    if response.status_code >= 400:
        raise AuthError(f"Spotify token refresh failed ({response.status_code}): {response.text[:300]}")
    payload = response.json()
    payload.setdefault("refresh_token", refresh_token)  # Spotify may omit it on refresh
    payload["obtained_at"] = int(time.time())
    return payload


def spotify_token_path():
    return credential_path("spotify_token.json")


def spotify_connect(
    cfg: Config,
    *,
    on_url: Callable[[str], None] | None = None,
    open_browser_flag: bool = True,
    timeout: float = 300.0,
) -> dict:
    """Run the PKCE flow end-to-end and persist the token."""
    if not cfg.spotify_client_id:
        raise AuthError(
            "no Spotify client id configured. Run `musicbridge auth spotify --client-id <id>` "
            "or `musicbridge setup spotify` for the guided walkthrough."
        )
    if not port_available(cfg.spotify_redirect_port):
        raise AuthError(
            f"port {cfg.spotify_redirect_port} on 127.0.0.1 is already in use. Set another port with "
            f"`musicbridge config set spotify_redirect_port <port>` and add the matching redirect URI "
            f"in the Spotify dashboard."
        )
    verifier, _ = _pkce_pair()
    state = secrets.token_urlsafe(16)
    url = spotify_authorize_url(cfg, state, verifier)

    with LoopbackCapture(port=cfg.spotify_redirect_port, timeout=timeout) as capture:
        if on_url:
            on_url(url)
        if open_browser_flag:
            open_browser(url)
        params = capture.wait()

    if params.get("state") != state:
        raise AuthError("state mismatch — the callback did not come from the link we opened; aborting")
    code = params.get("code")
    if not code:
        raise AuthError(f"no authorization code in callback: {params}")
    token = spotify_exchange_code(cfg, code, verifier)
    write_private_json(spotify_token_path(), token)
    return token


def spotify_load_token(cfg: Config, *, refresh_skew: int = 60) -> dict | None:
    token = read_json(spotify_token_path())
    if not token:
        return None
    expires_at = int(token.get("obtained_at", 0)) + int(token.get("expires_in", 3600))
    if time.time() > expires_at - refresh_skew and token.get("refresh_token"):
        token = spotify_refresh(cfg, token["refresh_token"])
        write_private_json(spotify_token_path(), token)
    return token


# --------------------------------------------------------------------------- #
# YouTube Music: Google OAuth 2.0 device flow (RFC 8628)
# --------------------------------------------------------------------------- #
def ytmusic_oauth_path():
    return credential_path("ytmusic_oauth.json")


def store_ytmusic_token(raw: dict, client_id: str) -> dict:
    """Normalise a Google token response into the shape ytmusicapi expects on disk.

    ytmusicapi's ``Token`` has exactly these members: scope, token_type, access_token,
    refresh_token, expires_at, expires_in. ``expires_at`` matters: RefreshingToken
    defaults it to 0, which reads as "always stale" and forces a refresh on every run.
    """
    expires_in = int(raw.get("expires_in", 3600))
    payload = {
        "access_token": raw["access_token"],
        "refresh_token": raw.get("refresh_token"),
        "scope": raw.get("scope", YOUTUBE_SCOPE),
        "token_type": raw.get("token_type", "Bearer"),
        "expires_in": expires_in,
        "expires_at": int(time.time()) + expires_in,
        "client_id": client_id,
    }
    write_private_json(ytmusic_oauth_path(), payload)
    return payload


def google_device_start(client_id: str, client_secret: str, *, client: "object | None" = None) -> dict:
    import httpx

    http = client or httpx
    response = http.post(
        google_device_url(),
        data={"client_id": client_id, "scope": YOUTUBE_SCOPE},
        timeout=30,
    )  # type: ignore[attr-defined]
    if response.status_code >= 400:
        raise AuthError(
            f"Google device authorization failed ({response.status_code}): {response.text[:300]}\n"
            "Check that the OAuth client is of type 'TVs and Limited Input devices' and that the "
            "YouTube Data API v3 is enabled for the project."
        )
    return response.json()


def google_device_poll(
    client_id: str,
    client_secret: str,
    device_code: str,
    *,
    interval: int = 5,
    expires_in: int = 1800,
    client: "object | None" = None,
    on_tick: Callable[[int], None] | None = None,
) -> dict:
    import httpx

    http = client or httpx
    deadline = time.time() + expires_in
    waited = 0
    while time.time() < deadline:
        time.sleep(interval)
        waited += interval
        if on_tick:
            on_tick(waited)
        response = http.post(
            google_token_url(),
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            },
            timeout=30,
        )  # type: ignore[attr-defined]
        payload = response.json() if response.content else {}
        if response.status_code < 400:
            return payload
        error = payload.get("error")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        if error == "access_denied":
            raise AuthError("authorization was denied in the browser")
        if error == "expired_token":
            raise AuthError("the device code expired; run the connect command again")
        raise AuthError(f"Google device token poll failed ({response.status_code}): {payload}")
    raise AuthError("timed out waiting for the device authorization to be approved")


def ytmusic_connect(
    client_id: str,
    client_secret: str,
    *,
    on_url: Callable[[str], None] | None = None,
    open_browser_flag: bool = False,
    client: "object | None" = None,
    poll: bool = True,
) -> dict:
    """Device-flow connect. Returns the token dict (also persisted ytmusicapi-compatible)."""
    start = google_device_start(client_id, client_secret, client=client)
    url = f"{start['verification_url']}?user_code={start['user_code']}"
    if on_url:
        on_url(url)
    if open_browser_flag:
        open_browser(url)
    if not poll:
        return start
    token = google_device_poll(
        client_id,
        client_secret,
        start["device_code"],
        interval=int(start.get("interval", 5)),
        expires_in=int(start.get("expires_in", 1800)),
        client=client,
    )
    return store_ytmusic_token(token, client_id)


def ytmusic_browser_headers(headers_raw: str) -> str:
    """Validate+store legacy cookie headers via ytmusicapi's own setup routine."""
    from ytmusicapi import setup as yt_setup

    path = str(credential_path("ytmusic_headers.json"))
    yt_setup(filepath=path, headers_raw=headers_raw)
    return path
