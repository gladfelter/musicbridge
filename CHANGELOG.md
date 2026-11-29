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
- Three-layer test suite, 255 tests, all offline: 108 unit, 91 backend-fake
  self-checks, 55 integration tests that run the real HTTP client against a loopback
  Spotify server; plus `scripts/smoke_extension.mjs`, which loads the TypeScript
  extension in a fake pi and drives the registered tool end to end.
- Backend fakes for Spotify (both API vintages), YouTube Music (ytmusicapi return
  shapes), last.fm and Google OAuth, specified in `specs/backend-fakes.md`, with
  `tests/fakes/CONTRACT-NOTES.md` recording every client/fake disagreement.

### Fixed (found by the fakes, verified against the 2026 Spotify changelog)

- Playlist contents moved from `/playlists/{id}/tracks` to `/playlists/{id}/items`
  with rows shaped `{item: ...}`; the client probes the modern path and falls back,
  and parses both payload generations.
- Playlist writes sent bare track ids instead of `spotify:track:<id>` URIs.
- `POST /users/{id}/playlists` no longer exists; creation uses `POST /me/playlists`.
- `/search` `limit` is capped at 10 in the 2026 API and is now clamped.
- Playlist contents are 403 for playlists you do not own or collaborate on; the error
  now says so instead of blaming scopes.
- Track `popularity` and user `product` are gone; neither is required any more
  (`external_ids.isrc` survived the March 2026 revert and is still used).
- `ytmusicapi.YTMusic` is built with `auth=`, not `token=`, and the token file now
  carries `expires_at` so refreshes are neither forced nor skipped.
- Search queries normalised release suffixes (`(Remastered 2019)`), and last.fm no
  longer caches transient failures.

### Known gaps

- Transfers create playlists; they do not update existing ones in place.
- Spotify radio is unavailable (endpoints removed for new apps), so discovery quality
  without last.fm depends on YouTube Music radio and your own library.
- YouTube Music API history timestamps are coarse; use the Takeout import for
  precise history.
- POSIX only.
