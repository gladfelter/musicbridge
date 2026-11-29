"""Provider interface shared by Spotify, YouTube Music and the offline demo backend."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Iterable

from ..models import PlayEvent, Playlist, PlaylistRef, Track


class ProviderError(RuntimeError):
    """Raised for provider-specific failures with an actionable hint."""


class NotAuthenticated(ProviderError):
    pass


class ProviderHTTPError(ProviderError):
    """Provider error carrying the HTTP status, so callers can fall back on 404s."""

    def __init__(self, message: str, status: int, body: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.body = body


class Provider(ABC):
    name: str = "provider"

    # -- identity ---------------------------------------------------------- #
    @abstractmethod
    def whoami(self) -> dict:
        """Return {'account': ..., 'id': ..., ...} for the connected account."""

    @abstractmethod
    def is_authenticated(self) -> bool: ...

    # -- playlists --------------------------------------------------------- #
    @abstractmethod
    def list_playlists(self, limit: int | None = None) -> list[PlaylistRef]: ...

    @abstractmethod
    def get_playlist(self, ref: str | PlaylistRef) -> Playlist:
        """Load a playlist by provider id, or by (case-insensitive) name."""

    @abstractmethod
    def create_playlist(
        self,
        name: str,
        tracks: Iterable[Track],
        description: str | None = None,
        public: bool = False,
    ) -> Playlist:
        """Create a playlist and append tracks in the given order. Returns what was actually written."""

    # -- catalog ----------------------------------------------------------- #
    @abstractmethod
    def search(self, track: Track, limit: int = 8) -> list[Track]:
        """Search the catalog for candidate matches of `track`."""

    def similar(self, track: Track, limit: int = 20) -> list[Track]:
        """Tracks similar to `track` (radio / related). Optional capability."""
        return []

    # -- library ----------------------------------------------------------- #
    def liked_tracks(self, limit: int | None = None) -> list[Track]:
        return []

    def recent_plays(self, limit: int = 50) -> list[PlayEvent]:
        return []

    def close(self) -> None:
        return None

    def resolve_playlist_ref(self, query: str) -> PlaylistRef:
        """Match a playlist by exact name, then unique substring, then provider id."""
        playlists = self.list_playlists()
        by_id = {p.provider_id: p for p in playlists}
        if query in by_id:
            return by_id[query]
        lowered = query.strip().lower()
        exact = [p for p in playlists if p.name.strip().lower() == lowered]
        if len(exact) == 1:
            return exact[0]
        partial = [p for p in playlists if lowered in p.name.lower()]
        if len(partial) == 1:
            return partial[0]
        if not partial:
            names = ", ".join(repr(p.name) for p in playlists[:12])
            raise ProviderError(f"no playlist matching {query!r} on {self.name}. Known playlists: {names}")
        names = ", ".join(repr(p.name) for p in partial[:12])
        raise ProviderError(f"{query!r} is ambiguous on {self.name}: {names}")


def require(provider: Provider | None, name: str) -> Provider:
    if provider is None:
        raise ProviderError(f"unknown provider {name!r}")
    if not provider.is_authenticated():
        raise NotAuthenticated(f"{name} is not connected yet. Run `musicbridge auth {name}` first.")
    return provider
