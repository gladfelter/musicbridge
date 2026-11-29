# Contract findings: where the fakes and the client disagreed

Written while building the fakes and the integration layer. Each row is a real
disagreement, the evidence used to adjudicate it, and the resolution. This is the
record of "is it the fake, the client, or a genuine ambiguity?".

Legend: **client** = `musicbridge` was wrong and was fixed · **fake** = the fake (or the
spec it implemented) was wrong and was fixed · **ambiguous** = both behaviours exist in
the wild, so the client tolerates both.

| # | Claim under test | Verdict | Evidence |
|---|---|---|---|
| 1 | Playlist contents live at `/playlists/{id}/tracks` | **client** | Spotify Feb-2026 changelog: `GET/POST/DELETE/PUT /playlists/{id}/tracks` **removed**; `/items` added. Client now tries `/items` then falls back to `/tracks` on 404 (grandfathered / extended-quota apps keep the old paths). |
| 2 | Playlist rows are `{track: {...}}` | **ambiguous** | Feb-2026 renames `tracks.tracks.track` → `items.items.item`. Both survive in the wild, so `_item_payload()` reads `item` **or** `track`, and playlist counts come from `items.total` **or** `tracks.total`. |
| 3 | Playlist contents are readable for any visible playlist | **fake** | Feb-2026: "Playlist contents are only returned for playlists the user owns or collaborates on." 2026 developer-forum reports show `GET /playlists/{id}/items` answering **403** for un-owned playlists while `GET /playlists/{id}` still succeeds. Fake now returns 403 on both segments in the modern profile; client maps a contents-403 to an ownership message instead of a generic scope hint. |
| 4 | `POST /users/{user_id}/playlists` creates playlists | **client** | Feb-2026: removed, replaced by `POST /me/playlists`. The client's legacy fallback was deleted. |
| 5 | `POST /playlists/{id}/items` takes bare track ids in `uris` | **client** | The endpoint takes **URIs** (`spotify:track:<id>`, max 100 per request). The old code sent ids, which the fake rejected with `400 Invalid track uri`. Found only because the fake validates like the real API. |
| 6 | `GET /search?limit=25` is fine | **client** | Feb-2026 caps `limit` at 10 (default 5). Client clamps to 10; the fake returns 400 above 10 in the modern profile. |
| 7 | Track objects include `popularity` | **client (tolerance)** | Feb-2026 removed `popularity`, `available_markets`, `linked_from` from tracks; `external_ids` was removed and then **reverted** (March 2026), so ISRC must still be used. Client treats popularity as optional and keeps the ISRC fast path; a `omit_isrc` fake mode proves matching still works without it. |
| 8 | `GET /me` returns `product` | **client (tolerance)** | `product`, `country`, `email`, `followers` removed in Feb-2026. `whoami()` no longer depends on them. |
| 9 | Search titles can be sent verbatim | **client (quality)** | Not a documented break, but searching `"Glass Corridor (Remastered 2019)"` misses the base track on stricter catalogs. Both providers now query `clean_title()` first and keep the raw title as a fallback. |
| 10 | `ytmusicapi.YTMusic` is constructed with `token=` | **client** | Real signature is `YTMusic(auth=…)`; `token=` raises `TypeError`. Caught by a unit test that builds the client (no network needed). Also: pass the token **path**, not the dict, so `RefreshingToken._local_cache` persists refreshed access tokens. |
| 11 | The stored `oauth.json` only needs `expires_in` | **client** | `ytmusicapi`'s `Token` members are `scope, token_type, access_token, refresh_token, expires_at, expires_in`, and `RefreshingToken` treats a missing `expires_at` (default 0) as "always stale". The token writer now persists `expires_at`. |
| 12 | Playlist items may carry `artists: null` or `artist: "<string>"` | **fake (spec error)** | `ytmusicapi/parsers/songs.py::parse_song_artists` always returns a list (`[]` when the flex column is absent); a string `artist` key appears only in `get_library_artists()` output and in album/playlist *search* results, neither of which the client consumes for tracks. Fake now emits `artists: []`; the client keeps its defensive handling anyway. |
| 13 | last.fm failures can be cached | **client** | A 429/network failure was cached as "no similar tracks", poisoning the rest of the run. Failures are no longer cached. |

## Genuine ambiguities and how the client handles them

1. **Two Spotify API vintages coexist.** A build must work for a new dev-mode app and a
   grandfathered extended-quota one. Resolution: probe modern endpoints first, fall back
   on 404/403-shaped failures, and parse both payload generations. The fake models both
   with one `profile=` switch.
2. **What a 403 on playlist contents means.** It can be ownership (2026 rule) or a
   missing `playlist-read-*` scope. The client's message names both possibilities
   because the API does not distinguish them.
3. **Whether `/playlists/{id}/items` 404s or 403s for un-owned playlists.** Documented
   behaviour is "metadata only"; community reports say 403. The client treats 403 as
   ownership, 404 as "try the legacy segment", and a 200-with-zero-items playlist as
   empty (and the transfer layer refuses to write an empty playlist).
