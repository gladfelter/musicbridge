---
name: musicbridge-share
description: Copy a playlist between Spotify and YouTube Music while preserving as much of the track list and order as possible, and report exactly what was lost. Use when sharing a playlist with a friend on another platform, migrating a library, cloning a playlist across accounts, or when a transfer lost/mismatched tracks.
license: MIT
metadata:
  area: musicbridge
  use-case: cross-platform-transfer
  invariant: order-is-preserved-for-matched-tracks
---

# Sharing a playlist across platforms

The contract: **every matched track keeps its source position**; anything that could
not be matched is reported, never silently dropped or shuffled.

## 1. Confirm both sides are usable

```bash
musicbridge status --json
musicbridge playlists --provider ytmusic     # find the exact source name
```

Playlist lookup accepts an exact name, a unique substring, or `--playlist-id`.

## 2. Rehearse the transfer

```bash
musicbridge transfer --from ytmusic --to spotify \
  --playlist "Road Trip" --dry-run --report /tmp/roadtrip.csv
```

Output is a four-bucket summary — `high`, `medium`, `low`, `none` — plus a
"Needs your eye" list. The CSV has one row per source track with the chosen target,
its score and the runner-up, which is what you use to justify decisions to the user.

Confidence bands come from title/artist/duration similarity, with ISRC equality as a
short circuit. `low`/`none` rows are the ones worth discussing.

## 3. Fix obvious misses before writing (optional)

- Bump `--accept 0.85` to be stricter (fewer, safer matches) or `--review 0.60` to
  consider weaker candidates (more coverage, more risk).
- `--no-cache` when a previous run cached a wrong resolution; the cache lives in the
  local `resolutions` table.
- A genuinely missing track (regional licensing, podcast episode, upload-only YT
  audio) cannot be fixed by thresholds — say so plainly and offer to substitute a
  specific alternative.

## 4. Write

```bash
musicbridge transfer --from ytmusic --to spotify \
  --playlist "Road Trip" --name "Road Trip (from YT Music)" --report ~/roadtrip.csv
```

Flags that matter:

| Flag | Effect |
|---|---|
| `--name` | target playlist name (defaults to the source name) |
| `--public` | make it shareable; without it the playlist is private |
| `--report` | CSV of every decision (matched, score, method, target id/url) |
| `--quiet` | no per-track progress lines |
| `--json` | full machine-readable plan, useful when the user wants to review in chat |

The command creates the playlist, appends in order (100 at a time), then records the
result in the local library. It prints the new playlist URL.

## 5. Share

- Spotify: `--public` + the printed `https://open.spotify.com/playlist/…` link.
  Anyone with the link can open it; collaborative editing is a separate, deliberate
  action the CLI does not take.
- YouTube Music: `--public` gives an unlisted/public playlist URL. Unlisted is
  usually the right default for sharing with one friend — say which one was created.

## 6. Verify, then report honestly

```bash
musicbridge show "Road Trip (from YT Music)" --provider spotify --limit 200
```

Compare against the source order. When reporting back, always include: number of
source tracks, how many matched, how many were dropped and why, and whether the order
was preserved. Do not claim a perfect copy when the summary says otherwise.

## Known limitations

- Tracks available only on one platform (uploads, regional licensing, podcast
  episodes) cannot be transferred. `musicbridge` never fabricates a substitute.
- Deliberately-live or remix matches are demoted; a cover that is the same song is
  not accepted as the original.
- Playlists over 100 items are written in batches; order is preserved but the
  platform may re-sort if the user has "sort" enabled in their client.
- Spotify development-mode apps allow 5 allowlisted users; sharing a *playlist* is
  unaffected, but other people cannot run the transfer through your app.
