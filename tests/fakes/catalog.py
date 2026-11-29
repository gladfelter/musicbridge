"""Shared fictional catalog + deterministic id helpers for the backend fakes.

The data lives in ``tests/fakes/data/demo_catalog.json``, a snapshot of
``src/musicbridge/data/demo_catalog.json`` (see ``CONTRACT-NOTES.md``). Every fake
derives its payloads from this one list so cross-fake scenarios line up: a track
that Spotify serves and YouTube Music serves describe the same song.

Identifiers are deterministic functions of the catalog entry:

* Spotify track   ``trk-<isrc>``          (spec §2.7)
* Spotify artist  ``art-<slug>``          (spec §2.7)
* Spotify album   ``alb-<slug>``          (spec §2.7)
* YouTube Music   ``yt-<title slug>``     (spec §3.1 ids are illustrative)

No wall clock, no randomness: the same JSON always yields the same ids.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

DATA_PATH = Path(__file__).resolve().parent / "data" / "demo_catalog.json"

#: Catalog entries dropped by ``sparse_catalog=True`` so transfers have real misses.
SPARSE_TITLES: tuple[str, ...] = ("Salt Window", "Quiet Machinery")


def slug(text: str) -> str:
    """Deterministic lowercase id fragment for a display string."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "x"


def format_duration(seconds: int) -> str:
    """``244`` -> ``"4:04"`` (the shape YouTube Music returns)."""
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}:{rest:02d}"


def format_playlist_duration(seconds: int) -> str:
    """Humanised playlist duration, e.g. ``"19 minutes"``."""
    minutes = max(1, round(int(seconds) / 60))
    if minutes >= 60:
        hours = round(minutes / 60)
        return f"{hours} hour" + ("" if hours == 1 else "s")
    return f"{minutes} minute" + ("" if minutes == 1 else "s")


@dataclass(frozen=True)
class CatalogTrack:
    """One catalog entry plus the per-platform ids the fakes derive from it."""

    title: str
    artists: tuple[str, ...]
    album: str
    duration_seconds: int
    isrc: str
    tags: tuple[str, ...]
    popularity: float
    spotify_title: str
    ytmusic_title: str

    @property
    def primary_artist(self) -> str:
        return self.artists[0]

    @property
    def artist_str(self) -> str:
        return ", ".join(self.artists)

    @property
    def spotify_id(self) -> str:
        return f"trk-{self.isrc}"

    @property
    def artist_id(self) -> str:
        return f"art-{slug(self.primary_artist)}"

    @property
    def album_id(self) -> str:
        return f"alb-{slug(self.album)}"

    @property
    def video_id(self) -> str:
        # Derived from the canonical title so ids stay stable across platform variants.
        return f"yt-{slug(self.title)}"

    @property
    def duration_text(self) -> str:
        return format_duration(self.duration_seconds)

    @property
    def search_terms(self) -> tuple[str, ...]:
        """Every text surface a search should be able to match on."""
        titles = {self.title, self.ytmusic_title}
        if self.spotify_title:
            titles.add(self.spotify_title)
        return tuple(sorted(titles)) + self.artists + (self.album,) + self.tags


def _track_from_entry(entry: dict) -> CatalogTrack:
    return CatalogTrack(
        title=entry["title"],
        artists=tuple(entry["artists"]),
        album=entry["album"],
        duration_seconds=int(entry["duration_seconds"]),
        isrc=entry["isrc"],
        tags=tuple(entry.get("tags") or ()),
        popularity=float(entry.get("popularity") or 0.0),
        spotify_title=entry.get("spotify_variant") or entry["title"],
        ytmusic_title=entry.get("ytmusic_variant") or entry["title"],
    )


@lru_cache(maxsize=4)
def _load(path: str, sparse: bool) -> tuple[CatalogTrack, ...]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    tracks = [_track_from_entry(entry) for entry in raw]
    if sparse:
        tracks = [track for track in tracks if track.title not in SPARSE_TITLES]
    return tuple(tracks)


def load_catalog(*, sparse: bool = False, path: Path | None = None) -> list[CatalogTrack]:
    """Return the demo catalog, optionally without the ``SPARSE_TITLES`` entries."""
    return list(_load(str(path or DATA_PATH), sparse))


def tokenize(text: str) -> list[str]:
    """Lowercase word tokens used by the fake search implementations."""
    return re.findall(r"[a-z0-9&]+", text.lower())


def matches_query(query: str, haystack: str) -> bool:
    """True when every token of ``query`` occurs in ``haystack`` (order-free)."""
    tokens = tokenize(query)
    if not tokens:
        return False
    hay = tokenize(haystack)
    if not hay:
        return False
    hay_text = " ".join(hay)
    return all(token in hay_text for token in tokens)


def clean_query(query: str) -> str:
    """Strip Spotify field filters and quotes: ``track:"X" artist:"Y"`` -> ``X Y``."""
    without_fields = re.sub(r"\b(?:track|artist|album):", " ", query)
    return without_fields.replace('"', " ")
