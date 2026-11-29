# Requirements spec: backend fakes for integration tests

Status: implementation brief for `tests/fakes/`
Owner of this file: parent agent. Implementer: subagent, restricted to `tests/fakes/**`.
Authoritative for: every HTTP/shape assumption the `musicbridge` client makes.

---

## 1. Why these fakes exist and where the seam belongs

`musicbridge` talks to four external surfaces. Each is faked at the seam the client
actually depends on:

| Surface | Fake at | Rationale |
|---|---|---|
| Spotify Web API + Accounts service | **HTTP/JSON level**, served on a real loopback port | The client owns this contract: paths, query params, paging, error codes. Every bug here is our bug. |
| YouTube Music | **`ytmusicapi.YTMusic` method level** (a duck-typed stand-in object) | `ytmusicapi` owns the wire protocol (protobuf-ish internal browse payloads). Faking protobuf requests buys nothing; what the client depends on is ytmusicapi's *documented return shapes*, which are stable and reproduced below from its parser source. |
| last.fm | **HTTP/JSON level** | Small documented surface, client owns parsing. |
| Google OAuth device flow | **HTTP/JSON level** | The client implements RFC 8628 and the token polling state machine itself. |

Non-goals: real network calls, audio, playback, images, rate-limit mathematics,
Spotify's `market` resolution logic, protobuf, HTTPS.

Fixtures must be **deterministic**: no wall-clock-derived data, no randomness, no
ordering that depends on dict iteration of unsorted input.

---

## 2. Spotify: the contract changed in 2026 (this is the important part)

The client targets apps created **after 2026-02-11**, i.e. the post-migration
contract. Source: Spotify's February 2026 changelog + migration guide, and the
March 2026 revert.

### 2.1 "Modern" profile (default) — required changes vs the 2014-era API

| Area | Modern (2026, dev-mode app) | Legacy (grandfathered app) |
|---|---|---|
| Playlist items read | `GET /playlists/{id}/items` | `GET /playlists/{id}/tracks` |
| Playlist items write | `POST /playlists/{id}/items` | `POST /playlists/{id}/tracks` |
| Paging row key | `{added_at, added_by, is_local, item: {...}}` | `{added_at, added_by, is_local, track: {...}}` |
| Playlist object | `items: {total,...}` and `items.items[].item` | `tracks: {total,...}` and `tracks.items[].track` |
| Playlist contents for un-owned playlists | **absent** (`items` omitted; metadata only) | present |
| `GET /me/playlists` count | `items.total` | `tracks.total` |
| Track object | no `popularity`, no `available_markets`, no `linked_from`; `external_ids.isrc` **present** (reverted Mar 2026) | includes `popularity` |
| `GET /search` | `limit` max **10**, default 5; `limit>10` → **400** | max 50 |
| `POST /users/{user_id}/playlists` | **404** (removed) — use `POST /me/playlists` | allowed |
| `GET /me` | no `product`, `country`, `email`, `followers`, `explicit_content` | includes them |
| `GET /me/tracks`, `GET /me/playlists`, `GET /playlists/{id}`, `GET /me/player/recently-played`, `GET /me/top/{type}` | still available | available |

The fake must implement **both** profiles, selectable at construction
(`profile="modern"` default, `profile="legacy"`), because the client must work for a
grandfathered app too. A profile switch must change paths, row keys, playlist keys,
field presence and search limits together — never half of them.

### 2.2 Endpoints to implement

All paths under a configurable prefix (`/v1`). Auth: `Authorization: Bearer <token>`,
else `401 {"error": {"status": 401, "message": "The access token expired"}}`.

| Method + path | Behaviour |
|---|---|
| `POST /api/token` (accounts host) | see §2.5 |
| `GET /v1/me` | `{id, display_name, type:"user", uri, external_urls:{spotify}, images:[]}` (+ modern: no `product`) |
| `GET /v1/me/playlists` | paging of playlist objects, `limit` default 20 max 50, `offset`, `next` absolute URL or null |
| `GET /v1/playlists/{id}` | playlist object; 404 `{"error":{"status":404,"message":"Resource not found"}}` |
| `GET /v1/playlists/{id}/items` (modern) or `/tracks` (legacy) | paging of item rows, `limit` default 100 max 100 |
| `POST /v1/me/playlists` | body `{name, description?, public?, collaborative?}` → 201 playlist object with `snapshot_id`, `items.total=0` |
| `POST /v1/playlists/{id}/items` (modern) or `/tracks` (legacy) | body `{uris:[...], position?}`, **max 100 uris per request**, `>100` → `400`; returns `202 {"snapshot_id": "..."}` |
| `GET /v1/search` | `q`, `type=track`, `limit`, `offset` → `{"tracks": {paging of track objects}}`; empty `q` → `400`; modern `limit>10` → 400 |
| `GET /v1/me/tracks` | paging of `{added_at, track: {...}}` |
| `GET /v1/me/player/recently-played` | `{items:[{track:{...}, played_at:"2026-01-02T03:04:05.000Z", context:null}], next, cursors}`; `limit` max 50 |
| `GET /v1/me/top/tracks` | paging of track objects, `time_range` in `short_term|medium_term|long_term` else 400 |
| `POST /v1/users/{id}/playlists` | modern → 404; legacy → works |
| anything else | `404 {"error":{"status":404,"message":"Resource not found"}}` |

Track object (both profiles unless noted):

```json
{
  "album": {"album_type": "album", "total_tracks": 9, "external_urls": {"spotify": "..."},
            "href": "...", "id": "alb1", "images": [], "name": "Slow Transit",
            "release_date": "2019-01-01", "release_date_precision": "day", "type": "album",
            "uri": "spotify:album:alb1", "artists": [{"id": "art1", "name": "Marlowe Vane", "type": "artist", "uri": "spotify:artist:art1"}]},
  "artists": [{"external_urls": {"spotify": "..."}, "href": "...", "id": "art1", "name": "Marlowe Vane", "type": "artist", "uri": "spotify:artist:art1"}],
  "disc_number": 1, "duration_ms": 244000, "explicit": false,
  "external_ids": {"isrc": "DEMO00000001"},
  "external_urls": {"spotify": "https://open.spotify.com/track/trk1"},
  "href": "https://api.spotify.com/v1/tracks/trk1", "id": "trk1",
  "is_playable": true, "name": "Copper Lantern", "preview_url": null,
  "track_number": 1, "type": "track", "uri": "spotify:track:trk1", "is_local": false
}
```

Legacy-only additions: `popularity` (0-100), `available_markets`, `linked_from`.
The fake must be able to **omit** `external_ids` too (flag `omit_isrc`) to model the
window where Spotify removed it — the client must still match, just less confidently.

Playlist item row edge cases the fake must support:

- `item: null` (track unavailable in market / removed) — legacy: `track: null`
- `is_local: true` with `item: {id: null, name: "Local File.flac", type: "track", is_local: true, ...}`
  and, in legacy, `track` present with `id: null`
- `item.type: "episode"` rows inside a music playlist
- a playlist where `items` is absent entirely (modern, not owned by the user)
- playlist `name: ""` and `name: null`

### 2.3 Paging

Exact shape, always:

```json
{"href": "...?offset=100&limit=100", "items": [...], "limit": 100, "next": "http://127.0.0.1:PORT/v1/playlists/p1/items?offset=200&limit=100", "offset": 100, "previous": "...", "total": 250}
```

`next` must be an absolute URL using the **request's Host header** (so the client can
follow it without knowing the base) and `null` on the last page. `limit` above the
endpoint maximum must be clamped, not rejected, except for `/search` (modern → 400).

### 2.4 Mutations and state

State is per-fake-instance, thread-safe (one lock around mutation), and observable:

- `create_playlist` appends to `/me/playlists`, assigns deterministic ids
  (`fakepl1`, `fakepl2`, …), sets `items.total == 0`, `snapshot_id` incrementing.
- `add_items` appends `uris` in order; each uri `spotify:track:<id>` resolves against
  the fake catalog; unknown id → 400. Support `position` insertion. Increment
  `snapshot_id` and `items.total`.
- Reading back a created playlist must return exactly the order that was POSTed —
  this is what the transfer order test asserts.
- `uris` longer than 100 → 400 with `{"error": {"status": 400, "message": "Invalid limit"}}`.

### 2.5 Spotify Accounts service (token endpoint)

`POST /api/token`, `application/x-www-form-urlencoded`:

| grant_type | Requirements | Response |
|---|---|---|
| `authorization_code` | `code`, `code_verifier` whose S256 matches the challenge registered for that code, `client_id`, `redirect_uri` exact match, code single-use | `{access_token, token_type:"Bearer", scope, expires_in: 3600, refresh_token}` |
| `refresh_token` | valid refresh token | new `access_token`, `expires_in: 3600`; optionally rotate `refresh_token` (flag) |
| anything else | — | `400 {"error":"unsupported_grant_type","error_description":"..."}` |

Failure cases that must be reachable: `400 invalid_grant` (bad/expired/reused code,
verifier mismatch, redirect mismatch), `400 invalid_client`, `401` with no
`WWW-Authenticate`, and a `500` for retry testing. Access tokens issued must be
accepted by the API fake and must expire (fake clock: `expires_in` configurable,
default 3600; a per-token `expired` flag lets a test force a 401 and check the client
refreshes exactly once).

`/api/token` is called with the **same httpx client** as the API in the client code, so
the fake can host both API and accounts on one port: serve `/v1/*` and `/api/token`
from one server.

### 2.6 Fault injection

Instance-level knobs, no file/env hacks:

```python
fake.inject(path_prefix="/v1/playlists", status=429, headers={"Retry-After": "0"}, times=2)
fake.inject(path_prefix="/v1/search", status=500, times=1)
fake.inject(path_prefix="/v1/me/playlists", body=b"{not json", times=1)   # malformed JSON
fake.inject(path_prefix="/v1/tracks", delay=0.05)                          # latency
fake.fail_next(count=1)                                                    # convenience
```

`Retry-After: 0` is required so the client's retry path is testable in milliseconds.
Faults apply in order per matching prefix and decrement `times`.

### 2.7 Seed data

Reuse the same fictional catalog as `src/musicbridge/data/demo_catalog.json` (titles,
artists, albums, durations, ISRCs, tags, popularity) so cross-fake scenarios line up,
but expose it in Spotify shape: deterministic ids (`trk-<isrc>`, `art-<slug>`,
`alb-<slug>`), and the platform variants from `spotify_variant` (e.g.
`Glass Corridor (Remastered 2019)`). The fake must support:

- `sparse_catalog=True` — drop a named subset (`Salt Window`, `Quiet Machinery`) so
  transfers have a genuine unmatched case
- playlists: one owned 4-track playlist, one 250-track playlist (paging), one
  un-owned playlist (modern: no items), one with a deleted/local/episode row
- `/me/tracks` with 120 saved tracks
- `recently-played` with 50 items, descending timestamps

Catalog of 28 tracks + generated filler for the 250-track playlist is fine; filler
must be deterministic and generated from the catalog, not random.

---

## 3. YouTube Music fake (method level)

Duck-type an object exposing the `YTMusic` methods the client calls. It must **raise
`ytmusicapi.exceptions.YTMusicUserError`** for the same conditions ytmusicapi does, and
must require auth for the same methods (client calls `is_authenticated()` first, but
the fake should still raise if used unauthenticated).

### 3.1 Methods, return shapes (verbatim from ytmusicapi parsers)

`get_account_info()` →
`{"accountName": "Demo User", "channelHandle": "@demouser", "accountPhotoUrl": "https://yt3.ggpht.com/x"}`

`get_library_playlists(limit=None)` → list, `count` is a **string**:

```json
[{"playlistId": "PLdemo1", "title": "Shoegaze Starter", "thumbnails": [], "count": "4", "owned": true}]
```

`get_playlist(playlistId, limit=None)` → playlist dict. Keys: `id, title, owned,
privacy, description, views, duration, duration_seconds, trackCount, tracks,
thumbnails, related, year` and `author {name, id}` for non-owned playlists.
`limit` truncates `tracks`; `trackCount` stays the full count.

Playlist item (song) dict — the client parses these keys:

```json
{
  "videoId": "ytCopper", "title": "Copper Lantern",
  "artists": [{"name": "Marlowe Vane", "id": "UCmarlowe"}],
  "album": {"name": "Slow Transit", "id": "MPREb1"},
  "likeStatus": "INDIFFERENT", "thumbnails": [], "isAvailable": true,
  "isExplicit": false, "videoType": "MUSIC_VIDEO_TYPE_ATV", "views": null,
  "communityVoteStatus": null, "duration": "4:04", "duration_seconds": 244,
  "setVideoId": "set1"
}
```

Required varations the fake must produce somewhere:

- `videoId: null` with `isAvailable: false` (greyed-out region-locked track)
- `artists: null` (no artist parsed) and `artists` as a single string
  (`"artist": "Marlowe Vane"` in some payloads) — the client accepts both
- `album: null`
- `duration_seconds` absent (client must tolerate `duration` only)
- `videoType`: `MUSIC_VIDEO_TYPE_ATV`, `MUSIC_VIDEO_TYPE_OMV`,
  `MUSIC_VIDEO_TYPE_UGC`, `MUSIC_VIDEO_TYPE_PODCAST_EPISODE`,
  `MUSIC_VIDEO_TYPE_PRIVATELY_OWNED_TRACK` (upload)
- a row whose `title` is `"Song deleted"` is **never** returned by ytmusicapi
  (parsers drop it) — so the fake must not produce it; instead the playlist must be
  short by one to model it

`get_liked_songs(limit=100)` → **playlist dict** (same shape as `get_playlist("LM")`),
with `id: "LM"`, `title: "Liked Songs"`, `tracks: [...]`.

`get_history()` → list of song dicts, each with extra `played` and `feedbackToken`:

```json
[{"videoId": "ytCopper", "title": "Copper Lantern", "artists": [...], "played": "Today", "feedbackToken": "..."},
 {"videoId": "ytUndertow", "title": "Undertow Cathedral", "played": "Yesterday", "artists": [...]},
 {"videoId": "ytSodium", "title": "Sodium Lights", "played": "3 days ago", "artists": [...]},
 {"videoId": "ytCargo", "title": "Night Cargo", "played": "Jun 3, 2025", "artists": [...]}]
```

`get_watch_playlist(videoId, limit=25, radio=True)` →
`{"tracks": [song dicts, first one is the seed], "lyrics": null, "playlistId": "RDAMVM..."}`.
Related tracks must be *similar by tag* using the demo catalog's `tags`, so discovery
tests are meaningful. Include one `MUSIC_VIDEO_TYPE_UGC` and one podcast row that the
client is expected to filter out, and one row with the same `videoId` as the seed.

`search(query, filter=None, limit=20, ignore_spelling=False)` → list of
`{videoId, title, artists, album, duration, duration_seconds, resultType: "song", videoType, category: "Songs"}`.
Search must be a real (simple) matcher over title+artist so that fuzzy client queries
find near-matches, including the `spotify_variant`/`ytmusic_variant` titles.

`create_playlist(title, description, privacy_status="PRIVATE", video_ids=None, source_playlist=None)` → `"PLdemoN"` (str).
Raises `YTMusicUserError` if `"<"` or `">"` in title. Records the playlist (with the
given `privacy_status` and `video_ids` order) so `get_library_playlists` and
`get_playlist` return it afterwards.

`add_playlist_items(playlistId, videoIds=None, source_playlist=None, duplicates=False)` →
`{"status": "STATUS_SUCCEEDED"}`; appends in order; unknown playlist → raise
`YTMusicServerError`; unknown videoId → raise `YTMusicUserError`.

`get_library_songs`, `get_library_artists`, `rate_song`, anything else → `NotImplementedError`
(the client must not call them; a test asserts it).

### 3.2 Auth states

Constructor flags: `authenticated=True` (default). When `False`, every
auth-requiring method raises `YTMusicUserError("Please provide authentication before using this function")`.
Provide a flag `raise_on_account_info=True` to simulate a stale token
(`UnauthorizedOAuthClient`) for the client's error-message path.

---

## 4. last.fm fake (HTTP)

Base path `/2.0/`, `format=json`, `api_key` required (`invalid key` → error 10).

`method=track.getSimilar` →
```json
{"similartracks": {"track": [{"name": "Glass Corridor", "match": "0.98",
   "artist": {"name": "Marlowe Vane", "mbid": ""}, "url": "https://last.fm/...", "duration": 271}], "@attr": {"artist": "Marlowe Vane"}}}
```
`method=track.getInfo` → `{"track": {"name": "...", "playcount": "1234567", "listeners": "98765", "artist": {"name": "..."}}}`
Unknown track → `{"error": 6, "message": "The track not found", "links": []}` with HTTP 200.
Invalid key → `{"error": 10, "message": "Invalid API key"}` HTTP 403.
Rate limited → `{"error": 29, "message": "Rate limit exceeded"}` HTTP 429.
`autocorrect=1` may return a different artist/title — model it for one fixture.

Must support an `available=False` mode (client treats last.fm as optional) and a
`disable_after=n` mode that starts returning 403 after n calls (client must degrade,
not crash).

---

## 5. Google OAuth device-flow fake (HTTP)

- `POST /device/code` (`client_id`, `scope`) → 200
  `{"device_code": "dev-1", "user_code": "ABCD-EFGH", "verification_url": "https://www.google.com/device", "expires_in": 1800, "interval": 1}`
  Unknown/malformed `client_id` → `400 {"error": "invalid_client"}`.
- `POST /token` with `grant_type=urn:ietf:params:oauth:grant-type:device_code`:
  scripted progression per device code: N × `{"error":"authorization_pending"}` (400),
  optionally one `{"error":"slow_down"}`, then
  `{"access_token": "...", "refresh_token": "...", "expires_in": 3599, "scope": "https://www.googleapis.com/auth/youtube", "token_type": "Bearer"}`.
  Terminal failures: `{"error":"access_denied"}`, `{"error":"expired_token"}`.
  Wrong `client_secret` → 401 `{"error": "invalid_client"}`.
- `grant_type=refresh_token` with a valid refresh token → new access token.
- Progression must be controllable before the flow starts:
  `fake.script(pending=2, slow_down=1, outcome="success"|"access_denied"|"expired_token")`.

---

## 6. Server harness requirements

`tests/fakes/server.py` must provide:

- `FakeServer(handlers)` context manager: `ThreadingHTTPServer` bound to
  `127.0.0.1:0` (ephemeral), `daemon_threads=True`, serving the fake, exposing
  `.base_url`, `.port`, `.requests` (list of `{method, path, query, headers, body}`),
  and `.close()`.
- Startup under 100 ms; a 200-request integration scenario under 2 s on a laptop.
- Byte-exact JSON (no HTML error pages), `Content-Type: application/json`,
  `Connection: close` where needed.
- Request logging that includes parsed JSON bodies, so tests can assert
  "the client POSTed 100 uris, then 100, then 50" and
  "search was called with limit<=10".
- Must tolerate keep-alive and concurrent requests (the client uses one
  `httpx.Client`; some tests will use a thread pool).
- No dependency outside the Python standard library plus `httpx` (already a
  dependency) and `pytest`.

Wire-up helper so the client can be pointed at the fakes without code changes:

```python
with fake_env(spotify=fake, lastfm=lf, google=g) as env:
    assert env["MUSICBRIDGE_SPOTIFY_API_BASE"] == f"{fake.base_url}/v1"
```

Exact env var names (parent will implement the client side):

```
MUSICBRIDGE_SPOTIFY_API_BASE      default https://api.spotify.com/v1
MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE default https://accounts.spotify.com
MUSICBRIDGE_LASTFM_BASE           default https://ws.audioscrobbler.com/2.0/
MUSICBRIDGE_GOOGLE_DEVICE_URL     default https://oauth2.googleapis.com/device/code
MUSICBRIDGE_GOOGLE_TOKEN_URL      default https://oauth2.googleapis.com/token
```

---

## 7. Acceptance criteria

The subagent's work is accepted when:

1. `tests/fakes/` contains `spotify_fake.py`, `ytmusic_fake.py`, `lastfm_fake.py`,
   `google_oauth_fake.py`, `server.py`, `__init__.py`, and fixture data in
   `tests/fakes/data/`.
2. `pytest tests/fakes/` passes with self-check tests that verify the fake against
   this spec **without importing `musicbridge` providers** (i.e. the fake is tested
   against HTTP/shape expectations, not against the client it must catch).
3. Both Spotify profiles work with a single switch, including search limit rules and
   playlist key renames.
4. Fault injection, request log, paging beyond 250 items, 150-uri append chunking,
   and the edge-case rows (`null` item, local file, episode, unavailable, missing
   items, `artists: null`) all have a self-check test.
5. `python -c "import tests.fakes"` and `pytest tests/fakes -q` run in under 5 s.
6. No edits outside `tests/fakes/**`. No new third-party dependencies. No network.
7. Style: type hints on public functions, docstrings that state which contract
   version they model, no global mutable state (all state per instance).

## 8. Ambiguity policy (read this before "fixing" the client's assumptions)

If a fake and the client disagree, the client is not automatically wrong and neither
is the fake. Do **not** silently bend the fake to match the client. Instead:

1. Find the authoritative source (Spotify changelog/reference, ytmusicapi parser
   source in `.venv/.../ytmusicapi/parsers/`, last.fm API docs).
2. If the fake is wrong, fix the fake and note the source in the docstring.
3. If the client is wrong, leave the fake alone, record the discrepancy in
   `tests/fakes/CONTRACT-NOTES.md` (one bullet: claim, evidence, verdict), and let the
   parent fix the client.
4. If the contract is genuinely ambiguous (undocumented, or differs by app age/region),
   implement **both** behaviours behind a flag, default to the documented one, and
   document the ambiguity in `CONTRACT-NOTES.md`.

`CONTRACT-NOTES.md` is part of the deliverable: every deliberate deviation from the
client's expectations gets an entry with its evidence link or source path.
