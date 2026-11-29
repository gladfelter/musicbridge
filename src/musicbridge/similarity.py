"""Optional last.fm client for similarity and popularity.

last.fm is used for two things the official APIs no longer provide:

* `track.getSimilar` — a similarity graph. Spotify deleted `/v1/recommendations`
  and `related-artists` for new apps; YouTube Music has radio, but only for its
  own catalog.
* `track.getInfo` — play counts and listener counts, a platform-neutral "how
  well liked is this" signal that works for YT Music tracks too (Spotify's
  `popularity` only exists on Spotify objects).

Both are best-effort: without an API key musicbridge degrades to provider radio
(`ytmusic.similar`) and local co-occurrence from your own playlists.
"""

from __future__ import annotations

import os
from typing import Any

import httpx

from .config import Config, lastfm_base
from .models import Track


class LastFM:
    def __init__(self, api_key: str | None = None, client: httpx.Client | None = None) -> None:
        self.api_key = api_key or os.environ.get("LASTFM_API_KEY")
        self._http = client or httpx.Client(timeout=15.0, headers={"User-Agent": "musicbridge/0.1"})
        self._similar_cache: dict[tuple[str, str], list[Track]] = {}
        self._info_cache: dict[tuple[str, str], float | None] = {}
        self._disabled = False

    @classmethod
    def from_config(cls, cfg: Config | None = None, client: httpx.Client | None = None) -> "LastFM":
        cfg = cfg or Config.load()
        instance = cls(cfg.lastfm_api_key, client=client)
        return instance

    @property
    def available(self) -> bool:
        return bool(self.api_key) and not self._disabled

    def _call(self, method: str, **params: Any) -> dict | None:
        if not self.available:
            return None
        payload = {"method": method, "api_key": self.api_key, "format": "json", **params}
        try:
            response = self._http.get(lastfm_base(), params=payload)
            if response.status_code in (403, 401):
                self._disabled = True
                return None
            if response.status_code >= 400:
                return None
            data = response.json()
        except Exception:  # noqa: BLE001 - network/JSON issues must never break a transfer
            return None
        if isinstance(data, dict) and data.get("error"):
            return None
        return data

    def similar(self, track: Track, limit: int = 20) -> list[Track]:
        key = (track.artist_str.lower(), track.title.lower())
        if key in self._similar_cache:
            return self._similar_cache[key][:limit]
        data = self._call(
            "track.getSimilar",
            artist=track.artist_str,
            track=track.title,
            limit=str(min(limit * 2, 100)),
            autocorrect="1",
        )
        if data is None:
            # Transient failure (rate limit, network, bad key): never cache it, or one
            # hiccup would poison the cache for the rest of the run.
            return []
        out: list[Track] = []
        for entry in ((data or {}).get("similartracks") or {}).get("track") or []:
            title = entry.get("name")
            artist_obj = entry.get("artist") or {}
            artist = artist_obj.get("name") if isinstance(artist_obj, dict) else str(artist_obj)
            if not title or not artist:
                continue
            out.append(Track(title=title, artists=(artist,)))
        self._similar_cache[key] = out
        return out[:limit]

    def popularity(self, track: Track) -> float | None:
        """Normalised 0..1 popularity from last.fm play counts (log scale)."""
        key = (track.artist_str.lower(), track.title.lower())
        if key in self._info_cache:
            return self._info_cache[key]
        data = self._call("track.getInfo", artist=track.artist_str, track=track.title, autocorrect="1")
        if data is None:
            return None
        value: float | None = None
        info = data.get("track") or {}
        playcount = info.get("playcount")
        if playcount:
            try:
                import math

                count = int(playcount)
                # 1 listen -> ~0, 1e9 listens -> 1 (log10(1e9)=9)
                value = max(0.0, min(1.0, (math.log10(max(count, 1)) - 1) / 8.0))
            except (TypeError, ValueError):
                value = None
        self._info_cache[key] = value
        return value

    def enrich_popularity(self, tracks: list[Track], *, limit: int = 40) -> dict[tuple[str, str], float]:
        """Fetch popularity for the most promising candidates only (rate-limit friendly)."""
        out: dict[tuple[str, str], float] = {}
        if not self.available:
            return out
        for track in tracks[:limit]:
            value = self.popularity(track)
            if value is not None:
                out[(track.title.lower(), track.artist_str.lower())] = value
        return out

    def close(self) -> None:
        self._http.close()
