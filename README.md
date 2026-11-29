# musicbridge

Multi-account music management for agents (and humans) who use more than one
platform: **transfer playlists between YouTube Music and Spotify without losing the
order**, **build "more like these, but the good ones" playlists that you iterate on**,
and **keep a local, millisecond-fast copy of your playlists and listening history**
that an agent can query with SQL.

It ships as a [pi](https://pi.dev) package: a small TypeScript extension plus four
skills, backed by a real Python CLI (`musicbridge`) that does the work.

```bash
pi install git:github.com/gladfelter/musicbridge
```

---

## The three workflows

### 1. Discovery: seeds in, ranked playlist out, repeat

> *"I have a few songs in mind; I want well-liked songs with similar characteristics
> in a playlist I can pare down, then use that as the next source of inspiration."*

```bash
musicbridge discover --source ytmusic --playlist "Shoegaze Starter" --count 25 --dry-run
musicbridge discover --source ytmusic --playlist "Shoegaze Starter" \
  --count 25 --write-to spotify --name "Shoegaze Iteration 1"
# …prune in the app, then feed it back:
musicbridge sync --provider spotify
musicbridge discover --source spotify --playlist "Shoegaze Iteration 1" --count 20
```

Candidates come from a union of signals — YouTube Music radio, last.fm similarity
(optional key), tracks that share playlists with your seeds, and tracks you play in
the same weeks — then rank as
`similarity_weight × similarity + popularity_weight × popularity`
with a per-artist cap, dead-seed removal and a demotion for live/remix versions.
Every candidate shows the sources that proposed it.

### 2. Sharing: same songs, same order

> *"My friend is on a different platform; get as close as possible to the same songs
> and order."*

```bash
musicbridge transfer --from ytmusic --to spotify --playlist "Road Trip" \
  --name "Road Trip (from YT Music)" --dry-run --report ~/roadtrip.csv
musicbridge transfer --from ytmusic --to spotify --playlist "Road Trip" \
  --name "Road Trip (from YT Music)" --public --report ~/roadtrip.csv
```

Matched tracks keep their source positions. Every track lands in a confidence band
(`high`/`medium`/`low`/`none`) and the CSV records the chosen target, the score and
the runner-up, so "as close as possible" is measured instead of hoped for.

### 3. Local library: fast search and agent Q&A

> *"I want a local copy of my playlists and listening history, with super-fast
> searching and fast question answering from my agent."*

```bash
musicbridge sync --provider all
musicbridge import spotify-history ~/Downloads/spotify_export/       # extended streaming history
musicbridge import google-takeout ~/Downloads/Takeout/…/watch-history.json
musicbridge search "hazel static"
musicbridge stats --days 90
musicbridge sql "SELECT artists, COUNT(*) plays FROM v_play_counts GROUP BY artists ORDER BY plays DESC LIMIT 10"
```

SQLite + FTS5, one file, no server. `musicbridge sql` is read-only. The pi extension
exposes the same thing as a `musicbridge` tool, so the agent answers from your data
instead of guessing.

---

## Install

### As a pi package (recommended)

```bash
pi install git:github.com/gladfelter/musicbridge
```

Requires Python ≥ 3.11. On first use the extension creates its own `.venv` inside the
package directory and installs the CLI there (`pip install -e .`); nothing is added to
your global Python. Set `MUSICBRIDGE_PYTHON=/path/to/python` to reuse an existing
environment instead.

Or run from a checkout:

```bash
git clone https://github.com/gladfelter/musicbridge
cd musicbridge
pi install ./           # or: pi -e ./extensions/musicbridge.ts
```

### As a plain CLI

```bash
git clone https://github.com/gladfelter/musicbridge && cd musicbridge
python3 -m venv .venv && .venv/bin/pip install -e .
.venv/bin/musicbridge doctor
```

No account yet? Try the offline demo (fake accounts with overlapping catalogs):

```bash
export MUSICBRIDGE_DEMO=1 MUSICBRIDGE_DATA_DIR=/tmp/mbdata
musicbridge demo seed
musicbridge transfer --from ytmusic --playlist "Shoegaze Starter" --to spotify --dry-run
musicbridge discover --source ytmusic --playlist "Shoegaze Starter" --count 12 --dry-run
```

## Connect accounts (guided, browser-confirmed)

```bash
musicbridge setup spotify --auth    # developer app + PKCE loopback flow
musicbridge setup ytmusic --auth    # Google device-code flow
musicbridge status
```

Details, including the two Spotify rules people trip over (dashboard account needs
Premium; `localhost` redirect URIs are rejected in favour of `127.0.0.1`), are in
[SETUP.md](SETUP.md). In the pi TUI: `/mb-connect spotify`, `/mb-connect ytmusic`.

## CLI reference

| Command | Purpose |
|---|---|
| `setup [spotify\|ytmusic\|all] [--auth]` | guided onboarding, prints the exact redirect URI / console steps |
| `auth spotify [--client-id] [--port]` | PKCE authorization-code flow on `127.0.0.1` |
| `auth ytmusic [--client-id --client-secret]`, `--browser` | Google device flow, or legacy header auth for uploads |
| `status [--json]`, `doctor [--json]`, `config get\|set\|list` | health and settings |
| `playlists`, `show <name> [--csv/--json]` | inspect remote playlists |
| `transfer --from … --to … --playlist …` | cross-platform copy with order preservation |
| `discover --seed\|--playlist … --write-to …` | similar-track playlist generation |
| `sync [--provider all] [--no-history]` | pull playlists, liked songs, recent plays |
| `import spotify-history\|google-takeout <paths…>` | bulk history archives, idempotent |
| `search <words>`, `sql <query>`, `stats [--days]`, `export <file>` | local library |
| `demo seed\|reset` | offline fixtures |

Every command that returns structured data supports `--json`.

## How it works

```
extensions/musicbridge.ts      pi extension: bootstraps the venv, registers the
                               musicbridge tool + /mb* commands
skills/musicbridge-*/SKILL.md  four CUJ skills (connect, discover, share, library)
src/musicbridge/
  providers/spotify.py         official Web API, PKCE, pagination, 429/403 handling
  providers/ytmusic.py         ytmusicapi (radio, playlists, liked, history)
  providers/demo.py            offline backend used by tests and the demo
  matching.py                  title/artist/duration scoring + version guards
  transfer.py                  plan → report → write, order-preserving
  discover.py                  candidate union → rank → write
  similarity.py                optional last.fm (similarity + popularity)
  history.py                   streaming-history / Takeout importers, live sync
  db.py                        SQLite schema, FTS5, read-only SQL gateway
  textnorm.py                  the normalisation that makes cross-platform matching work
  auth/                        loopback PKCE server, Google device flow
```

Local paths (overridable via env):

- config and tokens: `~/.config/musicbridge/` (`MUSICBRIDGE_CONFIG_DIR`), files 0600
- library: `~/.local/share/musicbridge/library.db` (`MUSICBRIDGE_DATA_DIR`, `MUSICBRIDGE_DB`)
- demo state: `demo_state.json` in the data dir

### Why it looks like this

- **YouTube Music isn't on the official API.** YouTube Data API v3 cannot read a
  YT Music library, liked songs, or history, so `ytmusicapi` is used for everything
  except uploads, which need browser-header auth.
- **Spotify deleted its recommendation endpoints.** `/v1/recommendations`,
  `/v1/audio-features` and `related-artists` are gone for apps created after
  November 2024, so discovery leans on YT Music radio, last.fm, and your own
  playlists instead of pretending those endpoints still work.
- **Spotify moved the playlist endpoints in 2026.** `/playlists/{id}/tracks` became
  `/playlists/{id}/items`, the playlist `tracks` object became `items`, rows became
  `{item: …}` instead of `{track: …}`, and `popularity` was removed. musicbridge tries
  the modern shape and falls back to the legacy one, and parses both, so it works
  whether your developer app is new or grandfathered.
- **Matching is the hard part, not HTTP.** Titles differ by remaster/live/collab
  suffixes, artists drift in order, durations differ by a few seconds. `textnorm.py`
  and `matching.py` are where the quality lives, and `tests/test_matching.py` is
  where the guard rails are.
- **Identity keys beat joins.** Each track row carries
  `primary_artist|normalised_title`, so cross-platform questions are a plain SQL join
  on `identity_key` — no mapping service, no embeddings required.

## Development

```bash
python3 -m venv .venv && .venv/bin/pip install -e '.[dev]'
.venv/bin/python -m pytest        # 255 tests, no network, no credentials
node scripts/smoke_extension.mjs  # loads the TS extension in a fake pi and drives the tool
```

Three test layers, all offline:

| Layer | Where | What it proves |
|---|---|---|
| unit | `tests/*.py` | text normalisation, matching, SQLite/FTS, importers, PKCE/device-flow state machine, CLI |
| fakes | `tests/fakes/` | the backend fakes themselves match the documented contracts (Spotify 2026 + legacy profiles, ytmusicapi return shapes, last.fm error codes, Google device flow) |
| integration | `tests/integration/` | the real `httpx` client against a loopback Spotify server: paging, auth refresh, 429/403, playlist writes in chunks of 100 with order preserved, plus full transfer/discovery/sync flows |

The fakes are specified in [`specs/backend-fakes.md`](specs/backend-fakes.md), and what
the integration layer must prove is in
[`specs/integration-test-plan.md`](specs/integration-test-plan.md).
[`specs/contract-findings.md`](specs/contract-findings.md) and
`tests/fakes/CONTRACT-NOTES.md` record every place where the client and a fake
disagreed, with the evidence used to decide who was right — six real client defects
came out of that loop.

Nothing in the suite touches a real account, and no test requires the network.

## Limitations (the honest list)

- Playlists are created, not repaired: transfers do not update an existing playlist
  in place, and re-running creates another one.
- Spotify development-mode apps allow 5 allowlisted users and need a Premium account
  to exist at all. Fine for personal use, not for distributing an app.
- Tracks that exist on only one platform (uploads, regional licensing, podcast
  episodes) cannot be transferred, and musicbridge will not substitute a cover.
- Spotify's 2026 API only returns playlist *contents* for playlists you own or
  collaborate on. Transferring a playlist a friend shared with you requires copying it
  to your library first.
- YouTube Music history timestamps are coarse ("Today", "Yesterday", "3 days ago");
  bulk precision comes from the Takeout export instead.
- Listening history is stored in UTC; time-of-day analysis is UTC unless you shift it
  in SQL.
- POSIX only (the extension assumes `python3`, venv and `/bin/bash`-style paths).

## License

MIT — see [LICENSE](LICENSE). No affiliation with Spotify or Google; YouTube Music
access via `ytmusicapi` uses the same private protocol third-party clients use.
