import json

import pytest

from musicbridge.db import Library, LibraryError, fts_query
from musicbridge.models import PlayEvent, Playlist, PlaylistRef, Track
from datetime import datetime, timezone


def make_playlist(lib: Library, name: str, titles: list[str], provider: str = "ytmusic") -> Playlist:
    ref = PlaylistRef(name=name, provider=provider, provider_id=f"{provider}-{name}")
    tracks = [
        Track(title=title, artists=("Marlowe Vane",), duration_ms=240000, provider=provider, provider_id=f"{provider}-{title}")
        for title in titles
    ]
    playlist = Playlist(ref=ref, tracks=tracks)
    lib.upsert_playlist(playlist)
    lib.conn.commit()
    return playlist


def test_upsert_track_is_idempotent():
    lib = Library()
    track = Track(title="Copper Lantern", artists=("Marlowe Vane",), provider="spotify", provider_id="abc")
    first = lib.upsert_track(track)
    second = lib.upsert_track(track)
    assert first == second
    assert lib.conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0] == 1


def test_upsert_track_updates_metadata():
    lib = Library()
    track = Track(title="Copper Lantern", artists=("Marlowe Vane",), provider="spotify", provider_id="abc")
    lib.upsert_track(track)
    lib.upsert_track(
        Track(title="Copper Lantern", artists=("Marlowe Vane",), album="Slow Transit", isrc="US1", provider="spotify", provider_id="abc")
    )
    row = lib.conn.execute("SELECT album, isrc FROM tracks").fetchone()
    assert row["album"] == "Slow Transit"
    assert row["isrc"] == "US1"


def test_playlist_items_keep_order_and_are_replaced():
    lib = Library()
    make_playlist(lib, "Seeds", ["One", "Two", "Three"])
    row = lib.conn.execute("SELECT id FROM playlists WHERE name='Seeds'").fetchone()
    assert lib.track_title_for_playlist(row["id"]) == [("One", "Marlowe Vane"), ("Two", "Marlowe Vane"), ("Three", "Marlowe Vane")]

    make_playlist(lib, "Seeds", ["Three", "One"])
    assert lib.track_title_for_playlist(row["id"]) == [("Three", "Marlowe Vane"), ("One", "Marlowe Vane")]


def test_record_plays_is_idempotent():
    lib = Library()
    track = Track(title="Night Cargo", artists=("Cato Mercer",), provider="spotify", provider_id="n1")
    when = datetime(2023, 5, 1, 20, 0, tzinfo=timezone.utc)
    event = PlayEvent(track=track, played_at=when, ms_played=1000, source="test")
    assert lib.record_plays([event]) == 1
    assert lib.record_plays([event]) == 0
    assert lib.conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0] == 1


def test_fts_search_finds_title_and_artist():
    lib = Library()
    for title, artist in [("Copper Lantern", "Marlowe Vane"), ("Night Cargo", "Cato Mercer")]:
        lib.upsert_track(Track(title=title, artists=(artist,), provider="ytmusic", provider_id=title))
    lib.conn.commit()
    assert [row["title"] for row in lib.search("copper")] == ["Copper Lantern"]
    assert [row["title"] for row in lib.search("marlowe")] == ["Copper Lantern"]
    assert [row["title"] for row in lib.search("cargo night")] == ["Night Cargo"]


def test_search_survives_fts_syntax_characters():
    lib = Library()
    lib.upsert_track(Track(title='Song "quoted" (live)', artists=("A",), provider="spotify", provider_id="x"))
    lib.conn.commit()
    assert fts_query('song "quoted" (live)')
    assert lib.search('song "quoted"') is not None


def test_query_is_read_only():
    lib = Library()
    with pytest.raises(LibraryError):
        lib.query("DELETE FROM tracks")
    with pytest.raises(LibraryError):
        lib.query("UPDATE tracks SET title='x'")
    assert lib.query("SELECT 1 AS one") == [{"one": 1}]


def test_stats_and_views():
    lib = Library()
    make_playlist(lib, "Mix", ["One", "Two"])
    track = Track(title="One", artists=("Marlowe Vane",), provider="ytmusic", provider_id="ytmusic-One")
    lib.record_plays([PlayEvent(track=track, played_at=datetime(2023, 5, 1, tzinfo=timezone.utc), ms_played=180000, source="t")])
    lib.conn.commit()
    stats = lib.stats()
    assert stats["totals"]["plays"] == 1
    assert stats["top_artists"][0]["artist"] == "Marlowe Vane"
    assert stats["top_tracks"][0]["title"] == "One"
    assert lib.query("SELECT * FROM v_monthly")[0]["month"] == "2023-05"


def test_co_occurring_tracks_ignores_seeds():
    lib = Library()
    make_playlist(lib, "P1", ["One", "Two"])
    keys = ["marlowe vane|one"]
    rows = lib.co_occurring_tracks(keys)
    assert [row["title"] for row in rows] == ["Two"]


def test_resolution_cache_roundtrip():
    lib = Library()
    source = Track(title="One", artists=("A",), provider="ytmusic", provider_id="y1")
    target = Track(title="One", artists=("A",), provider="spotify", provider_id="s1")
    lib.set_resolution(source, target, 0.99, "search")
    assert lib.get_resolution(source, "spotify") == "s1"
    lib.conn.commit()


def test_mark_import_detects_repeat_files():
    lib = Library()
    assert lib.mark_import("src", "digest", "path.json", 10) is True
    assert lib.mark_import("src", "digest", "path.json", 10) is False
    assert lib.mark_import("src", "other", "path2.json", 10) is True


def test_dump_json(tmp_path):
    from musicbridge.db import dump_json

    lib = Library()
    lib.upsert_track(Track(title="One", artists=("A",), provider="spotify", provider_id="s1"))
    lib.conn.commit()
    path = dump_json(lib, tmp_path / "export.json")
    payload = json.loads(path.read_text())
    assert payload["tracks"][0]["title"] == "One"
