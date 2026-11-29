"""Playlist transfer: resolve every source track on the target provider, then write in order.

The output is deliberately honest: every track lands in one of four buckets
(high / medium / low confidence, unmatched) so that "as close as possible" is
measurable instead of aspirational.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Sequence

from .db import Library
from .matching import resolve
from .models import MatchResult, Playlist, PlaylistRef, Track
from .providers.base import Provider


@dataclass
class TransferPlan:
    source: Playlist
    target_name: str
    matches: list[MatchResult] = field(default_factory=list)

    @property
    def matched(self) -> list[MatchResult]:
        return [m for m in self.matches if m.matched and m.target]

    @property
    def unmatched(self) -> list[MatchResult]:
        return [m for m in self.matches if not m.matched]

    def counts(self) -> dict[str, int]:
        buckets = {"high": 0, "medium": 0, "low": 0, "none": 0}
        for match in self.matches:
            buckets[match.confidence] = buckets.get(match.confidence, 0) + 1
        return buckets

    def review_items(self) -> list[MatchResult]:
        return [m for m in self.matches if m.confidence in ("low", "none")]

    def target_tracks(self) -> list[Track]:
        return [m.target for m in self.matched if m.target]


def plan_transfer(
    source: Playlist,
    target: Provider,
    *,
    name: str | None = None,
    library: Library | None = None,
    accept: float = 0.78,
    review: float = 0.66,
    use_cache: bool = True,
    progress=None,
) -> TransferPlan:
    plan = TransferPlan(source=source, target_name=name or source.name)
    for index, track in enumerate(source.tracks, start=1):
        if progress:
            progress(index, len(source.tracks), track)
        match = _resolve_track(track, target, library, accept, review, use_cache)
        plan.matches.append(match)
        if library and match.matched and match.target:
            # Store both sides so later runs resolve from the local library without API calls.
            library.upsert_track(track, provider=source.provider)
            library.upsert_track(match.target, provider=target.name)
            library.set_resolution(track, match.target, match.score, match.method)
    if library:
        library.conn.commit()
    return plan


def _resolve_track(
    track: Track,
    target: Provider,
    library: Library | None,
    accept: float,
    review: float,
    use_cache: bool,
) -> MatchResult:
    # 1. exact identity already in the local library for this provider (cheap, no API call)
    if library and use_cache:
        cached_id = library.get_resolution(track, target.name)
        if cached_id:
            row = library.track_by_provider_id(target.name, cached_id)
            if row:
                cached = Track(
                    title=row["title"],
                    artists=tuple(a.strip() for a in (row["artists"] or "").split(",") if a.strip()),
                    album=row["album"],
                    duration_ms=row["duration_ms"],
                    isrc=row["isrc"],
                    provider=target.name,
                    provider_id=row["provider_id"],
                    url=row["url"],
                )
                return MatchResult(source=track, target=cached, score=1.0, method="cached")

    # 2. ask the target provider's search, then score locally
    try:
        candidates = target.search(track, limit=10)
    except Exception as exc:  # noqa: BLE001 - surface as unmatched rather than aborting the transfer
        return MatchResult(source=track, target=None, score=0.0, method=f"error: {exc}")
    return resolve(track, candidates, accept=accept, review=review)


def execute_transfer(
    plan: TransferPlan,
    target: Provider,
    *,
    description: str | None = None,
    public: bool = False,
) -> Playlist:
    tracks = plan.target_tracks()
    if not tracks:
        raise ValueError("nothing matched — refusing to create an empty playlist")
    note = description or f"Imported from {plan.source.provider}: {plan.source.name}"
    created = target.create_playlist(plan.target_name, tracks, description=note, public=public)
    return created


def write_report(plan: TransferPlan, path: str | Path) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(
            [
                "position",
                "status",
                "confidence",
                "score",
                "method",
                "source_title",
                "source_artists",
                "source_album",
                "source_duration_s",
                "target_title",
                "target_artists",
                "target_id",
                "target_url",
            ]
        )
        for position, match in enumerate(plan.matches, start=1):
            source, target = match.source, match.target
            writer.writerow(
                [
                    position,
                    "matched" if match.matched else "unmatched",
                    match.confidence,
                    f"{match.score:.3f}",
                    match.method,
                    source.title,
                    source.artist_str,
                    source.album or "",
                    int(source.duration_ms / 1000) if source.duration_ms else "",
                    target.title if target else "",
                    target.artist_str if target else "",
                    target.provider_id if target else "",
                    target.url if target else "",
                ]
            )
    return path


def format_plan(plan: TransferPlan, limit: int = 6) -> str:
    counts = plan.counts()
    lines = [
        f"Source : {plan.source.provider} / {plan.source.name} ({len(plan.source.tracks)} tracks)",
        f"Target : {plan.target_name}",
        f"Matched: {len(plan.matched)}/{len(plan.matches)} "
        f"(high {counts['high']}, medium {counts['medium']}, low {counts['low']}, none {counts['none']})",
    ]
    review = plan.review_items()
    if review:
        lines.append("")
        lines.append("Needs your eye:")
        for match in review[:limit]:
            source = match.source
            if match.target:
                lines.append(
                    f"  ? {source.title} — {source.artist_str}"
                    f"  ⇒  {match.target.title} — {match.target.artist_str} ({match.score:.2f})"
                )
            else:
                lines.append(f"  ✗ {source.title} — {source.artist_str}  (no candidate above threshold)")
        if len(review) > limit:
            lines.append(f"  … {len(review) - limit} more (use --report to write the full CSV)")
    return "\n".join(lines)


def pairs(plan: TransferPlan) -> Iterable[tuple[Track, Track | None]]:
    for match in plan.matches:
        yield match.source, match.target


def playlist_ref_for(provider: Provider, name: str, playlist_id: str | None = None) -> PlaylistRef:
    return PlaylistRef(name=name, provider=provider.name, provider_id=playlist_id or name)


def diff_order(expected: Sequence[str], actual: Sequence[Track]) -> list[tuple[int, str, str | None]]:
    """Compare a requested order against what the provider actually stored."""
    problems = []
    for index, want in enumerate(expected):
        got = actual[index].title if index < len(actual) else None
        if got is None or got.strip().lower() != want.strip().lower():
            problems.append((index, want, got))
    return problems
