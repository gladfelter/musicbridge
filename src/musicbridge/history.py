"""Bulk listening-history importers.

The APIs only expose a sliver of your past (Spotify: 50 recently played; YT Music:
a few pages of history). Both platforms let you download the full archive, and that
archive is what makes the local library actually interesting.

Supported inputs
----------------
Spotify
  * ``Streaming_History_Audio_*.json`` — "Extended streaming history" privacy export
  * ``StreamingHistory*.json``         — older basic export (endTime / artistName / trackName)

Google / YouTube Music
  * ``watch-history.json`` from Google Takeout (YouTube and YouTube Music › history)
  * ``MyActivity.json`` from the same export

All imports are idempotent: files are hashed, and plays are unique on
(track, timestamp, source), so re-running never duplicates history.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator
from urllib.parse import parse_qs, urlparse

from .db import Library
from .models import PlayEvent, Track, parse_time


@dataclass
class ImportResult:
    source: str
    files: int = 0
    events: int = 0
    inserted: int = 0
    duplicates: int = 0
    skipped: int = 0
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "files": self.files,
            "events": self.events,
            "inserted": self.inserted,
            "duplicates": self.duplicates,
            "skipped": self.skipped,
            "errors": self.errors,
        }

    def summary(self) -> str:
        lines = [
            f"{self.source}: {self.files} file(s), {self.events} events, "
            f"{self.inserted} new plays, {self.duplicates} already known, {self.skipped} skipped"
        ]
        for error in self.errors[:5]:
            lines.append(f"  ! {error}")
        return "\n".join(lines)


def _expand(paths: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        path = Path(raw).expanduser()
        if path.is_dir():
            files.extend(sorted(p for p in path.rglob("*.json") if p.is_file()))
        elif path.is_file():
            files.append(path)
        else:
            raise FileNotFoundError(f"no such file or directory: {path}")
    return files


def _load(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except json.JSONDecodeError as exc:
        raise ValueError(f"{path.name}: not valid JSON ({exc})") from exc


def _digest(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


# --------------------------------------------------------------------------- #
# Spotify
# --------------------------------------------------------------------------- #
def _spotify_track_id(uri: str | None) -> str | None:
    if not uri:
        return None
    return uri.rsplit(":", 1)[-1] if ":" in uri else uri


def spotify_events(payload: Any) -> Iterator[PlayEvent]:
    if isinstance(payload, dict):
        payload = payload.get("items") or payload.get("plays") or []
    if not isinstance(payload, list):
        return
    for entry in payload:
        if not isinstance(entry, dict):
            continue
        title = entry.get("master_metadata_track_name") or entry.get("trackName")
        artist = entry.get("master_metadata_album_artist_name") or entry.get("artistName")
        if not title or not artist:
            continue
        played_at = parse_time(entry.get("ts") or entry.get("endTime"))
        if not played_at:
            continue
        track_id = _spotify_track_id(entry.get("spotify_track_uri"))
        track = Track(
            title=title,
            artists=(artist,),
            album=entry.get("master_metadata_album_album_name"),
            provider="spotify",
            provider_id=track_id,
            isrc=None,
        )
        ms_played = entry.get("ms_played") if entry.get("ms_played") is not None else entry.get("msPlayed")
        yield PlayEvent(
            track=track,
            played_at=played_at,
            ms_played=int(ms_played) if isinstance(ms_played, (int, float)) else None,
            source="spotify-history-export",
            skipped=entry.get("skipped"),
            platform=entry.get("platform"),
            country=entry.get("conn_country"),
        )


def import_spotify_history(library: Library, paths: Iterable[str | Path]) -> ImportResult:
    result = ImportResult(source="spotify-history-export")
    for path in _expand(paths):
        result.files += 1
        digest = _digest(path)
        try:
            payload = _load(path)
        except ValueError as exc:
            result.errors.append(str(exc))
            continue
        events = list(spotify_events(payload))
        if not events:
            result.skipped += 1
            continue
        if not library.mark_import("spotify-history-export", digest, str(path), len(events)):
            result.events += len(events)
            result.duplicates += len(events)
            continue
        inserted = library.record_plays(events, provider="spotify")
        result.events += len(events)
        result.inserted += inserted
        result.duplicates += len(events) - inserted
        library.conn.commit()
    return result


# --------------------------------------------------------------------------- #
# Google Takeout / YouTube Music
# --------------------------------------------------------------------------- #
def _is_music(entry: dict) -> bool:
    products = entry.get("products") or []
    if any("music" in str(p).lower() for p in products):
        return True
    if str(entry.get("header", "")).lower() == "youtube music":
        return True
    url = str(entry.get("titleUrl") or "")
    if "music.youtube.com" in url:
        return True
    for subtitle in entry.get("subtitles") or []:
        name = str((subtitle or {}).get("name") or "")
        if name.strip().lower().endswith("- topic"):
            return True
    return False


def _is_ad(entry: dict) -> bool:
    for detail in entry.get("details") or []:
        if "ads" in str((detail or {}).get("name", "")).lower():
            return True
    return False


def takeout_events(payload: Any) -> Iterator[PlayEvent]:
    if isinstance(payload, dict):
        payload = payload.get("items") or []
    if not isinstance(payload, list):
        return
    for entry in payload:
        if not isinstance(entry, dict) or _is_ad(entry) or not _is_music(entry):
            continue
        title = str(entry.get("title") or "").strip()
        if not title or title.lower().startswith("watched a video that has been removed"):
            continue
        for prefix in ("Watched ", "Listened to "):
            if title.startswith(prefix):
                title = title[len(prefix) :]
        artist = ""
        for subtitle in entry.get("subtitles") or []:
            name = str((subtitle or {}).get("name") or "").strip()
            if not name:
                continue
            if name.lower().endswith("- topic"):
                artist = name[: -len("- topic")].strip()
                break
            if not artist:
                artist = name
        played_at = parse_time(entry.get("time"))
        if not played_at:
            continue
        video_id = None
        url = str(entry.get("titleUrl") or "")
        if url:
            query = parse_qs(urlparse(url).query)
            video_id = (query.get("v") or [None])[0]
        track = Track(
            title=title,
            artists=(artist,) if artist else (),
            provider="ytmusic",
            provider_id=video_id,
            url=url or None,
        )
        yield PlayEvent(track=track, played_at=played_at, source="google-takeout", platform="ytmusic")


def import_google_takeout(library: Library, paths: Iterable[str | Path]) -> ImportResult:
    result = ImportResult(source="google-takeout")
    for path in _expand(paths):
        result.files += 1
        digest = _digest(path)
        try:
            payload = _load(path)
        except ValueError as exc:
            result.errors.append(str(exc))
            continue
        events = list(takeout_events(payload))
        if not events:
            result.skipped += 1
            result.errors.append(
                f"{path.name}: no YouTube Music activity found (export 'YouTube and YouTube Music › history')"
            )
            continue
        if not library.mark_import("google-takeout", digest, str(path), len(events)):
            result.events += len(events)
            result.duplicates += len(events)
            continue
        inserted = library.record_plays(events, provider="ytmusic")
        result.events += len(events)
        result.inserted += inserted
        result.duplicates += len(events) - inserted
        library.conn.commit()
    return result


# --------------------------------------------------------------------------- #
# Live sync
# --------------------------------------------------------------------------- #
def sync_provider(
    library: Library,
    provider,
    *,
    include_history: bool = True,
    include_liked: bool = True,
    include_playlists: bool = True,
    history_limit: int = 500,
    playlist_limit: int | None = None,
    progress=None,
) -> dict:
    """Pull a provider's playlists, liked songs and recent history into the library."""
    summary = {"provider": provider.name, "playlists": 0, "tracks": 0, "plays": 0, "errors": []}
    if include_playlists:
        for index, ref in enumerate(provider.list_playlists(limit=playlist_limit), start=1):
            if progress:
                progress(f"playlist {index}: {ref.name}")
            try:
                playlist = provider.get_playlist(ref)
            except Exception as exc:  # noqa: BLE001 - keep syncing the rest
                summary["errors"].append(f"{ref.name}: {exc}")
                continue
            library.upsert_playlist(playlist)
            summary["playlists"] += 1
            summary["tracks"] += len(playlist.tracks)
        library.conn.commit()
    if include_liked:
        if progress:
            progress("liked songs")
        try:
            liked = provider.liked_tracks()
            for track in liked:
                library.upsert_track(track, provider=provider.name)
            summary["tracks"] += len(liked)
            library.conn.commit()
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"liked songs: {exc}")
    if include_history:
        if progress:
            progress("listening history")
        try:
            events = provider.recent_plays(limit=history_limit)
            summary["plays"] = library.record_plays(events, provider=provider.name)
            library.conn.commit()
        except Exception as exc:  # noqa: BLE001
            summary["errors"].append(f"history: {exc}")
    return summary


def utc_iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")
