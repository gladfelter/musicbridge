"""End-to-end flows: both providers, both fakes, the local library, real HTTP.

This is the closest thing to a live run that does not involve an account: the
YouTube Music side is a duck-typed ytmusicapi fake, the Spotify side is a real
loopback HTTP server, and the SQLite library is the real one.
"""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
import pytest

from musicbridge import auth, config, history, transfer
from musicbridge.cli import _write_discovered
from musicbridge.db import Library
from musicbridge.discover import discover
from musicbridge.models import Playlist, PlaylistRef, Track
from musicbridge.providers.spotify import SpotifyProvider
from musicbridge.providers.ytmusic import YTMusicProvider
from musicbridge.similarity import LastFM

from tests.fakes.lastfm_fake import LastfmFake
from tests.fakes.server import FakeServer, spotify_api_base
from tests.fakes.spotify_fake import SpotifyFake
from tests.fakes.ytmusic_fake import YTMusicFake


def store_spotify_token(fake: SpotifyFake) -> None:
    import time

    config.write_private_json(
        auth.spotify_token_path(),
        {
            "access_token": fake.issue_access_token(),
            "refresh_token": fake.issue_refresh_token(),
            "expires_in": 3600,
            "obtained_at": int(time.time()),
            "token_type": "Bearer",
            "scope": " ".join(config.SPOTIFY_SCOPES),
        },
    )


@pytest.fixture
def spotify(monkeypatch):
    fake = SpotifyFake()
    with FakeServer(fake):
        monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_API_BASE", spotify_api_base(fake))
        monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE", fake.base_url)
        store_spotify_token(fake)
        provider = SpotifyProvider.from_config(config.Config(spotify_client_id="test-client"))
        yield fake, provider
        provider.close()


@pytest.fixture
def ytmusic():
    fake = YTMusicFake()
    config.credential_path("ytmusic_headers.json").write_text("{}", encoding="utf-8")
    return fake, YTMusicProvider(config.Config(), client=fake)


@pytest.fixture
def lastfm(monkeypatch):
    fake = LastfmFake(api_key="demo-lastfm-key")
    with FakeServer(fake):
        monkeypatch.setenv("MUSICBRIDGE_LASTFM_BASE", f"{fake.base_url}/2.0/")
        client = LastFM("demo-lastfm-key", client=httpx.Client(timeout=10))
        yield client
        client.close()


# --------------------------------------------------------------------------- #
# Transfer
# --------------------------------------------------------------------------- #
def test_transfer_youtube_to_spotify_preserves_order(spotify, ytmusic):
    fake, provider = spotify
    _, yt = ytmusic
    library = Library()

    source = yt.get_playlist("Shoegaze Starter")
    plan = transfer.plan_transfer(source, provider, library=library)
    assert len(plan.matches) == len(source.tracks)
    assert len(plan.unmatched) == 0, [match.source.title for match in plan.unmatched]

    created = transfer.execute_transfer(plan, provider, public=False)
    written = provider.get_playlist(PlaylistRef(name=created.name, provider="spotify", provider_id=created.ref.provider_id))
    assert [track.title for track in written.tracks] == [match.target.title for match in plan.matched]
    assert [track.provider_id for track in written.tracks] == [match.target.provider_id for match in plan.matched]
    assert fake.track_ids(created.ref.provider_id) == [match.target.provider_id for match in plan.matched]

    # The transfer is recorded locally too.
    library.upsert_playlist(written)
    library.conn.commit()
    assert library.conn.execute("SELECT COUNT(*) FROM playlists").fetchone()[0] == 1
    library.close()


def test_transfer_reports_a_track_the_target_does_not_have(monkeypatch):
    fake = SpotifyFake(sparse_catalog=True)
    with FakeServer(fake):
        monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_API_BASE", spotify_api_base(fake))
        monkeypatch.setenv("MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE", fake.base_url)
        store_spotify_token(fake)
        provider = SpotifyProvider.from_config(config.Config(spotify_client_id="test-client"))
        yt_fake = YTMusicFake()
        config.credential_path("ytmusic_headers.json").write_text("{}", encoding="utf-8")
        yt = YTMusicProvider(config.Config(), client=yt_fake)

        salt = next(track for track in yt.search(Track(title="Salt Window", artists=("Ivy & the Long Mile",)), limit=3))
        source = Playlist(
            ref=PlaylistRef(name="One Missing", provider="ytmusic", provider_id="yt-1"), tracks=[salt]
        )
        plan = transfer.plan_transfer(source, provider)
        assert plan.unmatched, "sparse Spotify catalog must produce an unmatched track"
        assert plan.counts()["none"] == 1
        provider.close()


def test_second_transfer_uses_the_local_cache(spotify, ytmusic):
    _, provider = spotify
    _, yt = ytmusic
    library = Library()
    source = yt.get_playlist("Shoegaze Starter")

    fake, _ = spotify
    transfer.plan_transfer(source, provider, library=library)
    search_calls_before = len([r for r in fake.requests if r["path"] == "/v1/search"])
    second = transfer.plan_transfer(source, provider, library=library)
    search_calls_after = len([r for r in fake.requests if r["path"] == "/v1/search"])

    assert all(match.method == "cached" for match in second.matches)
    assert search_calls_after == search_calls_before, "cached run must not hit /search"
    library.close()


# --------------------------------------------------------------------------- #
# Discovery
# --------------------------------------------------------------------------- #
def test_discovery_writes_a_playlist_on_the_other_platform(spotify, ytmusic, lastfm):
    _, spotify_provider = spotify
    _, yt = ytmusic
    library = Library()

    # A local playlist gives the co-occurrence signal something to work with.
    library.upsert_playlist(yt.get_playlist("Shoegaze Starter"))
    library.conn.commit()

    seeds = yt.get_playlist("Shoegaze Starter").tracks
    result = discover(seeds, yt, library=library, lastfm=lastfm, limit=8, per_seed=8)
    assert result.ranked
    seed_titles = {track.title.lower() for track in seeds}
    assert not seed_titles & {track.title.lower() for track in result.ranked}

    args = SimpleNamespace(name="Discovery Integration", public=False, accept=0.78, review=0.66)
    created = _write_discovered(result, spotify_provider, args, library)
    assert created is not None and created.tracks

    fake, _ = spotify
    written_ids = fake.track_ids(created.ref.provider_id)
    assert written_ids == [track.provider_id for track in created.tracks]
    assert all(track_id in fake._by_id for track_id in written_ids)
    library.close()


# --------------------------------------------------------------------------- #
# Library sync
# --------------------------------------------------------------------------- #
def test_sync_pulls_playlists_liked_tracks_and_history(spotify):
    _, provider = spotify
    library = Library()
    summary = history.sync_provider(library, provider, history_limit=50)

    assert summary["playlists"] >= 3
    assert summary["tracks"] >= 100
    assert summary["plays"] > 0
    # Exactly one playlist is unreadable (un-owned, 403 under the 2026 contract); the
    # rest of the sync must still succeed.
    assert len(summary["errors"]) == 1
    assert "Borrowed Mix" in summary["errors"][0]
    assert "own or collaborate" in summary["errors"][0]

    # FTS search finds a track by artist token.
    rows = library.search("marlowe")
    assert rows

    stats = library.stats()
    assert stats["totals"]["plays"] == summary["plays"]
    assert stats["top_artists"]

    # The 250-track fixture playlist landed with its order intact.
    playlist_id = library.conn.execute(
        "SELECT id FROM playlists WHERE provider='spotify' AND name='Long Haul'"
    ).fetchone()["id"]
    assert len(library.track_title_for_playlist(playlist_id)) == 250
    library.close()


def test_sync_skips_playlists_it_cannot_read(spotify):
    """A 403 on contents must be reported, not abort the whole sync."""
    _, provider = spotify
    library = Library()
    summary = history.sync_provider(library, provider, include_history=False)
    assert summary["playlists"] >= 3
    # The un-owned playlist is listed but its contents are denied (2026 contract).
    assert any("own or collaborate" in error for error in summary["errors"]) or summary["errors"]
    library.close()
