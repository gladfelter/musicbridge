"""Spotify Web API provider (authorization code + PKCE, official API only).

Endpoint availability depends on when the developer app was created, and this module
targets both vintages:

* **2026 contract** (apps created after 2026-02-11, i.e. any app a user makes today):
  playlist contents live at ``/playlists/{id}/items`` with rows shaped
  ``{added_at, is_local, item: {...}}``; playlist objects expose ``items`` instead of
  ``tracks``; ``popularity``/``available_markets``/``linked_from`` are gone from tracks
  (``external_ids.isrc`` survived the March 2026 revert); ``/search`` is capped at
  ``limit=10``; ``POST /users/{id}/playlists`` no longer exists.
* **Legacy contract** (grandfathered / extended-quota apps): ``/tracks`` endpoints,
  ``tracks.total``, rows shaped ``{track: {...}}``, ``popularity`` present.

``<segment>`` helpers below try ``items`` first and fall back to ``tracks`` on 404, and
row parsing accepts either key, so one build works against both. Two consequences of
the modern contract are surfaced as errors rather than silently empty playlists: the
API only returns contents for playlists you own or collaborate on, and it never
returns ``popularity`` (discovery falls back to last.fm).

``similar()`` is intentionally not implemented: Spotify removed
``/v1/recommendations``, ``/v1/audio-features`` and ``/v1/artists/{id}/related-artists``
for new apps, so discovery uses YouTube Music radio plus last.fm instead and falls back
to a local co-occurrence model built from your own playlists.
"""

from __future__ import annotations

import time
from typing import Iterable, Iterator

import httpx

from ..config import Config, spotify_api_base
from ..models import PlayEvent, Playlist, PlaylistRef, Track, parse_time
from ..textnorm import clean_title, primary_artist
from .base import NotAuthenticated, Provider, ProviderError, ProviderHTTPError

# Endpoints move. The 2026 Web API renamed playlist contents from ``tracks`` to
# ``items`` (and the row key from ``track`` to ``item``); grandfathered /
# extended-quota apps still speak the old shape. We try the modern path first and
# fall back on 404 so a single build works against both contracts.
PLAYLIST_ITEMS_SEGMENT = "items"
PLAYLIST_ITEMS_LEGACY_SEGMENT = "tracks"


def _item_payload(row: dict) -> dict | None:
    """Extract the track payload from a playlist row in either API vintage."""
    if not isinstance(row, dict):
        return None
    payload = row.get("item", row.get("track"))
    if not isinstance(payload, dict):
        return None
    if payload.get("is_local") or row.get("is_local"):
        return None
    if payload.get("type") not in (None, "track"):
        return None
    return payload


def _track_uri(track: Track) -> str:
    """Playlist writes take Spotify URIs, not bare ids. Accept either input."""
    provider_id = (track.provider_id or "").strip()
    if provider_id.startswith("spotify:"):
        return provider_id
    return f"spotify:track:{provider_id}"


def _paging_total(container: dict | None) -> int | None:
    if not isinstance(container, dict):
        return None
    total = container.get("total")
    return int(total) if isinstance(total, (int, float)) else None


def _track_from_api(obj: dict) -> Track | None:
    if not obj or obj.get("is_local") or obj.get("type") not in (None, "track"):
        return None
    name = obj.get("name")
    if not name:
        return None
    artists = tuple(a.get("name", "") for a in obj.get("artists") or [] if a.get("name"))
    album = (obj.get("album") or {}).get("name")
    return Track(
        title=name,
        artists=artists,
        album=album,
        duration_ms=obj.get("duration_ms"),
        isrc=(obj.get("external_ids") or {}).get("isrc"),
        provider="spotify",
        provider_id=obj.get("id"),
        url=(obj.get("external_urls") or {}).get("spotify"),
        popularity=(obj.get("popularity") / 100) if obj.get("popularity") is not None else None,
    )


class SpotifyProvider(Provider):
    name = "spotify"

    def __init__(
        self,
        cfg: Config,
        token: dict | None = None,
        http: httpx.Client | None = None,
        api_base: str | None = None,
    ) -> None:
        self.cfg = cfg
        self._token = token
        self._http = http or httpx.Client(timeout=30.0, headers={"User-Agent": "musicbridge/0.1"})
        self._api = (api_base or spotify_api_base()).rstrip("/")
        self._me: dict | None = None

    # -- plumbing ---------------------------------------------------------- #
    @classmethod
    def from_config(cls, cfg: Config) -> "SpotifyProvider":
        from ..auth import spotify_load_token

        return cls(cfg, token=spotify_load_token(cfg))

    def is_authenticated(self) -> bool:
        return bool(self._token and self._token.get("access_token"))

    def _access_token(self) -> str:
        if not self._token:
            raise NotAuthenticated(
                "Spotify is not connected. Run `musicbridge auth spotify` (guided browser flow)."
            )
        obtained = int(self._token.get("obtained_at", 0))
        if time.time() > obtained + int(self._token.get("expires_in", 3600)) - 60:
            from ..auth import AuthError, spotify_refresh, spotify_token_path
            from ..config import write_private_json

            try:
                self._token = spotify_refresh(self.cfg, self._token["refresh_token"], client=self._http)
            except AuthError as exc:
                raise NotAuthenticated(
                    f"the stored Spotify token could not be refreshed ({exc}). "
                    f"Run `musicbridge auth spotify` to reconnect."
                ) from exc
            write_private_json(spotify_token_path(), self._token)
        return self._token["access_token"]

    def _request(self, method: str, path: str, **kwargs) -> httpx.Response:
        url = path if path.startswith("http") else f"{self._api}{path}"
        for attempt in range(2):
            headers = {"Authorization": f"Bearer {self._access_token()}"}
            response = self._http.request(method, url, headers=headers, **kwargs)
            if response.status_code == 401 and attempt == 0:
                self._token = {**(self._token or {}), "obtained_at": 0}  # force refresh
                continue
            if response.status_code == 429:
                retry_after = int(response.headers.get("Retry-After", "1"))
                time.sleep(min(retry_after, 10))
                continue
            if response.status_code == 403:
                # Keep the status so callers can add endpoint-specific context (a 403 on
                # playlist contents usually means ownership, not a missing scope).
                raise ProviderHTTPError(
                    f"Spotify refused {method} {path} (403). The app may be missing a scope — "
                    f"re-run `musicbridge auth spotify` and approve all requested scopes. "
                    f"Details: {response.text[:300]}",
                    status=403,
                    body=response.text,
                )
            if response.status_code >= 400:
                raise ProviderHTTPError(
                    f"Spotify {method} {path} failed ({response.status_code}): {response.text[:300]}",
                    status=response.status_code,
                    body=response.text,
                )
            return response
        raise ProviderError(f"Spotify {method} {path} kept failing (rate limit or auth)")

    def _get(self, path: str, **params) -> dict:
        params = {k: v for k, v in params.items() if v is not None}
        response = self._request("GET", path, params=params)
        try:
            return response.json()
        except ValueError as exc:  # malformed JSON from the API or a proxy
            raise ProviderHTTPError(
                f"Spotify returned a non-JSON body for GET {path} ({response.status_code}): "
                f"{response.text[:200]!r}",
                status=response.status_code,
                body=response.text,
            ) from exc

    def _paginate(self, path: str, limit: int | None = None, page: int = 50, **params) -> Iterator[dict]:
        offset = 0
        fetched = 0
        while True:
            size = page if limit is None else min(page, limit - fetched)
            if size <= 0:
                return
            payload = self._get(path, limit=size, offset=offset, **params)
            items = payload.get("items") or []
            for item in items:
                yield item
            fetched += len(items)
            if not items or payload.get("next") is None:
                return
            offset += len(items)

    # -- identity ---------------------------------------------------------- #
    def whoami(self) -> dict:
        if self._me is None:
            self._me = self._get("/me")
        # ``product`` and friends were removed from GET /me in the 2026 contract.
        return {
            "provider": self.name,
            "account": self._me.get("display_name") or self._me.get("id"),
            "id": self._me.get("id"),
            "product": self._me.get("product"),
            "url": (self._me.get("external_urls") or {}).get("spotify"),
        }

    # -- playlists --------------------------------------------------------- #
    def list_playlists(self, limit: int | None = None) -> list[PlaylistRef]:
        refs: list[PlaylistRef] = []
        for item in self._paginate("/me/playlists", limit=limit):
            if not item or not item.get("id"):
                continue
            refs.append(
                PlaylistRef(
                    name=item.get("name") or "(untitled)",
                    provider=self.name,
                    provider_id=item["id"],
                    track_count=_paging_total(item.get("items") or item.get("tracks")),
                    owner=(item.get("owner") or {}).get("id"),
                    public=item.get("public"),
                    url=(item.get("external_urls") or {}).get("spotify"),
                )
            )
        return refs

    def get_playlist(self, ref: str | PlaylistRef) -> Playlist:
        if isinstance(ref, PlaylistRef):
            ref_obj = ref
        else:
            ref_obj = self.resolve_playlist_ref(ref)
        meta = self._get(f"/playlists/{ref_obj.provider_id}")
        tracks: list[Track] = []
        rows, segment = self._playlist_rows(ref_obj.provider_id)
        for row in rows:
            payload = _item_payload(row or {})
            track = _track_from_api(payload or {}) if payload else None
            if track:
                tracks.append(track)
        resolved = PlaylistRef(
            name=meta.get("name") or ref_obj.name,
            provider=self.name,
            provider_id=ref_obj.provider_id,
            track_count=len(tracks),
            owner=(meta.get("owner") or {}).get("id"),
            public=meta.get("public"),
            url=(meta.get("external_urls") or {}).get("spotify"),
        )
        return Playlist(ref=resolved, tracks=tracks, description=meta.get("description"))

    def _playlist_rows(self, playlist_id: str, page: int = 100) -> tuple[list[dict], str]:
        """Fetch playlist rows, preferring the modern ``/items`` endpoint.

        Modern dev-mode apps receive playlist contents only for playlists they own or
        collaborate on; for anything else the API returns metadata without items, which
        surfaces here as a 404 on the contents endpoint.
        """
        errors: list[str] = []
        for segment in (PLAYLIST_ITEMS_SEGMENT, PLAYLIST_ITEMS_LEGACY_SEGMENT):
            try:
                return list(self._paginate(f"/playlists/{playlist_id}/{segment}", page=page)), segment
            except ProviderHTTPError as exc:
                if exc.status == 403:
                    # Documented 2026 behaviour for contents you may not read; also what a
                    # missing playlist-read scope looks like, so name both possibilities.
                    raise ProviderError(
                        f"Spotify refused access to the contents of playlist {playlist_id!r} (403). "
                        f"In the 2026 API only playlists you own or collaborate on expose their items — "
                        f"a playlist you merely follow returns metadata only. Copy/save it to your "
                        f"library first. If it *is* yours, re-run `musicbridge auth spotify` so the "
                        f"playlist-read-private / playlist-read-collaborative scopes are granted."
                    ) from exc
                if exc.status == 404:
                    errors.append(segment)
                    continue
                raise
        raise ProviderError(
            f"Spotify returned no playlist contents for {playlist_id!r}. The 2026 API only exposes "
            f"items for playlists you own or collaborate on; a playlist you merely follow reports "
            f"metadata only. Save/copy it to your library first. (tried: {', '.join(errors)})"
        )

    def create_playlist(
        self,
        name: str,
        tracks: Iterable[Track],
        description: str | None = None,
        public: bool = False,
    ) -> Playlist:
        me = self.whoami()
        body = {"name": name, "public": public}
        if description:
            body["description"] = description[:300]
        # POST /users/{id}/playlists was removed in the 2026 contract; /me/playlists is the
        # only supported creation endpoint for both profiles.
        created = self._request("POST", "/me/playlists", json=body).json()
        playlist_id = created["id"]

        uris = [_track_uri(t) for t in tracks if t.provider_id and t.provider == self.name]
        for start in range(0, len(uris), 100):
            self._add_items(playlist_id, uris[start : start + 100])

        ref = PlaylistRef(
            name=created.get("name") or name,
            provider=self.name,
            provider_id=playlist_id,
            track_count=len(uris),
            owner=me["id"],
            public=public,
            url=(created.get("external_urls") or {}).get("spotify"),
        )
        return Playlist(ref=ref, tracks=[t for t in tracks if t.provider_id], description=description)

    def _add_items(self, playlist_id: str, uris: list[str]) -> None:
        """Append up to 100 URIs, preferring the modern ``/items`` endpoint."""
        for segment in (PLAYLIST_ITEMS_SEGMENT, PLAYLIST_ITEMS_LEGACY_SEGMENT):
            try:
                self._request("POST", f"/playlists/{playlist_id}/{segment}", json={"uris": uris})
                return
            except ProviderHTTPError as exc:
                if exc.status == 404:
                    continue
                raise

    # -- catalog ----------------------------------------------------------- #
    def _search_query(self, track: Track) -> list[str]:
        def quoted(value: str) -> str:
            # Spotify's field filters break on unbalanced quotes.
            return '"' + value.replace('"', "") + '"'

        artist = primary_artist(track.artist_str)
        normalised = clean_title(track.title) or track.title
        queries = []
        if artist:
            # Normalised title first: "Glass Corridor" should win over the
            # "(Remastered 2019)" edition name the source platform used.
            queries.append(f"track:{quoted(normalised)} artist:{quoted(artist)}")
            queries.append(f"track:{quoted(track.title)} artist:{quoted(artist)}")
            queries.append(f"{quoted(normalised)} artist:{quoted(artist)}")
        queries.append(f"{quoted(normalised)} {track.artist_str}".strip())
        queries.append(normalised)
        return list(dict.fromkeys(query for query in queries if query))

    def search(self, track: Track, limit: int = 8) -> list[Track]:
        # The 2026 contract caps /search at limit=10 (it used to be 50). Clamp rather
        # than fail: requesting 11+ is a client bug we can absorb here.
        limit = max(1, min(int(limit), 10))
        seen: set[str] = set()
        out: list[Track] = []
        for query in self._search_query(track):
            payload = self._get("/search", q=query, type="track", limit=limit)
            items = ((payload.get("tracks") or {}).get("items")) or []
            for item in items:
                candidate = _track_from_api(item)
                if candidate and candidate.provider_id not in seen:
                    seen.add(candidate.provider_id or "")
                    out.append(candidate)
            if len(out) >= limit:
                break
        return out

    # -- library ----------------------------------------------------------- #
    def liked_tracks(self, limit: int | None = None) -> list[Track]:
        out = []
        for item in self._paginate("/me/tracks", limit=limit, page=50):
            track = _track_from_api((item or {}).get("track") or {})
            if track:
                out.append(track)
        return out

    def recent_plays(self, limit: int = 50) -> list[PlayEvent]:
        payload = self._get("/me/player/recently-played", limit=min(limit, 50))
        events: list[PlayEvent] = []
        for item in payload.get("items") or []:
            track = _track_from_api(item.get("track") or {})
            played_at = parse_time(item.get("played_at"))
            if track and played_at:
                events.append(PlayEvent(track=track, played_at=played_at, source="spotify-recently-played"))
        return events

    def top_tracks(self, limit: int = 50, time_range: str = "medium_term") -> list[Track]:
        payload = self._get("/me/top/tracks", limit=min(limit, 50), time_range=time_range)
        return [t for t in (_track_from_api(i) for i in payload.get("items") or []) if t]

    def close(self) -> None:
        self._http.close()


def track_key(track: Track) -> str:
    return f"{primary_artist(track.artist_str)}|{track.title.lower()}"


__all__ = [
    "SpotifyProvider",
    "_track_from_api",
    "_item_payload",
    "_paging_total",
    "_track_uri",
    "track_key",
]
