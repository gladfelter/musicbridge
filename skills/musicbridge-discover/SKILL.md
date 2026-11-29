---
name: musicbridge-discover
description: Build and iterate "more songs like these, but the good ones" playlists from a few seed tracks or an existing playlist. Use when the user wants similar songs, a discovery playlist, more in the same vein, to expand or refresh a playlist, or to iterate on a playlist by feeding it back in as the next seed set.
license: MIT
metadata:
  area: musicbridge
  use-case: discovery
  iteration: seed-playlist-write-pare-down-repeat
---

# Discovery: seeds in, ranked playlist out

The loop this skill implements:

```
few songs in mind  →  generate ranked candidates  →  write playlist
        ↑                                                  │
        └──────────  prune by taste  ←────────────────────┘
```

Each iteration uses the pruned playlist as the next seed set, so the playlist drifts
toward what the user actually keeps.

## 0. Prerequisites

```bash
musicbridge status --json
```

Discovery needs one authenticated provider to search and supply radio. YouTube
Music's radio (`get_watch_playlist`) is the strongest free similarity source;
Spotify cannot supply radio at all (it removed `/v1/recommendations` and
`related-artists` for new apps), so with `--source spotify` musicbridge relies on
last.fm and the local library instead.

Optional but valuable — a free last.fm API key adds a platform-neutral similarity
graph *and* a popularity signal that works for YouTube Music tracks:

```bash
musicbridge config set lastfm_api_key <key>
```

## 1. Seeds

Either an existing playlist, explicit tracks, or both:

```bash
# an existing playlist (exact name or unique substring)
musicbridge discover --source ytmusic --playlist "Shoegaze Starter" --count 25 --dry-run

# named tracks: "Artist - Title" (repeatable)
musicbridge discover --source ytmusic \
  --seed "Marlowe Vane - Copper Lantern" \
  --seed "Ivy & the Long Mile - Ninth Street Bloom" \
  --count 20 --dry-run
```

`--exclude-playlist <name>` keeps titles the user already has; repeat the flag for
several. Seeds are always excluded automatically.

## 2. Read the dry run

Columns: rank, `score` (0-1), `pop` (0-1 normalised popularity, `-` when unknown),
track, and `[sources]` — which signals proposed it (`ytmusic-radio`, `lastfm`,
`playlist-cooccurrence`, `listening-neighbourhood`). A track corroborated by several
sources is usually a good bet; a lone `listening-neighbourhood` hit is a guess.

Present the top ~10 to the user before writing anything. Explain the mix instead of
dumping scores.

## 3. Write

```bash
musicbridge discover --source ytmusic --playlist "Shoegaze Starter" \
  --count 25 --write-to spotify --name "Shoegaze Iteration 1" --dry-run   # rehearse
musicbridge discover ... --write-to spotify --name "Shoegaze Iteration 1" # commit
```

`--write-to` re-resolves every candidate on the target platform (fuzzy match,
confidence-scored) and appends in rank order. Candidates that cannot be matched are
dropped; the command reports how many. Add `--public` only if the user asked for a
shareable playlist.

## 4. Tune (only when the output misses)

| Symptom | Lever |
|---|---|
| Too obscure / too many unknowns | `--popularity-weight 0.6 --similarity-weight 0.4` |
| Too samey, one artist everywhere | `--max-per-artist 1` |
| Wants a wide net | `--count 40 --per-seed 25` |
| Live/remix versions creeping in | already demoted automatically; also pass `--seed` from studio tracks |
| Suggestions they already own | `--exclude-playlist "<their big playlist>"` |
| No last.fm key | `--no-lastfm` (quiet) or set the key |

## 5. Iterate

After the user prunes the generated playlist (in the platform UI or with
`musicbridge show`):

```bash
musicbridge sync --provider spotify                      # refresh the local copy
musicbridge discover --source spotify --playlist "Shoegaze Iteration 1" \
  --count 20 --exclude-playlist "Shoegaze Starter" --dry-run
```

That is the whole point of the workflow: the playlist they kept becomes the seed for
iteration 2. Keep `--exclude-playlist` pointed at every earlier iteration so the
list does not chase its tail.

## Notes

- `--dry-run` is mandatory for the first pass and whenever the user has not seen the
  list. Writing a playlist to their real account is a side effect they must expect.
- If a discovery run returns almost nothing, the seeds are probably not in the
  provider's catalog (`ytmusic radio failed for …` notes appear at the top of the
  output). Try `--source spotify` or different seeds.
- Everything is deterministic for a given seed set and provider data; re-running the
  same command is safe.
