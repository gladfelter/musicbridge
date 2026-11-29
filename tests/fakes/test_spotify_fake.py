"""Self-checks for the Spotify Web API + Accounts fake against spec §2.

These assert the fake's HTTP contract (paths, paging, keys, limits, error bodies,
mutations, faults) — never against a ``musicbridge`` provider.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time

import pytest

from tests.fakes.spotify_fake import MODERN, SpotifyFake

TRACK_KEYS = {
    "album",
    "artists",
    "disc_number",
    "duration_ms",
    "explicit",
    "external_ids",
    "external_urls",
    "href",
    "id",
    "is_local",
    "is_playable",
    "name",
    "preview_url",
    "track_number",
    "type",
    "uri",
}
LEGACY_TRACK_KEYS = TRACK_KEYS | {"popularity", "available_markets"}

AUTH = {"Authorization": "Bearer test-token"}


def token_verifier(code_challenge_source: str = "verifier-123") -> tuple[str, str]:
    """Return ``(verifier, S256 challenge)`` for the PKCE exchange."""
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(code_challenge_source.encode()).digest())
        .decode()
        .rstrip("=")
    )
    return code_challenge_source, challenge


# --------------------------------------------------------------------------- #
# Identity, keys, profiles
# --------------------------------------------------------------------------- #
def test_me_payload_differs_by_profile(serve) -> None:
    modern = serve(SpotifyFake())
    me = modern.client.get("/v1/me").json()
    assert me["id"] == "demo-user"
    assert me["type"] == "user"
    assert me["images"] == []
    assert me["external_urls"]["spotify"].endswith("/user/demo-user")
    for legacy_only in ("product", "country", "email", "followers", "explicit_content"):
        assert legacy_only not in me

    legacy = serve(SpotifyFake(profile="legacy"))
    legacy_me = legacy.client.get("/v1/me").json()
    assert legacy_me["product"] == "premium"
    assert {"country", "email", "followers", "explicit_content"} <= set(legacy_me)


def test_missing_or_bad_token_is_401_with_the_documented_envelope(serve) -> None:
    served = serve(SpotifyFake(), headers=None)
    response = served.client.get("/v1/me")
    assert response.status_code == 401
    assert response.json() == {"error": {"status": 401, "message": "The access token expired"}}

    served.fake.expire_token("test-token")
    assert served.client.get("/v1/me", headers=AUTH).status_code == 401


def test_seed_ids_are_deterministic(serve) -> None:
    served = serve(SpotifyFake())
    assert served.fake.library_ids == [
        "pl-owned",
        "pl-long",
        "pl-unowned",
        "pl-edges",
        "pl-empty-name",
        "pl-null-name",
    ]
    assert served.fake.track_ids("pl-owned") == [
        "trk-DEMO00000001",
        "trk-DEMO00000002",
        "trk-DEMO00000003",
        "trk-DEMO00000004",
    ]
    assert len(served.fake.track_ids("pl-long")) == 250


def test_track_object_keys_are_the_modern_contract(serve) -> None:
    served = serve(SpotifyFake())
    track = served.client.get("/v1/tracks/trk-DEMO00000001").json()
    assert set(track) == TRACK_KEYS
    assert track["external_ids"] == {"isrc": "DEMO00000001"}
    assert track["album"]["total_tracks"] == 4  # Slow Transit has four catalog tracks
    assert track["album"]["uri"] == f"spotify:album:{track['album']['id']}"
    assert track["duration_ms"] == 244000
    assert track["is_local"] is False


def test_omit_isrc_models_the_removal_window(serve) -> None:
    served = serve(SpotifyFake(omit_isrc=True))
    assert "external_ids" not in served.client.get("/v1/tracks/trk-DEMO00000001").json()


def test_legacy_track_adds_popularity_and_relink_fields(serve) -> None:
    served = serve(SpotifyFake(profile="legacy"))
    plain = served.client.get("/v1/tracks/trk-DEMO00000001").json()
    assert set(plain) == LEGACY_TRACK_KEYS
    assert 0 <= plain["popularity"] <= 100
    assert "US" in plain["available_markets"]

    variant = served.client.get("/v1/tracks/trk-DEMO00000002").json()
    assert variant["name"] == "Glass Corridor (Remastered 2019)"
    assert variant["linked_from"]["id"] == variant["id"]


# --------------------------------------------------------------------------- #
# Paging
# --------------------------------------------------------------------------- #
def test_paging_math_and_absolute_next_urls(serve) -> None:
    served = serve(SpotifyFake())
    first = served.client.get("/v1/playlists/pl-long/items").json()
    assert (first["limit"], first["offset"], first["total"]) == (100, 0, 250)
    assert len(first["items"]) == 100
    assert first["previous"] is None
    assert first["next"] == (
        f"{served.base_url}/v1/playlists/pl-long/items?offset=100&limit=100"
    )
    assert first["href"] == f"{served.base_url}/v1/playlists/pl-long/items?offset=0&limit=100"

    second = served.client.get(first["next"]).json()
    assert (second["offset"], len(second["items"])) == (100, 100)
    assert second["previous"].endswith("?offset=0&limit=100")
    assert second["next"].endswith("?offset=200&limit=100")

    last = served.client.get(second["next"]).json()
    assert (last["offset"], len(last["items"])) == (200, 50)
    assert last["next"] is None
    assert last["previous"].endswith("?offset=100&limit=100")

    beyond = served.client.get("/v1/playlists/pl-long/items", params={"offset": 400}).json()
    assert beyond["items"] == []
    assert beyond["next"] is None


def test_item_limits_are_clamped_not_rejected(serve) -> None:
    served = serve(SpotifyFake())
    assert served.client.get("/v1/playlists/pl-long/items", params={"limit": 500}).json()["limit"] == 100
    assert served.client.get("/v1/me/playlists", params={"limit": 500}).json()["limit"] == 50
    assert served.client.get("/v1/me/playlists").json()["limit"] == 20
    assert served.client.get("/v1/me/tracks", params={"limit": 900}).json()["limit"] == 50
    recent = served.client.get("/v1/me/player/recently-played", params={"limit": 100}).json()
    assert recent["limit"] == 50 and len(recent["items"]) == 50


def test_me_playlists_paging_reports_counts_only(serve) -> None:
    served = serve(SpotifyFake())
    page = served.client.get("/v1/me/playlists").json()
    assert page["total"] == 6
    owned = next(item for item in page["items"] if item["id"] == "pl-owned")
    assert owned["items"]["total"] == 4
    assert "items" not in owned["items"]  # simplified playlist objects
    assert page["next"] is None


# --------------------------------------------------------------------------- #
# Profile switch: keys and paths move together
# --------------------------------------------------------------------------- #
def test_modern_uses_items_everywhere_and_404s_on_tracks(serve) -> None:
    served = serve(SpotifyFake())
    rows = served.client.get("/v1/playlists/pl-owned/items").json()["items"]
    assert set(rows[0]) == {"added_at", "added_by", "is_local", "item"}
    playlist = served.client.get("/v1/playlists/pl-owned").json()
    assert playlist["items"]["total"] == 4
    assert "tracks" not in playlist
    assert served.client.get("/v1/playlists/pl-owned/tracks").status_code == 404


def test_legacy_uses_tracks_everywhere_and_404s_on_items(serve) -> None:
    served = serve(SpotifyFake(profile="legacy"))
    rows = served.client.get("/v1/playlists/pl-owned/tracks").json()["items"]
    assert set(rows[0]) == {"added_at", "added_by", "is_local", "track"}
    playlist = served.client.get("/v1/playlists/pl-owned").json()
    assert playlist["tracks"]["total"] == 4
    assert "items" not in playlist
    assert served.client.get("/v1/playlists/pl-owned/items").status_code == 404


def test_unowned_playlist_contents_are_403_in_modern_and_readable_in_legacy(serve) -> None:
    modern = serve(SpotifyFake())
    metadata = modern.client.get("/v1/playlists/pl-unowned")
    assert metadata.status_code == 200
    assert "items" not in metadata.json()  # metadata only
    for segment in ("items", "tracks"):
        response = modern.client.get(f"/v1/playlists/pl-unowned/{segment}")
        assert response.status_code == 403
        assert response.json()["error"]["status"] == 403

    legacy = serve(SpotifyFake(profile="legacy"))
    legacy_body = legacy.client.get("/v1/playlists/pl-unowned").json()
    assert legacy_body["tracks"]["total"] == 3
    rows = legacy.client.get("/v1/playlists/pl-unowned/tracks").json()["items"]
    assert len(rows) == 3


def test_playlist_names_may_be_empty_or_null(serve) -> None:
    served = serve(SpotifyFake())
    names = {
        item["id"]: item["name"]
        for item in served.client.get("/v1/me/playlists").json()["items"]
    }
    assert names["pl-empty-name"] == ""
    assert names["pl-null-name"] is None


def test_edge_rows_null_local_and_episode(serve) -> None:
    served = serve(SpotifyFake())
    rows = served.client.get("/v1/playlists/pl-edges/items").json()["items"]
    assert len(rows) == 5
    assert rows[0]["item"]["type"] == "track"
    assert rows[1]["item"] is None
    assert rows[2]["is_local"] is True
    assert rows[2]["item"]["id"] is None
    assert rows[2]["item"]["name"] == "Local File.flac"
    assert rows[3]["item"]["type"] == "episode"
    assert rows[4]["item"]["id"] == "trk-DEMO00000006"

    legacy = serve(SpotifyFake(profile="legacy"))
    legacy_rows = legacy.client.get("/v1/playlists/pl-edges/tracks").json()["items"]
    assert legacy_rows[1]["track"] is None
    assert legacy_rows[2]["track"]["id"] is None


# --------------------------------------------------------------------------- #
# Search
# --------------------------------------------------------------------------- #
def test_search_matches_field_queries_and_variants(serve) -> None:
    served = serve(SpotifyFake())
    payload = served.client.get(
        "/v1/search", params={"q": 'track:"Copper Lantern" artist:"Marlowe Vane"', "type": "track"}
    ).json()
    assert [item["id"] for item in payload["tracks"]["items"]] == ["trk-DEMO00000001"]

    variant = served.client.get("/v1/search", params={"q": "Remastered 2019", "type": "track"}).json()
    assert [item["id"] for item in variant["tracks"]["items"]] == ["trk-DEMO00000002"]


def test_search_limit_rules_per_profile(serve) -> None:
    modern = serve(SpotifyFake())
    assert modern.client.get("/v1/search", params={"q": "marlowe"}).json()["tracks"]["limit"] == 5
    assert modern.client.get("/v1/search", params={"q": "marlowe", "limit": 10}).status_code == 200
    rejected = modern.client.get("/v1/search", params={"q": "marlowe", "limit": 11})
    assert rejected.status_code == 400
    assert rejected.json()["error"]["status"] == 400
    assert modern.client.get("/v1/search", params={"q": "", "type": "track"}).status_code == 400
    assert modern.client.get("/v1/search", params={"q": "marlowe", "type": "album"}).status_code == 400

    legacy = serve(SpotifyFake(profile="legacy"))
    assert legacy.client.get("/v1/search", params={"q": "marlowe", "limit": 50}).status_code == 200


def test_sparse_catalog_drops_named_tracks(serve) -> None:
    served = serve(SpotifyFake(sparse_catalog=True))
    for title in ("Salt Window", "Quiet Machinery"):
        payload = served.client.get("/v1/search", params={"q": title, "type": "track"}).json()
        assert payload["tracks"]["total"] == 0


# --------------------------------------------------------------------------- #
# Mutations
# --------------------------------------------------------------------------- #
def _uris(fake: SpotifyFake, count: int) -> list[str]:
    return [f"spotify:track:{track_id}" for track_id in fake.track_ids("pl-long")[:count]]


def test_create_playlist_then_chunked_append_preserves_order(serve) -> None:
    served = serve(SpotifyFake())
    created = served.client.post("/v1/me/playlists", json={"name": "Transfer Target", "public": False})
    assert created.status_code == 201
    body = created.json()
    assert body["id"] == "fakepl1"
    assert body["items"]["total"] == 0
    assert body["snapshot_id"] == "snapshot-1"

    uris = _uris(served.fake, 150)
    first = served.client.post("/v1/playlists/fakepl1/items", json={"uris": uris[:100]})
    second = served.client.post("/v1/playlists/fakepl1/items", json={"uris": uris[100:]})
    assert first.status_code == 202 and second.status_code == 202
    assert served.fake.track_ids("fakepl1") == [uri.split(":")[-1] for uri in uris]
    assert served.client.get("/v1/playlists/fakepl1").json()["items"]["total"] == 150
    posted = [
        request
        for request in served.fake.requests
        if request["method"] == "POST" and request["path"].endswith("/fakepl1/items")
    ]
    assert [len(request["json"]["uris"]) for request in posted] == [100, 50]
    assert [request["json"]["uris"][0] for request in posted] == [uris[0], uris[100]]

    created_second = served.client.post("/v1/me/playlists", json={"name": "Second"}).json()
    assert created_second["id"] == "fakepl2"


def test_add_items_rejects_batches_over_100_and_unknown_uris(serve) -> None:
    served = serve(SpotifyFake())
    playlist_id = served.client.post("/v1/me/playlists", json={"name": "Chunk"}).json()["id"]
    too_many = served.client.post(
        f"/v1/playlists/{playlist_id}/items", json={"uris": _uris(served.fake, 101)}
    )
    assert too_many.status_code == 400
    assert too_many.json() == {"error": {"status": 400, "message": "Invalid limit"}}

    unknown = served.client.post(
        f"/v1/playlists/{playlist_id}/items", json={"uris": ["spotify:track:trk-NOPE"]}
    )
    assert unknown.status_code == 400


def test_add_items_honours_position(serve) -> None:
    served = serve(SpotifyFake())
    playlist_id = served.client.post("/v1/me/playlists", json={"name": "Ordered"}).json()["id"]
    first = _uris(served.fake, 3)
    served.client.post(f"/v1/playlists/{playlist_id}/items", json={"uris": first})
    served.client.post(
        f"/v1/playlists/{playlist_id}/items",
        json={"uris": ["spotify:track:trk-DEMO00000009"], "position": 1},
    )
    assert served.fake.track_ids(playlist_id) == [
        "trk-DEMO00000001",
        "trk-DEMO00000009",
        "trk-DEMO00000002",
        "trk-DEMO00000003",
    ]


def test_user_scoped_playlist_creation_is_404_in_modern_only(serve) -> None:
    modern = serve(SpotifyFake())
    created = modern.client.post("/v1/users/demo-user/playlists", json={"name": "Legacy Call"})
    assert created.status_code == 404
    assert created.json()["error"]["status"] == 404

    legacy = serve(SpotifyFake(profile="legacy"))
    assert legacy.client.post("/v1/users/demo-user/playlists", json={"name": "Legacy Call"}).status_code == 201


# --------------------------------------------------------------------------- #
# Library endpoints
# --------------------------------------------------------------------------- #
def test_saved_tracks_paging(serve) -> None:
    served = serve(SpotifyFake())
    page = served.client.get("/v1/me/tracks").json()
    assert page["total"] == 120
    assert set(page["items"][0]) == {"added_at", "track"}
    assert set(page["items"][0]["track"]) == TRACK_KEYS


def test_recently_played_descends_and_carries_cursors(serve) -> None:
    served = serve(SpotifyFake())
    payload = served.client.get("/v1/me/player/recently-played").json()
    stamps = [item["played_at"] for item in payload["items"]]
    assert stamps == sorted(stamps, reverse=True)
    assert stamps[0] == "2026-01-02T03:04:05.000Z"
    assert payload["cursors"]["before"] == stamps[0]
    assert payload["cursors"]["after"] == stamps[-1]
    assert payload["next"] is None
    assert all(item["context"] is None for item in payload["items"])


def test_top_tracks_validates_time_range(serve) -> None:
    served = serve(SpotifyFake())
    ok = served.client.get("/v1/me/top/tracks", params={"time_range": "short_term"}).json()
    popularity = [item.get("popularity", 0) for item in ok["items"]]
    assert popularity == sorted(popularity, reverse=True)
    assert served.client.get("/v1/me/top/tracks", params={"time_range": "forever"}).status_code == 400


# --------------------------------------------------------------------------- #
# Accounts service
# --------------------------------------------------------------------------- #
def test_authorization_code_exchange_with_pkce(serve) -> None:
    served = serve(SpotifyFake(), headers=None)
    verifier, challenge = token_verifier()
    served.fake.register_code("code-1", code_challenge=challenge, redirect_uri="http://127.0.0.1:9/cb")

    response = served.client.post(
        "/api/token",
        data={
            "grant_type": "authorization_code",
            "code": "code-1",
            "code_verifier": verifier,
            "client_id": "demo-client",
            "redirect_uri": "http://127.0.0.1:9/cb",
        },
    )
    assert response.status_code == 200
    token = response.json()
    assert token["token_type"] == "Bearer"
    assert token["expires_in"] == 3600
    assert token["refresh_token"]
    assert "user-read-private" in token["scope"]

    # The issued access token is accepted by the API side of the same fake.
    assert served.client.get("/v1/me", headers={"Authorization": f"Bearer {token['access_token']}"}).status_code == 200

    reused = served.client.post(
        "/api/token",
        data={
            "grant_type": "authorization_code",
            "code": "code-1",
            "code_verifier": verifier,
            "client_id": "demo-client",
            "redirect_uri": "http://127.0.0.1:9/cb",
        },
    )
    assert reused.status_code == 400
    assert reused.json()["error"] == "invalid_grant"


def test_authorization_code_failures(serve) -> None:
    served = serve(SpotifyFake(), headers=None)
    verifier, challenge = token_verifier()
    served.fake.register_code("code-2", code_challenge=challenge, redirect_uri="http://127.0.0.1:9/cb")
    served.fake.register_code("code-3", expired=True)

    def exchange(**overrides: str) -> "object":
        data = {
            "grant_type": "authorization_code",
            "code": "code-2",
            "code_verifier": verifier,
            "client_id": "demo-client",
            "redirect_uri": "http://127.0.0.1:9/cb",
        }
        data.update(overrides)
        return served.client.post("/api/token", data=data)

    assert exchange(code_verifier="wrong").json()["error"] == "invalid_grant"
    assert exchange(redirect_uri="http://127.0.0.1:9/other").json()["error"] == "invalid_grant"
    assert exchange(code="code-3").json()["error"] == "invalid_grant"
    assert exchange(code="missing").status_code == 400


def test_refresh_grant_and_optional_rotation(serve) -> None:
    served = serve(SpotifyFake(), headers=None)
    refresh = served.fake.issue_refresh_token("refresh-abc")
    response = served.client.post("/api/token", data={"grant_type": "refresh_token", "refresh_token": refresh})
    assert response.status_code == 200
    assert "refresh_token" not in response.json()  # not rotated by default
    assert served.fake.refresh_calls == 1

    rotating = serve(SpotifyFake(rotate_refresh_token=True), headers=None)
    original = rotating.fake.issue_refresh_token("refresh-xyz")
    rotated = rotating.client.post(
        "/api/token", data={"grant_type": "refresh_token", "refresh_token": original}
    ).json()
    assert rotated["refresh_token"] and rotated["refresh_token"] != original

    rotating.fake.revoke_refresh_token(rotated["refresh_token"])
    denied = rotating.client.post(
        "/api/token", data={"grant_type": "refresh_token", "refresh_token": rotated["refresh_token"]}
    )
    assert denied.status_code == 400 and denied.json()["error"] == "invalid_grant"


def test_unsupported_grant_and_invalid_client(serve) -> None:
    served = serve(SpotifyFake(), headers=None)
    unsupported = served.client.post("/api/token", data={"grant_type": "password"})
    assert unsupported.status_code == 400
    assert unsupported.json()["error"] == "unsupported_grant_type"

    strict = serve(SpotifyFake(client_ids={"allowed-client"}), headers=None)
    rejected = strict.client.post(
        "/api/token", data={"grant_type": "refresh_token", "refresh_token": "x", "client_id": "other"}
    )
    assert rejected.status_code == 400
    assert rejected.json()["error"] == "invalid_client"


def test_token_endpoint_faults_are_injectable(serve) -> None:
    served = serve(SpotifyFake(), headers=None)
    served.fake.inject(path_prefix="/api/token", status=500, times=1)
    served.fake.inject(
        path_prefix="/api/token",
        status=401,
        body=json.dumps({"error": "server_error"}).encode(),
        times=1,
    )
    first = served.client.post("/api/token", data={"grant_type": "refresh_token"})
    assert first.status_code == 500
    second = served.client.post("/api/token", data={"grant_type": "refresh_token"})
    assert second.status_code == 401
    assert second.headers.get("www-authenticate") is None
    assert served.client.post("/api/token", data={"grant_type": "refresh_token"}).status_code == 400


def test_expired_access_token_forces_exactly_one_refresh(serve) -> None:
    served = serve(SpotifyFake(), headers=None)
    access = served.fake.issue_access_token("access-1")
    refresh = served.fake.issue_refresh_token("refresh-1")
    headers = {"Authorization": f"Bearer {access}"}
    assert served.client.get("/v1/me", headers=headers).status_code == 200

    served.fake.expire_token(access)
    assert served.client.get("/v1/me", headers=headers).status_code == 401

    new_access = served.client.post(
        "/api/token", data={"grant_type": "refresh_token", "refresh_token": refresh}
    ).json()["access_token"]
    assert served.client.get("/v1/me", headers={"Authorization": f"Bearer {new_access}"}).status_code == 200
    assert served.fake.refresh_calls == 1


# --------------------------------------------------------------------------- #
# Fault injection + request log
# --------------------------------------------------------------------------- #
def test_rate_limit_fault_with_retry_after_then_success(serve) -> None:
    served = serve(SpotifyFake())
    served.fake.inject(path_prefix="/v1/playlists", status=429, headers={"Retry-After": "0"}, times=2)
    first = served.client.get("/v1/playlists/pl-owned/items")
    assert first.status_code == 429
    assert first.headers["retry-after"] == "0"
    assert served.client.get("/v1/playlists/pl-owned/items").status_code == 429
    assert served.client.get("/v1/playlists/pl-owned/items").status_code == 200


def test_malformed_json_and_latency_faults(serve) -> None:
    served = serve(SpotifyFake())
    served.fake.inject(path_prefix="/v1/me/playlists", body=b"{not json", times=1)
    broken = served.client.get("/v1/me/playlists")
    assert broken.status_code == 200
    assert broken.content == b"{not json"

    served.fake.inject(path_prefix="/v1/tracks", delay=0.05, times=1)
    began = time.perf_counter()
    assert served.client.get("/v1/tracks/trk-DEMO00000001").status_code == 200
    assert time.perf_counter() - began >= 0.04


def test_request_log_records_paths_queries_and_bodies(serve) -> None:
    served = serve(SpotifyFake())
    served.client.get("/v1/search", params={"q": "copper", "type": "track", "limit": 8})
    served.client.post("/v1/me/playlists", json={"name": "Logged"})

    search = served.fake.requests[0]
    assert search["method"] == "GET"
    assert search["path"] == "/v1/search"
    assert search["query"] == {"q": "copper", "type": "track", "limit": "8"}
    assert int(search["query"]["limit"]) <= 10
    assert served.fake.requests[1]["json"] == {"name": "Logged"}


def test_unknown_path_is_404_json(serve) -> None:
    served = serve(SpotifyFake())
    response = served.client.get("/v1/albums/alb-slow-transit")
    assert response.status_code == 404
    assert response.json() == {"error": {"status": 404, "message": "Resource not found"}}
    assert response.headers["content-type"].startswith("application/json")


def test_profiles_are_mutually_exclusive_but_share_state_model(serve) -> None:
    for profile in (MODERN, "legacy"):
        served = serve(SpotifyFake(profile=profile))
        assert served.fake.profile == profile
        assert served.fake.library_ids[0] == "pl-owned"
    with pytest.raises(ValueError):
        SpotifyFake(profile="2027")
