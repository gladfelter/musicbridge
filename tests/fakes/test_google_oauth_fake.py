"""Self-checks for the Google OAuth device-flow fake against spec §5 and RFC 8628."""

from __future__ import annotations

from tests.fakes.google_oauth_fake import DEFAULT_SCOPE, DEVICE_GRANT, GoogleOAuthFake

CLIENT_ID = "demo-google-client-id"
CLIENT_SECRET = "demo-google-client-secret"


def start(served):
    return served.client.post(
        "/device/code", data={"client_id": CLIENT_ID, "scope": DEFAULT_SCOPE}
    )


def poll(served, device_code: str):
    return served.client.post(
        "/token",
        data={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "device_code": device_code,
            "grant_type": DEVICE_GRANT,
        },
    )


def test_device_code_shape(serve) -> None:
    served = serve(GoogleOAuthFake())
    response = start(served)
    assert response.status_code == 200
    payload = response.json()
    assert payload["device_code"] == "dev-1"
    assert payload["user_code"] == "ABCD-EFGH"
    assert payload["verification_url"] == "https://www.google.com/device"
    assert payload["expires_in"] == 1800
    assert payload["interval"] == 1
    assert start(served).json()["device_code"] == "dev-2"


def test_unknown_client_id_is_400_invalid_client(serve) -> None:
    served = serve(GoogleOAuthFake())
    response = served.client.post("/device/code", data={"client_id": "other", "scope": DEFAULT_SCOPE})
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_client"}
    assert served.client.post("/device/code", data={"scope": DEFAULT_SCOPE}).status_code == 400


def test_scripted_progression_pending_slow_down_then_success(serve) -> None:
    served = serve(GoogleOAuthFake())
    served.fake.script(pending=2, slow_down=1, outcome="success")
    device_code = start(served).json()["device_code"]

    for _ in range(2):
        pending = poll(served, device_code)
        assert pending.status_code == 400
        assert pending.json() == {"error": "authorization_pending"}

    slowed = poll(served, device_code)
    assert slowed.status_code == 400
    assert slowed.json() == {"error": "slow_down"}

    granted = poll(served, device_code)
    assert granted.status_code == 200
    token = granted.json()
    assert token["access_token"] == "goog-access-1"
    assert token["refresh_token"] == "goog-refresh-1"
    assert token["expires_in"] == 3599
    assert token["scope"] == DEFAULT_SCOPE
    assert token["token_type"] == "Bearer"
    assert served.fake.poll_count == 4


def test_terminal_outcomes(serve) -> None:
    for outcome in ("access_denied", "expired_token"):
        served = serve(GoogleOAuthFake())
        served.fake.script(pending=0, outcome=outcome)
        device_code = start(served).json()["device_code"]
        response = poll(served, device_code)
        assert response.status_code == 400
        assert response.json() == {"error": outcome}


def test_wrong_client_secret_is_401(serve) -> None:
    served = serve(GoogleOAuthFake())
    device_code = start(served).json()["device_code"]
    response = served.client.post(
        "/token",
        data={
            "client_id": CLIENT_ID,
            "client_secret": "wrong",
            "device_code": device_code,
            "grant_type": DEVICE_GRANT,
        },
    )
    assert response.status_code == 401
    assert response.json() == {"error": "invalid_client"}


def test_unknown_device_code_is_expired_token(serve) -> None:
    served = serve(GoogleOAuthFake())
    response = poll(served, "dev-does-not-exist")
    assert response.status_code == 400
    assert response.json() == {"error": "expired_token"}


def test_refresh_grant_issues_a_new_access_token(serve) -> None:
    served = serve(GoogleOAuthFake())
    served.fake.script(pending=0, outcome="success")
    device_code = start(served).json()["device_code"]
    refresh = poll(served, device_code).json()["refresh_token"]

    refreshed = served.client.post(
        "/token",
        data={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": refresh,
        },
    )
    assert refreshed.status_code == 200
    assert refreshed.json()["access_token"] == "goog-access-2"
    assert refreshed.json()["expires_in"] == 3599

    rejected = served.client.post(
        "/token",
        data={
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "grant_type": "refresh_token",
            "refresh_token": "goog-refresh-nope",
        },
    )
    assert rejected.status_code == 400
    assert rejected.json() == {"error": "invalid_grant"}


def test_unsupported_grant_and_unknown_path(serve) -> None:
    served = serve(GoogleOAuthFake())
    unsupported = served.client.post(
        "/token",
        data={"client_id": CLIENT_ID, "client_secret": CLIENT_SECRET, "grant_type": "password"},
    )
    assert unsupported.status_code == 400
    assert unsupported.json() == {"error": "unsupported_grant_type"}
    assert served.client.post("/nothing").status_code == 404


def test_script_validates_the_outcome(serve) -> None:
    served = serve(GoogleOAuthFake())
    try:
        served.fake.script(outcome="approved")
    except ValueError as exc:
        assert "access_denied" in str(exc)
    else:  # pragma: no cover - the fake must reject unknown outcomes
        raise AssertionError("unknown outcomes must be rejected")


def test_requests_are_logged_with_form_bodies(serve) -> None:
    served = serve(GoogleOAuthFake())
    start(served)
    assert served.fake.requests[0]["path"] == "/device/code"
    assert served.fake.requests[0]["form"] == {"client_id": CLIENT_ID, "scope": DEFAULT_SCOPE}
