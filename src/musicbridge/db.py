"""Local SQLite library: playlists, tracks, listening history, FTS5 search.

Design notes
------------
* One database file, WAL mode, no server. `sqlite3` is in the stdlib, so the whole
  knowledge base is a single portable file you can copy or back up.
* `tracks` rows are per-provider, but every row carries an `identity_key`
  (normalised title + primary artist). Joins on `identity_key` give you the same
  recording across Spotify and YouTube Music without a separate mapping table.
* `tracks_fts` is an FTS5 external-content index kept in sync by triggers, which is
  what makes "search 10 years of history in <50ms" work.
* Listening history is append-only and de-duplicated on (track, timestamp, source),
  so re-running an import is idempotent.
"""

from __future__ import annotations

import json
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Sequence

from . import config
from .models import PlayEvent, Playlist, Track, utcnow
from .textnorm import identity_key

SCHEMA_VERSION = 1

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS tracks (
    id            INTEGER PRIMARY KEY,
    provider      TEXT NOT NULL,
    provider_id   TEXT NOT NULL,
    title         TEXT NOT NULL,
    artists       TEXT NOT NULL,
    album         TEXT,
    duration_ms   INTEGER,
    isrc          TEXT,
    url           TEXT,
    popularity    REAL,
    identity_key  TEXT NOT NULL,
    first_seen    TEXT NOT NULL,
    last_seen     TEXT NOT NULL,
    UNIQUE(provider, provider_id)
);
CREATE INDEX IF NOT EXISTS idx_tracks_identity ON tracks(identity_key);
CREATE INDEX IF NOT EXISTS idx_tracks_isrc ON tracks(isrc) WHERE isrc IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_tracks_artist ON tracks(artists);

CREATE TABLE IF NOT EXISTS playlists (
    id           INTEGER PRIMARY KEY,
    provider     TEXT NOT NULL,
    provider_id  TEXT NOT NULL,
    name         TEXT NOT NULL,
    description  TEXT,
    owner        TEXT,
    public       INTEGER,
    url          TEXT,
    track_count  INTEGER,
    updated_at   TEXT NOT NULL,
    UNIQUE(provider, provider_id)
);

CREATE TABLE IF NOT EXISTS playlist_items (
    playlist_id  INTEGER NOT NULL REFERENCES playlists(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,
    track_id     INTEGER NOT NULL REFERENCES tracks(id),
    added_at     TEXT,
    PRIMARY KEY (playlist_id, position)
);
CREATE INDEX IF NOT EXISTS idx_items_track ON playlist_items(track_id);

CREATE TABLE IF NOT EXISTS plays (
    id           INTEGER PRIMARY KEY,
    track_id     INTEGER NOT NULL REFERENCES tracks(id),
    played_at    TEXT NOT NULL,
    played_epoch INTEGER NOT NULL,
    ms_played    INTEGER,
    skipped      INTEGER,
    platform     TEXT,
    country      TEXT,
    source       TEXT NOT NULL,
    UNIQUE(track_id, played_at, source)
);
CREATE INDEX IF NOT EXISTS idx_plays_epoch ON plays(played_epoch);
CREATE INDEX IF NOT EXISTS idx_plays_track ON plays(track_id);

CREATE TABLE IF NOT EXISTS imports (
    source      TEXT NOT NULL,
    digest      TEXT NOT NULL,
    path        TEXT,
    rows        INTEGER,
    imported_at TEXT NOT NULL,
    PRIMARY KEY (source, digest)
);

CREATE TABLE IF NOT EXISTS resolutions (
    source_provider TEXT NOT NULL,
    source_id       TEXT NOT NULL,
    target_provider TEXT NOT NULL,
    target_id       TEXT NOT NULL,
    score           REAL,
    method          TEXT,
    updated_at      TEXT NOT NULL,
    PRIMARY KEY (source_provider, source_id, target_provider)
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE VIRTUAL TABLE IF NOT EXISTS tracks_fts USING fts5(
    title, artists, album,
    content='tracks', content_rowid='id',
    tokenize='unicode61 remove_diacritics 2'
);

CREATE TRIGGER IF NOT EXISTS tracks_ai AFTER INSERT ON tracks BEGIN
    INSERT INTO tracks_fts(rowid, title, artists, album) VALUES (new.id, new.title, new.artists, new.album);
END;
CREATE TRIGGER IF NOT EXISTS tracks_ad AFTER DELETE ON tracks BEGIN
    INSERT INTO tracks_fts(tracks_fts, rowid, title, artists, album) VALUES ('delete', old.id, old.title, old.artists, old.album);
END;
CREATE TRIGGER IF NOT EXISTS tracks_au AFTER UPDATE ON tracks BEGIN
    INSERT INTO tracks_fts(tracks_fts, rowid, title, artists, album) VALUES ('delete', old.id, old.title, old.artists, old.album);
    INSERT INTO tracks_fts(rowid, title, artists, album) VALUES (new.id, new.title, new.artists, new.album);
END;
"""

VIEWS = """
CREATE VIEW IF NOT EXISTS v_play_counts AS
SELECT t.id AS track_id, t.title, t.artists, t.provider, t.identity_key,
       COUNT(p.id) AS plays,
       ROUND(SUM(COALESCE(p.ms_played, t.duration_ms, 0)) / 60000.0, 1) AS minutes,
       datetime(MAX(p.played_epoch), 'unixepoch') AS last_played
FROM tracks t JOIN plays p ON p.track_id = t.id
GROUP BY t.id;

CREATE VIEW IF NOT EXISTS v_top_artists AS
SELECT t.artists AS artists,
       COUNT(p.id) AS plays,
       COUNT(DISTINCT t.identity_key) AS distinct_tracks,
       ROUND(SUM(COALESCE(p.ms_played, t.duration_ms, 0)) / 60000.0, 1) AS minutes
FROM tracks t JOIN plays p ON p.track_id = t.id
GROUP BY t.artists
ORDER BY plays DESC;

CREATE VIEW IF NOT EXISTS v_monthly AS
SELECT strftime('%Y-%m', datetime(played_epoch, 'unixepoch')) AS month,
       COUNT(*) AS plays,
       ROUND(SUM(COALESCE(ms_played, 0)) / 60000.0, 1) AS minutes
FROM plays
GROUP BY month
ORDER BY month;

CREATE VIEW IF NOT EXISTS v_hours AS
SELECT CAST(strftime('%H', datetime(played_epoch, 'unixepoch')) AS INTEGER) AS hour_utc,
       COUNT(*) AS plays
FROM plays
GROUP BY hour_utc
ORDER BY hour_utc;
"""

_READ_ONLY = re.compile(r"^\s*(select|with|pragma|explain)\b", re.IGNORECASE)


class LibraryError(RuntimeError):
    pass


def _iso(dt: datetime | None = None) -> str:
    return (dt or utcnow()).astimezone(timezone.utc).isoformat(timespec="seconds")


def fts_query(text: str) -> str:
    """Turn free text into a safe FTS5 AND-prefix query."""
    terms = [t for t in re.split(r"[^\w']+", text, flags=re.UNICODE) if t]
    if not terms:
        return '""'
    escaped = []
    for term in terms:
        safe = term.replace('"', "")
        escaped.append(f'"{safe}"*')
    return " AND ".join(escaped)


class Library:
    def __init__(self, path: str | Path | None = None) -> None:
        self.path = Path(path) if path else config.db_path()
        self._conn: sqlite3.Connection | None = None

    # -- lifecycle --------------------------------------------------------- #
    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._conn = sqlite3.connect(str(self.path), timeout=30.0)
            self._conn.row_factory = sqlite3.Row
            self._conn.executescript(SCHEMA)
            self._conn.executescript(VIEWS)
            self._conn.execute(
                "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (str(SCHEMA_VERSION),),
            )
            self._rebuild_fts_if_needed()
            self._conn.commit()
        return self._conn

    def _rebuild_fts_if_needed(self) -> None:
        assert self._conn is not None
        count = self._conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        if count:
            indexed = self._conn.execute("SELECT COUNT(*) FROM tracks_fts").fetchone()[0]
            if indexed == 0:
                self._conn.execute("INSERT INTO tracks_fts(tracks_fts) VALUES('rebuild')")

    def close(self) -> None:
        if self._conn is not None:
            self._conn.commit()
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "Library":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        conn = self.conn
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    # -- writes ------------------------------------------------------------ #
    def upsert_track(self, track: Track, *, provider: str | None = None) -> int:
        provider = provider or track.provider or "unknown"
        provider_id = track.provider_id or track.url or f"{track.title}|{track.artist_str}"
        now = _iso()
        key = identity_key(track.title, track.artists)
        self.conn.execute(
            """
            INSERT INTO tracks (provider, provider_id, title, artists, album, duration_ms, isrc, url,
                                popularity, identity_key, first_seen, last_seen)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider, provider_id) DO UPDATE SET
                title=excluded.title, artists=excluded.artists, album=COALESCE(excluded.album, tracks.album),
                duration_ms=COALESCE(excluded.duration_ms, tracks.duration_ms),
                isrc=COALESCE(excluded.isrc, tracks.isrc), url=COALESCE(excluded.url, tracks.url),
                popularity=COALESCE(excluded.popularity, tracks.popularity),
                identity_key=excluded.identity_key, last_seen=excluded.last_seen
            """,
            (
                provider,
                provider_id,
                track.title,
                track.artist_str,
                track.album,
                track.duration_ms,
                track.isrc,
                track.url,
                track.popularity,
                key,
                now,
                now,
            ),
        )
        row = self.conn.execute(
            "SELECT id FROM tracks WHERE provider=? AND provider_id=?", (provider, provider_id)
        ).fetchone()
        return int(row[0])

    def upsert_playlist(self, playlist: Playlist) -> int:
        ref = playlist.ref
        now = _iso()
        self.conn.execute(
            """
            INSERT INTO playlists (provider, provider_id, name, description, owner, public, url,
                                   track_count, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(provider, provider_id) DO UPDATE SET
                name=excluded.name, description=COALESCE(excluded.description, playlists.description),
                owner=COALESCE(excluded.owner, playlists.owner),
                public=COALESCE(excluded.public, playlists.public),
                url=COALESCE(excluded.url, playlists.url),
                track_count=excluded.track_count, updated_at=excluded.updated_at
            """,
            (
                ref.provider,
                ref.provider_id,
                ref.name,
                playlist.description,
                ref.owner,
                None if ref.public is None else int(ref.public),
                ref.url,
                len(playlist.tracks) if playlist.tracks else ref.track_count,
                now,
            ),
        ).fetchone()
        playlist_id = int(
            self.conn.execute(
                "SELECT id FROM playlists WHERE provider=? AND provider_id=?", (ref.provider, ref.provider_id)
            ).fetchone()[0]
        )
        self.conn.execute("DELETE FROM playlist_items WHERE playlist_id = ?", (playlist_id,))
        for position, track in enumerate(playlist.tracks):
            track_id = self.upsert_track(track, provider=ref.provider)
            self.conn.execute(
                "INSERT INTO playlist_items (playlist_id, position, track_id) VALUES (?, ?, ?)",
                (playlist_id, position, track_id),
            )
        return playlist_id

    def record_plays(self, events: Iterable[PlayEvent], *, provider: str | None = None) -> int:
        inserted = 0
        for event in events:
            track_id = self.upsert_track(event.track, provider=provider or event.track.provider)
            cursor = self.conn.execute(
                """
                INSERT OR IGNORE INTO plays (track_id, played_at, played_epoch, ms_played, skipped,
                                             platform, country, source)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    track_id,
                    event.played_at.isoformat(timespec="seconds"),
                    int(event.played_at.timestamp()),
                    event.ms_played,
                    None if event.skipped is None else int(event.skipped),
                    event.platform,
                    event.country,
                    event.source,
                ),
            )
            inserted += cursor.rowcount if cursor.rowcount > 0 else 0
        return inserted

    # -- resolutions cache -------------------------------------------------- #
    def get_resolution(self, source: Track, target_provider: str) -> str | None:
        if not (source.provider and source.provider_id):
            return None
        row = self.conn.execute(
            "SELECT target_id FROM resolutions WHERE source_provider=? AND source_id=? AND target_provider=?",
            (source.provider, source.provider_id, target_provider),
        ).fetchone()
        return row["target_id"] if row else None

    def set_resolution(self, source: Track, target: Track, score: float, method: str) -> None:
        if not (source.provider and source.provider_id and target.provider and target.provider_id):
            return
        self.conn.execute(
            """
            INSERT INTO resolutions (source_provider, source_id, target_provider, target_id, score, method, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(source_provider, source_id, target_provider) DO UPDATE SET
                target_id=excluded.target_id, score=excluded.score, method=excluded.method,
                updated_at=excluded.updated_at
            """,
            (
                source.provider,
                source.provider_id,
                target.provider,
                target.provider_id,
                score,
                method,
                _iso(),
            ),
        )

    # -- reads -------------------------------------------------------------- #
    def search(self, query: str, *, limit: int = 25, provider: str | None = None) -> list[sqlite3.Row]:
        sql = fts_query(query)
        params: list[Any] = [sql]
        provider_clause = ""
        if provider:
            provider_clause = " AND t.provider = ?"
            params.append(provider)
        params.append(limit)
        try:
            return self.conn.execute(
                f"""
                SELECT t.id, t.title, t.artists, t.album, t.provider, t.duration_ms, t.url,
                       bm25(tracks_fts) AS rank,
                       (SELECT COUNT(*) FROM plays p WHERE p.track_id = t.id) AS plays
                FROM tracks_fts JOIN tracks t ON t.id = tracks_fts.rowid
                WHERE tracks_fts MATCH ?{provider_clause}
                ORDER BY rank LIMIT ?
                """,
                params,
            ).fetchall()
        except sqlite3.OperationalError:
            like = f"%{query}%"
            return self.conn.execute(
                """
                SELECT t.id, t.title, t.artists, t.album, t.provider, t.duration_ms, t.url,
                       0.0 AS rank,
                       (SELECT COUNT(*) FROM plays p WHERE p.track_id = t.id) AS plays
                FROM tracks t
                WHERE (t.title LIKE ? OR t.artists LIKE ? OR t.album LIKE ?)
                ORDER BY plays DESC LIMIT ?
                """,
                (like, like, like, limit),
            ).fetchall()

    def stats(self, *, days: int | None = None) -> dict:
        since = int((utcnow() - timedelta(days=days)).timestamp()) if days else 0
        conn = self.conn
        totals = conn.execute(
            """
            SELECT (SELECT COUNT(*) FROM tracks) AS tracks,
                   (SELECT COUNT(DISTINCT artists) FROM tracks) AS artists,
                   (SELECT COUNT(*) FROM playlists) AS playlists,
                   (SELECT COUNT(*) FROM plays WHERE played_epoch >= ?) AS plays,
                   (SELECT ROUND(SUM(COALESCE(ms_played,0))/60000.0,1) FROM plays WHERE played_epoch >= ?) AS minutes
            """,
            (since, since),
        ).fetchone()
        top_artists = conn.execute(
            """
            SELECT t.artists AS artist, COUNT(*) AS plays,
                   ROUND(SUM(COALESCE(p.ms_played, t.duration_ms, 0))/60000.0,1) AS minutes
            FROM plays p JOIN tracks t ON t.id = p.track_id
            WHERE p.played_epoch >= ?
            GROUP BY t.artists ORDER BY plays DESC LIMIT 10
            """,
            (since,),
        ).fetchall()
        top_tracks = conn.execute(
            """
            SELECT t.title, t.artists, COUNT(*) AS plays
            FROM plays p JOIN tracks t ON t.id = p.track_id
            WHERE p.played_epoch >= ?
            GROUP BY t.identity_key ORDER BY plays DESC LIMIT 10
            """,
            (since,),
        ).fetchall()
        monthly = conn.execute(
            "SELECT * FROM v_monthly WHERE month IS NOT NULL ORDER BY month DESC LIMIT 12"
        ).fetchall()
        return {
            "totals": dict(totals) if totals else {},
            "top_artists": [dict(row) for row in top_artists],
            "top_tracks": [dict(row) for row in top_tracks],
            "monthly": [dict(row) for row in reversed(monthly)],
        }

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict]:
        """Run a read-only query. Writes are rejected; the connection is query_only."""
        if not _READ_ONLY.match(sql or ""):
            raise LibraryError("read-only mode: only SELECT / WITH / PRAGMA / EXPLAIN queries are allowed")
        conn = self.conn
        conn.execute("PRAGMA query_only=ON")
        try:
            cursor = conn.execute(sql, params)
            rows = cursor.fetchall()
            return [dict(row) for row in rows]
        finally:
            conn.execute("PRAGMA query_only=OFF")

    def track_by_provider_id(self, provider: str, provider_id: str) -> sqlite3.Row | None:
        return self.conn.execute(
            "SELECT * FROM tracks WHERE provider=? AND provider_id=?", (provider, provider_id)
        ).fetchone()

    def track_title_for_playlist(self, playlist_id: int) -> list[tuple[str, str]]:
        return [
            (row["title"], row["artists"])
            for row in self.conn.execute(
                """
                SELECT t.title, t.artists FROM playlist_items i JOIN tracks t ON t.id = i.track_id
                WHERE i.playlist_id = ? ORDER BY i.position
                """,
                (playlist_id,),
            )
        ]

    def co_occurring_tracks(self, identity_keys: Sequence[str], *, limit: int = 100) -> list[sqlite3.Row]:
        """Tracks that appear alongside the given identities in the same playlists."""
        if not identity_keys:
            return []
        placeholders = ",".join("?" for _ in identity_keys)
        return self.conn.execute(
            f"""
            SELECT t.title, t.artists, t.album, t.provider, t.provider_id, t.duration_ms, t.isrc,
                   COUNT(DISTINCT i2.playlist_id) AS shared_playlists
            FROM playlist_items i1
            JOIN tracks t1 ON t1.id = i1.track_id
            JOIN playlist_items i2 ON i2.playlist_id = i1.playlist_id AND i2.track_id != i1.track_id
            JOIN tracks t ON t.id = i2.track_id
            WHERE t1.identity_key IN ({placeholders}) AND t.identity_key NOT IN ({placeholders})
            GROUP BY t.identity_key
            ORDER BY shared_playlists DESC
            LIMIT ?
            """,
            (*identity_keys, *identity_keys, limit),
        ).fetchall()

    def similar_history_tracks(self, identity_keys: Sequence[str], *, limit: int = 50) -> list[sqlite3.Row]:
        """Tracks you play in the same weeks as the seeds (a taste-neighbourhood signal)."""
        if not identity_keys:
            return []
        placeholders = ",".join("?" for _ in identity_keys)
        seeds = self.conn.execute(
            f"SELECT id, identity_key FROM tracks WHERE identity_key IN ({placeholders})", tuple(identity_keys)
        ).fetchall()
        if not seeds:
            return []
        seed_ids = [row["id"] for row in seeds]
        seed_marks = ",".join("?" for _ in seed_ids)
        return self.conn.execute(
            f"""
            WITH seed_weeks AS (
                SELECT DISTINCT strftime('%Y-%W', datetime(played_epoch, 'unixepoch')) AS wk
                FROM plays WHERE track_id IN ({seed_marks})
            )
            SELECT t.title, t.artists, t.album, t.provider, t.provider_id, t.duration_ms, t.isrc,
                   COUNT(*) AS plays_in_shared_weeks
            FROM plays p
            JOIN tracks t ON t.id = p.track_id
            WHERE strftime('%Y-%W', datetime(p.played_epoch, 'unixepoch')) IN (SELECT wk FROM seed_weeks)
              AND t.identity_key NOT IN ({placeholders})
            GROUP BY t.identity_key
            ORDER BY plays_in_shared_weeks DESC
            LIMIT ?
            """,
            (*seed_ids, *identity_keys, limit),
        ).fetchall()

    def mark_import(self, source: str, digest: str, path: str, rows: int) -> bool:
        """Return False when this exact file was already imported."""
        cursor = self.conn.execute(
            "INSERT OR IGNORE INTO imports (source, digest, path, rows, imported_at) VALUES (?, ?, ?, ?, ?)",
            (source, digest, path, rows, _iso()),
        )
        return cursor.rowcount > 0

    def get_meta(self, key: str, default: str | None = None) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def summary(self) -> str:
        conn = self.conn
        tracks = conn.execute("SELECT COUNT(*) FROM tracks").fetchone()[0]
        plays = conn.execute("SELECT COUNT(*) FROM plays").fetchone()[0]
        playlists = conn.execute("SELECT COUNT(*) FROM playlists").fetchone()[0]
        size = self.path.stat().st_size if self.path.exists() else 0
        return (
            f"{self.path} — {tracks:,} tracks, {playlists:,} playlists, {plays:,} plays, "
            f"{size / 1_048_576:.1f} MiB"
        )


def rows_to_tracks(rows: Iterable[sqlite3.Row]) -> list[Track]:
    out: list[Track] = []
    for row in rows:
        keys = row.keys()
        out.append(
            Track(
                title=row["title"],
                artists=tuple(a.strip() for a in (row["artists"] or "").split(",") if a.strip()),
                album=row["album"] if "album" in keys else None,
                duration_ms=row["duration_ms"] if "duration_ms" in keys else None,
                isrc=row["isrc"] if "isrc" in keys else None,
                provider=row["provider"] if "provider" in keys else None,
                provider_id=row["provider_id"] if "provider_id" in keys else None,
            )
        )
    return out


def export_json(library: Library) -> dict:
    """Full portable dump — the 'local copy' escape hatch."""
    conn = library.conn
    return {
        "exported_at": _iso(),
        "tracks": [dict(row) for row in conn.execute("SELECT * FROM tracks")],
        "playlists": [dict(row) for row in conn.execute("SELECT * FROM playlists")],
        "playlist_items": [dict(row) for row in conn.execute("SELECT * FROM playlist_items")],
        "plays": [dict(row) for row in conn.execute("SELECT * FROM plays")],
        "resolutions": [dict(row) for row in conn.execute("SELECT * FROM resolutions")],
    }


def dump_json(library: Library, path: Path) -> Path:
    payload = export_json(library)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
    return path
