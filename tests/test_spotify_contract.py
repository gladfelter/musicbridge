"""Unit-level checks of the Spotify wire contract, without a server.

The HTTP-level fakes in ``tests/fakes`` prove the whole flow; these tests pin the
individual decisions that are easy to regress: which endpoint is used, how rows are
unwrapped across API vintages, and how limits are clamped.
"""

from __future__ import annotations

import json

import httpx
import pytest

from musicbridge.config import Config
from musicbridge.providers.spotify import SpotifyProvider, _item_payload, _paging_total, _track_uri
from musicbridge.models import Track


def track_obj(track_id: str, name: str, **overrides) -> dict:
    payload = {
        "id": track_id,
        "name": name,
        "type": "track",
        "uri": f"spotify:track:{track_id}",
        "duration_ms": 240000,
        "artists": [{"id": "a1", "name": "Marlowe Vane", "type": "artist"}],
        "album": {"id": "al1", "name": "Slow Transit", "type": "album"},
        "external_ids": {"isrc": "DEMO00000001"},
        "external_urls": {"spotify": f"https://open.spotify.com/track/{track_id}"},
        "is_local": False,
    }
    payload.update(overrides)
    return payload


def make_provider(routes: dict[tuple[str, str], object], *, token: dict | None = None):
    """routes maps (method, path) -> callable(request) or (status, payload)."""
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        key = (request.method, request.url.path)
        route = routes.get(key)
        if route is None:
            return httpx.Response(404, json={"error": {"status": 404, "message": "Resource not found"}})
        if callable(route):
            return route(request)
        status, payload = route
        return httpx.Response(status, json=payload)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    provider = SpotifyProvider(
        Config(spotify_client_id="cid"),
        token=token or {"access_token": "tok", "obtained_at": 9_999_999_999, "expires_in": 3600},
        http=client,
        api_base="https://fake.test/v1",
    )
    return provider, calls


def paging(path: str, rows: list[dict], *, total: int | None = None, limit: int = 100, offset: int = 0):
    return {
        "href": f"https://fake.test{path}?offset={offset}&limit={limit}",
        "items": rows,
        "limit": limit,
        "offset": offset,
        "next": None,
        "previous": None,
        "total": total if total is not None else len(rows),
    }


def test_item_payload_unwraps_both_vintages():
    modern = {"added_at": "2026-01-01T00:00:00Z", "is_local": False, "item": track_obj("t1", "Modern")}
    legacy = {"added_at": "2020-01-01T00:00:00Z", "is_local": False, "track": track_obj("t2", "Legacy")}
    assert _item_payload(modern)["name"] == "Modern"
    assert _item_payload(legacy)["name"] == "Legacy"
    assert _item_payload({"item": None}) is None
    assert _item_payload({"track": None}) is None
    assert _item_payload({}) is None


def test_item_payload_rejects_local_files_and_episodes():
    local = {"is_local": True, "item": track_obj("t3", "Local", is_local=True, id=None)}
    episode = {"item": {"id": "e1", "name": "Ep", "type": "episode"}}
    assert _item_payload(local) is None
    assert _item_payload(episode) is None


def test_paging_total_handles_both_containers_and_none():
    assert _paging_total({"total": 7}) == 7
    assert _paging_total(None) is None
    assert _paging_total({"total": "9"}) is None  # non-numeric is treated as unknown


def test_modern_playlist_read_by_ref():
    from musicbridge.models import PlaylistRef

    rows = [
        {"added_at": "x", "is_local": False, "item": track_obj("t1", "One")},
        {"added_at": "x", "is_local": False, "item": None},
        {"added_at": "x", "is_local": True, "item": track_obj("t2", "Local", is_local=True)},
        {"added_at": "x", "is_local": False, "item": {"id": "e1", "name": "Ep", "type": "episode"}},
        {"added_at": "x", "is_local": False, "item": track_obj("t3", "Two")},
    ]
    provider, calls = make_provider(
        {
            ("GET", "/v1/playlists/p1"): (200, {"id": "p1", "name": "List", "items": {"total": 5}}),
            ("GET", "/v1/playlists/p1/items"): (200, paging("/v1/playlists/p1/items", rows)),
        }
    )
    playlist = provider.get_playlist(PlaylistRef(name="List", provider="spotify", provider_id="p1"))
    assert [track.title for track in playlist.tracks] == ["One", "Two"]
    assert any(call.url.path == "/v1/playlists/p1/items" for call in calls)


def test_legacy_playlist_falls_back_to_tracks_endpoint():
    from musicbridge.models import PlaylistRef

    rows = [{"added_at": "x", "is_local": False, "track": track_obj("t1", "One")}]
    provider, calls = make_provider(
        {
            ("GET", "/v1/playlists/p1"): (200, {"id": "p1", "name": "List", "tracks": {"total": 1}}),
            ("GET", "/v1/playlists/p1/tracks"): (200, paging("/v1/playlists/p1/tracks", rows)),
        }
    )
    playlist = provider.get_playlist(PlaylistRef(name="List", provider="spotify", provider_id="p1"))
    assert [track.title for track in playlist.tracks] == ["One"]
    assert [call.url.path for call in calls] == ["/v1/playlists/p1", "/v1/playlists/p1/items", "/v1/playlists/p1/tracks"]


def test_unowned_playlist_error_is_actionable():
    from musicbridge.models import PlaylistRef
    from musicbridge.providers.base import ProviderError

    provider, _ = make_provider(
        {("GET", "/v1/playlists/p1"): (200, {"id": "p1", "name": "Friend's List"})}
    )
    with pytest.raises(ProviderError, match="own or collaborate"):
        provider.get_playlist(PlaylistRef(name="Friend's List", provider="spotify", provider_id="p1"))


def test_search_limit_is_clamped_to_ten():
    provider, calls = make_provider(
        {
            ("GET", "/v1/search"): (
                200,
                {"tracks": paging("/v1/search", [track_obj("t1", "One")], limit=10)},
            )
        }
    )
    provider.search(Track(title="One", artists=("Marlowe Vane",)), limit=50)
    limits = {int(call.url.params["limit"]) for call in calls}
    assert limits == {10}


def test_list_playlists_reads_items_total_in_modern_shape():
    rows = [
        {
            "id": "p1",
            "name": "Modern",
            "owner": {"id": "me"},
            "public": False,
            "items": {"total": 12},
            "external_urls": {"spotify": "https://open.spotify.com/playlist/p1"},
        },
        {"id": "p2", "name": "Followed", "owner": {"id": "friend"}, "items": {"total": 3}},
    ]
    provider, _ = make_provider(
        {("GET", "/v1/me/playlists"): (200, paging("/v1/me/playlists", rows, limit=50))}
    )
    refs = provider.list_playlists()
    assert [ref.track_count for ref in refs] == [12, 3]


def test_create_playlist_posts_to_me_and_appends_in_chunks_of_100():
    uris = []

    def create(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            201,
            json={
                "id": "new",
                "name": "Copy",
                "external_urls": {"spotify": "https://open.spotify.com/playlist/new"},
                "items": {"total": 0},
            },
        )

    def append(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        assert request.url.path == "/v1/playlists/new/items"
        uris.extend(payload["uris"])
        return httpx.Response(202, json={"snapshot_id": "s1"})

    provider, calls = make_provider(
        {
            ("GET", "/v1/me"): (200, {"id": "me", "display_name": "Me"}),
            ("POST", "/v1/me/playlists"): create,
            ("POST", "/v1/playlists/new/items"): append,
        }
    )
    tracks = [
        Track(title=f"T{i}", artists=("A",), provider="spotify", provider_id=f"id{i}") for i in range(150)
    ]
    created = provider.create_playlist("Copy", tracks)
    assert created.ref.provider_id == "new"
    assert len(uris) == 150
    assert uris == [f"spotify:track:id{i}" for i in range(150)]
    batches = [call for call in calls if call.method == "POST" and call.url.path.endswith("/items")]
    assert len(batches) == 2
    assert [len(json.loads(call.content)["uris"]) for call in batches] == [100, 50]

    # No removed /users/{id}/playlists call was attempted.
    assert not any(call.url.path.startswith("/v1/users/") for call in calls)


def test_expired_token_triggers_one_refresh():
    from musicbridge.config import spotify_accounts_base

    refresh_calls = []

    def token_route(request: httpx.Request) -> httpx.Response:
        refresh_calls.append(request)
        return httpx.Response(200, json={"access_token": "fresh", "expires_in": 3600})

    provider, calls = make_provider(
        {
            ("GET", "/v1/me"): lambda request: httpx.Response(
                200 if request.headers["authorization"] == "Bearer fresh" else 401, json={"id": "me"}
            ),
        },
        token={"access_token": "stale", "refresh_token": "r1", "obtained_at": 0, "expires_in": 3600},
    )
    # Route the refresh through the same mock transport.
    provider._http = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: token_route(request)
            if request.url.path.endswith("/api/token")
            else httpx.Response(200 if request.headers["authorization"] == "Bearer fresh" else 401, json={"id": "me"})
        )
    )
    me = provider.whoami()
    assert me["id"] == "me"
    assert len(refresh_calls) == 1
    assert refresh_calls[0].url.host == httpx.URL(spotify_accounts_base()).host


def test_retry_after_is_honoured():
    attempts = {"count": 0}

    def flaky(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(429, headers={"Retry-After": "0"}, json={"error": {"status": 429}})
        return httpx.Response(200, json=paging("/v1/me/playlists", []))

    provider, _ = make_provider({("GET", "/v1/me/playlists"): flaky})
    assert provider.list_playlists() == []
    assert attempts["count"] == 2


def test_forbidden_error_mentions_scopes():
    from musicbridge.providers.base import ProviderError

    provider, _ = make_provider({("GET", "/v1/me/playlists"): (403, {"error": {"status": 403, "message": "Forbidden"}})})
    with pytest.raises(ProviderError, match="scope"):
        provider.list_playlists()


def test_whoami_works_without_product_field():
    provider, _ = make_provider({("GET", "/v1/me"): (200, {"id": "me", "display_name": "Me"})})
    me = provider.whoami()
    assert me["account"] == "Me"
    assert me["product"] is None


def test_track_uri_accepts_ids_and_uris():
    assert _track_uri(Track(title="X", artists=("A",), provider="spotify", provider_id="abc")) == "spotify:track:abc"
    assert (
        _track_uri(Track(title="X", artists=("A",), provider="spotify", provider_id="spotify:track:abc"))
        == "spotify:track:abc"
    )


def test_playlist_contents_403_names_the_ownership_rule():
    from musicbridge.models import PlaylistRef
    from musicbridge.providers.base import ProviderError

    provider, _ = make_provider(
        {
            ("GET", "/v1/playlists/p1"): (200, {"id": "p1", "name": "Borrowed"}),
            ("GET", "/v1/playlists/p1/items"): (403, {"error": {"status": 403, "message": "Forbidden"}}),
        }
    )
    with pytest.raises(ProviderError, match="own or collaborate"):
        provider.get_playlist(PlaylistRef(name="Borrowed", provider="spotify", provider_id="p1"))


def test_malformed_json_becomes_provider_error():
    from musicbridge.providers.base import ProviderHTTPError

    provider, _ = make_provider({("GET", "/v1/me/playlists"): (200, {})})
    provider._http = httpx.Client(
        transport=httpx.MockTransport(lambda request: httpx.Response(200, content=b"{nope"))
    )
    with pytest.raises(ProviderHTTPError, match="non-JSON"):
        provider.list_playlists()
