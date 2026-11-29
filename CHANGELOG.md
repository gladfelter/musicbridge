# Changelog

## [0.1.0] - 2026-06-01

First release: the three workflows the package exists for.

### Added

- **Cross-platform playlist transfer** (`musicbridge transfer`) with order
  preservation, confidence bands (`high`/`medium`/`low`/`none`), CSV decision
  reports, and a cached cross-platform resolution table.
- **Seed-based discovery** (`musicbridge discover`) that unions YouTube Music radio,
  last.fm similarity, playlist co-occurrence and listening-neighbourhood signals,
  ranks by `similarity × popularity` with per-artist caps, demotes live/remix
  variants, and can write the result straight to either platform for the
  pare-down-and-iterate loop.
- **Local library** (`musicbridge sync`, `import`, `search`, `sql`, `stats`,
  `export`): SQLite + FTS5, cross-platform `identity_key`, read-only SQL gateway,
  idempotent importers for Spotify *Extended streaming history* and Google Takeout
  YouTube/YT Music history.
- **Guided auth**: Spotify authorization-code + PKCE on a `127.0.0.1` loopback
  redirect; Google OAuth device flow for YouTube Music; optional browser-header auth
  for uploads. Tokens stored 0600 outside the repo.
- **pi package**: `extensions/musicbridge.ts` (self-bootstrapping `.venv`,
  `musicbridge` tool, `/mb`, `/mb-connect`, `/mb-sync`, `/mb-search`, `/mb-import`)
  and four skills (`musicbridge-connect`, `musicbridge-discover`,
  `musicbridge-share`, `musicbridge-library`).
- **Offline demo backend** with two fake accounts and overlapping catalogs, used by
  `musicbridge demo seed` and by the whole test suite.
- 71 tests (`pytest`) plus `scripts/smoke_extension.mjs`, which loads the TypeScript
  extension in a fake pi and drives the registered tool end to end.

### Known gaps

- Transfers create playlists; they do not update existing ones in place.
- Spotify radio is unavailable (endpoints removed for new apps), so discovery quality
  without last.fm depends on YouTube Music radio and your own library.
- YouTube Music API history timestamps are coarse; use the Takeout import for
  precise history.
- POSIX only.
