"""Provider-neutral data model.

Every provider converts its native payloads into these objects so that matching,
transfer, discovery and indexing stay platform independent.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
from datetime import datetime, timezone
from typing import Iterable


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    value = value.strip()
    return value or None


@dataclass(frozen=True)
class Track:
    """A track as seen through one provider."""

    title: str
    artists: tuple[str, ...] = ()
    album: str | None = None
    duration_ms: int | None = None
    isrc: str | None = None
    provider: str | None = None
    provider_id: str | None = None
    url: str | None = None
    popularity: float | None = None

    def __post_init__(self) -> None:  # normalise messy provider payloads
        object.__setattr__(self, "title", (self.title or "").strip())
        object.__setattr__(self, "artists", tuple(a.strip() for a in self.artists if a and a.strip()))
        object.__setattr__(self, "album", _clean(self.album))
        object.__setattr__(self, "isrc", (self.isrc or "").strip().upper() or None)

    @property
    def artist_str(self) -> str:
        return ", ".join(self.artists)

    def with_provider(self, provider: str, provider_id: str | None, url: str | None = None) -> "Track":
        return replace(self, provider=provider, provider_id=provider_id, url=url or self.url)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "artists": list(self.artists),
            "album": self.album,
            "duration_ms": self.duration_ms,
            "isrc": self.isrc,
            "provider": self.provider,
            "provider_id": self.provider_id,
            "url": self.url,
            "popularity": self.popularity,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Track":
        return cls(
            title=data.get("title") or "",
            artists=tuple(data.get("artists") or ()),
            album=data.get("album"),
            duration_ms=data.get("duration_ms"),
            isrc=data.get("isrc"),
            provider=data.get("provider"),
            provider_id=data.get("provider_id"),
            url=data.get("url"),
            popularity=data.get("popularity"),
        )


@dataclass(frozen=True)
class PlaylistRef:
    """Lightweight playlist identity, used for listing and lookup by name."""

    name: str
    provider: str
    provider_id: str
    track_count: int | None = None
    owner: str | None = None
    public: bool | None = None
    url: str | None = None

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "provider": self.provider,
            "provider_id": self.provider_id,
            "track_count": self.track_count,
            "owner": self.owner,
            "public": self.public,
            "url": self.url,
        }


@dataclass
class Playlist:
    ref: PlaylistRef
    tracks: list[Track] = field(default_factory=list)
    description: str | None = None

    def __len__(self) -> int:
        return len(self.tracks)

    @property
    def name(self) -> str:
        return self.ref.name

    @property
    def provider(self) -> str:
        return self.ref.provider


@dataclass(frozen=True)
class PlayEvent:
    """One listen. `played_at` is always timezone-aware UTC."""

    track: Track
    played_at: datetime
    ms_played: int | None = None
    source: str = "api"
    skipped: bool | None = None
    platform: str | None = None
    country: str | None = None

    def __post_init__(self) -> None:
        if self.played_at.tzinfo is None:
            object.__setattr__(self, "played_at", self.played_at.replace(tzinfo=timezone.utc))
        else:
            object.__setattr__(self, "played_at", self.played_at.astimezone(timezone.utc))


@dataclass
class MatchResult:
    """Outcome of resolving one track on another provider."""

    source: Track
    target: Track | None
    score: float
    method: str  # isrc | search | cached | exact | none
    runner_up: Track | None = None
    runner_up_score: float = 0.0

    @property
    def matched(self) -> bool:
        return self.target is not None

    @property
    def confidence(self) -> str:
        if not self.matched:
            return "none"
        if self.method == "isrc" or self.score >= 0.92:
            return "high"
        if self.score >= 0.78:
            return "medium"
        return "low"

    def to_dict(self) -> dict:
        return {
            "source": self.source.to_dict(),
            "target": self.target.to_dict() if self.target else None,
            "score": round(self.score, 4),
            "method": self.method,
            "confidence": self.confidence,
            "runner_up": self.runner_up.to_dict() if self.runner_up else None,
            "runner_up_score": round(self.runner_up_score, 4),
        }


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def parse_time(value: str | int | float | None) -> datetime | None:
    """Parse the timestamp shapes found in streaming-history exports."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        # Spotify extended history uses epoch milliseconds; some tools use seconds.
        seconds = value / 1000.0 if value > 10_000_000_000 else float(value)
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    text = str(value).strip()
    if text.isdigit():
        return parse_time(int(text))
    # Google Takeout: "2023-04-01T13:22:41.123Z"
    normalised = text.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalised)
    except ValueError:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%b %d, %Y, %I:%M:%S %p"):
            try:
                parsed = datetime.strptime(text, fmt)  # type: ignore[assignment]
                break
            except ValueError:
                continue
        else:
            return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def dedupe_tracks(tracks: Iterable[Track], key=lambda t: (t.title.lower(), t.artist_str.lower())) -> list[Track]:
    """Stable de-duplication that keeps the first occurrence."""
    seen: set = set()
    out: list[Track] = []
    for track in tracks:
        k = key(track)
        if k in seen:
            continue
        seen.add(k)
        out.append(track)
    return out
