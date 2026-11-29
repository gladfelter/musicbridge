from musicbridge import history
from musicbridge.db import Library


def test_spotify_extended_import_skips_podcasts(fixtures):
    lib = Library()
    result = history.import_spotify_history(lib, [fixtures / "spotify_extended.json"])
    assert result.files == 1
    assert result.inserted == 4  # the podcast row has no track metadata
    assert result.errors == []
    rows = lib.query("SELECT t.title, t.provider, p.skipped, p.country FROM plays p JOIN tracks t ON t.id=p.track_id")
    assert {row["title"] for row in rows} == {"Copper Lantern", "Hazel Static", "Ninth Street Bloom", "Pale Receiver"}
    assert all(row["provider"] == "spotify" for row in rows)
    skipped = [row for row in rows if row["title"] == "Hazel Static"][0]
    assert skipped["skipped"] == 1


def test_spotify_import_is_idempotent(fixtures):
    lib = Library()
    first = history.import_spotify_history(lib, [fixtures / "spotify_extended.json"])
    second = history.import_spotify_history(lib, [fixtures / "spotify_extended.json"])
    assert first.inserted == 4
    assert second.inserted == 0
    assert second.duplicates == 4
    assert lib.conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0] == 4


def test_basic_streaming_history_format(fixtures):
    lib = Library()
    result = history.import_spotify_history(lib, [fixtures / "streaming_history_basic.json"])
    assert result.inserted == 3
    row = lib.query("SELECT played_at FROM plays ORDER BY played_at LIMIT 1")[0]
    assert row["played_at"].startswith("2020-03-01")


def test_takeout_import_keeps_music_and_drops_ads_and_videos(fixtures):
    lib = Library()
    result = history.import_google_takeout(lib, [fixtures / "watch-history.json"])
    assert result.inserted == 3
    titles = {row["title"] for row in lib.query("SELECT title FROM tracks")}
    assert titles == {"Copper Lantern", "Undertow Cathedral", "Sodium Lights"}
    artist = lib.query("SELECT artists FROM tracks WHERE title='Copper Lantern'")[0]["artists"]
    assert artist == "Marlowe Vane"


def test_takeout_import_is_idempotent(fixtures):
    lib = Library()
    history.import_google_takeout(lib, [fixtures / "watch-history.json"])
    second = history.import_google_takeout(lib, [fixtures / "watch-history.json"])
    assert second.inserted == 0
    assert second.duplicates == 3


def test_directory_import_walks_json_files(fixtures):
    lib = Library()
    result = history.import_spotify_history(lib, [fixtures])
    assert result.files >= 2
    assert result.inserted >= 7


def test_sync_provider_populates_library(demo_env):
    """sync_provider is the bridge between a provider and SQLite: exercise all three phases."""
    from musicbridge.providers.demo import demo_provider

    library = Library()
    provider = demo_provider("ytmusic")
    messages = []
    summary = history.sync_provider(
        library,
        provider,
        include_history=True,
        include_liked=True,
        include_playlists=True,
        history_limit=50,
        progress=messages.append,
    )
    assert summary["playlists"] >= 1
    assert summary["tracks"] >= 4
    assert summary["plays"] > 0
    assert summary["errors"] == []
    assert any("playlist" in message for message in messages)

    rows = library.search("copper")
    assert rows and rows[0]["title"] == "Copper Lantern"
    stats = library.stats()
    assert stats["totals"]["plays"] == summary["plays"]
    assert stats["top_artists"]

    # Idempotent: a second sync adds no new plays.
    again = history.sync_provider(library, provider, history_limit=50)
    assert again["plays"] == 0
    library.close()


def test_sync_provider_survives_a_broken_playlist(demo_env):
    from musicbridge.providers.base import ProviderError
    from musicbridge.providers.demo import DemoProvider

    class Flaky(DemoProvider):
        def get_playlist(self, ref):
            if getattr(ref, "name", ref) == "Shoegaze Starter":
                raise ProviderError("boom")
            return super().get_playlist(ref)

    library = Library()
    summary = history.sync_provider(library, Flaky(name="ytmusic"), include_history=False, include_liked=False)
    assert summary["errors"] and "boom" in summary["errors"][0]
    assert summary["playlists"] == 0  # only one playlist exists, and it failed
    library.close()
