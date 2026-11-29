"""Fuzzy cross-provider track matching.

The same recording looks different on every platform:

    YT Music:  "Ninth Street Bloom"            — Ivy & the Long Mile
    Spotify:   "Ninth Street Bloom - Remaster" — Ivy & the Long Mile, feat. Someone

`resolve()` scores candidates on normalised title, artist and duration, applies
version guards (live/remix/instrumental confuse naive title matching) and returns a
confidence band so the caller can auto-accept, ask, or report the track as missing.
"""

from __future__ import annotations

import re
from typing import Iterable, Sequence

from rapidfuzz import fuzz

from .models import MatchResult, Track
from .textnorm import clean_artist, clean_title, primary_artist

W_TITLE = 0.52
W_ARTIST = 0.30
W_DURATION = 0.18

_VERSION_MARKERS = {
    "live": re.compile(r"\blive\b", re.I),
    "remix": re.compile(r"\b(remix|rmx|bootleg|flip)\b", re.I),
    "instrumental": re.compile(r"\binstrumental\b", re.I),
    "acoustic": re.compile(r"\bacoustic\b", re.I),
    "demo": re.compile(r"\bdemo\b", re.I),
    "karaoke": re.compile(r"\bkaraoke\b|\bcover\b", re.I),
    "sped-up": re.compile(r"\bsped\s*up\b|\bnightcore\b", re.I),
}


def version_tags(track: Track) -> set[str]:
    text = f"{track.title} {track.album or ''}"
    return {name for name, pattern in _VERSION_MARKERS.items() if pattern.search(text)}


def _duration_score(a: Track, b: Track) -> float | None:
    if not a.duration_ms or not b.duration_ms:
        return None
    diff = abs(a.duration_ms - b.duration_ms)
    if diff <= 2000:
        return 1.0
    if diff <= 5000:
        return 0.92
    if diff <= 12000:
        return 0.75
    if diff <= 25000:
        return 0.45
    if diff <= 45000:
        return 0.2
    return 0.0


def score_pair(source: Track, candidate: Track) -> tuple[float, str]:
    """Return (score 0..1, reason). ISRC equality short-circuits."""
    if source.isrc and candidate.isrc and source.isrc == candidate.isrc:
        return 1.0, "isrc"

    title_a, title_b = clean_title(source.title), clean_title(candidate.title)
    if not title_a or not title_b:
        return 0.0, "empty"
    title_score = max(
        fuzz.ratio(title_a, title_b) / 100.0,
        # Partial credit for "Song" vs "Song Pt. 2", but capped so a short title
        # contained in a long unrelated one cannot score a near-match.
        0.9 * fuzz.partial_ratio(title_a, title_b) / 100.0 if min(len(title_a), len(title_b)) >= 6 else 0.0,
    )

    artist_a = clean_artist(primary_artist(source.artist_str) or source.artist_str)
    artist_b = clean_artist(primary_artist(candidate.artist_str) or candidate.artist_str)
    if artist_a and artist_b:
        # token_set_ratio is order-insensitive and handles containment ("Ostrava Set" vs
        # "The Ostrava Set"). partial_ratio is deliberately not used here: it happily pairs
        # unrelated names that share a substring.
        artist_score = fuzz.token_set_ratio(artist_a, artist_b) / 100.0
        all_a = {clean_artist(a) for a in source.artists}
        all_b = {clean_artist(a) for a in candidate.artists}
        if all_a & all_b:
            artist_score = max(artist_score, 0.95)
    else:
        artist_score = 0.6  # unknown artist on one side: neither reward nor punish hard

    duration_score = _duration_score(source, candidate)

    if duration_score is None:
        total = (W_TITLE * title_score + W_ARTIST * artist_score) / (W_TITLE + W_ARTIST)
    else:
        total = W_TITLE * title_score + W_ARTIST * artist_score + W_DURATION * duration_score

    tags_a, tags_b = version_tags(source), version_tags(candidate)
    if tags_a != tags_b:
        # A live take is not the studio recording: refuse to call it the same track.
        total -= 0.18 if (tags_a | tags_b) else 0.0
    elif tags_a and tags_a == tags_b:
        total += 0.03

    return max(0.0, min(1.0, total)), "search"


def resolve(
    source: Track,
    candidates: Sequence[Track],
    *,
    accept: float = 0.78,
    review: float = 0.66,
) -> MatchResult:
    """Pick the best candidate for `source`, honouring the accept/review bands."""
    scored: list[tuple[float, str, Track]] = []
    for candidate in candidates:
        if not candidate:
            continue
        score, reason = score_pair(source, candidate)
        scored.append((score, reason, candidate))
    if not scored:
        return MatchResult(source=source, target=None, score=0.0, method="none")
    scored.sort(key=lambda item: item[0], reverse=True)
    best_score, best_reason, best = scored[0]
    runner_score, _, runner = scored[1] if len(scored) > 1 else (0.0, "", None)

    if best_score < review:
        return MatchResult(
            source=source, target=None, score=best_score, method="none", runner_up=best, runner_up_score=best_score
        )
    method = best_reason if best_reason == "isrc" else ("search" if best_score >= accept else "search-low")
    return MatchResult(
        source=source,
        target=best,
        score=best_score,
        method=method,
        runner_up=runner,
        runner_up_score=runner_score,
    )


def match_against(
    source_track: Track,
    catalog: Iterable[Track],
    *,
    accept: float = 0.78,
    review: float = 0.66,
) -> MatchResult:
    return resolve(source_track, list(catalog), accept=accept, review=review)
