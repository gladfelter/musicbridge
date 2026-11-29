# Integration test plan (fakes → client)

Companion to `specs/backend-fakes.md`. This file states what the integration suite
must *prove*, so a green run means something specific. Unit tests (`tests/*.py`) cover
pure logic; these tests cover the wire contract.

## Environment seams

| Env var | Wired by | Used in |
|---|---|---|
| `MUSICBRIDGE_SPOTIFY_API_BASE` | `config.spotify_api_base()` | `SpotifyProvider` |
| `MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE` | `config.spotify_accounts_base()` | `auth.spotify_*` |
| `MUSICBRIDGE_LASTFM_BASE` | `config.lastfm_base()` | `LastFM` |
| `MUSICBRIDGE_GOOGLE_DEVICE_URL` / `..._TOKEN_URL` | `config.google_*_url()` | `auth.ytmusic_*` |

All are resolved at call time (not import time), so a fixture can flip them per test.

## A. Spotify contract (`tests/integration/test_spotify_contract.py`)

1. **Modern profile, read path.** `list_playlists()` returns counts from
   `items.total`; `get_playlist()` reads `/playlists/{id}/items`, not `/tracks`
   (assert on the fake's request log).
2. **Row filtering.** Local files, `item: null`, and `item.type == "episode"` rows are
   dropped; the surviving order equals the seeded order.
3. **Legacy profile, same client.** With a fake in `legacy` mode (only `/tracks`
   exists) the client falls back automatically and produces the same `Playlist`.
4. **Un-owned playlist (modern).** Contents 404 on both segments → `ProviderError`
   whose message explains the ownership restriction (this is a real 2026 behaviour,
   not a bug to paper over).
5. **Write path.** `create_playlist()` POSTs `/me/playlists`, then appends via
   `/playlists/{id}/items` in chunks of 100 for a 150-track list; asserting the fake's
   recorded order matches the input order exactly.
6. **Search limit.** A call with `limit=25` issues a request with `limit<=10`; the
   client never sends an illegal value (modern fake would 400).
7. **Auth refresh.** An expired access token produces exactly one `/api/token`
   refresh and then succeeds; a failing refresh raises `NotAuthenticated` with a
   re-auth hint, not a raw HTTP error.
8. **Retry.** `429` with `Retry-After: 0` on the first attempt of a paged read still
   returns the full list.
9. **Missing ISRC.** With `omit_isrc`, matching still transfers (lower confidence),
   proving the client tolerates the field's removal window.
10. **No `product`.** `whoami()` works when `GET /me` omits `product`.

## B. YouTube Music contract (`tests/integration/test_ytmusic_contract.py`)

1. `list_playlists()` coerces `count` `"4"` → `4`.
2. `get_playlist()` tolerates `artists: null`, single-string artists, `album: null`,
   and items with no `duration_seconds`.
3. `get_history()` parses `"Today"`, `"Yesterday"`, `"3 days ago"` and
   `"Jun 3, 2025"`, and skips podcast-episode rows.
4. `similar()` excludes the seed, drops UGC and podcast rows, keeps art tracks,
   official videos and privately-owned uploads.
5. `liked_tracks()` unwraps the playlist-dict shape returned by `get_liked_songs`.
6. `create_playlist()` chunking for >100 ids and detection of the
   dict-on-error return value.
7. Unauthenticated provider raises `NotAuthenticated` with an actionable message
   before touching the client object.

## C. End-to-end flows (`tests/integration/test_flows.py`)

1. **Transfer ytmusic → spotify** through `plan_transfer` + `execute_transfer`:
   4/4 matched, written order == source order, reads back identically.
2. **Transfer with a genuinely missing track** (sparse Spotify catalog): plan reports
   `none`, the created playlist has exactly the matched subset, and the CSV report has
   one row per source track.
3. **Cache behaviour**: second plan run resolves with `method == "cached"` and makes
   zero `/search` requests (assert on request log).
4. **Discovery**: fake YT radio + fake last.fm similarity + local co-occurrence; ranked
   output excludes seeds, respects `max_per_artist`, and can be written to Spotify with
   every candidate re-resolved to a Spotify id.
5. **Sync**: `sync_provider` writes playlists, liked tracks and recent plays into
   SQLite; FTS search finds a track by artist token; `stats` counts the plays.
6. **Whole-suite performance**: the scenario above completes in < 5 s wall clock
   (fakes are local; anything slower means accidental O(n²) paging).

## D. Auth flows (`tests/integration/test_auth_flows.py`)

1. Spotify PKCE: URL is built against the fake accounts host, the loopback capture
   receives `code`+`state`, the exchange sends the correct `code_verifier`, and the
   token file is written 0600 with a refresh token.
2. Refresh: a second provider instance past `expires_in` refreshes transparently.
3. Device flow: `authorization_pending` ×N → `slow_down` → success yields a token
   compatible with `ytmusicapi`'s `RefreshingToken` field set.
4. `access_denied` and `expired_token` surface as `AuthError` with distinct messages.

## Rules for resolving disagreements

Follow §8 of the fakes spec. When a test fails because the fake and client disagree,
the deliverable is a verdict backed by a source (Spotify changelog/reference,
ytmusicapi parser source, last.fm docs), recorded in `tests/fakes/CONTRACT-NOTES.md`:
either the fake is wrong (fix fake), the client is wrong (fix client, keep the fake),
or the contract is genuinely ambiguous (support both behind a flag, default to the
documented behaviour).
