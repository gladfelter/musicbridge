import json
import socket
import urllib.error
import urllib.parse
import urllib.request

import pytest

from musicbridge import auth
from musicbridge.config import Config


class FakeResponse:
    def __init__(self, status_code=200, payload=None, content=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.content = content if content is not None else json.dumps(self._payload).encode()

    def json(self):
        return self._payload

    @property
    def text(self):
        return self.content.decode()


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return self.responses.pop(0)


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def test_authorize_url_has_loopback_redirect_and_pkce():
    cfg = Config(spotify_client_id="client-123", spotify_redirect_port=9123)
    url = auth.spotify_authorize_url(cfg, "the-state", "the-verifier")
    parsed = urllib.parse.urlparse(url)
    params = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
    assert parsed.netloc == "accounts.spotify.com"
    assert params["redirect_uri"] == "http://127.0.0.1:9123/callback"
    assert "localhost" not in params["redirect_uri"]
    assert params["code_challenge_method"] == "S256"
    assert params["state"] == "the-state"
    assert "playlist-modify-public" in params["scope"]
    assert params["code_challenge"] != "the-verifier"


def test_loopback_capture_receives_callback():
    port = free_port()
    capture = auth.LoopbackCapture(port=port, timeout=5)
    with capture:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?code=abc123&state=xyz"):
            pass
        params = capture.wait()
    assert params == {"code": "abc123", "state": "xyz"}


def test_loopback_capture_surfaces_denial():
    port = free_port()
    capture = auth.LoopbackCapture(port=port, timeout=5)
    with capture:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?error=access_denied")
        except urllib.error.HTTPError:
            pass
        with pytest.raises(auth.AuthError, match="access_denied"):
            capture.wait()


def test_loopback_capture_ignores_other_paths():
    port = free_port()
    capture = auth.LoopbackCapture(port=port, timeout=5)
    with capture:
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/favicon.ico")
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/callback?code=ok"):
            pass
        assert capture.wait()["code"] == "ok"


def test_port_available_detects_squatter():
    port = free_port()
    assert auth.port_available(port) is True
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", port))
        sock.listen(1)
        assert auth.port_available(port) is False


def test_exchange_code_sends_verifier():
    cfg = Config(spotify_client_id="client-123", spotify_redirect_port=9123)
    client = FakeClient([FakeResponse(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3600})])
    token = auth.spotify_exchange_code(cfg, "the-code", "the-verifier", client=client)
    _, kwargs = client.calls[0]
    assert kwargs["data"]["code_verifier"] == "the-verifier"
    assert kwargs["data"]["grant_type"] == "authorization_code"
    assert kwargs["data"]["client_id"] == "client-123"
    assert token["access_token"] == "at"
    assert "obtained_at" in token


def test_exchange_code_failure_is_actionable():
    cfg = Config(spotify_client_id="client-123")
    client = FakeClient([FakeResponse(400, {"error": "invalid_grant"})])
    with pytest.raises(auth.AuthError, match="invalid_grant"):
        auth.spotify_exchange_code(cfg, "bad", "verifier", client=client)


def test_refresh_keeps_old_refresh_token():
    cfg = Config(spotify_client_id="client-123")
    client = FakeClient([FakeResponse(200, {"access_token": "new", "expires_in": 3600})])
    token = auth.spotify_refresh(cfg, "old-refresh", client=client)
    assert token["refresh_token"] == "old-refresh"


def test_device_start_requires_tv_client_type():
    client = FakeClient([FakeResponse(401, {"error": "invalid_client"})])
    with pytest.raises(auth.AuthError, match="TVs and Limited Input"):
        auth.google_device_start("id", "secret", client=client)


def test_device_poll_waits_through_pending():
    client = FakeClient(
        [
            FakeResponse(400, {"error": "authorization_pending"}),
            FakeResponse(400, {"error": "slow_down"}),
            FakeResponse(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3599}),
        ]
    )
    token = auth.google_device_poll("id", "secret", "device-code", interval=0, client=client)
    assert token["access_token"] == "at"
    assert len(client.calls) == 3


def test_device_poll_reports_denial():
    client = FakeClient([FakeResponse(403, {"error": "access_denied"})])
    with pytest.raises(auth.AuthError, match="denied"):
        auth.google_device_poll("id", "secret", "device-code", interval=0, client=client)


def test_ytmusic_connect_persists_compatible_token(monkeypatch):
    client = FakeClient(
        [
            FakeResponse(200, {"device_code": "dc", "user_code": "UC-1", "verification_url": "https://google.com/device", "interval": 0, "expires_in": 60}),
            FakeResponse(200, {"access_token": "at", "refresh_token": "rt", "expires_in": 3599, "scope": auth.YOUTUBE_SCOPE}),
        ]
    )
    urls = []
    token = auth.ytmusic_connect("id", "secret", client=client, on_url=urls.append)
    assert urls and "user_code=UC-1" in urls[0]
    assert token["refresh_token"] == "rt"
    stored = json.loads(auth.ytmusic_oauth_path().read_text())
    assert stored["refresh_token"] == "rt"
    assert stored["client_id"] == "id"


def test_spotify_connect_rejects_busy_port(monkeypatch):
    cfg = Config(spotify_client_id="client-123", spotify_redirect_port=free_port())
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", cfg.spotify_redirect_port))
        sock.listen(1)
        with pytest.raises(auth.AuthError, match="already in use"):
            auth.spotify_connect(cfg, open_browser_flag=False, timeout=1)


def test_spotify_connect_requires_client_id():
    with pytest.raises(auth.AuthError, match="client id"):
        auth.spotify_connect(Config(), open_browser_flag=False)
