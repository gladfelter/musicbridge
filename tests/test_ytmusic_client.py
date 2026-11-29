"""Regression tests for how the YT Music provider constructs and drives ytmusicapi.

These are cheap because `YTMusic.__init__` performs no network I/O: it only builds a
refreshing token object. That means a wrong keyword name (e.g. `token=` instead of
`auth=`) fails here instead of at the first real API call.
"""

from __future__ import annotations

import json

import pytest

from musicbridge import config
from musicbridge.providers.ytmusic import YTMusicProvider, _as_int, _is_song, _played_at, _track


@pytest.fixture
def oauth_configured():
    cfg = config.Config(ytmusic_client_id="client-id", ytmusic_client_secret="client-secret")
    cfg.save()
    from musicbridge import auth

    auth.store_ytmusic_token(
        {
            "access_token": "access",
            "refresh_token": "refresh",
            "scope": "https://www.googleapis.com/auth/youtube",
            "token_type": "Bearer",
            "expires_in": 3600,
        },
        "client-id",
    )
    return cfg


def test_provider_builds_an_oauth_client(oauth_configured):
    from ytmusicapi import YTMusic

    provider = YTMusicProvider(oauth_configured)
    client = provider.client
    assert isinstance(client, YTMusic)
    assert provider.is_authenticated() is True
    assert provider._auth_kind == "oauth"


def test_provider_reports_missing_secret(oauth_configured, monkeypatch):
    oauth_configured.ytmusic_client_secret = None
    oauth_configured.save()
    provider = YTMusicProvider(oauth_configured)
    from musicbridge.providers.base import NotAuthenticated

    with pytest.raises(NotAuthenticated, match="client id/secret"):
        _ = provider.client


def test_unauthenticated_provider_is_detected():
    provider = YTMusicProvider(config.Config())
    assert provider.is_authenticated() is False
    from musicbridge.providers.base import NotAuthenticated

    with pytest.raises(NotAuthenticated):
        provider.list_playlists()


def test_track_mapping_tolerates_odd_payloads():
    track = _track(
        {
            "videoId": "v1",
            "title": "Copper Lantern",
            "artists": [{"name": "Marlowe Vane", "id": "UC1"}],
            "album": {"name": "Slow Transit", "id": "MPRE1"},
            "duration_seconds": 244,
        }
    )
    assert track is not None
    assert track.artists == ("Marlowe Vane",)
    assert track.album == "Slow Transit"
    assert track.duration_ms == 244000

    assert _track({"videoId": "v2", "title": "X", "artists": None, "album": None}) is not None
    assert _track({"videoId": "v3", "title": "Y", "artist": "Single Artist"}) is not None
    assert _track({"videoId": "v4", "title": "Z"}).duration_ms is None
    assert _track({"videoId": None, "title": "Unavailable"}) is not None
    assert _track({}) is None


def test_count_coercion():
    assert _as_int("4") == 4
    assert _as_int(4) == 4
    assert _as_int(None) is None
    assert _as_int("") is None
    assert _as_int("n/a") is None


def test_song_filter_drops_ugc_and_podcasts_keeps_uploads():
    assert _is_song({"videoType": "MUSIC_VIDEO_TYPE_ATV"})
    assert _is_song({"videoType": "MUSIC_VIDEO_TYPE_OMV"})
    assert _is_song({"videoType": "MUSIC_VIDEO_TYPE_PRIVATELY_OWNED_TRACK"})
    assert _is_song({})
    assert not _is_song({"videoType": "MUSIC_VIDEO_TYPE_UGC"})
    assert not _is_song({"videoType": "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"})


def test_played_at_labels():
    from datetime import datetime, timezone

    assert _played_at("Today") is not None
    assert _played_at("Yesterday") is not None
    assert _played_at("3 days ago") is not None
    assert _played_at("Jun 3, 2025") == datetime(2025, 6, 3, tzinfo=timezone.utc)
    assert _played_at("") is None
    assert _played_at("sometime last year") is None


def test_stored_token_is_recognised_by_ytmusicapi(oauth_configured):
    """The on-disk token must satisfy ytmusicapi's Token contract exactly."""
    from ytmusicapi.auth.auth_parse import determine_auth_type
    from ytmusicapi.auth.oauth.token import Token
    from ytmusicapi.auth.types import AuthType

    path = config.credential_path("ytmusic_oauth.json")
    payload = json.loads(path.read_text())
    assert set(Token.members()) <= set(payload)
    assert payload["expires_at"] > 0

    headers, parsed_path = __import__("ytmusicapi.auth.auth_parse", fromlist=["parse_auth_str"]).parse_auth_str(
        str(path)
    )
    assert parsed_path == path
    assert determine_auth_type(headers) in (AuthType.OAUTH_CUSTOM_CLIENT, AuthType.OAUTH_CUSTOM_FULL)


def test_refresh_token_is_cached_to_disk(oauth_configured):
    provider = YTMusicProvider(oauth_configured)
    client = provider.client
    assert str(client._token.local_cache) == str(config.credential_path("ytmusic_oauth.json"))
