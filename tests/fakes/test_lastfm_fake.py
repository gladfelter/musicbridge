"""Self-checks for the last.fm fake against spec §4."""

from __future__ import annotations

from tests.fakes.lastfm_fake import LastfmFake

LASTFM = "/2.0/"


def call(client, **params):
    return client.get(LASTFM, params={"format": "json", "api_key": "demo-lastfm-key", **params})


def test_similar_tracks_rank_by_shared_tags(serve) -> None:
    served = serve(LastfmFake())
    payload = call(
        served.client, method="track.getSimilar", artist="Marlowe Vane", track="Copper Lantern"
    ).json()

    sibling = payload["similartracks"]
    assert sibling["@attr"]["artist"] == "Marlowe Vane"
    names = [entry["name"] for entry in sibling["track"]]
    assert "Glass Corridor (Remastered 2019)" in names
    assert names[0] != "Copper Lantern"
    first = sibling["track"][0]
    assert isinstance(first["match"], str) and float(first["match"]) > 0.5
    assert first["artist"] == {"name": "Marlowe Vane", "mbid": ""}
    assert first["url"].startswith("https://www.last.fm/music/")
    assert isinstance(first["duration"], int)


def test_similar_respects_limit(serve) -> None:
    served = serve(LastfmFake())
    payload = call(
        served.client, method="track.getSimilar", artist="Cato Mercer", track="Sodium Lights", limit="3"
    ).json()
    assert len(payload["similartracks"]["track"]) == 3


def test_track_info_string_numbers(serve) -> None:
    served = serve(LastfmFake())
    payload = call(
        served.client, method="track.getInfo", artist="Niloufar Rahimi", track="Fever Cartography"
    ).json()["track"]
    assert payload["name"] == "Fever Cartography"
    assert payload["artist"]["name"] == "Niloufar Rahimi"
    assert isinstance(payload["playcount"], str) and int(payload["playcount"]) > 0
    assert isinstance(payload["listeners"], str) and int(payload["listeners"]) > 0


def test_unknown_track_is_error_6_with_http_200(serve) -> None:
    served = serve(LastfmFake())
    response = call(served.client, method="track.getInfo", artist="Nobody", track="Nothing")
    assert response.status_code == 200
    assert response.json() == {"error": 6, "message": "The track not found", "links": []}


def test_autocorrect_fixes_one_fixture(serve) -> None:
    served = serve(LastfmFake())
    corrected = call(
        served.client,
        method="track.getInfo",
        artist="Marolwe Vane",
        track="Copper Lantern",
        autocorrect="1",
    ).json()["track"]
    assert corrected["artist"]["name"] == "Marlowe Vane"

    uncorrected = call(
        served.client, method="track.getInfo", artist="Marolwe Vane", track="Copper Lantern"
    ).json()
    assert uncorrected["error"] == 6


def test_invalid_api_key_is_403_error_10(serve) -> None:
    served = serve(LastfmFake())
    response = served.client.get(
        LASTFM, params={"format": "json", "api_key": "wrong", "method": "track.getInfo"}
    )
    assert response.status_code == 403
    assert response.json() == {"error": 10, "message": "Invalid API key"}


def test_rate_limit_is_429_error_29(serve) -> None:
    served = serve(LastfmFake())
    served.fake.rate_limit(times=1)
    response = call(served.client, method="track.getSimilar", artist="Cato Mercer", track="Sodium Lights")
    assert response.status_code == 429
    assert response.json() == {"error": 29, "message": "Rate limit exceeded"}
    recovered = call(served.client, method="track.getInfo", artist="Cato Mercer", track="Sodium Lights")
    assert recovered.status_code == 200 and "track" in recovered.json()


def test_available_false_mode_reports_temporary_unavailability(serve) -> None:
    served = serve(LastfmFake(available=False))
    response = call(served.client, method="track.getInfo", artist="Cato Mercer", track="Night Cargo")
    assert response.status_code == 503
    assert response.json()["error"] == 16


def test_disable_after_n_calls_starts_rejecting(serve) -> None:
    served = serve(LastfmFake(disable_after=2))
    params = {"method": "track.getInfo", "artist": "Cato Mercer", "track": "Night Cargo"}
    assert call(served.client, **params).status_code == 200
    assert call(served.client, **params).status_code == 200
    third = call(served.client, **params)
    assert third.status_code == 403
    assert third.json()["error"] == 10


def test_unknown_method_and_format_are_errors(serve) -> None:
    served = serve(LastfmFake())
    assert call(served.client, method="artist.getTopTracks").json()["error"] == 3
    bad_format = served.client.get(
        LASTFM, params={"api_key": "demo-lastfm-key", "method": "track.getInfo", "format": "xml"}
    )
    assert bad_format.json()["error"] == 5
    assert served.client.get("/2.0/other").json()["error"] == 2


def test_request_log_records_the_documented_parameters(serve) -> None:
    served = serve(LastfmFake())
    call(served.client, method="track.getSimilar", artist="Marlowe Vane", track="Copper Lantern")
    params = served.fake.request_params[-1]
    assert params["method"] == "track.getSimilar"
    assert params["format"] == "json"
    assert params["api_key"] == "demo-lastfm-key"
    assert served.fake.requests[-1]["path"] == "/2.0/"
