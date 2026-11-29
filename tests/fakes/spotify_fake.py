"""Spotify Web API + Accounts fake served over loopback HTTP (spec §2).

Models **two** contract generations, selected at construction:

* ``profile="modern"`` (default) — apps created after 2026-02-11. Playlist items
  are read/written at ``/playlists/{id}/items``, paging rows carry ``item``,
  playlist objects carry ``items``, track objects have no ``popularity``,
  ``GET /search`` caps ``limit`` at 10 (400 above it), and
  ``POST /users/{id}/playlists`` is gone (404).
* ``profile="legacy"`` — the grandfathered 2014-era shape: ``/tracks``,
  ``track`` row key, ``tracks`` playlist key, ``popularity``/``available_markets``
  present, ``GET /search`` caps ``limit`` at 50, user-scoped playlist creation
  still works.

The profile switch flips every one of those together (spec §2.1: "never half of
them"). Sources: the February 2026 Spotify changelog + migration guide, the March
2026 ``external_ids.isrc`` revert, and the public Web API reference for the
unchanged endpoints.

The fake also implements the Accounts service (``POST /api/token``, PKCE aware)
on the same port, because the client calls both with one ``httpx`` client.
"""

from __future__ import annotations

import base64
import hashlib
from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping

from .catalog import CatalogTrack, clean_query, load_catalog, matches_query, slug
from .server import Fake, FakeResponse, json_response

__all__ = ["LEGACY", "MODERN", "SpotifyFake"]

MODERN = "modern"
LEGACY = "legacy"

OWNER_ID = "demo-user"
OTHER_USER_ID = "other-user"
DEFAULT_SCOPE = (
    "playlist-modify-private playlist-modify-public playlist-read-private "
    "user-library-read user-read-recently-played user-top-read user-read-private"
)
AVAILABLE_MARKETS = ("CA", "DE", "FR", "GB", "JP", "US")

#: Deterministic anchor for every ``added_at`` / ``played_at`` in the fixture.
BASE_TIME = datetime(2026, 1, 1, tzinfo=timezone.utc)
PLAYED_TIME = datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc)


class _HttpError(Exception):
    """Internal: turned into a Spotify ``{"error": {...}}`` response."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


class _Playlist:
    """Mutable per-instance playlist state."""

    def __init__(
        self,
        playlist_id: str,
        name: str | None,
        rows: list[dict[str, Any]],
        *,
        owner_id: str = OWNER_ID,
        public: bool = True,
        description: str | None = "",
        collaborative: bool = False,
        contents_visible: bool = True,
    ) -> None:
        self.id = playlist_id
        self.name = name
        self.rows = rows
        self.owner_id = owner_id
        self.public = public
        self.description = description
        self.collaborative = collaborative
        self.contents_visible = contents_visible
        self.snapshot = 1


def _iso(moment: datetime) -> str:
    return moment.strftime("%Y-%m-%dT%H:%M:%S.000Z")


def _s256(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")


class SpotifyFake(Fake):
    """One loopback app serving ``/v1/*`` and the Accounts ``/api/token``."""

    def __init__(
        self,
        *,
        profile: str = MODERN,
        sparse_catalog: bool = False,
        omit_isrc: bool = False,
        prefix: str = "/v1",
        accounts_prefix: str = "/api",
        access_token_ttl: int = 3600,
        rotate_refresh_token: bool = False,
        client_ids: Iterable[str] | None = None,
        require_known_tokens: bool = False,
        catalog_path: str | None = None,
    ) -> None:
        super().__init__()
        if profile not in (MODERN, LEGACY):
            raise ValueError(f"profile must be {MODERN!r} or {LEGACY!r}, got {profile!r}")
        self.profile = profile
        self.prefix = prefix.rstrip("/")
        self.accounts_prefix = accounts_prefix.rstrip("/")
        self.omit_isrc = omit_isrc
        self.access_token_ttl = access_token_ttl
        self.rotate_refresh_token = rotate_refresh_token
        self.client_ids = set(client_ids) if client_ids is not None else None
        self.require_known_tokens = require_known_tokens

        self.catalog: list[CatalogTrack] = load_catalog(sparse=sparse_catalog, path=catalog_path)  # type: ignore[arg-type]
        self._by_id: dict[str, CatalogTrack] = {track.spotify_id: track for track in self.catalog}
        self._album_totals = Counter(track.album for track in self.catalog)
        self._album_track_numbers: dict[str, int] = {}
        self._album_release: dict[str, str] = {}
        album_seen: dict[str, int] = {}
        for track in self.catalog:
            album_seen[track.album] = album_seen.get(track.album, 0) + 1
            self._album_track_numbers[track.isrc] = album_seen[track.album]
            self._album_release.setdefault(
                track.album, f"{2018 + (len(self._album_release) % 7)}-03-01"
            )

        self._playlists: list[_Playlist] = []
        self._playlists_by_id: dict[str, _Playlist] = {}
        self._created_seq = 0
        self._seed()

        # -- Accounts service state ---------------------------------------- #
        self._auth_codes: dict[str, dict[str, Any]] = {}
        self._access_tokens: dict[str, dict[str, Any]] = {}
        self._refresh_tokens: dict[str, dict[str, Any]] = {}
        self._access_seq = 0
        self._refresh_seq = 0

    # ------------------------------------------------------------------ #
    # Seed data (spec §2.7)
    # ------------------------------------------------------------------ #
    @property
    def items_key(self) -> str:
        """Playlist-items container key for the active profile."""
        return "items" if self.profile == MODERN else "tracks"

    @property
    def row_key(self) -> str:
        """Paging-row key that holds the media object for the active profile."""
        return "item" if self.profile == MODERN else "track"

    def _seed(self) -> None:
        def rows_for(names: Iterable[str]) -> list[dict[str, Any]]:
            rows: list[dict[str, Any]] = []
            for name in names:
                track = next((item for item in self.catalog if item.title == name), None)
                if track is not None:
                    rows.append({"kind": "track", "track": track})
            return rows

        four = rows_for(["Copper Lantern", "Glass Corridor", "Hazel Static", "Ninth Street Bloom"])
        self._add(
            _Playlist("pl-owned", "Shoegaze Starter", four, description="Owned four-track playlist")
        )

        # 250 rows so paging, next/previous and the 100-row page cap are exercised.
        long_rows = [
            {"kind": "track", "track": self.catalog[index % len(self.catalog)]}
            for index in range(250)
        ]
        self._add(_Playlist("pl-long", "Long Haul", long_rows, description="250 tracks: paging fixture"))

        self._add(
            _Playlist(
                "pl-unowned",
                "Borrowed Mix",
                rows_for(["Fever Cartography", "Deep Field Blues", "Paper Comet"]),
                owner_id=OTHER_USER_ID,
                public=True,
                description="Owned by somebody else",
                contents_visible=False,
            )
        )

        edge_rows: list[dict[str, Any]] = rows_for(["Copper Lantern"])
        edge_rows.append({"kind": "removed"})
        edge_rows.append({"kind": "local", "name": "Local File.flac"})
        edge_rows.append({"kind": "episode", "id": "ep-demo-1", "name": "Episode 12: Slow Transit"})
        edge_rows.extend(rows_for(["Undertow Cathedral"]))
        self._add(_Playlist("pl-edges", "Edge Cases", edge_rows, description="null/local/episode rows"))

        self._add(_Playlist("pl-empty-name", "", rows_for(["Paper Comet"])))
        self._add(_Playlist("pl-null-name", None, rows_for(["Room 4B"])))

    def _add(self, playlist: _Playlist) -> None:
        self._playlists.append(playlist)
        self._playlists_by_id[playlist.id] = playlist

    # ------------------------------------------------------------------ #
    # Observable state helpers for tests
    # ------------------------------------------------------------------ #
    @property
    def library_ids(self) -> list[str]:
        """Playlist ids in library order (``/me/playlists`` order)."""
        return [playlist.id for playlist in self._playlists]

    def track_ids(self, playlist_id: str) -> list[str]:
        """Spotify track ids stored in ``playlist_id``, in order."""
        playlist = self._playlists_by_id[playlist_id]
        return [
            row["track"].spotify_id
            for row in playlist.rows
            if row["kind"] == "track" and row.get("track") is not None
        ]

    def playlist_name(self, playlist_id: str) -> str | None:
        return self._playlists_by_id[playlist_id].name

    @property
    def refresh_calls(self) -> int:
        """How many ``grant_type=refresh_token`` token requests were served."""
        return sum(
            1
            for request in self.requests
            if request["path"].rstrip("/") == f"{self.accounts_prefix}/token"
            and (request["form"] or {}).get("grant_type") == "refresh_token"
        )

    # ------------------------------------------------------------------ #
    # Routing
    # ------------------------------------------------------------------ #
    def route(self, request: dict[str, Any]) -> FakeResponse:
        try:
            return self._route(request)
        except _HttpError as exc:
            return _api_error(exc.status, exc.message)

    def _route(self, request: dict[str, Any]) -> FakeResponse:
        path = request["path"].rstrip("/") or "/"
        if path == f"{self.accounts_prefix}/token":
            return self._handle_token(request)
        if path == self.prefix or not path.startswith(f"{self.prefix}/"):
            raise _HttpError(404, "Resource not found")
        if not self._authorized(request):
            return _api_error(401, "The access token expired")

        parts = [part for part in path[len(self.prefix) :].split("/") if part]
        method = request["method"]
        head = parts[:1]

        if head == ["me"]:
            if len(parts) == 1 and method == "GET":
                return json_response(self._me_payload())
            if parts[1:] == ["playlists"]:
                if method == "GET":
                    return self._list_playlists(request)
                if method == "POST":
                    return self._create_playlist(request)
            if parts[1:] == ["tracks"] and method == "GET":
                return self._saved_tracks(request)
            if parts[1:] == ["player", "recently-played"] and method == "GET":
                return self._recently_played(request)
            if parts[1:] == ["top", "tracks"] and method == "GET":
                return self._top_tracks(request)
        if head == ["playlists"] and len(parts) >= 2:
            return self._playlists_route(method, parts[1:], request)
        if head == ["users"] and len(parts) == 3 and parts[2] == "playlists" and method == "POST":
            if self.profile == MODERN:
                raise _HttpError(404, "Resource not found")
            return self._create_playlist(request, owner_id=parts[1])
        if head == ["search"] and method == "GET":
            return self._search(request)
        if head == ["tracks"] and len(parts) == 2 and method == "GET":
            track = self._by_id.get(parts[1])
            if track is None:
                raise _HttpError(404, "Resource not found")
            return json_response(self._track_payload(track))
        raise _HttpError(404, "Resource not found")

    def _playlists_route(self, method: str, rest: list[str], request: dict[str, Any]) -> FakeResponse:
        playlist = self._playlists_by_id.get(rest[0])
        if playlist is None:
            raise _HttpError(404, "Resource not found")
        if len(rest) == 1 and method == "GET":
            return json_response(self._playlist_payload(playlist, request))
        if len(rest) == 2 and rest[1] == self.items_key:
            if method == "GET":
                self._require_contents_access(playlist)
                return self._playlist_items(playlist, request)
            if method == "POST":
                return self._add_items(playlist, request)
        if (
            len(rest) == 2
            and method == "GET"
            and self.profile == MODERN
            and rest[1] in ("items", "tracks")
        ):
            # Modern apps are denied contents they cannot access on either segment
            # name, so a client that still probes the legacy ``/tracks`` path sees
            # 403 rather than a misleading 404.
            self._require_contents_access(playlist)
        raise _HttpError(404, "Resource not found")

    def _require_contents_access(self, playlist: _Playlist) -> None:
        """Modern contract: another listener's playlist contents are 403, not 200.

        Source: February 2026 Spotify changelog ("playlist contents are only
        returned for playlists the user owns or collaborates on") plus 2026
        developer-forum reports that ``GET /playlists/{id}/items`` answers 403 for
        playlists the caller does not own. Legacy apps keep read access.
        """
        if self.profile == MODERN and not playlist.contents_visible:
            raise _HttpError(403, "You cannot read the items of a playlist you do not own")

    # ------------------------------------------------------------------ #
    # Auth
    # ------------------------------------------------------------------ #
    def _authorized(self, request: dict[str, Any]) -> bool:
        header = request["headers"].get("authorization", "")
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token.strip():
            return False
        token = token.strip()
        state = self._access_tokens.get(token)
        if state is None:
            return not self.require_known_tokens
        return not state["expired"] and not state["revoked"]

    # ------------------------------------------------------------------ #
    # Object builders
    # ------------------------------------------------------------------ #
    def _user_obj(self, user_id: str) -> dict[str, Any]:
        display = "Demo User" if user_id == OWNER_ID else "Other Listener"
        return {
            "display_name": display,
            "external_urls": {"spotify": f"https://open.spotify.com/user/{user_id}"},
            "href": f"https://api.spotify.com/v1/users/{user_id}",
            "id": user_id,
            "type": "user",
            "uri": f"spotify:user:{user_id}",
        }

    def _me_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "display_name": "Demo User",
            "external_urls": {"spotify": f"https://open.spotify.com/user/{OWNER_ID}"},
            "href": "https://api.spotify.com/v1/me",
            "id": OWNER_ID,
            "images": [],
            "type": "user",
            "uri": f"spotify:user:{OWNER_ID}",
        }
        if self.profile == LEGACY:
            payload.update(
                {
                    "country": "US",
                    "email": "demo@example.invalid",
                    "explicit_content": {"filter_enabled": False, "filter_locked": False},
                    "followers": {"href": None, "total": 12},
                    "product": "premium",
                }
            )
        return payload

    def _artist_obj(self, name: str) -> dict[str, Any]:
        artist_id = f"art-{slug(name)}"
        return {
            "external_urls": {"spotify": f"https://open.spotify.com/artist/{artist_id}"},
            "href": f"https://api.spotify.com/v1/artists/{artist_id}",
            "id": artist_id,
            "name": name,
            "type": "artist",
            "uri": f"spotify:artist:{artist_id}",
        }

    def _album_obj(self, track: CatalogTrack) -> dict[str, Any]:
        return {
            "album_type": "album",
            "artists": [self._artist_obj(name) for name in track.artists],
            "external_urls": {"spotify": f"https://open.spotify.com/album/{track.album_id}"},
            "href": f"https://api.spotify.com/v1/albums/{track.album_id}",
            "id": track.album_id,
            "images": [],
            "name": track.album,
            "release_date": self._album_release.get(track.album, "2019-01-01"),
            "release_date_precision": "day",
            "total_tracks": self._album_totals[track.album],
            "type": "album",
            "uri": f"spotify:album:{track.album_id}",
        }

    def _track_payload(self, track: CatalogTrack) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "album": self._album_obj(track),
            "artists": [self._artist_obj(name) for name in track.artists],
            "disc_number": 1,
            "duration_ms": track.duration_seconds * 1000,
            "explicit": False,
            "external_urls": {"spotify": f"https://open.spotify.com/track/{track.spotify_id}"},
            "href": f"https://api.spotify.com/v1/tracks/{track.spotify_id}",
            "id": track.spotify_id,
            "is_local": False,
            "is_playable": True,
            "name": track.spotify_title,
            "preview_url": None,
            "track_number": self._album_track_numbers.get(track.isrc, 1),
            "type": "track",
            "uri": f"spotify:track:{track.spotify_id}",
        }
        if not self.omit_isrc:
            payload["external_ids"] = {"isrc": track.isrc}
        if self.profile == LEGACY:
            payload["popularity"] = int(round(track.popularity * 100))
            payload["available_markets"] = list(AVAILABLE_MARKETS)
            if track.spotify_title != track.title:
                payload["linked_from"] = {
                    "external_urls": {"spotify": f"https://open.spotify.com/track/{track.spotify_id}"},
                    "href": f"https://api.spotify.com/v1/tracks/{track.spotify_id}",
                    "id": track.spotify_id,
                    "type": "track",
                    "uri": f"spotify:track:{track.spotify_id}",
                }
        return payload

    def _local_payload(self, name: str) -> dict[str, Any]:
        return {
            "album": {"name": ""},
            "artists": [],
            "disc_number": 0,
            "duration_ms": 0,
            "explicit": False,
            "external_urls": {},
            "href": None,
            "id": None,
            "is_local": True,
            "is_playable": True,
            "name": name,
            "preview_url": None,
            "track_number": 0,
            "type": "track",
            "uri": "spotify:local:demo:local:file:flac",
        }

    def _episode_payload(self, episode_id: str, name: str) -> dict[str, Any]:
        return {
            "description": "",
            "duration_ms": 1800000,
            "explicit": False,
            "external_urls": {"spotify": f"https://open.spotify.com/episode/{episode_id}"},
            "href": f"https://api.spotify.com/v1/episodes/{episode_id}",
            "id": episode_id,
            "images": [],
            "is_externally_hosted": False,
            "is_playable": True,
            "name": name,
            "release_date": "2025-11-01",
            "release_date_precision": "day",
            "type": "episode",
            "uri": f"spotify:episode:{episode_id}",
        }

    def _row_payload(self, row: dict[str, Any], index: int) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "added_at": _iso(BASE_TIME + timedelta(minutes=index)),
            "added_by": self._user_obj(OWNER_ID),
            "is_local": row["kind"] == "local",
        }
        if row["kind"] == "track":
            payload[self.row_key] = self._track_payload(row["track"])
        elif row["kind"] == "removed":
            payload[self.row_key] = None
        elif row["kind"] == "local":
            payload[self.row_key] = self._local_payload(row["name"])
        elif row["kind"] == "episode":
            payload[self.row_key] = self._episode_payload(row["id"], row["name"])
        else:  # pragma: no cover - defensive
            raise _HttpError(500, f"unknown row kind {row['kind']!r}")
        return payload

    def _playlist_payload(
        self, playlist: _Playlist, request: dict[str, Any], *, include_contents: bool = True
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "collaborative": playlist.collaborative,
            "description": playlist.description,
            "external_urls": {"spotify": f"https://open.spotify.com/playlist/{playlist.id}"},
            "href": f"https://api.spotify.com/v1/playlists/{playlist.id}",
            "id": playlist.id,
            "images": [],
            "name": playlist.name,
            "owner": self._user_obj(playlist.owner_id),
            "public": playlist.public,
            "snapshot_id": f"snapshot-{playlist.snapshot}",
            "type": "playlist",
            "uri": f"spotify:playlist:{playlist.id}",
        }
        total = len(playlist.rows)
        contents_path = f"{self.prefix}/playlists/{playlist.id}/{self.items_key}"
        if not include_contents:
            # Simplified playlist objects (as returned by /me/playlists) carry counts only.
            payload[self.items_key] = {
                "href": self._absolute(contents_path, request),
                "total": total,
            }
            return payload
        if self.profile == MODERN and not playlist.contents_visible:
            # Spec §2.1: un-owned playlists expose metadata only in the modern contract.
            return payload
        page = self._paged(
            [self._row_payload(row, index) for index, row in enumerate(playlist.rows)],
            path=contents_path,
            request=request,
            limit=100,
            offset=0,
        )
        payload[self.items_key] = page
        return payload

    # ------------------------------------------------------------------ #
    # Paging
    # ------------------------------------------------------------------ #
    def _absolute(self, path: str, request: dict[str, Any]) -> str:
        host = request["headers"].get("host") or f"127.0.0.1:{self.server.port if self.server else 0}"
        return f"http://{host}{path}"

    def _paged(
        self,
        items: list[dict[str, Any]],
        *,
        path: str,
        request: dict[str, Any],
        limit: int,
        offset: int,
    ) -> dict[str, Any]:
        total = len(items)
        base = self._absolute(path, request)

        def url(off: int) -> str:
            return f"{base}?offset={off}&limit={limit}"

        return {
            "href": url(offset),
            "items": items[offset : offset + limit],
            "limit": limit,
            "next": url(offset + limit) if offset + limit < total else None,
            "offset": offset,
            "previous": url(max(0, offset - limit)) if offset > 0 else None,
            "total": total,
        }

    @staticmethod
    def _int_param(
        request: dict[str, Any], name: str, default: int, *, maximum: int | None = None
    ) -> int:
        raw = request["query"].get(name)
        if raw is None or raw == "":
            value = default
        else:
            try:
                value = int(raw)
            except ValueError:
                raise _HttpError(400, f"Invalid {name}") from None
        if value < 0:
            raise _HttpError(400, f"Invalid {name}")
        if maximum is not None:
            value = min(value, maximum)
        return value

    # ------------------------------------------------------------------ #
    # Endpoint handlers
    # ------------------------------------------------------------------ #
    def _list_playlists(self, request: dict[str, Any]) -> FakeResponse:
        limit = self._int_param(request, "limit", 20, maximum=50)
        offset = self._int_param(request, "offset", 0)
        payloads = [
            self._playlist_payload(playlist, request, include_contents=False)
            for playlist in self._playlists
        ]
        return json_response(
            self._paged(
                payloads,
                path=f"{self.prefix}/me/playlists",
                request=request,
                limit=limit,
                offset=offset,
            )
        )

    def _playlist_items(self, playlist: _Playlist, request: dict[str, Any]) -> FakeResponse:
        limit = self._int_param(request, "limit", 100, maximum=100)
        offset = self._int_param(request, "offset", 0)
        rows = [self._row_payload(row, index) for index, row in enumerate(playlist.rows)]
        return json_response(
            self._paged(
                rows,
                path=f"{self.prefix}/playlists/{playlist.id}/{self.items_key}",
                request=request,
                limit=limit,
                offset=offset,
            )
        )

    def _create_playlist(
        self, request: dict[str, Any], *, owner_id: str = OWNER_ID
    ) -> FakeResponse:
        body: Mapping[str, Any] = request["json"] or {}
        if "name" not in body or not isinstance(body["name"], str):
            raise _HttpError(400, "Missing required field: name")
        self._created_seq += 1
        playlist = _Playlist(
            f"fakepl{self._created_seq}",
            body["name"],
            [],
            owner_id=owner_id,
            public=bool(body.get("public", False)),
            description=body.get("description"),
            collaborative=bool(body.get("collaborative", False)),
        )
        self._add(playlist)
        return json_response(self._playlist_payload(playlist, request), status=201)

    def _add_items(self, playlist: _Playlist, request: dict[str, Any]) -> FakeResponse:
        if playlist.owner_id != OWNER_ID:
            raise _HttpError(403, "You cannot modify this playlist")
        body: Mapping[str, Any] = request["json"] or {}
        uris = body.get("uris")
        if not isinstance(uris, list):
            raise _HttpError(400, "Missing required field: uris")
        if len(uris) > 100:
            raise _HttpError(400, "Invalid limit")
        position = body.get("position")
        if position is not None and not isinstance(position, int):
            raise _HttpError(400, "Invalid position")
        rows: list[dict[str, Any]] = []
        for uri in uris:
            if not isinstance(uri, str) or not uri.startswith("spotify:track:"):
                raise _HttpError(400, f"Invalid track uri: {uri!r}")
            track = self._by_id.get(uri.split(":", 2)[2])
            if track is None:
                raise _HttpError(400, f"Invalid track uri: {uri!r}")
            rows.append({"kind": "track", "track": track})
        if position is None or position >= len(playlist.rows):
            playlist.rows.extend(rows)
        else:
            playlist.rows[position:position] = rows
        playlist.snapshot += 1
        return json_response({"snapshot_id": f"snapshot-{playlist.snapshot}"}, status=202)

    def _saved_tracks(self, request: dict[str, Any]) -> FakeResponse:
        limit = self._int_param(request, "limit", 20, maximum=50)
        offset = self._int_param(request, "offset", 0)
        rows = [
            {
                "added_at": _iso(BASE_TIME - timedelta(days=index)),
                "track": self._track_payload(self.catalog[index % len(self.catalog)]),
            }
            for index in range(120)
        ]
        return json_response(
            self._paged(
                rows, path=f"{self.prefix}/me/tracks", request=request, limit=limit, offset=offset
            )
        )

    def _recently_played(self, request: dict[str, Any]) -> FakeResponse:
        limit = self._int_param(request, "limit", 20, maximum=50)
        items = [
            {
                "context": None,
                "played_at": _iso(PLAYED_TIME - timedelta(minutes=7 * index)),
                "track": self._track_payload(
                    self.catalog[(index + len(self.catalog) - 1) % len(self.catalog)]
                ),
            }
            for index in range(50)
        ][:limit]
        cursors = {
            "after": items[-1]["played_at"] if items else None,
            "before": items[0]["played_at"] if items else None,
        }
        return json_response(
            {
                "href": self._absolute(f"{self.prefix}/me/player/recently-played", request),
                "items": items,
                "limit": limit,
                "next": None,
                "cursors": cursors,
            }
        )

    def _top_tracks(self, request: dict[str, Any]) -> FakeResponse:
        time_range = request["query"].get("time_range", "medium_term")
        if time_range not in ("short_term", "medium_term", "long_term"):
            raise _HttpError(400, "Invalid time_range")
        limit = self._int_param(request, "limit", 20, maximum=50)
        offset = self._int_param(request, "offset", 0)
        ranked = sorted(self.catalog, key=lambda track: (-track.popularity, track.spotify_id))
        rows = [self._track_payload(track) for track in ranked]
        return json_response(
            self._paged(
                rows,
                path=f"{self.prefix}/me/top/tracks",
                request=request,
                limit=limit,
                offset=offset,
            )
        )

    def _search(self, request: dict[str, Any]) -> FakeResponse:
        query = request["query"].get("q", "")
        if not query.strip():
            raise _HttpError(400, "No search query")
        kind = request["query"].get("type", "track")
        if kind != "track":
            raise _HttpError(400, "Invalid type")
        if self.profile == MODERN:
            limit = self._int_param(request, "limit", 5)
            if limit > 10:
                raise _HttpError(400, "Invalid limit")
        else:
            limit = self._int_param(request, "limit", 20, maximum=50)
        offset = self._int_param(request, "offset", 0)
        needle = clean_query(query)
        results = [
            self._track_payload(track)
            for track in self.catalog
            if matches_query(needle, " ".join(track.search_terms))
        ]
        page = self._paged(
            results, path=f"{self.prefix}/search", request=request, limit=limit, offset=offset
        )
        return json_response({"tracks": page})

    # ------------------------------------------------------------------ #
    # Accounts service (spec §2.5)
    # ------------------------------------------------------------------ #
    def register_code(
        self,
        code: str,
        *,
        code_challenge: str | None = None,
        redirect_uri: str | None = None,
        scope: str = DEFAULT_SCOPE,
        expired: bool = False,
    ) -> None:
        """Register an authorization code the token endpoint will accept once."""
        self._auth_codes[code] = {
            "code_challenge": code_challenge,
            "redirect_uri": redirect_uri,
            "scope": scope,
            "used": False,
            "expired": expired,
        }

    def expire_code(self, code: str) -> None:
        """Mark a registered authorization code as expired."""
        self._auth_codes[code]["expired"] = True

    def issue_access_token(self, token: str | None = None, *, scope: str = DEFAULT_SCOPE) -> str:
        """Register an access token accepted by the API side of this fake."""
        self._access_seq += 1
        token = token or f"fake-access-{self._access_seq}"
        self._access_tokens[token] = {"expired": False, "revoked": False, "scope": scope}
        return token

    def issue_refresh_token(self, token: str | None = None, *, scope: str = DEFAULT_SCOPE) -> str:
        """Register a refresh token the ``refresh_token`` grant accepts."""
        self._refresh_seq += 1
        token = token or f"fake-refresh-{self._refresh_seq}"
        self._refresh_tokens[token] = {"revoked": False, "scope": scope}
        return token

    def expire_token(self, token: str) -> None:
        """Force the API to answer 401 for ``token`` until it is refreshed."""
        self._access_tokens.setdefault(token, {"revoked": False, "scope": DEFAULT_SCOPE})[
            "expired"
        ] = True

    def revoke_token(self, token: str) -> None:
        """Revoke an access token (API answers 401)."""
        self._access_tokens.setdefault(token, {"expired": False, "scope": DEFAULT_SCOPE})[
            "revoked"
        ] = True

    def revoke_refresh_token(self, token: str) -> None:
        """Revoke a refresh token (``refresh_token`` grant answers ``invalid_grant``)."""
        self._refresh_tokens.setdefault(token, {"scope": DEFAULT_SCOPE})["revoked"] = True

    def _handle_token(self, request: dict[str, Any]) -> FakeResponse:
        form = request["form"] or {}
        if self.client_ids is not None and form.get("client_id") not in self.client_ids:
            return _token_error(400, "invalid_client", "Invalid client")
        grant = form.get("grant_type")
        if grant == "authorization_code":
            return self._grant_authorization_code(form)
        if grant == "refresh_token":
            return self._grant_refresh_token(form)
        return _token_error(
            400, "unsupported_grant_type", f"grant_type {grant!r} is not supported"
        )

    def _grant_authorization_code(self, form: dict[str, str]) -> FakeResponse:
        code = form.get("code") or ""
        state = self._auth_codes.get(code)
        if state is None or state["used"] or state["expired"]:
            return _token_error(400, "invalid_grant", "Invalid authorization code")
        if state["redirect_uri"] is not None and form.get("redirect_uri") != state["redirect_uri"]:
            return _token_error(400, "invalid_grant", "redirect_uri mismatch")
        if state["code_challenge"] is not None:
            verifier = form.get("code_verifier")
            if not verifier or _s256(verifier) != state["code_challenge"]:
                return _token_error(400, "invalid_grant", "code_verifier mismatch")
        state["used"] = True
        access = self.issue_access_token(scope=state["scope"])
        refresh = self.issue_refresh_token(scope=state["scope"])
        return json_response(
            {
                "access_token": access,
                "expires_in": self.access_token_ttl,
                "refresh_token": refresh,
                "scope": state["scope"],
                "token_type": "Bearer",
            }
        )

    def _grant_refresh_token(self, form: dict[str, str]) -> FakeResponse:
        token = form.get("refresh_token") or ""
        state = self._refresh_tokens.get(token)
        if state is None or state["revoked"]:
            return _token_error(400, "invalid_grant", "Invalid refresh token")
        payload: dict[str, Any] = {
            "access_token": self.issue_access_token(scope=state["scope"]),
            "expires_in": self.access_token_ttl,
            "scope": state["scope"],
            "token_type": "Bearer",
        }
        if self.rotate_refresh_token:
            state["revoked"] = True
            payload["refresh_token"] = self.issue_refresh_token(scope=state["scope"])
        return json_response(payload)


def _api_error(status: int, message: str) -> FakeResponse:
    return json_response({"error": {"status": status, "message": message}}, status=status)


def _token_error(status: int, error: str, description: str) -> FakeResponse:
    return json_response(
        {"error": error, "error_description": description},
        status=status,
        headers={"Cache-Control": "no-store"},
    )
