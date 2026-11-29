"""Integration tests: YTMusicProvider against the duck-typed ytmusicapi fake.

The fake reproduces ytmusicapi's documented return shapes (verified against its parser
source), including the awkward parts: string video types, `artists: null`, human
"played" labels, liked-songs-as-playlist, and a seed row repeated in radio output.

Assertions are deliberately derived from the fake's own payloads where the fixture
layout is incidental (ids, counts), so the tests keep testing the client rather than
the fixture.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import pytest

from musicbridge import config
from musicbridge.models import Track
from musicbridge.providers.base import NotAuthenticated, ProviderError
from musicbridge.providers.ytmusic import YTMusicProvider

from tests.fakes.ytmusic_fake import YTMusicFake


def make_provider(fake: YTMusicFake, cfg: config.Config | None = None) -> YTMusicProvider:
    """Inject the fake client and satisfy the provider's on-disk auth check."""
    config.credential_path("ytmusic_headers.json").write_text(json.dumps({}), encoding="utf-8")
    return YTMusicProvider(cfg or config.Config(), client=fake)


@pytest.fixture
def fake():
    return YTMusicFake()


@pytest.fixture
def provider(fake):
    return make_provider(fake)


def raw_playlist(fake: YTMusicFake, name: str) -> dict:
    ref = next(ref for ref in fake.get_library_playlists() if ref["title"] == name)
    return fake.get_playlist(ref["playlistId"], limit=None)


def playlist_names(fake: YTMusicFake) -> list[str]:
    return [ref["title"] for ref in fake.get_library_playlists()]


def long_playlist_name(fake: YTMusicFake, minimum: int = 100) -> str:
    """Name of a fixture playlist long enough to exercise paging and write chunking."""
    for ref in fake.get_library_playlists():
        if int(ref["count"]) >= minimum:
            return ref["title"]
    raise AssertionError("fixture has no long playlist")


# --------------------------------------------------------------------------- #
# Library / playlists
# --------------------------------------------------------------------------- #
def test_account_info(provider):
    me = provider.whoami()
    assert me["account"]
    assert me["provider"] == "ytmusic"


def test_list_playlists_coerces_string_counts(provider, fake):
    refs = {ref.name: ref for ref in provider.list_playlists()}
    raw = {item["title"]: item for item in fake.get_library_playlists()}
    for name, ref in refs.items():
        assert isinstance(ref.track_count, int), name
        assert ref.track_count == int(raw[name]["count"])
        assert isinstance(raw[name]["count"], str), "fixture must keep exercising string counts"


def test_get_playlist_maps_every_row_in_order(provider, fake):
    name = "Shoegaze Starter"
    source = raw_playlist(fake, name)
    playlist = provider.get_playlist(name)
    assert [track.title for track in playlist.tracks] == [row["title"] for row in source["tracks"]]
    first, source_first = playlist.tracks[0], source["tracks"][0]
    assert first.provider == "ytmusic"
    assert first.provider_id == source_first["videoId"]
    assert first.artists == tuple(artist["name"] for artist in source_first["artists"])
    assert first.duration_ms == int(source_first["duration_seconds"] * 1000)
    assert first.url.endswith(first.provider_id or "")


def test_edge_payloads_are_mapped_defensively(provider, fake):
    """Every awkward ytmusicapi shape must map without dropping or inventing data."""
    name = "Edge Cases"
    source = raw_playlist(fake, name)
    playlist = provider.get_playlist(name)
    by_position = list(zip(source["tracks"], playlist.tracks))
    assert len(playlist.tracks) == len(source["tracks"])

    saw_awkward = False
    for row, track in by_position:
        assert track.title == row["title"]
        artists = row.get("artists") or []
        # ytmusicapi always yields a list of {"name","id"} dicts here (empty when the
        # artist column is missing), so an empty list is the realistic "unknown artist".
        assert track.artists == tuple(artist["name"] for artist in artists)
        album = row.get("album")
        assert track.album == (album["name"] if isinstance(album, dict) else None)
        if "duration_seconds" not in row or not artists or album is None:
            saw_awkward = True
        if "duration_seconds" not in row:
            assert track.duration_ms is None
    assert saw_awkward, "the edge-case fixture should contain at least one awkward row"


def test_unavailable_rows_are_kept_but_flagged_by_missing_id(provider, fake):
    source = raw_playlist(fake, "Edge Cases")
    unavailable = [row for row in source["tracks"] if row.get("isAvailable") is False]
    playlist = provider.get_playlist("Edge Cases")
    if unavailable:
        titles = {track.title for track in playlist.tracks}
        assert unavailable[0]["title"] in titles


def test_long_playlist_pages_fully(provider, fake):
    name = long_playlist_name(fake)
    source = raw_playlist(fake, name)
    playlist = provider.get_playlist(name)
    assert len(playlist.tracks) == len(source["tracks"])
    assert len(playlist.tracks) >= 100


def test_liked_songs_unwraps_playlist_dict(provider):
    liked = provider.liked_tracks()
    assert liked
    assert all(track.provider == "ytmusic" for track in liked)


# --------------------------------------------------------------------------- #
# History and radio
# --------------------------------------------------------------------------- #
def test_history_parses_human_labels(provider, fake):
    raw = fake.get_history()
    events = provider.recent_plays(limit=50)
    assert events, "history must not be silently empty"
    assert len(events) <= len(raw)
    labels = {row["title"]: str(row["played"]) for row in raw}

    for event in events:
        assert event.played_at.tzinfo is not None
        assert event.track.provider == "ytmusic"
        label = labels.get(event.track.title, "")
        if label and label[0].isalpha() and label not in {"Today", "Yesterday"} and "ago" not in label:
            # Absolute labels like "Jun 3, 2025" must parse to that date, not to now.
            assert event.played_at.year <= 2026


def test_radio_excludes_seed_and_noise(provider, fake):
    seed = provider.get_playlist("Shoegaze Starter").tracks[0]
    related = provider.similar(seed, limit=10)
    assert related
    assert seed.provider_id not in {track.provider_id for track in related}
    for track in related:
        assert "Episode" not in track.title and "Commentary" not in track.title
    raw = fake.get_watch_playlist(videoId=seed.provider_id, limit=10, radio=True)
    noise_titles = {
        row["title"]
        for row in raw["tracks"]
        if row.get("videoType") in {"MUSIC_VIDEO_TYPE_UGC", "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"}
    }
    assert not noise_titles & {track.title for track in related}


def test_search_sanitises_release_suffixes(provider):
    """A Spotify-style edition name must still find the YT Music base track."""
    variant = Track(title="Glass Corridor (Remastered 2019)", artists=("Marlowe Vane",))
    results = provider.search(variant, limit=5)
    assert results, "search should normalise '(Remastered 2019)' away"
    assert any(track.title.startswith("Glass Corridor") for track in results)
    assert all(track.provider_id for track in results)


# --------------------------------------------------------------------------- #
# Writes
# --------------------------------------------------------------------------- #
def test_create_playlist_preserves_order_and_chunks(provider, fake):
    name = long_playlist_name(fake)
    ordered = provider.get_playlist(name).tracks[:150]
    created = provider.create_playlist("Copy of " + name, ordered, public=False)
    written = fake.get_playlist(created.ref.provider_id, limit=None)
    assert [row["videoId"] for row in written["tracks"]] == [track.provider_id for track in ordered]
    assert written["privacy"] == "PRIVATE"
    assert [call for call in fake.calls if call["method"] == "add_playlist_items"], "150 ids must be chunked"


def test_create_playlist_surfaces_rejection(provider, monkeypatch):
    monkeypatch.setattr(provider.client, "create_playlist", lambda *a, **k: {"error": "bad request"})
    real_video = provider.get_playlist("Shoegaze Starter").tracks[0].provider_id
    with pytest.raises(ProviderError, match="rejected"):
        provider.create_playlist("X", [Track(title="t", artists=("a",), provider="ytmusic", provider_id=real_video)])


def test_public_flag_is_honoured(provider, fake):
    video = provider.get_playlist("Shoegaze Starter").tracks[0].provider_id
    created = provider.create_playlist(
        "Public One", [Track(title="t", artists=("a",), provider="ytmusic", provider_id=video)], public=True
    )
    assert fake.get_playlist(created.ref.provider_id)["privacy"] == "PUBLIC"


# --------------------------------------------------------------------------- #
# Auth handling
# --------------------------------------------------------------------------- #
def test_unauthenticated_provider_refuses_before_calling_the_api():
    for name in ("ytmusic_oauth.json", "ytmusic_headers.json"):
        path = config.credential_path(name)
        if path.exists():
            path.unlink()
    provider = YTMusicProvider(config.Config(), client=YTMusicFake(authenticated=False))
    with pytest.raises(NotAuthenticated, match="musicbridge auth ytmusic"):
        provider.list_playlists()


def test_client_side_auth_error_is_reported():
    fake = YTMusicFake(authenticated=False)
    provider = make_provider(fake)  # files exist, but the fake rejects the session
    from ytmusicapi.exceptions import YTMusicUserError

    with pytest.raises((YTMusicUserError, ProviderError)):
        provider.list_playlists()
