"""Integration tests for the two guided OAuth flows, end to end against fakes.

Spotify: authorization code + PKCE on a real loopback socket, with the code exchange
verified by the fake's own S256 check (so a wrong verifier or redirect URI fails).
Google: RFC 8628 device flow including pending/slow_down progression.
"""

from __future__ import annotations

import json
import queue
import sys
import threading
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
import pytest

from musicbridge import auth, config

from tests.fakes.google_oauth_fake import GoogleOAuthFake
from tests.fakes.server import FakeServer
from tests.fakes.spotify_fake import SpotifyFake


# --------------------------------------------------------------------------- #
# Spotify: PKCE end to end
# --------------------------------------------------------------------------- #
@pytest.fixture
def spotify_fake():
    fake = SpotifyFake()
    with FakeServer(fake):
        yield fake


def run_pkce(fake: SpotifyFake, monkeypatch, *, port: int) -> dict:
    """Drive the real flow while playing the browser in a second thread."""
    monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE", fake.base_url)
    cfg = config.Config(spotify_client_id="demo-client", spotify_redirect_port=port)

    urls: queue.Queue[str] = queue.Queue()
    result: dict = {}

    def worker() -> None:
        try:
            result["token"] = auth.spotify_connect(
                cfg, on_url=lambda url: urls.put(url), open_browser_flag=False, timeout=20
            )
        except BaseException as exc:  # noqa: BLE001 - surfaced in the assertion below
            result["error"] = exc

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()

    authorize_url = urls.get(timeout=10)
    query = {key: values[0] for key, values in urllib.parse.parse_qs(urllib.parse.urlparse(authorize_url).query).items()}
    assert query["redirect_uri"] == cfg.spotify_redirect_uri
    assert query["code_challenge_method"] == "S256"

    # The fake checks S256(code_verifier) against this challenge on exchange.
    fake.register_code(
        "code-1",
        code_challenge=query["code_challenge"],
        redirect_uri=query["redirect_uri"],
        scope=query["scope"],
    )
    callback = (
        f"http://127.0.0.1:{port}{config.SPOTIFY_REDIRECT_PATH}"
        f"?code=code-1&state={query['state']}"
    )
    with urllib.request.urlopen(callback, timeout=10):
        pass

    thread.join(timeout=15)
    assert not thread.is_alive(), "connect() did not return after the callback"
    if "error" in result:
        raise result["error"]
    return result["token"]


def test_spotify_pkce_flow_writes_a_refreshable_token(spotify_fake, monkeypatch, free_tcp_port):
    token = run_pkce(spotify_fake, monkeypatch, port=free_tcp_port)

    assert token["access_token"] and token["refresh_token"]
    stored = json.loads(auth.spotify_token_path().read_text())
    assert stored["refresh_token"] == token["refresh_token"]
    assert int(stored["obtained_at"]) > 0
    mode = auth.spotify_token_path().stat().st_mode & 0o777
    assert mode == 0o600, f"token file must be private, got {oct(mode)}"


def test_spotify_pkce_rejects_state_mismatch(spotify_fake, monkeypatch, free_tcp_port):
    monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE", spotify_fake.base_url)
    cfg = config.Config(spotify_client_id="demo-client", spotify_redirect_port=free_tcp_port)
    urls: queue.Queue[str] = queue.Queue()
    outcomes: queue.Queue[BaseException] = queue.Queue()

    def worker() -> None:
        try:
            auth.spotify_connect(cfg, on_url=urls.put, open_browser_flag=False, timeout=20)
        except BaseException as exc:  # noqa: BLE001
            outcomes.put(exc)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    urls.get(timeout=10)
    fake = spotify_fake
    fake.register_code("code-2", redirect_uri=cfg.spotify_redirect_uri)
    with urllib.request.urlopen(
        f"http://127.0.0.1:{free_tcp_port}/callback?code=code-2&state=wrong", timeout=10
    ):
        pass
    thread.join(timeout=15)
    error = outcomes.get(timeout=5)
    assert isinstance(error, auth.AuthError)
    assert "state" in str(error)


def test_spotify_uses_pkce_without_a_client_secret(spotify_fake, monkeypatch, free_tcp_port):
    run_pkce(spotify_fake, monkeypatch, port=free_tcp_port)
    exchange = [
        request for request in spotify_fake.requests if request["path"].rstrip("/").endswith("/api/token")
    ]
    assert exchange
    form = exchange[0]["form"] or {}
    assert form["grant_type"] == "authorization_code"
    assert "client_secret" not in form
    assert form["code_verifier"]


# --------------------------------------------------------------------------- #
# Google: device flow end to end
# --------------------------------------------------------------------------- #
@pytest.fixture
def google_fake():
    fake = GoogleOAuthFake(interval=0)  # poll immediately; no artificial sleeps in tests
    with FakeServer(fake):
        yield fake


def test_device_flow_polls_until_approved(google_fake, monkeypatch, tmp_path):
    monkeypatch.setenv("MUSICBRIDGE_GOOGLE_DEVICE_URL", f"{google_fake.base_url}/device/code")
    monkeypatch.setenv("MUSICBRIDGE_GOOGLE_TOKEN_URL", f"{google_fake.base_url}/token")
    google_fake.script(pending=2, slow_down=1, outcome="success")

    urls: list[str] = []
    token = auth.ytmusic_connect(
        google_fake.client_id,
        google_fake.client_secret,
        client=httpx.Client(timeout=10),
        on_url=urls.append,
    )

    assert urls and "user_code=" in urls[0]
    assert token["refresh_token"]
    assert google_fake.poll_count >= 4  # pending, pending, slow_down, success

    stored = json.loads(auth.ytmusic_oauth_path().read_text())
    from ytmusicapi.auth.oauth.token import Token

    assert set(Token.members()) <= set(stored)
    assert stored["expires_at"] > 0


def test_device_flow_reports_denial(google_fake, monkeypatch):
    monkeypatch.setenv("MUSICBRIDGE_GOOGLE_DEVICE_URL", f"{google_fake.base_url}/device/code")
    monkeypatch.setenv("MUSICBRIDGE_GOOGLE_TOKEN_URL", f"{google_fake.base_url}/token")
    google_fake.script(pending=0, outcome="access_denied")
    with pytest.raises(auth.AuthError, match="denied"):
        auth.ytmusic_connect(google_fake.client_id, google_fake.client_secret, client=httpx.Client(timeout=10))


def test_device_flow_reports_expiry(google_fake, monkeypatch):
    monkeypatch.setenv("MUSICBRIDGE_GOOGLE_DEVICE_URL", f"{google_fake.base_url}/device/code")
    monkeypatch.setenv("MUSICBRIDGE_GOOGLE_TOKEN_URL", f"{google_fake.base_url}/token")
    google_fake.script(pending=0, outcome="expired_token")
    with pytest.raises(auth.AuthError, match="expired"):
        auth.ytmusic_connect(google_fake.client_id, google_fake.client_secret, client=httpx.Client(timeout=10))


def test_token_refresh_after_expiry(spotify_fake, monkeypatch):
    monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE", spotify_fake.base_url)
    cfg = config.Config(spotify_client_id="demo-client")
    access = spotify_fake.issue_access_token()
    refresh = spotify_fake.issue_refresh_token()
    config.write_private_json(
        auth.spotify_token_path(),
        {
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": 3600,
            "obtained_at": 1,  # ancient: forces a refresh before the first request
            "token_type": "Bearer",
            "scope": " ".join(config.SPOTIFY_SCOPES),
        },
    )
    token = auth.spotify_load_token(cfg)
    assert token["access_token"] != access
    assert spotify_fake.refresh_calls == 1
    stored = json.loads(auth.spotify_token_path().read_text())
    assert stored["access_token"] == token["access_token"]
