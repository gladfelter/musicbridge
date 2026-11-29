"""YouTube Music provider built on `ytmusicapi`.

Why not the official YouTube Data API v3? It cannot see your YT Music library,
uploads, liked songs or listening history — only public YouTube playlists. Every
practical YT Music client (including the ones you already use) speaks the internal
`music.youtube.com` browse protocol, which `ytmusicapi` wraps.

Auth options, both guided:
  * Google OAuth device flow  -> `musicbridge auth ytmusic`      (recommended)
  * Browser request headers   -> `musicbridge auth ytmusic --browser`  (needed for uploads)
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

from ..config import Config, credential_path, read_json
from ..models import PlayEvent, Playlist, PlaylistRef, Track
from ..textnorm import clean_title
from .base import NotAuthenticated, Provider, ProviderError

# Music video types ytmusicapi reports. We keep art tracks, official videos, official
# source audio and privatly-owned uploads; UGC (fan uploads) and podcast episodes are
# not songs and must not end up in a playlist.
_SONG_VIDEO_TYPES = {
    None,
    "MUSIC_VIDEO_TYPE_ATV",
    "MUSIC_VIDEO_TYPE_OMV",
    "MUSIC_VIDEO_TYPE_OFFICIAL_SOURCE_MUSIC",
    "MUSIC_VIDEO_TYPE_PRIVATELY_OWNED_TRACK",
}
_NON_SONG_VIDEO_TYPES = {"MUSIC_VIDEO_TYPE_UGC", "MUSIC_VIDEO_TYPE_PODCAST_EPISODE"}


def _artists(entry: dict) -> tuple[str, ...]:
    raw = entry.get("artists") or entry.get("artist")
    if isinstance(raw, str):
        return (raw,)
    names = []
    for artist in raw or []:
        if isinstance(artist, dict):
            name = artist.get("name") or artist.get("text")
            if name:
                names.append(name)
        elif isinstance(artist, str):
            names.append(artist)
    return tuple(names)


def _track(entry: dict) -> Track | None:
    if not isinstance(entry, dict):
        return None
    video_id = entry.get("videoId") or entry.get("videoId".lower())
    title = entry.get("title")
    if not title:
        return None
    album = entry.get("album")
    album_name = album.get("name") if isinstance(album, dict) else album if isinstance(album, str) else None
    seconds = entry.get("duration_seconds") or entry.get("duration")
    duration_ms = int(seconds * 1000) if isinstance(seconds, (int, float)) and seconds else None
    return Track(
        title=title,
        artists=_artists(entry),
        album=album_name,
        duration_ms=duration_ms,
        isrc=entry.get("isrc"),
        provider="ytmusic",
        provider_id=video_id,
        url=f"https://music.youtube.com/watch?v={video_id}" if video_id else None,
    )


def _as_int(value: Any) -> int | None:
    """ytmusicapi returns library playlist counts as strings ("4")."""
    try:
        return int(value) if value is not None and value != "" else None
    except (TypeError, ValueError):
        return None


def _is_song(entry: dict) -> bool:
    video_type = entry.get("videoType")
    if video_type in _NON_SONG_VIDEO_TYPES:
        return False
    return video_type in _SONG_VIDEO_TYPES


def _played_at(value: Any) -> datetime | None:
    """YT Music history returns human labels: 'Today', 'Yesterday', '3 days ago', or a date."""
    now = datetime.now(timezone.utc)
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(
            value / 1000 if value > 10_000_000_000 else value, tz=timezone.utc
        )
    text = str(value).strip().lower()
    if not text:
        return None
    if text in ("today", "just now"):
        return now
    if text == "yesterday":
        return now - timedelta(days=1)
    relative = re.match(r"(\d+)\s+(minute|hour|day|week|month|year)s?\s+ago", text)
    if relative:
        amount, unit = int(relative.group(1)), relative.group(2)
        return now - {
            "minute": timedelta(minutes=amount),
            "hour": timedelta(hours=amount),
            "day": timedelta(days=amount),
            "week": timedelta(weeks=amount),
            "month": timedelta(days=30 * amount),
            "year": timedelta(days=365 * amount),
        }[unit]
    for fmt in ("%b %d, %Y", "%Y-%m-%d", "%b %d, %Y, %I:%M:%S %p"):
        try:
            return datetime.strptime(str(value).strip(), fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


class YTMusicProvider(Provider):
    name = "ytmusic"

    def __init__(self, cfg: Config, client: Any | None = None) -> None:
        self.cfg = cfg
        self._client = client
        self._auth_kind: str | None = None
        self._me: dict | None = None

    # -- auth -------------------------------------------------------------- #
    def _build_client(self) -> Any:
        from ytmusicapi import OAuthCredentials, YTMusic

        oauth_token = read_json(credential_path("ytmusic_oauth.json"))
        if oauth_token and oauth_token.get("refresh_token"):
            client_id = oauth_token.get("client_id") or self.cfg.ytmusic_client_id
            client_secret = self.cfg.ytmusic_client_secret
            if not (client_id and client_secret):
                raise NotAuthenticated(
                    "found a YouTube Music OAuth token but the client id/secret are missing from config. "
                    "Re-run `musicbridge auth ytmusic`."
                )
            self._auth_kind = "oauth"
            # Pass the *path*, not the dict: ytmusicapi records it as the token's local
            # cache, so a refreshed access token is written back to disk instead of being
            # re-fetched on every run. The first parameter is `auth` (there is no
            # `token=` keyword), and it accepts either a path or a token dict.
            return YTMusic(
                auth=str(credential_path("ytmusic_oauth.json")),
                oauth_credentials=OAuthCredentials(client_id, client_secret),
            )
        headers = read_json(credential_path("ytmusic_headers.json"))
        if headers:
            self._auth_kind = "browser"
            return YTMusic(str(credential_path("ytmusic_headers.json")))
        self._auth_kind = "anonymous"
        return YTMusic()

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = self._build_client()
        return self._client

    def is_authenticated(self) -> bool:
        oauth = credential_path("ytmusic_oauth.json")
        headers = credential_path("ytmusic_headers.json")
        return bool(
            (oauth.exists() and (read_json(oauth) or {}).get("refresh_token")) or headers.exists()
        )

    def _require_auth(self, what: str) -> None:
        if not self.is_authenticated():
            raise NotAuthenticated(
                f"YouTube Music is not connected, so {what} is unavailable. "
                f"Run `musicbridge auth ytmusic` for the guided Google device flow."
            )

    def whoami(self) -> dict:
        if self._me is None:
            try:
                account = self.client.get_account_info()
            except Exception as exc:  # noqa: BLE001 - ytmusicapi raises various types
                raise ProviderError(f"could not read YouTube Music account info: {exc}") from exc
            self._me = account
        return {
            "provider": self.name,
            "account": self._me.get("accountName") or self._me.get("channelHandle"),
            "id": self._me.get("channelHandle"),
            "auth": self._auth_kind or ("oauth" if self.is_authenticated() else "anonymous"),
        }

    # -- playlists --------------------------------------------------------- #
    def list_playlists(self, limit: int | None = None) -> list[PlaylistRef]:
        self._require_auth("listing your playlists")
        raw = self.client.get_library_playlists(limit=limit)
        refs = []
        for item in raw or []:
            playlist_id = item.get("playlistId")
            if not playlist_id:
                continue
            refs.append(
                PlaylistRef(
                    name=item.get("title") or "(untitled)",
                    provider=self.name,
                    provider_id=playlist_id,
                    track_count=_as_int(item.get("count")),
                    owner=None,
                    public=None,
                    url=f"https://music.youtube.com/playlist?list={playlist_id}",
                )
            )
        return refs

    def get_playlist(self, ref: str | PlaylistRef) -> Playlist:
        self._require_auth("reading playlists")
        ref_obj = ref if isinstance(ref, PlaylistRef) else self.resolve_playlist_ref(ref)
        raw = self.client.get_playlist(ref_obj.provider_id, limit=None)
        tracks = [t for t in (_track(item) for item in raw.get("tracks") or []) if t]
        resolved = PlaylistRef(
            name=raw.get("title") or ref_obj.name,
            provider=self.name,
            provider_id=ref_obj.provider_id,
            track_count=len(tracks),
            owner=(raw.get("author") or {}).get("name"),
            public=raw.get("privacy") == "PUBLIC",
            url=ref_obj.url or f"https://music.youtube.com/playlist?list={ref_obj.provider_id}",
        )
        return Playlist(ref=resolved, tracks=tracks, description=raw.get("description"))

    def create_playlist(
        self,
        name: str,
        tracks: Iterable[Track],
        description: str | None = None,
        public: bool = False,
    ) -> Playlist:
        self._require_auth("creating playlists")
        ordered = list(tracks)
        video_ids = [t.provider_id for t in ordered if t.provider_id]
        if not video_ids:
            raise ProviderError("no YouTube Music video ids to write (match the tracks first)")
        # ytmusicapi caps create payloads; write the first chunk on create, append the rest.
        chunk, rest = video_ids[:100], video_ids[100:]
        playlist_id = self.client.create_playlist(
            name,
            description or "",
            privacy_status="PUBLIC" if public else "PRIVATE",
            video_ids=chunk,
        )
        # ytmusicapi returns a dict instead of an id when YouTube rejects the write.
        if not isinstance(playlist_id, str) or not playlist_id:
            raise ProviderError(f"YouTube Music rejected the playlist creation: {playlist_id!r}")
        for start in range(0, len(rest), 100):
            self.client.add_playlist_items(playlist_id, videoIds=rest[start : start + 100])
        ref = PlaylistRef(
            name=name,
            provider=self.name,
            provider_id=playlist_id,
            track_count=len(video_ids),
            public=public,
            url=f"https://music.youtube.com/playlist?list={playlist_id}",
        )
        return Playlist(ref=ref, tracks=[t for t in ordered if t.provider_id], description=description)

    # -- catalog ----------------------------------------------------------- #
    def search(self, track: Track, limit: int = 8) -> list[Track]:
        # Search engines tolerate release suffixes, but not forever: query the
        # normalised title first ("Glass Corridor" beats "Glass Corridor (Remastered
        # 2019)") and fall back to the raw title so exact uploads still match.
        normalised = clean_title(track.title) or track.title
        queries = [
            f"{normalised} {track.artist_str}".strip(),
            f"{track.title} {track.artist_str}".strip(),
            normalised,
            track.title,
        ]
        queries = list(dict.fromkeys(query for query in queries if query))
        seen: set[str] = set()
        out: list[Track] = []
        for query in queries:
            try:
                results = self.client.search(query, filter="songs", limit=limit)
            except Exception as exc:  # noqa: BLE001
                raise ProviderError(f"YouTube Music search failed for {query!r}: {exc}") from exc
            for item in results or []:
                candidate = _track(item)
                if candidate and candidate.provider_id not in seen:
                    seen.add(candidate.provider_id or "")
                    out.append(candidate)
            if len(out) >= limit:
                break
        return out

    def similar(self, track: Track, limit: int = 20) -> list[Track]:
        """YouTube Music 'radio': the same related-track graph the YT Music UI uses."""
        if not track.provider_id:
            return []
        try:
            payload = self.client.get_watch_playlist(videoId=track.provider_id, limit=limit + 1, radio=True)
        except Exception:  # noqa: BLE001 - radio is best effort
            return []
        out: list[Track] = []
        for item in payload.get("tracks") or []:
            candidate = _track(item)
            if not candidate or candidate.provider_id == track.provider_id:
                continue
            if not _is_song(item):
                continue
            out.append(candidate)
            if len(out) >= limit:
                break
        return out

    # -- library ----------------------------------------------------------- #
    def liked_tracks(self, limit: int | None = None) -> list[Track]:
        self._require_auth("reading liked songs")
        payload = self.client.get_liked_songs(limit=limit)
        items = payload.get("tracks") if isinstance(payload, dict) else payload
        return [t for t in (_track(i) for i in items or []) if t]

    def recent_plays(self, limit: int = 200) -> list[PlayEvent]:
        self._require_auth("reading listening history")
        raw = self.client.get_history() or []
        events: list[PlayEvent] = []
        for item in raw[:limit]:
            if not _is_song(item):
                continue
            track = _track(item)
            played_at = _played_at(item.get("played"))
            if track and played_at:
                events.append(
                    PlayEvent(track=track, played_at=played_at, source="ytmusic-history", platform="ytmusic")
                )
        return events


__all__ = ["YTMusicProvider", "_track", "_played_at", "_is_song", "_as_int"]
