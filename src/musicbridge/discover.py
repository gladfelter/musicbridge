"""Similar-track discovery: seeds -> candidates -> ranked playlist.

This is the engine behind the "more like these few songs, but good ones" workflow.

Candidate generation (union, each contributing a similarity signal):
  1. ``provider.similar()``      YouTube Music radio for the seed.
  2. ``lastfm.similar()``        platform-neutral similarity graph, optional.
  3. local co-occurrence         tracks that share playlists with the seeds in your library.
  4. local co-listening          tracks you play in the same weeks as the seeds.

Ranking: score = similarity_weight * similarity + popularity_weight * popularity,
then de-duplicate by identity, drop seeds / banned tracks, and cap repetitions per
artist so a single artist cannot eat the playlist.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Iterable

from .db import Library
from .matching import version_tags
from .models import Track
from .providers.base import Provider
from .similarity import LastFM
from .textnorm import identity_key


@dataclass
class Candidate:
    track: Track
    similarity: float
    popularity: float | None = None
    support: int = 0
    sources: set[str] = field(default_factory=set)
    score: float = 0.0

    @property
    def key(self) -> str:
        return identity_key(self.track.title, self.track.artists)


@dataclass
class DiscoveryResult:
    seeds: list[Track]
    candidates: list[Candidate]
    ranked: list[Track]
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "seeds": [t.to_dict() for t in self.seeds],
            "ranked": [t.to_dict() for t in self.ranked],
            "candidates": [
                {
                    "track": c.track.to_dict(),
                    "similarity": round(c.similarity, 3),
                    "popularity": None if c.popularity is None else round(c.popularity, 3),
                    "support": c.support,
                    "sources": sorted(c.sources),
                    "score": round(c.score, 3),
                }
                for c in self.candidates
            ],
            "notes": self.notes,
        }


def _merge(bucket: dict[str, Candidate], track: Track, similarity: float, source: str) -> None:
    key = identity_key(track.title, track.artists)
    if not key.strip("|"):
        return
    existing = bucket.get(key)
    if existing:
        existing.support += 1
        existing.sources.add(source)
        existing.similarity = max(existing.similarity, similarity)
        # keep the richest metadata: prefer an entry that has a provider id
        if existing.track.provider_id is None and track.provider_id is not None:
            existing.track = track
        if existing.track.popularity is None and track.popularity is not None:
            existing.track = Track(
                title=existing.track.title,
                artists=existing.track.artists,
                album=existing.track.album or track.album,
                duration_ms=existing.track.duration_ms or track.duration_ms,
                isrc=existing.track.isrc or track.isrc,
                provider=existing.track.provider or track.provider,
                provider_id=existing.track.provider_id or track.provider_id,
                url=existing.track.url or track.url,
                popularity=track.popularity,
            )
        return
    bucket[key] = Candidate(track=track, similarity=similarity, popularity=track.popularity, support=1, sources={source})


def gather(
    seeds: list[Track],
    provider: Provider,
    *,
    library: Library | None = None,
    lastfm: LastFM | None = None,
    per_seed: int = 15,
    use_lastfm: bool = True,
    use_local: bool = True,
    notes: list[str] | None = None,
) -> dict[str, Candidate]:
    notes = notes if notes is not None else []
    bucket: dict[str, Candidate] = {}

    for seed in seeds:
        related = []
        try:
            related = provider.similar(seed, limit=per_seed)
        except Exception as exc:  # noqa: BLE001
            notes.append(f"{provider.name} radio failed for {seed.title}: {exc}")
        for rank, track in enumerate(related):
            _merge(bucket, track, similarity=0.95 - 0.03 * rank, source=f"{provider.name}-radio")

        if use_lastfm and lastfm and lastfm.available:
            for rank, track in enumerate(lastfm.similar(seed, limit=per_seed)):
                _merge(bucket, track, similarity=0.85 - 0.03 * rank, source="lastfm")

    if use_local and library is not None:
        seed_keys = [identity_key(s.title, s.artists) for s in seeds]
        for rank, row in enumerate(library.co_occurring_tracks(seed_keys, limit=per_seed * 2)):
            track = Track(
                title=row["title"],
                artists=tuple(a.strip() for a in (row["artists"] or "").split(",") if a.strip()),
                album=row["album"],
                duration_ms=row["duration_ms"],
                isrc=row["isrc"],
                provider=row["provider"],
                provider_id=row["provider_id"],
            )
            _merge(bucket, track, similarity=0.7 - 0.02 * rank, source="playlist-cooccurrence")
        for rank, row in enumerate(library.similar_history_tracks(seed_keys, limit=per_seed * 2)):
            track = Track(
                title=row["title"],
                artists=tuple(a.strip() for a in (row["artists"] or "").split(",") if a.strip()),
                album=row["album"],
                duration_ms=row["duration_ms"],
                isrc=row["isrc"],
                provider=row["provider"],
                provider_id=row["provider_id"],
            )
            _merge(bucket, track, similarity=0.55 - 0.02 * rank, source="listening-neighbourhood")

    return bucket


def rank(
    candidates: dict[str, Candidate],
    *,
    exclude_keys: Iterable[str] = (),
    seed_version_tags: set[str] | None = None,
    limit: int = 30,
    similarity_weight: float = 0.6,
    popularity_weight: float = 0.4,
    max_per_artist: int = 2,
    lastfm: LastFM | None = None,
    enrich_top: int = 60,
) -> list[Candidate]:
    excluded = {k for k in exclude_keys if k}
    pool = [c for key, c in candidates.items() if key not in excluded]
    if not pool:
        return []

    # Fill missing popularity from last.fm (cheap signal, widens the ranking's reach).
    missing = [c for c in pool if c.popularity is None]
    if lastfm and lastfm.available and missing:
        missing.sort(key=lambda c: c.similarity, reverse=True)
        for candidate in missing[:enrich_top]:
            value = lastfm.popularity(candidate.track)
            if value is not None:
                candidate.popularity = value

    known = [c.popularity for c in pool if c.popularity is not None]
    if known and len(known) < len(pool):
        fallback = sum(known) / len(known)
        for candidate in pool:
            if candidate.popularity is None:
                candidate.popularity = fallback * 0.9  # unknown popularity ranks slightly lower
    elif not known:
        for candidate in pool:
            candidate.popularity = None

    have_popularity = any(c.popularity is not None for c in pool)
    for candidate in pool:
        similarity = candidate.similarity
        if have_popularity:
            popularity = candidate.popularity or 0.0
            candidate.score = similarity_weight * similarity + popularity_weight * popularity
        else:
            candidate.score = similarity
        # A live take / remix when the seeds were all studio recordings is usually not what
        # "more like these" means, so demote it rather than letting popularity carry it.
        extra_tags = version_tags(candidate.track) - (seed_version_tags or set())
        if extra_tags:
            candidate.score -= 0.06 * len(extra_tags)

        # Tracks corroborated by several independent sources get a small nudge. The nudge is
        # scaled by similarity_weight so `--similarity-weight 0` really is a pure
        # popularity ranking ("well-liked tracks in this vein", ignoring the graph).
        candidate.score += similarity_weight * (0.02 * max(0, candidate.support - 1) + 0.01 * math.log1p(candidate.support))

    pool.sort(key=lambda c: (c.score, c.similarity), reverse=True)

    selected: list[Candidate] = []
    artist_counts: dict[str, int] = {}
    for candidate in pool:
        artist = (candidate.track.artists[0] if candidate.track.artists else "").strip().lower()
        if max_per_artist and artist_counts.get(artist, 0) >= max_per_artist:
            continue
        artist_counts[artist] = artist_counts.get(artist, 0) + 1
        selected.append(candidate)
        if len(selected) >= limit:
            break
    return selected


def discover(
    seeds: list[Track],
    provider: Provider,
    *,
    library: Library | None = None,
    lastfm: LastFM | None = None,
    limit: int = 30,
    per_seed: int = 15,
    use_lastfm: bool = True,
    use_local: bool = True,
    exclude: Iterable[Track] = (),
    similarity_weight: float = 0.6,
    popularity_weight: float = 0.4,
    max_per_artist: int = 2,
) -> DiscoveryResult:
    notes: list[str] = []
    bucket = gather(
        seeds,
        provider,
        library=library,
        lastfm=lastfm,
        per_seed=per_seed,
        use_lastfm=use_lastfm,
        use_local=use_local,
        notes=notes,
    )
    exclude_keys = {identity_key(t.title, t.artists) for t in exclude}
    exclude_keys |= {identity_key(s.title, s.artists) for s in seeds}
    ranked = rank(
        bucket,
        exclude_keys=exclude_keys,
        seed_version_tags=set().union(*(version_tags(seed) for seed in seeds)) if seeds else set(),
        limit=limit,
        similarity_weight=similarity_weight,
        popularity_weight=popularity_weight,
        max_per_artist=max_per_artist,
        lastfm=lastfm,
    )
    notes.append(
        f"{len(bucket)} candidates from {len(seeds)} seeds "
        f"({', '.join(sorted({s for c in bucket.values() for s in c.sources})) or 'no sources'})"
    )
    return DiscoveryResult(seeds=seeds, candidates=list(bucket.values()), ranked=[c.track for c in ranked], notes=notes)


def format_result(result: DiscoveryResult, limit: int = 30) -> str:
    lines = [f"Seeds ({len(result.seeds)}): " + ", ".join(f"{t.title} — {t.artist_str}" for t in result.seeds)]
    lines.extend(result.notes)
    lines.append("")
    lines.append(f"{'#':>3}  {'score':>5}  {'pop':>5}  track")
    by_key = {identity_key(c.track.title, c.track.artists): c for c in result.candidates}
    for index, track in enumerate(result.ranked, start=1):
        candidate = by_key.get(identity_key(track.title, track.artists))
        score = f"{candidate.score:.3f}" if candidate else "  -  "
        pop = f"{candidate.popularity:.2f}" if candidate and candidate.popularity is not None else "  -  "
        sources = ",".join(sorted(candidate.sources)) if candidate else ""
        lines.append(f"{index:>3}  {score:>5}  {pop:>5}  {track.title} — {track.artist_str}  [{sources}]")
    return "\n".join(lines)
