"""Integration tests: SpotifyProvider against the HTTP-level Spotify fake.

These exercise the real httpx client, real paging, real auth refresh — the parts that
unit tests with a mocked transport cannot prove.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:  # allow `tests.fakes` imports without packaging tests/
    sys.path.insert(0, str(ROOT))

import time

import pytest

from musicbridge import auth, config
from musicbridge.matching import resolve
from musicbridge.models import PlaylistRef, Track
from musicbridge.providers.base import NotAuthenticated, ProviderError
from musicbridge.providers.spotify import SpotifyProvider

from tests.fakes.server import FakeServer, spotify_api_base
from tests.fakes.spotify_fake import SpotifyFake


def wire(monkeypatch, fake: SpotifyFake) -> dict[str, str]:
    monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_API_BASE", spotify_api_base(fake))
    monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE", fake.base_url)
    return {
        "MUSICBRIDGE_SPOTIFY_API_BASE": spotify_api_base(fake),
        "MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE": fake.base_url,
    }


def store_token(fake: SpotifyFake, *, ttl: int = 3600) -> tuple[str, str]:
    access = fake.issue_access_token()
    refresh = fake.issue_refresh_token()
    config.write_private_json(
        auth.spotify_token_path(),
        {
            "access_token": access,
            "refresh_token": refresh,
            "expires_in": ttl,
            "obtained_at": int(time.time()),
            "token_type": "Bearer",
            "scope": " ".join(config.SPOTIFY_SCOPES),
        },
    )
    return access, refresh


@pytest.fixture
def fake():
    instance = SpotifyFake()
    with FakeServer(instance):
        yield instance


@pytest.fixture
def provider(fake, monkeypatch):
    wire(monkeypatch, fake)
    store_token(fake)
    provider = SpotifyProvider.from_config(config.Config(spotify_client_id="test-client"))
    yield provider
    provider.close()


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #
def test_list_playlists_maps_modern_fields(provider, fake):
    refs = {ref.name: ref for ref in provider.list_playlists()}
    assert refs["Shoegaze Starter"].track_count == 4
    assert refs["Long Haul"].track_count == 250
    # The 2026 API removes playlist contents for playlists you do not own, and the
    # client must still list them (as metadata).
    assert refs["Borrowed Mix"].owner != refs["Shoegaze Starter"].owner


def test_get_playlist_preserves_order_and_filters_edges(provider):
    playlist = provider.get_playlist("Shoegaze")
    assert [track.title for track in playlist.tracks] == [
        "Copper Lantern",
        # The fake models the Spotify edition of each track, as the real catalog does.
        "Glass Corridor (Remastered 2019)",
        "Hazel Static",
        "Ninth Street Bloom",
    ]
    assert playlist.tracks[0].isrc
    assert playlist.tracks[0].duration_ms == pytest.approx(244_000, abs=1000)


def test_paging_reads_a_250_track_playlist(provider):
    playlist = provider.get_playlist(PlaylistRef(name="Long Haul", provider="spotify", provider_id="pl-long"))
    assert len(playlist.tracks) == 250


def test_edge_rows_are_skipped(provider):
    playlist = provider.get_playlist(PlaylistRef(name="Edge Cases", provider="spotify", provider_id="pl-edges"))
    assert [track.title for track in playlist.tracks] == ["Copper Lantern", "Undertow Cathedral"]


def test_unowned_playlist_raises_actionable_error(provider):
    # 2026 contract: contents are 403 for playlists you don't own or collaborate on,
    # while metadata (GET /playlists/{id}) still succeeds.
    with pytest.raises(ProviderError, match="own or collaborate"):
        provider.get_playlist(PlaylistRef(name="Borrowed Mix", provider="spotify", provider_id="pl-unowned"))


def test_whitespace_names_are_tolerated(provider):
    refs = {ref.provider_id: ref for ref in provider.list_playlists()}
    assert refs["pl-empty-name"].name == "(untitled)"
    assert refs["pl-null-name"].name == "(untitled)"


def test_whoami_without_product_field(provider):
    me = provider.whoami()
    assert me["account"]
    assert me["product"] is None  # GET /me dropped `product` in 2026


def test_saved_tracks_and_recent_plays_paginate(provider):
    assert len(provider.liked_tracks()) == 120
    plays = provider.recent_plays(limit=50)
    assert len(plays) == 50
    assert all(event.played_at.tzinfo is not None for event in plays)


def test_top_tracks(provider):
    assert len(provider.top_tracks(limit=10)) <= 10


# --------------------------------------------------------------------------- #
# Writes
# --------------------------------------------------------------------------- #
def test_create_playlist_writes_in_order_and_chunks(provider, fake):
    catalog = fake.catalog
    ids = [catalog[index % len(catalog)].spotify_id for index in range(150)]
    tracks = [Track(title=f"T{index}", artists=("A",), provider="spotify", provider_id=track_id) for index, track_id in enumerate(ids)]

    created = provider.create_playlist("Chunked", tracks)
    written = fake.track_ids(created.ref.provider_id)
    assert written == ids, "order must be preserved exactly as appended"

    appends = [
        request
        for request in fake.requests
        if request["method"] == "POST" and request["path"].endswith("/items")
    ]
    assert [len(request["json"]["uris"]) for request in appends] == [100, 50]
    assert all(request["path"] == f"/v1/playlists/{created.ref.provider_id}/items" for request in appends)


def test_create_playlist_never_calls_removed_users_endpoint(provider, fake):
    provider.create_playlist("Solo", [Track(title="T", artists=("A",), provider="spotify", provider_id=fake.catalog[0].spotify_id)])
    assert not any(request["path"].startswith("/v1/users/") for request in fake.requests)


# --------------------------------------------------------------------------- #
# Contract edge cases
# --------------------------------------------------------------------------- #
def test_legacy_profile_falls_back_to_tracks_endpoint(monkeypatch):
    legacy = SpotifyFake(profile="legacy")
    with FakeServer(legacy):
        wire(monkeypatch, legacy)
        store_token(legacy)
        provider = SpotifyProvider.from_config(config.Config(spotify_client_id="test-client"))
        playlist = provider.get_playlist(PlaylistRef(name="Shoegaze Starter", provider="spotify", provider_id="pl-owned"))
        assert len(playlist.tracks) == 4
        paths = [request["path"] for request in legacy.requests]
        assert "/v1/playlists/pl-owned/items" in paths  # modern attempt
        assert "/v1/playlists/pl-owned/tracks" in paths  # legacy fallback
        provider.close()


def test_search_limit_is_clamped_for_the_2026_api(provider, fake):
    provider.search(Track(title="Copper Lantern", artists=("Marlowe Vane",)), limit=25)
    search_requests = [request for request in fake.requests if request["path"] == "/v1/search"]
    assert search_requests
    assert all(int(request["query"]["limit"]) <= 10 for request in search_requests)


def test_missing_isrc_still_matches(monkeypatch):
    no_isrc = SpotifyFake(omit_isrc=True)
    with FakeServer(no_isrc):
        wire(monkeypatch, no_isrc)
        store_token(no_isrc)
        provider = SpotifyProvider.from_config(config.Config(spotify_client_id="test-client"))
        source = Track(title="Glass Corridor", artists=("Marlowe Vane",), duration_ms=271_000)
        match = resolve(source, provider.search(source, limit=5))
        assert match.matched and match.target is not None
        assert match.target.isrc is None
        assert match.score > 0.8
        provider.close()


def test_expired_access_token_refreshes_once(provider, fake):
    fake.expire_token(provider._token["access_token"])
    me = provider.whoami()
    assert me["account"]
    assert fake.refresh_calls == 1


def test_revoked_refresh_token_asks_for_reconnect(provider, fake):
    fake.expire_token(provider._token["access_token"])
    fake.revoke_refresh_token(provider._token["refresh_token"])
    with pytest.raises(NotAuthenticated, match="auth spotify"):
        provider.whoami()


def test_rate_limit_is_retried(provider, fake):
    fake.inject(path_prefix="/v1/me/playlists", status=429, headers={"Retry-After": "0"}, times=1)
    refs = provider.list_playlists()
    assert refs


def test_forbidden_explains_scopes(provider, fake):
    fake.inject(path_prefix="/v1/me/playlists", status=403, times=1)
    with pytest.raises(ProviderError, match="scope"):
        provider.list_playlists()


def test_server_error_surfaces_status(provider, fake):
    from musicbridge.providers.base import ProviderHTTPError

    fake.inject(path_prefix="/v1/me/playlists", status=500, times=1)
    with pytest.raises(ProviderHTTPError) as error:
        provider.list_playlists()
    assert error.value.status == 500


def test_malformed_json_is_a_clean_error(provider, fake):
    fake.inject(path_prefix="/v1/me/playlists", body=b"{not json", times=1)
    with pytest.raises(Exception) as error:  # noqa: BLE001 - must not hang or crash the process
        provider.list_playlists()
    assert "JSON" in str(error.value) or "json" in str(error.value).lower()
