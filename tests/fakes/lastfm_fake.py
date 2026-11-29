"""last.fm fake (``/2.0/`` JSON API, spec §4).

Serves ``track.getSimilar`` and ``track.getInfo`` from the shared demo catalog so
similarity is tag-driven and deterministic. Error shapes follow the last.fm API
documentation:

===========================  ======  =========================================
condition                    status  body
===========================  ======  =========================================
unknown track                200     ``{"error": 6, ...}``
missing/invalid ``api_key``  403     ``{"error": 10, ...}``
``available=False``          503     ``{"error": 16, ...}`` (temporarily unavailable)
rate limited                 429     ``{"error": 29, ...}``
===========================  ======  =========================================

``error`` is an **integer** in last.fm responses and accompanies an HTTP status;
the client treats any non-empty ``error`` as "no data" and disables itself on
401/403 (see ``src/musicbridge/similarity.py``).
"""

from __future__ import annotations

import json
from typing import Any

from .catalog import CatalogTrack, load_catalog
from .server import Fake, FakeResponse, json_response

__all__ = ["LastfmFake"]

PREFIX = "/2.0"

#: One autocorrect fixture: a misspelled artist/title the fake silently fixes when
#: the caller sends ``autocorrect=1`` (last.fm does the same for near matches).
MISSPELLINGS: dict[tuple[str, str], tuple[str, str]] = {
    ("marolwe vane", "copper lantern"): ("Marlowe Vane", "Copper Lantern"),
}


class LastfmFake(Fake):
    """Loopback last.fm v2 endpoint with the two methods musicbridge uses."""

    def __init__(
        self,
        *,
        api_key: str = "demo-lastfm-key",
        available: bool = True,
        disable_after: int | None = None,
        catalog_path: str | None = None,
    ) -> None:
        super().__init__()
        self.api_key = api_key
        self.available = available
        self.disable_after = disable_after
        self.calls = 0
        self.catalog: list[CatalogTrack] = load_catalog(path=catalog_path)  # type: ignore[arg-type]

    # ------------------------------------------------------------------ #
    # Test conveniences
    # ------------------------------------------------------------------ #
    @property
    def request_params(self) -> list[dict[str, str]]:
        """The query parameters of every call, in order."""
        return [dict(request["query"]) for request in self.requests]

    def rate_limit(self, times: int = 1) -> None:
        """Make the next ``times`` calls (any method) answer ``429`` / ``error 29``."""
        body = json.dumps({"error": 29, "message": "Rate limit exceeded"}).encode("utf-8")
        self.inject(status=429, body=body, times=times)

    # ------------------------------------------------------------------ #
    # Routing
    # ------------------------------------------------------------------ #
    def route(self, request: dict[str, Any]) -> FakeResponse:
        path = request["path"].rstrip("/") or "/"
        if path != PREFIX:
            return _error_response(404, {"error": 2, "message": "Invalid service"})
        params = dict(request["query"])
        if request["form"]:
            params.update(request["form"])

        with self._lock:
            self.calls += 1
            call_number = self.calls

        if not self.available:
            return _error_response(503, {"error": 16, "message": "The service is temporarily unavailable"})
        if self.disable_after is not None and call_number > self.disable_after:
            return _error_response(403, {"error": 10, "message": "Invalid API key"})
        if self.api_key and params.get("api_key") != self.api_key:
            return _error_response(403, {"error": 10, "message": "Invalid API key"})
        if params.get("format", "json") != "json":
            return _error_response(400, {"error": 5, "message": "Invalid format"})

        method = params.get("method")
        if method == "track.getSimilar":
            return self._similar(params)
        if method == "track.getInfo":
            return self._info(params)
        return _error_response(400, {"error": 3, "message": "Invalid method"})

    # ------------------------------------------------------------------ #
    # track.getSimilar / track.getInfo
    # ------------------------------------------------------------------ #
    def _similar(self, params: dict[str, str]) -> FakeResponse:
        seed = self._resolve(params)
        if seed is None:
            return _error_response(200, {"error": 6, "message": "The track not found", "links": []})
        limit = _int_param(params.get("limit"), default=20, maximum=100)
        rank_from_tags = sorted(
            (track for track in self.catalog if track.isrc != seed.isrc),
            key=lambda track: (-len(set(track.tags) & set(seed.tags)), self.catalog.index(track)),
        )
        entries = [
            {
                "name": track.spotify_title,
                "match": f"{max(0.1, 0.98 - 0.03 * rank):.2f}",
                "artist": {"name": track.primary_artist, "mbid": ""},
                "url": _track_url(track),
                "duration": track.duration_seconds,
            }
            for rank, track in enumerate(rank_from_tags[:limit])
        ]
        return json_response(
            {
                "similartracks": {
                    "artist": {"name": seed.primary_artist},
                    "track": entries,
                    "@attr": {"artist": seed.primary_artist},
                }
            }
        )

    def _info(self, params: dict[str, str]) -> FakeResponse:
        seed = self._resolve(params)
        if seed is None:
            return _error_response(200, {"error": 6, "message": "The track not found", "links": []})
        playcount = 1_000 + int(round(seed.popularity * 1_000_000))
        listeners = 900 + int(round(seed.popularity * 100_000))
        return json_response(
            {
                "track": {
                    "name": seed.spotify_title,
                    "artist": {"name": seed.primary_artist, "mbid": ""},
                    "album": {"title": seed.album, "artist": seed.primary_artist},
                    "duration": seed.duration_seconds,
                    "playcount": str(playcount),
                    "listeners": str(listeners),
                    "url": _track_url(seed),
                }
            }
        )

    def _resolve(self, params: dict[str, str]) -> CatalogTrack | None:
        artist = (params.get("artist") or "").strip()
        title = (params.get("track") or "").strip()
        autocorrect = params.get("autocorrect") == "1"
        if autocorrect:
            corrected = MISSPELLINGS.get((artist.lower(), title.lower()))
            if corrected is not None:
                artist, title = corrected
        for track in self.catalog:
            if track.title.lower() != title.lower() and track.spotify_title.lower() != title.lower():
                continue
            if artist and artist.lower() not in {name.lower() for name in track.artists}:
                continue
            return track
        return None


def _track_url(track: CatalogTrack) -> str:
    def encode(text: str) -> str:
        return "".join(character if character.isalnum() else "+" for character in text)

    return f"https://www.last.fm/music/{encode(track.primary_artist)}/_/{encode(track.title)}"


def _int_param(raw: str | None, *, default: int, maximum: int) -> int:
    try:
        value = int(raw or default)
    except (TypeError, ValueError):
        value = default
    return max(1, min(value, maximum))


def _error_response(status: int, payload: dict[str, Any]) -> FakeResponse:
    return json_response(payload, status=status)
