"""Offline demo backend.

Two fake accounts with overlapping-but-not-identical catalogs. It exists so the whole
pipeline (transfer, discovery, history import, search) can be exercised and tested
without any credentials, and so `musicbridge demo` has something to show.

Set `MUSICBRIDGE_DEMO=1` (or run `musicbridge demo seed`) to route every provider
through this module; state lives in `demo_state.json` under the data directory, so a
playlist you create in demo mode can be read back and used as the next seed.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Iterable

from ..config import data_dir, read_json, write_private_json
from ..matching import score_pair
from ..models import PlayEvent, Playlist, PlaylistRef, Track
from .base import Provider, ProviderError

CATALOG_PATH = Path(__file__).resolve().parent.parent / "data" / "demo_catalog.json"

# Tracks that intentionally do not exist on one of the two platforms.
SPOTIFY_MISSING = {"Salt Window", "Quiet Machinery"}
YTMUSIC_MISSING = {"Vantablack Kites", "Bright Tenement"}

SEED_PLAYLISTS = {
    "ytmusic": ("Shoegaze Starter", ["Copper Lantern", "Glass Corridor", "Ninth Street Bloom", "Undertow Cathedral"]),
    "spotify": ("Late Night Cargo", ["Sodium Lights", "Night Cargo", "Deep Field Blues", "Small Hours, Long Table"]),
}


def _state_path() -> Path:
    return data_dir() / "demo_state.json"


def load_catalog() -> list[dict]:
    return json.loads(CATALOG_PATH.read_text(encoding="utf-8"))


def _default_state() -> dict:
    return {"playlists": {}, "appended": False}


def load_state() -> dict:
    state = read_json(_state_path(), None)
    if state is None:
        state = _default_state()
        save_state(state)
    return state


def save_state(state: dict) -> None:
    write_private_json(_state_path(), state)


def reset_state() -> None:
    save_state(_default_state())


@dataclass
class DemoProvider(Provider):
    name: str
    platform_key: str = ""
    catalog: list[dict] | None = None
    state: dict | None = None

    def __post_init__(self) -> None:
        self.platform_key = self.platform_key or self.name
        self.catalog = self.catalog if self.catalog is not None else load_catalog()
        self.state = self.state if self.state is not None else load_state()

    # -- construction ------------------------------------------------------ #
    def _track(self, entry: dict | None) -> Track:
        if not entry:
            raise ProviderError("demo catalog entry not found")
        suffix_key = f"{self.platform_key}_variant"
        title = entry.get(suffix_key) or entry["title"]
        isrc = entry["isrc"] if not entry.get(suffix_key) else None
        return Track(
            title=title,
            artists=tuple(entry["artists"]),
            album=entry["album"],
            duration_ms=int(entry["duration_seconds"] * 1000),
            isrc=isrc,
            provider=self.platform_key,
            provider_id=f"{self.platform_key}-{entry['isrc']}",
            url=f"https://example.invalid/{self.platform_key}/{entry['isrc']}",
            popularity=float(entry.get("popularity") or 0.0),
        )

    def _visible(self) -> list[dict]:
        missing = SPOTIFY_MISSING if self.platform_key == "spotify" else YTMUSIC_MISSING
        return [entry for entry in self.catalog or [] if entry["title"] not in missing]

    def _find(self, title: str) -> dict | None:
        for entry in self._visible():
            if entry["title"].lower() == title.lower():
                return entry
        return None

    # -- identity ---------------------------------------------------------- #
    def is_authenticated(self) -> bool:
        return True

    def whoami(self) -> dict:
        return {
            "provider": self.platform_key,
            "account": f"demo-{self.platform_key}",
            "id": f"demo-{self.platform_key}",
            "mode": "offline-demo",
        }

    # -- playlists --------------------------------------------------------- #
    def list_playlists(self, limit: int | None = None) -> list[PlaylistRef]:
        refs = self._refs()
        return refs[:limit] if limit else refs

    def _refs(self) -> list[PlaylistRef]:
        out: list[PlaylistRef] = []
        playlists = (self.state or {}).get("playlists", {})
        name, seed_titles = SEED_PLAYLISTS[self.platform_key]
        out.append(
            PlaylistRef(
                name=name,
                provider=self.platform_key,
                provider_id=f"demo-{self.platform_key}-seed",
                track_count=len(seed_titles),
                public=False,
                url="https://example.invalid/demo",
            )
        )
        for playlist_id, payload in playlists.items():
            if payload.get("provider") != self.platform_key:
                continue
            out.append(
                PlaylistRef(
                    name=payload["name"],
                    provider=self.platform_key,
                    provider_id=playlist_id,
                    track_count=len(payload.get("titles", [])),
                    public=payload.get("public", False),
                    url="https://example.invalid/demo",
                )
            )
        return out

    def get_playlist(self, ref: str | PlaylistRef) -> Playlist:
        ref_obj = ref if isinstance(ref, PlaylistRef) else self.resolve_playlist_ref(ref)
        if ref_obj.provider_id.endswith("-seed"):
            name, titles = SEED_PLAYLISTS[self.platform_key]
            tracks = [self._track(entry) for entry in (self._find(title) for title in titles) if entry]
            return Playlist(ref=ref_obj, tracks=tracks, description="Demo starter playlist")
        payload = (self.state or {}).get("playlists", {}).get(ref_obj.provider_id)
        if not payload:
            raise ProviderError(f"demo playlist {ref_obj.provider_id} not found")
        tracks = [self._track(entry) for entry in (self._find(title) for title in payload.get("titles", [])) if entry]
        return Playlist(ref=ref_obj, tracks=tracks, description=payload.get("description"))

    def create_playlist(
        self,
        name: str,
        tracks: Iterable[Track],
        description: str | None = None,
        public: bool = False,
    ) -> Playlist:
        ordered = [t for t in tracks if t.provider_id]
        playlist_id = f"demo-{self.platform_key}-{abs(hash((name, tuple(t.provider_id for t in ordered)))) % 10**8}"
        state = self.state if self.state is not None else load_state()
        state.setdefault("playlists", {})[playlist_id] = {
            "provider": self.platform_key,
            "name": name,
            "description": description,
            "public": public,
            "titles": [_canonical_title(t, self.catalog or []) for t in ordered],
            "created_at": datetime.now(timezone.utc).isoformat(),
        }
        save_state(state)
        ref = PlaylistRef(
            name=name,
            provider=self.platform_key,
            provider_id=playlist_id,
            track_count=len(ordered),
            public=public,
            url="https://example.invalid/demo",
        )
        return Playlist(ref=ref, tracks=ordered, description=description)

    # -- catalog ----------------------------------------------------------- #
    def search(self, track: Track, limit: int = 8) -> list[Track]:
        candidates = [self._track(entry) for entry in self._visible()]
        scored = sorted(
            ((score_pair(track, candidate)[0], candidate) for candidate in candidates),
            key=lambda item: item[0],
            reverse=True,
        )
        return [candidate for score, candidate in scored[:limit] if score > 0.35]

    def similar(self, track: Track, limit: int = 20) -> list[Track]:
        entry = _canonical_entry(track, self.catalog or [])
        if not entry:
            return []
        tags = set(entry.get("tags") or [])
        scored = []
        for other in self._visible():
            if other["isrc"] == entry["isrc"]:
                continue
            other_tags = set(other.get("tags") or [])
            overlap = len(tags & other_tags)
            if not overlap:
                continue
            jaccard = overlap / len(tags | other_tags)
            same_artist = 0.15 if set(other["artists"]) & set(entry["artists"]) else 0.0
            scored.append((jaccard + same_artist, self._track(other)))
        scored.sort(key=lambda item: item[0], reverse=True)
        return [track for _, track in scored[:limit]]

    # -- library ----------------------------------------------------------- #
    def liked_tracks(self, limit: int | None = None) -> list[Track]:
        entries = self._visible()[::3]
        tracks = [self._track(entry) for entry in entries]
        return tracks[:limit] if limit else tracks

    def recent_plays(self, limit: int = 200) -> list[PlayEvent]:
        now = datetime.now(timezone.utc)
        events: list[PlayEvent] = []
        entries = self._visible()
        for index in range(min(limit, 120)):
            entry = entries[(index * 7) % len(entries)]
            events.append(
                PlayEvent(
                    track=self._track(entry),
                    played_at=now - timedelta(hours=3 * index + index % 5),
                    ms_played=int(entry["duration_seconds"] * 1000) if index % 4 else 15000,
                    source=f"demo-{self.platform_key}",
                    skipped=index % 4 == 0,
                    platform=self.platform_key,
                )
            )
        return events

    def close(self) -> None:
        return None


def _canonical_entry(track: Track, catalog: list[dict]) -> dict | None:
    best, best_score = None, 0.0
    for entry in catalog:
        if entry["isrc"] == track.isrc:
            return entry
        candidate = Track(title=entry["title"], artists=tuple(entry["artists"]))
        score, _ = score_pair(track, candidate)
        if score > best_score:
            best, best_score = entry, score
    return best if best_score >= 0.7 else None


def _canonical_title(track: Track, catalog: list[dict]) -> str:
    entry = _canonical_entry(track, catalog)
    return entry["title"] if entry else track.title


def demo_provider(name: str) -> DemoProvider:
    return DemoProvider(name=name)
