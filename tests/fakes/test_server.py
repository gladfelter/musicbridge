"""Self-checks for the loopback harness and the env-var wire-up (spec §6)."""

from __future__ import annotations

import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from tests.fakes.google_oauth_fake import GoogleOAuthFake
from tests.fakes.lastfm_fake import LastfmFake
from tests.fakes.server import ENV_VARS, Fake, FakeServer, fake_env, json_response
from tests.fakes.spotify_fake import SpotifyFake


class EchoFake(Fake):
    """Minimal fake: echoes what the harness handed it."""

    def route(self, request: dict) -> object:
        return json_response(
            {
                "method": request["method"],
                "path": request["path"],
                "query": request["query"],
                "json": request["json"],
                "form": request["form"],
            }
        )


def test_server_binds_ephemeral_loopback_port() -> None:
    with FakeServer(EchoFake()) as first, FakeServer(EchoFake()) as second:
        assert first.base_url.startswith("http://127.0.0.1:")
        assert first.port > 0
        assert first.port != second.port
        assert first.base_url.endswith(str(first.port))


def test_request_log_captures_json_and_form_bodies(serve) -> None:
    served = serve(EchoFake())
    served.client.post("/v1/thing", json={"uris": ["a", "b"]})
    served.client.post("/api/token", data={"grant_type": "refresh_token", "client_id": "cid"})

    assert [request["method"] for request in served.fake.requests] == ["POST", "POST"]
    assert served.fake.requests[0]["path"] == "/v1/thing"
    assert served.fake.requests[0]["json"] == {"uris": ["a", "b"]}
    assert served.fake.requests[0]["headers"]["content-type"] == "application/json"
    assert served.fake.requests[1]["form"] == {"grant_type": "refresh_token", "client_id": "cid"}


def test_query_params_are_logged_flat(serve) -> None:
    served = serve(EchoFake())
    served.client.get("/v1/search", params={"q": "copper", "type": "track", "limit": 10})
    assert served.fake.requests[-1]["query"] == {"q": "copper", "type": "track", "limit": "10"}


def test_keep_alive_client_serves_many_requests(serve) -> None:
    served = serve(EchoFake())
    codes = [served.client.get("/ping").status_code for _ in range(3)]
    assert codes == [200, 200, 200]
    assert len(served.fake.requests) == 3


def test_concurrent_requests_are_all_served(serve) -> None:
    served = serve(EchoFake())

    def call(index: int) -> int:
        return served.client.get("/ping", params={"n": index}).status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = list(pool.map(call, range(25)))
    assert codes == [200] * 25
    assert len(served.fake.requests) == 25


def test_startup_and_throughput_budget() -> None:
    started = time.perf_counter()
    server = FakeServer(EchoFake()).start()
    startup = time.perf_counter() - started
    try:
        with httpx.Client(base_url=server.base_url) as client:
            began = time.perf_counter()
            for _ in range(200):
                assert client.get("/ping").status_code == 200
            elapsed = time.perf_counter() - began
    finally:
        server.close()
    assert startup < 0.1, f"server startup took {startup * 1000:.1f} ms"
    assert elapsed < 2.0, f"200 requests took {elapsed:.2f} s"


def test_injected_body_is_byte_exact(serve) -> None:
    served = serve(EchoFake())
    served.fake.inject(path_prefix="/v1/x", body=b"{not json", times=1)
    response = served.client.get("/v1/x")
    assert response.status_code == 200
    assert response.content == b"{not json"
    assert response.headers["content-type"].startswith("application/json")


def test_faults_apply_in_order_and_decrement_times(serve) -> None:
    served = serve(EchoFake())
    served.fake.inject(path_prefix="/v1", status=429, headers={"Retry-After": "0"}, times=2)
    served.fake.inject(path_prefix="/v1/other", status=500, times=1)

    assert served.client.get("/v1/thing").status_code == 429
    assert served.client.get("/v1/thing").status_code == 429
    assert served.client.get("/v1/thing").status_code == 200
    assert served.client.get("/v1/other").status_code == 500
    assert served.client.get("/v1/other").status_code == 200
    assert served.client.get("/v1/thing").headers.get("retry-after") is None


def test_fail_next_fails_the_next_requests_only(serve) -> None:
    served = serve(EchoFake())
    served.fake.fail_next(count=1)
    assert served.client.get("/anything").status_code == 500
    assert served.client.get("/anything").status_code == 200


def test_latency_injection_delays_the_real_response(serve) -> None:
    served = serve(EchoFake())
    served.fake.inject(path_prefix="/slow", delay=0.05, times=1)
    began = time.perf_counter()
    response = served.client.get("/slow")
    elapsed = time.perf_counter() - began
    assert response.status_code == 200
    assert elapsed >= 0.04


def test_close_releases_the_port_and_fake() -> None:
    fake = EchoFake()
    server = FakeServer(fake).start()
    assert fake.server is server
    server.close()
    assert fake.server is None


def test_fake_env_exposes_the_five_documented_variables(monkeypatch) -> None:
    spotify, lastfm, google = SpotifyFake(), LastfmFake(), GoogleOAuthFake()
    with fake_env(spotify=spotify, lastfm=lastfm, google=google, monkeypatch=monkeypatch) as env:
        assert set(env) == set(ENV_VARS)
        assert env["MUSICBRIDGE_SPOTIFY_API_BASE"] == f"{spotify.base_url}/v1"
        assert env["MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE"] == spotify.base_url
        assert env["MUSICBRIDGE_LASTFM_BASE"] == f"{lastfm.base_url}/2.0/"
        assert env["MUSICBRIDGE_GOOGLE_DEVICE_URL"] == f"{google.base_url}/device/code"
        assert env["MUSICBRIDGE_GOOGLE_TOKEN_URL"] == f"{google.base_url}/token"
        import os

        for key, value in env.items():
            assert os.environ[key] == value
    # Server lifetime is bounded by the context manager.
    assert spotify.server is None


def test_fake_env_reuses_an_already_running_server() -> None:
    fake = EchoFake()
    with FakeServer(fake) as server:
        with fake_env(spotify=fake):
            assert fake.base_url == server.base_url
        assert fake.server is server
