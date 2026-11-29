"""Self-checks for the YouTube Music fake against spec §3 and the ytmusicapi parsers.

Expectations come from ``.venv/.../ytmusicapi/parsers`` and the ``get_playlist`` /
``get_library_playlists`` / ``get_history`` docstrings, not from musicbridge.
"""

from __future__ import annotations

import pytest
from ytmusicapi.auth.oauth.exceptions import UnauthorizedOAuthClient
from ytmusicapi.exceptions import YTMusicServerError, YTMusicUserError

from tests.fakes.catalog import load_catalog
from tests.fakes.ytmusic_fake import VIDEO_TYPES, YTMusicFake

PLAYLIST_KEYS = {
    "id",
    "title",
    "owned",
    "privacy",
    "description",
    "views",
    "duration",
    "duration_seconds",
    "trackCount",
    "tracks",
    "thumbnails",
    "related",
    "year",
}


def edge_playlist() -> dict:
    return YTMusicFake().get_playlist("PLdemo2")


def by_title(tracks: list[dict], title: str) -> dict:
    return next(track for track in tracks if track["title"] == title)


def test_account_info_shape_and_stale_token_path() -> None:
    fake = YTMusicFake()
    assert fake.get_account_info() == {
        "accountName": "Demo User",
        "channelHandle": "@demouser",
        "accountPhotoUrl": "https://yt3.ggpht.com/x",
    }
    assert fake.is_authenticated() is True

    stale = YTMusicFake(raise_on_account_info=True)
    with pytest.raises(UnauthorizedOAuthClient):
        stale.get_account_info()


def test_unauthenticated_calls_raise_the_ytmusicapi_user_error() -> None:
    fake = YTMusicFake(authenticated=False)
    assert fake.is_authenticated() is False
    auth_required = (
        fake.get_account_info,
        fake.get_library_playlists,
        fake.get_liked_songs,
        fake.get_history,
        lambda: fake.create_playlist("Title", ""),
        lambda: fake.add_playlist_items("PLdemo1", videoIds=["yt-copper-lantern"]),
    )
    for call in auth_required:
        with pytest.raises(YTMusicUserError) as excinfo:
            call()
        assert str(excinfo.value) == "Please provide authentication before using this function"
    # Public reads do not need auth.
    assert fake.get_playlist("PLdemo1")["title"] == "Shoegaze Starter"


def test_library_playlists_shape_uses_string_counts() -> None:
    fake = YTMusicFake()
    playlists = fake.get_library_playlists(limit=None)
    assert [item["playlistId"] for item in playlists] == [
        "PLdemo1",
        "PLdemo2",
        "PLdemo3",
        "PLdemo4",
    ]
    starter = playlists[0]
    assert starter == {
        "playlistId": "PLdemo1",
        "title": "Shoegaze Starter",
        "thumbnails": [],
        "count": "4",
        "owned": True,
    }
    assert isinstance(starter["count"], str)
    assert playlists[2]["count"] == "250"
    assert playlists[3]["owned"] is False
    assert len(fake.get_library_playlists(limit=2)) == 2


def test_get_playlist_keys_and_deleted_row_accounting() -> None:
    playlist = edge_playlist()
    assert PLAYLIST_KEYS | {"author"} >= set(playlist)
    assert set(playlist) - {"author"} == PLAYLIST_KEYS
    # A "Song deleted" row is dropped by the parser, so tracks is short by one...
    assert playlist["trackCount"] == 10
    assert len(playlist["tracks"]) == 9
    assert "Song deleted" not in [track["title"] for track in playlist["tracks"]]
    assert isinstance(playlist["duration_seconds"], int)
    assert playlist["owned"] is True


def test_get_playlist_limit_truncates_tracks_but_not_track_count() -> None:
    fake = YTMusicFake()
    full = fake.get_playlist("PLdemo3", limit=None)
    assert len(full["tracks"]) == 250 and full["trackCount"] == 250
    truncated = fake.get_playlist("PLdemo3", limit=5)
    assert len(truncated["tracks"]) == 5
    assert truncated["trackCount"] == 250


def test_non_owned_playlist_carries_author() -> None:
    playlist = YTMusicFake().get_playlist("PLdemo4")
    assert playlist["owned"] is False
    assert playlist["author"] == {"name": "Demo Listener", "id": "UCdemolistener"}


def test_required_song_variations_are_present() -> None:
    tracks = edge_playlist()["tracks"]

    greyed = by_title(tracks, "Pale Receiver")
    assert greyed["videoId"] is None and greyed["isAvailable"] is False

    # parse_song_artists() yields [] when the artist column is missing.
    assert by_title(tracks, "Hazel Static (Official Audio)")["artists"] == []

    assert by_title(tracks, "Room 4B")["album"] is None

    duration_only = by_title(tracks, "Paper Comet")
    assert "duration_seconds" not in duration_only and duration_only["duration"] == "3:32"

    assert {track["videoType"] for track in tracks} == set(VIDEO_TYPES)


def test_song_rows_never_carry_null_or_string_artists() -> None:
    """ytmusicapi's parse_song_artists() always returns a list of {name, id} dicts."""
    fake = YTMusicFake()
    rows: list[dict] = []
    for item in fake.get_library_playlists(limit=None):
        rows.extend(fake.get_playlist(item["playlistId"], limit=None)["tracks"])
    rows.extend(fake.get_liked_songs(limit=None)["tracks"])
    rows.extend(fake.get_history())
    rows.extend(fake.get_watch_playlist(videoId="yt-copper-lantern", limit=25)["tracks"])
    rows.extend(fake.search("marlowe", filter="songs", limit=50))
    rows.extend(fake.search("slow transit", filter="songs", limit=50))

    assert rows
    for row in rows:
        artists = row.get("artists")
        assert isinstance(artists, list), f"{row.get('title')!r} has artists={artists!r}"
        for artist in artists:
            assert isinstance(artist, dict)
            assert isinstance(artist.get("name"), str)
    assert not any("artist" in row for row in rows)


def test_liked_songs_is_a_playlist_dict_with_id_lm() -> None:
    fake = YTMusicFake()
    liked = fake.get_liked_songs(limit=3)
    assert liked["id"] == "LM"
    assert liked["title"] == "Liked Songs"
    assert liked["owned"] is True
    assert len(liked["tracks"]) == 3
    assert liked["trackCount"] == 8
    assert fake.get_playlist("LM", limit=None)["id"] == "LM"


def test_history_uses_human_played_labels() -> None:
    history = YTMusicFake().get_history()
    assert [row["played"] for row in history] == ["Today", "Yesterday", "3 days ago", "Jun 3, 2025"]
    assert [row["title"] for row in history] == [
        "Copper Lantern",
        "Undertow Cathedral",
        "Sodium Lights",
        "Night Cargo",
    ]
    assert all(row["feedbackToken"] for row in history)


def test_watch_playlist_puts_the_seed_first_and_ranks_by_tags() -> None:
    fake = YTMusicFake()
    payload = fake.get_watch_playlist(videoId="yt-copper-lantern", limit=12, radio=True)
    tracks = payload["tracks"]
    assert payload["lyrics"] is None
    assert payload["playlistId"] == "RDAMVMyt-copper-lantern"
    assert tracks[0]["videoId"] == "yt-copper-lantern"
    # One row repeats the seed's videoId, one is UGC, one is a podcast episode.
    assert tracks[1]["videoId"] == "yt-copper-lantern"
    assert tracks[2]["videoType"] == "MUSIC_VIDEO_TYPE_UGC"
    assert tracks[3]["videoType"] == "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"

    catalog = {track.video_id: track for track in load_catalog()}
    seed = catalog["yt-copper-lantern"]
    related = [catalog[track["videoId"]] for track in tracks[4:]]
    overlaps = [len(set(track.tags) & set(seed.tags)) for track in related]
    assert overlaps == sorted(overlaps, reverse=True)
    assert overlaps[0] > 0


def test_search_matches_titles_artists_and_variants() -> None:
    fake = YTMusicFake()
    assert [row["videoId"] for row in fake.search("copper lantern")] == ["yt-copper-lantern"]
    assert [row["title"] for row in fake.search("Hazel Static (Official Audio)")] == [
        "Hazel Static (Official Audio)"
    ]
    assert fake.search("Telegraph Wires (Live)")[0]["videoId"] == "yt-telegraph-wires"
    # The Spotify-only variant title is still a near match for the client's fuzzy path.
    assert fake.search("Glass Corridor (Remastered 2019)")[0]["videoId"] == "yt-glass-corridor"

    result = fake.search("marlowe", filter="songs", limit=2)
    assert len(result) == 2
    assert set(result[0]) >= {
        "videoId",
        "title",
        "artists",
        "album",
        "duration",
        "duration_seconds",
        "resultType",
        "videoType",
        "category",
    }
    assert result[0]["resultType"] == "song"
    assert result[0]["category"] == "Songs"


def test_sparse_catalog_drops_named_tracks_from_search() -> None:
    fake = YTMusicFake(sparse_catalog=True)
    assert fake.search("Salt Window") == []
    assert fake.search("Quiet Machinery") == []


def test_create_playlist_records_state_and_rejects_invalid_titles() -> None:
    fake = YTMusicFake()
    video_ids = ["yt-copper-lantern", "yt-glass-corridor", "yt-hazel-static"]
    playlist_id = fake.create_playlist(
        "Fresh Start", "from a transfer", privacy_status="PUBLIC", video_ids=video_ids
    )
    assert playlist_id == "PLdemo5"

    created = fake.get_playlist(playlist_id)
    assert [row["videoId"] for row in created["tracks"]] == video_ids
    assert created["privacy"] == "PUBLIC"
    assert created["title"] == "Fresh Start"
    assert fake.get_library_playlists(limit=None)[-1]["count"] == "3"

    with pytest.raises(YTMusicUserError):
        fake.create_playlist("bad <title>", "")
    with pytest.raises(YTMusicUserError):
        fake.create_playlist("ok", "", video_ids=["yt-does-not-exist"])


def test_add_playlist_items_appends_in_order() -> None:
    fake = YTMusicFake()
    playlist_id = fake.create_playlist("Append", "")
    response = fake.add_playlist_items(
        playlist_id, videoIds=["yt-night-cargo", "yt-room-4b", "yt-paper-comet"]
    )
    assert response["status"] == "STATUS_SUCCEEDED"
    assert [row["videoId"] for row in fake.get_playlist(playlist_id)["tracks"]] == [
        "yt-night-cargo",
        "yt-room-4b",
        "yt-paper-comet",
    ]


def test_add_playlist_items_errors_match_ytmusicapi() -> None:
    fake = YTMusicFake()
    with pytest.raises(YTMusicServerError):
        fake.add_playlist_items("PLmissing", videoIds=["yt-room-4b"])
    with pytest.raises(YTMusicUserError):
        fake.add_playlist_items("PLdemo1", videoIds=["yt-nope"])
    with pytest.raises(YTMusicUserError):
        fake.add_playlist_items("PLdemo1", videoIds=["yt-room-4b", "yt-room-4b"])
    assert fake.add_playlist_items(
        "PLdemo1", videoIds=["yt-room-4b", "yt-room-4b"], duplicates=True
    )["status"] == "STATUS_SUCCEEDED"


def test_hundred_item_chunking_round_trip() -> None:
    """The 100-then-rest write pattern the client uses for large transfers."""
    fake = YTMusicFake()
    long_ids = [row["videoId"] for row in fake.get_playlist("PLdemo3", limit=None)["tracks"]]
    assert len(long_ids) == 250 and len(set(long_ids)) == 250

    playlist_id = fake.create_playlist("Big Transfer", "", video_ids=long_ids[:100])
    fake.add_playlist_items(playlist_id, videoIds=long_ids[100:150])

    created = fake.get_playlist(playlist_id, limit=None)
    assert [row["videoId"] for row in created["tracks"]] == long_ids[:150]
    methods = [call["method"] for call in fake.calls]
    assert methods.count("create_playlist") == 1
    appended = [call for call in fake.calls if call["method"] == "add_playlist_items"]
    assert len(appended[0]["kwargs"]["videoIds"]) == 50


def test_unimplemented_surface_is_loud() -> None:
    fake = YTMusicFake()
    for name in ("get_library_songs", "get_library_artists", "rate_song"):
        with pytest.raises(NotImplementedError):
            getattr(fake, name)()
    with pytest.raises(NotImplementedError):
        fake.subscribe_artists(["UCx"])
