"""Text normalisation used for cross-provider matching and database identity keys.

Cross-platform matching lives or dies on this module: the same recording is titled
`Song (Remastered 2011)`, `Song - Remastered`, `Song (feat. X)` or `Song (Live at Y)`
depending on the platform. We strip the noise, keep the signal.
"""

from __future__ import annotations

import re
import unicodedata

# Bracketed/bare suffixes that describe a release variant, not the song itself.
_VARIANT_NOISE = re.compile(
    r"""
    (?:
        remaster(?:ed)?(?:\s*\d{2,4})?
      | \d{4}\s*remaster(?:ed)?
      | deluxe(?:\s*edition)?
      | (?:super\s*)?special\s*edition
      | bonus\s*track
      | explicit
      | clean
      | album\s*version
      | single\s*version
      | radio\s*(?:edit|version|mix)
      | (?:original\s*)?(?:motion\s*picture\s*)?soundtrack
      | from\s+the\s+.*?(?:soundtrack|movie|film)
      | mono(?:phonic)?
      | stereo(?:phonic)?
      | re-?issue
      | anniversary(?:\s*edition)?
      | expanded(?:\s*edition)?
    )
    """,
    re.IGNORECASE | re.VERBOSE,
)

# Content that belongs to the track name but must not be dropped blindly: we only
# drop it when it appears in parentheses/brackets, which is unambiguous.
_BRACKETED = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")

# Collaborations are joined with "feat.", "ft.", ",", ";" or "/". We deliberately do NOT
# split on "&" or "x": "Ivy & the Long Mile" and "Simon & Garfunkel" are single artist
# names, and splitting them destroys the signal used for matching.
_ARTIST_JOINERS = re.compile(r"\s*(?:,|;|/|\bfeat\.?|\bft\.?|\bfeaturing\b)\s*", re.IGNORECASE)
_PUNCT = re.compile(r"[^\w\s]|_", re.UNICODE)
_WS = re.compile(r"\s+")


def strip_accents(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


def _strip_bracketed_noise(text: str) -> str:
    def repl(match: re.Match[str]) -> str:
        inner = match.group(1) or ""
        # Keep parentheticals that are part of the title (e.g. "(Don't Fear) The Reaper"
        # is not bracketed noise, but "Song (Live)" is a variant we drop).
        if re.search(r"\b(live|remix|mix|version|edit|acoustic|instrumental|demo|session|reprise)\b", inner, re.I):
            return " "
        if _VARIANT_NOISE.search(inner):
            return " "
        return match.group(0)

    return _BRACKETED.sub(repl, text)


def clean_title(title: str) -> str:
    """Normalised title used for comparisons and identity keys."""
    text = strip_accents(title or "")
    text = _strip_bracketed_noise(text)
    # Dash suffixes: "Song - Remastered", "Song - Live at Wembley"
    text = re.sub(r"\s+[-–—]\s+.*$", " ", text) if re.search(r"\s+[-–—]\s+", text) else text
    text = _VARIANT_NOISE.sub(" ", text)
    text = _PUNCT.sub(" ", text.lower())
    text = _WS.sub(" ", text).strip()
    return text


def primary_artist(artist: str) -> str:
    """'A feat. B & C' -> 'a'. Used for identity keys where collaboration order drifts."""
    text = strip_accents(artist or "")
    parts = [p for p in _ARTIST_JOINERS.split(text.lower()) if p and p.strip()]
    return _WS.sub(" ", _PUNCT.sub(" ", parts[0])).strip() if parts else ""


def split_artists(artist: str) -> tuple[str, ...]:
    text = strip_accents(artist or "")
    parts = [p.strip() for p in _ARTIST_JOINERS.split(text) if p and p.strip()]
    return tuple(parts) if parts else ()


def clean_artist(artist: str) -> str:
    text = strip_accents(artist or "").lower()
    text = re.sub(r"\s*-\s*topic$", "", text)  # YouTube auto-generated artist channels
    text = _PUNCT.sub(" ", text)
    return _WS.sub(" ", text).strip()


def identity_key(title: str, artists: tuple[str, ...] | list[str] | str) -> str:
    """Platform-independent key: normalised title + primary artist.

    Deliberately ignores album and duration so that a remaster on Spotify and the
    album cut on YouTube Music collapse to the same identity.
    """
    artist = artists if isinstance(artists, str) else ", ".join(a for a in artists if a)
    return f"{primary_artist(artist)}|{clean_title(title)}"


def compact(text: str, limit: int = 60) -> str:
    text = _WS.sub(" ", (text or "").strip())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"
