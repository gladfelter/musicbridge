"""YouTube Music fake at the ``ytmusicapi.YTMusic`` method seam (spec §3).

``ytmusicapi`` owns the wire protocol (protobuf-ish ``youtubei/v1`` payloads), so
faking those bytes buys nothing. What ``musicbridge`` depends on is ytmusicapi's
*documented return shapes*, reproduced here from the installed parser sources:

* ``parsers/playlists.py`` — playlist dict + playlist-item ("song") dicts,
  including ``trackCount`` staying at the full count while ``tracks`` is truncated
  and rows whose title is ``"Song deleted"`` being dropped by the parser.
* ``mixins/library.py`` — ``get_library_playlists`` (``count`` is a **string**),
  ``get_liked_songs`` (a playlist dict with id ``"LM"``), ``get_history``
  (``played`` human labels + ``feedbackToken``).
* ``mixins/playlists.py`` — ``create_playlist`` (``"<"``/``">"`` rejected with
  ``YTMusicUserError``), ``add_playlist_items`` ordering and duplicate rules.
* ``mixins/watch.py`` — ``get_watch_playlist`` shape.
* ``models/content/enums.py`` + ``parsers/search.py`` — ``videoType`` values and
  search result dicts.
* ``parsers/songs.py::parse_song_artists`` — song rows always carry ``artists`` as a
  list of ``{"name", "id"}`` dicts, and ``[]`` (never ``None``, never a bare string)
  when the artist column is missing. The string-typed ``artist`` keys elsewhere in
  ytmusicapi belong to ``get_library_artists`` output and album/playlist search
  results, which this client never reads.

Auth failures mirror ytmusicapi: ``YTMusicUserError`` when a method needs
authentication, ``YTMusicServerError`` for backend-level failures (unknown
playlist), and ``ytmusicapi.auth.oauth.exceptions.UnauthorizedOAuthClient`` for the
stale-OAuth-token path.
"""

from __future__ import annotations

import threading
from typing import Any, Iterable

from ytmusicapi.auth.oauth.exceptions import UnauthorizedOAuthClient
from ytmusicapi.exceptions import YTMusicUserError, YTMusicServerError

from .catalog import (
    CatalogTrack,
    clean_query,
    format_playlist_duration,
    load_catalog,
    matches_query,
    slug,
)

__all__ = ["VIDEO_TYPES", "YTMusicFake"]

ATV = "MUSIC_VIDEO_TYPE_ATV"
OMV = "MUSIC_VIDEO_TYPE_OMV"
UGC = "MUSIC_VIDEO_TYPE_UGC"
PODCAST_EPISODE = "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"
PRIVATELY_OWNED_TRACK = "MUSIC_VIDEO_TYPE_PRIVATELY_OWNED_TRACK"

VIDEO_TYPES = (ATV, OMV, UGC, PODCAST_EPISODE, PRIVATELY_OWNED_TRACK)

AUTH_ERROR = "Please provide authentication before using this function"
DELETED_TITLE = "Song deleted"
_STALE_TOKEN = "Token refresh error. Most likely client/token mismatch."


def _artist_id(name: str) -> str:
    return "UC" + slug(name).replace("-", "")


def _album_id(name: str) -> str:
    return f"MPREb-{slug(name)}"


class YTMusicFake:
    """Duck-typed stand-in for ``ytmusicapi.YTMusic`` covering the client's surface.

    Methods the client never calls are intentionally absent and answer
    ``NotImplementedError`` through :meth:`__getattr__`, so an accidental call is a
    loud test failure rather than a silent empty result.
    """

    def __init__(
        self,
        *,
        authenticated: bool = True,
        raise_on_account_info: bool = False,
        sparse_catalog: bool = False,
        catalog_path: str | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self.authenticated = authenticated
        self.raise_on_account_info = raise_on_account_info
        self.catalog: list[CatalogTrack] = load_catalog(
            sparse=sparse_catalog, path=catalog_path  # type: ignore[arg-type]
        )
        self._by_video: dict[str, CatalogTrack] = {track.video_id: track for track in self.catalog}
        self.calls: list[dict[str, Any]] = []
        self._playlists: dict[str, dict[str, Any]] = {}
        self._created_seq = 4
        self._seed()

    # ------------------------------------------------------------------ #
    # Seed data
    # ------------------------------------------------------------------ #
    def _seed(self) -> None:
        def tracks(names: Iterable[str]) -> list[dict[str, Any]]:
            rows = []
            for index, name in enumerate(names):
                track = next((item for item in self.catalog if item.title == name), None)
                if track is not None:
                    rows.append(self._song(track, index=index))
            return rows

        starter = tracks(
            ["Copper Lantern", "Glass Corridor", "Hazel Static", "Ninth Street Bloom"]
        )
        self._store("PLdemo1", "Shoegaze Starter", starter, owned=True, privacy="PUBLIC")

        edges: list[dict[str, Any]] = []
        copper = self._track("Copper Lantern")
        if copper is not None:
            edges.append(self._song(copper, index=0))
        pale = self._track("Pale Receiver")
        if pale is not None:
            greyed = self._song(pale, index=1)
            greyed.update({"videoId": None, "isAvailable": False})
            edges.append(greyed)
        hazel = self._track("Hazel Static")
        if hazel is not None:
            # parse_song_artists() returns [] when the artist flex column is missing.
            empty_artists = self._song(hazel, index=2)
            empty_artists["artists"] = []
            edges.append(empty_artists)
        room = self._track("Room 4B")
        if room is not None:
            no_album = self._song(room, index=3)
            no_album["album"] = None
            edges.append(no_album)
        comet = self._track("Paper Comet")
        if comet is not None:
            duration_only = self._song(comet, index=4)
            duration_only.pop("duration_seconds")
            edges.append(duration_only)
        corridor = self._track("Glass Corridor")
        if corridor is not None:
            edges.append(self._song(corridor, index=5, video_type=OMV))
        bloom = self._track("Ninth Street Bloom")
        if bloom is not None:
            edges.append(self._song(bloom, index=6, video_type=UGC))
        stairwell = self._track("Marta in the Stairwell")
        if stairwell is not None:
            upload = self._song(stairwell, index=7, video_type=PRIVATELY_OWNED_TRACK)
            upload["videoId"] = "yt-upload-marta"
            edges.append(upload)
        edges.append(
            {
                "videoId": "yt-episode-12",
                "title": "Episode 12: Slow Transit (Commentary)",
                "artists": [],
                "album": None,
                "likeStatus": "INDIFFERENT",
                "thumbnails": [],
                "isAvailable": True,
                "isExplicit": False,
                "videoType": PODCAST_EPISODE,
                "views": None,
                "communityVoteStatus": None,
                "duration": "31:00",
                "duration_seconds": 1860,
                "setVideoId": "set-8",
            }
        )
        # ytmusicapi's parser drops rows titled "Song deleted": the fake keeps the
        # row so trackCount is one higher than len(tracks), exactly like the backend.
        edges.append({"_deleted": True})
        self._store("PLdemo2", "Edge Cases", edges, owned=True, privacy="PRIVATE")

        # A 250-item playlist with distinct video ids: paging plus 100-item write chunks.
        long_rows: list[dict[str, Any]] = []
        for index in range(250):
            track = self.catalog[index % len(self.catalog)]
            song = self._song(track, index=index)
            if index >= len(self.catalog):
                song["videoId"] = f"{track.video_id}-{index}"
                self._by_video[song["videoId"]] = track
            long_rows.append(song)
        self._store("PLdemo3", "Long Haul", long_rows, owned=True, privacy="PRIVATE")

        borrowed = tracks(["Fever Cartography", "Deep Field Blues", "Night Cargo"])
        self._store(
            "PLdemo4",
            "Someone Else's Mix",
            borrowed,
            owned=False,
            privacy="PUBLIC",
            author={"name": "Demo Listener", "id": "UCdemolistener"},
        )

    def _track(self, title: str) -> CatalogTrack | None:
        return next((item for item in self.catalog if item.title == title), None)

    def _store(
        self,
        playlist_id: str,
        title: str,
        rows: list[dict[str, Any]],
        *,
        owned: bool,
        privacy: str,
        description: str | None = None,
        author: dict[str, str] | None = None,
    ) -> None:
        self._playlists[playlist_id] = {
            "id": playlist_id,
            "title": title,
            "rows": rows,
            "owned": owned,
            "privacy": privacy,
            "description": description,
            "author": author,
        }

    # ------------------------------------------------------------------ #
    # Builders
    # ------------------------------------------------------------------ #
    def _song(
        self, track: CatalogTrack, *, index: int = 0, video_type: str = ATV
    ) -> dict[str, Any]:
        return {
            "videoId": track.video_id,
            "title": track.ytmusic_title,
            "artists": [{"name": name, "id": _artist_id(name)} for name in track.artists],
            "album": {"name": track.album, "id": _album_id(track.album)},
            "likeStatus": "INDIFFERENT",
            "thumbnails": [],
            "isAvailable": True,
            "isExplicit": False,
            "videoType": video_type,
            "views": None,
            "communityVoteStatus": None,
            "duration": track.duration_text,
            "duration_seconds": track.duration_seconds,
            "setVideoId": f"set-{index}",
        }

    @staticmethod
    def _with_video_id(song: dict[str, Any], video_id: str) -> dict[str, Any]:
        """Keep the caller's video id (catalog aliases resolve to the same track)."""
        song["videoId"] = video_id
        return song

    def _visible_rows(self, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [row for row in rows if not row.get("_deleted")]

    def _playlist_dict(self, state: dict[str, Any], limit: int | None) -> dict[str, Any]:
        rows = self._visible_rows(state["rows"])
        tracks = rows if limit is None else rows[:limit]
        seconds = sum(int(row.get("duration_seconds") or 0) for row in rows)
        payload: dict[str, Any] = {
            "id": state["id"],
            "title": state["title"],
            "owned": state["owned"],
            "privacy": state["privacy"],
            "description": state["description"],
            "views": None,
            "duration": format_playlist_duration(seconds) if rows else None,
            "duration_seconds": seconds,
            "trackCount": len(state["rows"]),
            "tracks": tracks,
            "thumbnails": [],
            "related": [],
            "year": None,
        }
        if state.get("author"):
            payload["author"] = dict(state["author"])
        return payload

    def _log(self, name: str, args: tuple[Any, ...], kwargs: dict[str, Any]) -> None:
        with self._lock:
            self.calls.append({"method": name, "args": args, "kwargs": dict(kwargs)})

    def _check_auth(self) -> None:
        if not self.authenticated:
            raise YTMusicUserError(AUTH_ERROR)

    # ------------------------------------------------------------------ #
    # Account
    # ------------------------------------------------------------------ #
    def is_authenticated(self) -> bool:
        """Mirror of ``ytmusicapi``'s auth state check."""
        return self.authenticated

    def get_account_info(self) -> dict[str, Any]:
        """``mixins/library.py:get_account_info`` shape."""
        self._log("get_account_info", (), {})
        self._check_auth()
        if self.raise_on_account_info:
            raise UnauthorizedOAuthClient(_STALE_TOKEN)
        return {
            "accountName": "Demo User",
            "channelHandle": "@demouser",
            "accountPhotoUrl": "https://yt3.ggpht.com/x",
        }

    # ------------------------------------------------------------------ #
    # Library
    # ------------------------------------------------------------------ #
    def get_library_playlists(self, limit: int | None = 25) -> list[dict[str, Any]]:
        """List playlists; ``count`` is a string, as ytmusicapi always returns."""
        self._log("get_library_playlists", (), {"limit": limit})
        self._check_auth()
        items = [
            {
                "playlistId": state["id"],
                "title": state["title"],
                "thumbnails": [],
                "count": str(len(state["rows"])),
                "owned": state["owned"],
            }
            for state in self._playlists.values()
        ]
        return items if limit is None else items[:limit]

    def get_playlist(
        self,
        playlistId: str,
        limit: int | None = 100,
        related: bool = False,
        suggestions_limit: int = 0,
    ) -> dict[str, Any]:
        """Playlist dict; ``limit`` truncates ``tracks`` but not ``trackCount``."""
        self._log(
            "get_playlist",
            (playlistId,),
            {"limit": limit, "related": related, "suggestions_limit": suggestions_limit},
        )
        if playlistId in ("LM", "VLLM"):
            return self.get_liked_songs(limit if limit is not None else 100)
        state = self._playlists.get(playlistId)
        if state is None:
            raise YTMusicServerError(f"Server returned HTTP 404: Not Found.\nPlaylist {playlistId}")
        return self._playlist_dict(state, limit)

    def get_liked_songs(self, limit: int = 100) -> dict[str, Any]:
        """Liked songs are a playlist dict with id ``"LM"``."""
        self._log("get_liked_songs", (), {"limit": limit})
        self._check_auth()
        liked = [self._song(track, index=index) for index, track in enumerate(self.catalog[:8])]
        state = {
            "id": "LM",
            "title": "Liked Songs",
            "rows": liked,
            "owned": True,
            "privacy": "PRIVATE",
            "description": None,
            "author": None,
        }
        return self._playlist_dict(state, limit)

    def get_history(self) -> list[dict[str, Any]]:
        """History rows carry human ``played`` labels and a ``feedbackToken``."""
        self._log("get_history", (), {})
        self._check_auth()
        played = (
            ("Copper Lantern", "Today"),
            ("Undertow Cathedral", "Yesterday"),
            ("Sodium Lights", "3 days ago"),
            ("Night Cargo", "Jun 3, 2025"),
        )
        history: list[dict[str, Any]] = []
        for index, (title, label) in enumerate(played):
            track = self._track(title)
            if track is None:
                continue
            song = self._song(track, index=index)
            song["played"] = label
            song["feedbackToken"] = f"feedback-{track.video_id}"
            history.append(song)
        return history

    # ------------------------------------------------------------------ #
    # Watch playlist / search
    # ------------------------------------------------------------------ #
    def get_watch_playlist(
        self,
        videoId: str | None = None,
        playlistId: str | None = None,
        limit: int = 25,
        radio: bool = False,
        shuffle: bool = False,
    ) -> dict[str, Any]:
        """Radio: the seed first, then tracks ranked by shared catalog tags."""
        self._log(
            "get_watch_playlist",
            (),
            {"videoId": videoId, "playlistId": playlistId, "limit": limit, "radio": radio, "shuffle": shuffle},
        )
        seed = self._by_video.get(videoId or "")
        if seed is None:
            return {"tracks": [], "lyrics": None, "playlistId": None}
        seed_song = self._song(seed, index=0)
        tags = set(seed.tags)
        related = sorted(
            (track for track in self.catalog if track.video_id != seed.video_id),
            key=lambda track: (-len(tags & set(track.tags)), self.catalog.index(track)),
        )
        noise: list[dict[str, Any]] = [
            {**seed_song, "setVideoId": "set-duplicate"},
            {
                **self._song(seed, index=99),
                "videoId": "yt-ugc-glass-corridor-live",
                "title": "Glass Corridor (Live at Kenmore Hall)",
                "videoType": UGC,
            },
            {
                "videoId": "yt-episode-4",
                "title": "Episode 4: Slow Transit",
                "artists": [],
                "album": None,
                "likeStatus": "INDIFFERENT",
                "thumbnails": [],
                "isAvailable": True,
                "isExplicit": False,
                "videoType": PODCAST_EPISODE,
                "views": None,
                "communityVoteStatus": None,
                "duration": "12:00",
                "duration_seconds": 720,
                "setVideoId": "set-podcast",
            },
        ]
        tracks = [seed_song, *noise, *(self._song(track, index=index) for index, track in enumerate(related))]
        return {
            "tracks": tracks[:limit],
            "lyrics": None,
            "playlistId": f"RDAMVM{seed.video_id}",
        }

    def search(
        self,
        query: str,
        filter: str | None = None,
        scope: str | None = None,
        limit: int = 20,
        ignore_spelling: bool = False,
    ) -> list[dict[str, Any]]:
        """Token-AND matcher over title/artist/album/tag variants (deterministic)."""
        self._log(
            "search",
            (query,),
            {"filter": filter, "scope": scope, "limit": limit, "ignore_spelling": ignore_spelling},
        )
        needle = clean_query(query)
        results = []
        for track in self.catalog:
            if not needle.strip() or not matches_query(needle, " ".join(track.search_terms)):
                continue
            song = self._song(track)
            results.append(
                {
                    "videoId": song["videoId"],
                    "title": song["title"],
                    "artists": song["artists"],
                    "album": song["album"],
                    "duration": song["duration"],
                    "duration_seconds": song["duration_seconds"],
                    "resultType": "song",
                    "videoType": song["videoType"],
                    "category": "Songs",
                    "isAvailable": True,
                    "isExplicit": False,
                }
            )
        return results[:limit]

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #
    def create_playlist(
        self,
        title: str,
        description: str,
        privacy_status: str = "PRIVATE",
        video_ids: list[str] | None = None,
        source_playlist: str | None = None,
    ) -> str:
        """Create a playlist and return its id; ``<``/``>`` raise ``YTMusicUserError``."""
        self._log(
            "create_playlist",
            (title, description),
            {
                "privacy_status": privacy_status,
                "video_ids": video_ids,
                "source_playlist": source_playlist,
            },
        )
        self._check_auth()
        invalid = [character for character in ("<", ">") if character in title]
        if invalid:
            raise YTMusicUserError(f"{title} contains invalid characters: {', '.join(invalid)}")
        rows: list[dict[str, Any]] = []
        for video_id in video_ids or []:
            track = self._by_video.get(video_id)
            if track is None:
                raise YTMusicUserError(f"Invalid videoId: {video_id}")
            rows.append(self._with_video_id(self._song(track, index=len(rows)), video_id))
        if source_playlist is not None:
            source = self._playlists.get(source_playlist)
            if source is None:
                raise YTMusicServerError(f"Server returned HTTP 404: Not Found.\nPlaylist {source_playlist}")
            rows.extend(self._visible_rows(source["rows"]))
        self._created_seq += 1
        playlist_id = f"PLdemo{self._created_seq}"
        self._store(
            playlist_id,
            title,
            rows,
            owned=True,
            privacy=privacy_status,
            description=description or None,
        )
        return playlist_id

    def add_playlist_items(
        self,
        playlistId: str,
        videoIds: list[str] | None = None,
        source_playlist: str | None = None,
        duplicates: bool = False,
    ) -> dict[str, Any]:
        """Append items in order; unknown playlist -> server error, unknown id -> user error."""
        self._log(
            "add_playlist_items",
            (playlistId,),
            {"videoIds": videoIds, "source_playlist": source_playlist, "duplicates": duplicates},
        )
        self._check_auth()
        state = self._playlists.get(playlistId)
        if state is None:
            raise YTMusicServerError(f"Server returned HTTP 404: Not Found.\nPlaylist {playlistId}")
        if not videoIds and not source_playlist:
            raise YTMusicUserError(
                "You must provide either videoIds or a source_playlist to add to the playlist"
            )
        if videoIds and not duplicates:
            repeated = sorted({video_id for video_id in videoIds if videoIds.count(video_id) > 1})
            if repeated:
                raise YTMusicUserError(
                    "Duplicate videoIds provided to add_playlist_items while duplicates=False: "
                    + ", ".join(repeated)
                )
        added: list[dict[str, Any]] = []
        for video_id in videoIds or []:
            track = self._by_video.get(video_id)
            if track is None:
                raise YTMusicUserError(f"Invalid videoId: {video_id}")
            added.append(
                self._with_video_id(
                    self._song(track, index=len(state["rows"]) + len(added)), video_id
                )
            )
        if source_playlist is not None:
            source = self._playlists.get(source_playlist)
            if source is None:
                raise YTMusicServerError(f"Server returned HTTP 404: Not Found.\nPlaylist {source_playlist}")
            added.extend(self._visible_rows(source["rows"]))
        state["rows"].extend(added)
        return {
            "status": "STATUS_SUCCEEDED",
            "playlistEditResults": [
                {
                    "playlistEditVideoAddedResultData": {
                        "videoId": row.get("videoId"),
                        "setVideoId": row.get("setVideoId"),
                    }
                }
                for row in added
            ],
        }

    # ------------------------------------------------------------------ #
    # Deliberately unimplemented surface
    # ------------------------------------------------------------------ #
    def get_library_songs(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("YTMusicFake.get_library_songs: the client must not call this")

    def get_library_artists(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("YTMusicFake.get_library_artists: the client must not call this")

    def rate_song(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError("YTMusicFake.rate_song: the client must not call this")

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        raise NotImplementedError(f"YTMusicFake does not implement YTMusic.{name}()")
