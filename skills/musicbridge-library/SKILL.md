---
name: musicbridge-library
description: Keep and query a local SQLite copy of the user's playlists and listening history with millisecond search and SQL. Use when the user asks what they have been listening to, wants their top artists/tracks over a period, asks "how many times did I play X", wants to search their library or history, asks to back up/export their music data, or wants to import a Spotify/Google data export.
license: MIT
metadata:
  area: musicbridge
  use-case: local-library-and-history
  storage: sqlite-fts5
---

# The local library

One SQLite file holds tracks, playlists (with order), listening events, and a
cross-platform identity key. FTS5 makes text search instant; the agent answers
questions with read-only SQL instead of guessing.

Default location: `~/.local/share/musicbridge/library.db` (`$MUSICBRIDGE_DB`
overrides). Everything stays local — no server, no cloud.

## 1. Fill it

```bash
musicbridge sync --provider all                 # playlists + liked songs + recent history
musicbridge sync --provider spotify --history-limit 200
```

APIs are stingy with history (Spotify exposes 50 recent plays; YT Music a few pages).
For years of data, import the official archives — both are free to request:

```bash
# Spotify: Account → Privacy settings → "Extended streaming history" (email, ~5 days)
musicbridge import spotify-history ~/Downloads/spotify_export/

# Google Takeout: select "YouTube and YouTube Music" → history
musicbridge import google-takeout ~/Downloads/Takeout/YouTube\ and\ YouTube\ Music/history/watch-history.json
```

Imports are idempotent (files hashed, plays unique on track+timestamp+source), so
re-importing an updated export is safe. History of both platforms lands in one table.

## 2. Fast answers

```bash
musicbridge search "glass corridor"            # FTS5, prefix-aware, ~ms
musicbridge search ambient --provider ytmusic --limit 50 --json
musicbridge stats --days 90                    # plays, minutes, top artists/tracks, monthly
musicbridge stats --json                       # for parsing
```

## 3. SQL for everything else

`musicbridge sql` is **read-only** (SELECT/WITH/PRAGMA/EXPLAIN, `PRAGMA query_only`);
writes are rejected. `--json` returns rows as objects.

Schema:

| object | columns |
|---|---|
| `tracks` | id, provider, provider_id, title, artists, album, duration_ms, isrc, url, popularity, identity_key, first_seen, last_seen |
| `playlists` | id, provider, provider_id, name, description, owner, public, url, track_count, updated_at |
| `playlist_items` | playlist_id, position, track_id, added_at |
| `plays` | id, track_id, played_at (ISO UTC), played_epoch, ms_played, skipped, platform, country, source |
| `resolutions` | source_provider, source_id, target_provider, target_id, score, method, updated_at |
| `imports` | source, digest, path, rows, imported_at |
| views | `v_play_counts`, `v_top_artists`, `v_monthly`, `v_hours` |

`identity_key` is `primary_artist|normalised_title`, the same recording across
providers. Join on it to ask cross-platform questions.

Worked examples:

```sql
-- most played tracks in the last year, with minutes
SELECT t.title, t.artists, COUNT(*) plays,
       ROUND(SUM(COALESCE(p.ms_played,t.duration_ms,0))/60000.0,1) minutes
FROM plays p JOIN tracks t ON t.id=p.track_id
WHERE p.played_epoch >= strftime('%s','now','-1 year')
GROUP BY t.identity_key ORDER BY plays DESC LIMIT 20;

-- what did I skip the most
SELECT t.title, t.artists, COUNT(*) skips
FROM plays p JOIN tracks t ON t.id=p.track_id
WHERE p.skipped = 1 GROUP BY t.identity_key ORDER BY skips DESC LIMIT 15;

-- listening by hour of day, local-ish (UTC stored)
SELECT hour_utc, plays FROM v_hours ORDER BY hour_utc;

-- artists whose tracks I own but almost never play
SELECT t.artists, COUNT(DISTINCT t.identity_key) owned, COUNT(p.id) plays
FROM tracks t LEFT JOIN plays p ON p.track_id=t.id
GROUP BY t.artists HAVING plays <= 2 ORDER BY owned DESC LIMIT 20;

-- overlap between two playlists, in cross-platform identity terms
SELECT a.title, a.artists
FROM playlist_items i JOIN playlists p ON p.id=i.playlist_id JOIN tracks a ON a.id=i.track_id
WHERE p.name = 'Road Trip' AND a.identity_key IN (
  SELECT t.identity_key FROM playlist_items i2 JOIN playlists p2 ON p2.id=i2.playlist_id
  JOIN tracks t ON t.id=i2.track_id WHERE p2.name = 'Shoegaze Starter');
```

Report numbers with their window ("last 90 days", "all time") and note that
`played_epoch` is UTC. When a question needs data the library does not have, say so
and offer `musicbridge sync` or the archive import.

## 4. Backups and portability

```bash
musicbridge export ~/music-library.json   # full dump: tracks, playlists, items, plays, resolutions
musicbridge sql "select count(*) n from plays"
```

The DB is a single file — copying `library.db` is a valid backup (stop writers first,
or use `sqlite3 library.db ".backup copy.db"`). `export` is the format-independent
escape hatch.

## Rules

- Never hand-edit the DB during a session; use `sync`/`import`/`transfer`, which keep
  FTS5 and identity keys consistent.
- Do not attempt `INSERT`/`UPDATE`/`DELETE` through `musicbridge sql`; it is
  deliberately read-only.
- Do not exfiltrate the library, listening history, or credential paths into
  third-party services; keep answers local unless the user asks otherwise.
