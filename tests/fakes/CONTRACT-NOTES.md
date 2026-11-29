# CONTRACT-NOTES — `tests/fakes/`

Every deliberate deviation from `specs/backend-fakes.md`, every ambiguity I had to
resolve, and every place the client and the fake disagreed. Per spec §8 the
authoritative source decides; the client is not assumed correct, and the fakes were
not bent to match it.

Format: **claim → evidence → verdict**.

---

## 1. Spotify

### 1.1 Contents of a playlist you do not own are `403`, not `200` (spec gap fixed)

* **Claim (spec §2.1/§2.2):** un-owned playlists simply omit `items` from the
  playlist object; the contents endpoint was unspecified.
* **Evidence:** February 2026 Spotify changelog / migration guide ("playlist contents
  (`items`) are only returned for playlists the user owns or collaborates on") plus
  2026 developer-forum reports that `GET /playlists/{id}/items` — and the legacy
  `/tracks` path — answer **403 Forbidden** for playlists the caller only follows,
  even when the metadata request succeeds. Legacy (grandfathered) apps are exempt.
* **Verdict:** fake is spec-plus-evidence. In `profile="modern"`,
  `contents_visible=False` → `403 {"error": {"status": 403, "message": ...}}` from
  **both** the modern `items` and the legacy `tracks` segment (so a client that still
  probes `/tracks` gets an honest 403 rather than a misleading 404). Playlist
  *metadata* stays `200` with `items` omitted. `profile="legacy"` keeps `200` with
  rows. Test: `test_unowned_playlist_contents_are_403_in_modern_and_readable_in_legacy`.
* Implemented in `SpotifyFake._require_contents_access()`.

### 1.2 Simplified playlist objects in `/me/playlists`

* **Claim (spec §2.1):** `/me/playlists` exposes the count as `items.total`.
* **Evidence:** the Web API's "simplified playlist object" carries the count object
  with `href` and `total` only — no embedded rows.
* **Verdict:** the fake emits `{"href": ..., "total": N}` for `/me/playlists` and the
  full embedded first page (`limit` 100) for `GET /playlists/{id}` on playlists whose
  contents are visible. Test: `test_me_playlists_paging_reports_counts_only`.

### 1.3 `linked_from` is per-track, not global (spec §2.2 read narrowly)

* **Claim:** "Legacy-only additions: `popularity` (0-100), `available_markets`,
  `linked_from`".
* **Evidence:** the reference marks `linked_from` as present **only** for relinked
  tracks (a track that replaced another id); it is absent otherwise.
* **Verdict:** legacy tracks always carry `popularity` + `available_markets`;
  `linked_from` is attached only to the one relinked fixture
  (`Glass Corridor (Remastered 2019)`, id `trk-DEMO00000002`). Test:
  `test_legacy_track_adds_popularity_and_relink_fields`.

### 1.4 Which URLs are absolute (spec §2.2 vs §2.3)

* **Claim:** `next`/`previous` must be absolute using the request's `Host` header.
* **Evidence:** that is the only URL the client dereferences; object `href`s are
  informational.
* **Verdict:** paging URLs are built from the request `Host` (falling back to the
  bound loopback port); object `href`/`external_urls` keep the canonical
  `https://api.spotify.com/v1/...` / `https://open.spotify.com/...` values, so the
  payloads stay byte-stable regardless of the ephemeral port. Query order is
  `?offset=..&limit=..`, matching the spec example.

### 1.5 Token acceptance, expiry and the "issued token" rule

* **Claim (spec §2.5):** tokens issued by the fake must be accepted by the API side;
  a per-token `expired` flag must force a 401.
* **Verdict:** `issue_access_token()`, `issue_refresh_token()`, `expire_token()`,
  `revoke_token()`, `revoke_refresh_token()` are the test knobs. By default any
  non-empty `Bearer` value is accepted (`require_known_tokens=False`) so a client
  fixture can hard-code a token; tokens the fake knows about honour
  `expired`/`revoked`. `require_known_tokens=True` opts into strict mode.
  `refresh_calls` counts served `grant_type=refresh_token` requests, which is what a
  "refreshes exactly once" assertion needs.

### 1.6 Other choices inside the spec's latitude

* **Seed ids** are readable (`pl-owned`, `pl-long`, `pl-unowned`, `pl-edges`,
  `pl-empty-name`, `pl-null-name`); only *created* playlists get `fakepl1`, `fakepl2`,
  … as §2.4 requires.
* **The 250-track playlist is listed in `/me/playlists`** (the task brief called it
  "hidden"; spec §2.7 lists it among the user's playlists). It is reachable both by
  id and through the library listing.
* **Writes to a playlist you do not own** answer `403`
  (`"You cannot modify this playlist"`) — not specified, but consistent with §1.1.
* **Search** accepts `type=track` or an absent `type`; any other type is `400`
  (`Invalid type`). The matcher strips Spotify field filters (`track:"…" artist:"…"`)
  and requires every query token to appear in the track's title/artists/album/variant
  titles/tags — deterministic, and it finds the `spotify_variant` renames.
* **`GET /v1/tracks/{id}`** exists (real endpoint) so the spec's
  `inject(path_prefix="/v1/tracks", delay=…)` example matches something.
* **Snapshot ids** are `snapshot-<n>` (per playlist, incrementing), not the opaque
  base64 blobs the real API uses; only monotonicity is observable.
* **`/api/token` client validation** is opt-in (`client_ids={...}`), because a strict
  default would reject the arbitrary client ids used in fixtures.
* **`/api/token` 500 / 401-without-`WWW-Authenticate`** are reachable through
  `inject(path_prefix="/api/token", status=…)` rather than dedicated methods.

---

## 2. YouTube Music

### 2.1 `artists` is always a list — spec §3.1 was wrong (corrected)

* **Claim (spec §3.1):** playlist items may carry `artists: null` or a single
  `"artist": "<string>"`.
* **Evidence:** `ytmusicapi/parsers/songs.py::parse_song_artists()` returns
  `parse_artists_runs(...)`, which always builds a list of `{"name","id"}` dicts, and
  `[]` when the flex column is missing. String-typed `artist` keys only appear in
  `parsers/library.py` (`get_library_artists()`, never called by musicbridge) and in
  `parsers/search.py` for album/playlist/podcast/profile **search result types**, not
  songs.
* **Verdict:** the fake emits `artists: []` for the "artist column missing" fixture
  and never emits `null` or a string. The string-artist row was removed. All other
  edge rows stand (`videoId: null` + `isAvailable: false`, `album: null`, missing
  `duration_seconds`, OMV/UGC/upload/podcast `videoType`s, deleted row). Test:
  `test_song_rows_never_carry_null_or_string_artists`.

### 2.2 `UnauthorizedOAuthClient` lives in `ytmusicapi.auth.oauth.exceptions`

* **Claim (spec §3.2):** raise `UnauthorizedOAuthClient`.
* **Evidence:** `ytmusicapi/exceptions.py` only defines `YTMusicError`,
  `YTMusicUserError`, `YTMusicServerError`, `YTMusicGatedError`;
  `UnauthorizedOAuthClient` is defined in `ytmusicapi/auth/oauth/exceptions.py` and
  raised by `OAuthCredentials._send_request()` on a 401 `unauthorized_client`.
* **Verdict:** imported from `ytmusicapi.auth.oauth.exceptions`; raised by
  `get_account_info()` when `raise_on_account_info=True`.

### 2.3 Signatures follow the installed ytmusicapi (1.12.4), not the spec sketch

* `get_library_playlists(limit=25)` (spec wrote `limit=None`) — `None` still means
  "all", so the difference is invisible for the seed library.
* `get_playlist(playlistId, limit=100, related=False, suggestions_limit=0)` (spec
  wrote `limit=None`); the client passes `limit=None`, which returns everything.
* `search(query, filter=None, scope=None, limit=20, ignore_spelling=False)` and
  `get_watch_playlist(videoId=None, playlistId=None, limit=25, radio=False,
  shuffle=False)` — the real methods have extra parameters, so the fake accepts them
  and ignores the ones it does not model (`scope`, `shuffle`).

### 2.4 `add_playlist_items` returns a superset of the spec's body

* **Claim (spec §3.1):** → `{"status": "STATUS_SUCCEEDED"}`.
* **Evidence:** `mixins/playlists.py::add_playlist_items` returns
  `{"status": ..., "playlistEditResults": [...]}` on success.
* **Verdict:** the fake returns both keys (`status` plus one
  `playlistEditVideoAddedResultData` per added video), so a `status`-only assertion
  passes and the shape stays faithful.

### 2.5 Deterministic ids

* Track video ids are `yt-<title-slug>` (e.g. `yt-copper-lantern`), not the
  illustrative `ytCopper` of §3.1; artist ids are `UC<slug>`, album ids
  `MPREb-<slug>`. The 250-track playlist (`PLdemo3`) exposes
  `yt-<slug>-<n>` aliases so 250 **distinct** video ids exist, which is what the
  100-item write-chunk self-check needs (ytmusicapi rejects duplicate `videoIds` in
  one call). Seed playlists are `PLdemo1` (Shoegaze Starter), `PLdemo2` (Edge Cases),
  `PLdemo3` (Long Haul, 250 tracks), `PLdemo4` (Someone Else's Mix, not owned);
  created playlists continue at `PLdemo5`.

### 2.6 Radio noise placement

`get_watch_playlist()` returns the seed first, then (in this order) a row repeating
the seed's `videoId`, one `MUSIC_VIDEO_TYPE_UGC` row and one
`MUSIC_VIDEO_TYPE_PODCAST_EPISODE` row — all before the genuinely tag-related
tracks. The related tail is sorted by shared-tag count, then catalog order, so
discovery tests are meaningful and stable.

---

## 3. last.fm

* **Error codes are integers and carry the documented HTTP status.** Unknown track →
  `200 {"error": 6, ...}` (last.fm answers 200 for "not found"); missing/wrong
  `api_key` → `403 {"error": 10}`; rate limited → `429 {"error": 29}`;
  `available=False` → `503 {"error": 16, "message": "The service is temporarily
  unavailable"}`; unknown method → `400 {"error": 3}`; `format` other than `json` →
  `400 {"error": 5}`; wrong path → `404 {"error": 2}`.
  `src/musicbridge/similarity.py::_call()` disables itself on 401/403 and returns
  `None` on every `error` payload, so both degrade paths are reachable.
* **`autocorrect=1`** fixes one fixture: `Marolwe Vane / Copper Lantern` →
  `Marlowe Vane / Copper Lantern`. Without `autocorrect=1` the same query is
  `error 6`.
* **`rate_limit(times=n)`** is a convenience over `inject()`; it applies to the next
  `n` calls of any last.fm method (the harness `method=` filter matches the HTTP
  verb, not the last.fm `method` parameter).
* **`disable_after=n`** keeps answering real data for `n` calls and then `403`
  `error 10` forever, modelling a key that gets suspended mid-run.

---

## 4. Google OAuth device flow

* Poll failures are `400` with a bare `{"error": "<code>"}` body (RFC 8628 §3.4/§3.5).
  An unknown `device_code` answers `expired_token`; a wrong `client_secret` **or**
  client id at `/token` answers `401 {"error": "invalid_client"}`; an unknown
  `client_id` at `/device/code` answers `400 {"error": "invalid_client"}`.
* `script(pending=…, slow_down=…, outcome=…)` applies to device codes issued **after**
  the call (spec: "controllable before the flow starts"). The default script is
  `pending=1, slow_down=0, outcome="success"`, i.e. one `authorization_pending` poll
  like the real service.
* `grant_type=refresh_token` returns a new `access_token` and **omits**
  `refresh_token` (Google behaviour; the client keeps the old one).
* User codes walk the alphabet deterministically (`ABCD-EFGH`, `IJKL-MNOP`, …).

---

## 5. Harness

* `FakeServer(fake)` takes a **fake object** (spec §6 wrote `FakeServer(handlers)`):
  one object owns the routing, the request log and the fault queue; the server owns
  only transport. `/v1/*` and `/api/token` are therefore served by one port/instance.
* `request["query"]` is a flat `dict[str, str]` (last value wins) and bodies are
  exposed as `body` (bytes), `json` (parsed when `Content-Type: application/json`)
  and `form` (parsed when form-encoded) — enough to assert "POSTed 100, then 100,
  then 50" and "search limit ≤ 10".
* `disable_nagle_algorithm = True` and `serve_forever(poll_interval=0.01)`:
  without them every loopback request paid the 40 ms delayed-ACK penalty and every
  server shutdown waited 0.5 s, which alone blew the §6/§7 performance budgets.
* `fake_env(spotify=…, lastfm=…, google=…)` starts servers for fakes that are not
  already served, yields the five §6 variables, applies them through `monkeypatch`
  when given, and closes only the servers it started.
* `tests/fakes/data/demo_catalog.json` is a **snapshot** of
  `src/musicbridge/data/demo_catalog.json` (the fakes must not import project code).
  `test_fixtures.py::test_snapshot_matches_the_project_catalog` fails loudly if the
  two drift, so re-copy the file after editing the catalog.

---

## 6. Client observations (for the parent; the fakes were not changed)

Everything below was true of `src/musicbridge` at the time of writing. It was being
edited concurrently, so re-check before acting.

* `providers/spotify.py::_playlist_rows` tries `items` and falls back to `tracks` on
  404 — correct against both profiles, and the 403 branch now matches §1.1.
* `providers/spotify.py::search` calls `/search` with `limit=8`, inside the modern
  cap of 10. No change needed; the fake rejects `>10` on purpose so a regression to
  `limit=50` fails loudly.
* `auth/__init__.py` and `providers/spotify.py` now resolve endpoints through
  `config.spotify_api_base()/spotify_accounts_base()/google_device_url()/
  google_token_url()/lastfm_base()`, so the §6 env vars take effect. Earlier in this
  task they were hard-coded module constants; that has been fixed by the client owner.
* `providers/ytmusic.py::_played_at` accepts the human `played` labels verbatim
  (`"Today"`, `"Yesterday"`, `"3 days ago"`, `"Jun 3, 2025"`) — covered by the
  fake's history fixture.
* `providers/ytmusic.py::_artists` still tolerates `None`/string `artists`. That is
  harmless defensive code (the fake no longer produces those shapes) and is covered
  by `tests/test_ytmusic_client.py`, per the parent's instruction.

---

## 7. Test map (spec §7.4)

| Requirement | Test |
|---|---|
| Fault injection (429 + `Retry-After: 0`, 500, malformed JSON, delay) | `test_spotify_fake.py::test_rate_limit_fault_with_retry_after_then_success`, `test_malformed_json_and_latency_faults`, `test_server.py::test_faults_apply_in_order_and_decrement_times` |
| Request log | `test_spotify_fake.py::test_request_log_records_paths_queries_and_bodies`, `test_server.py::test_request_log_captures_json_and_form_bodies` |
| Paging beyond 250 items | `test_spotify_fake.py::test_paging_math_and_absolute_next_urls`, `test_ytmusic_fake.py::test_get_playlist_limit_truncates_tracks_but_not_track_count` |
| 150-uri append chunking | `test_spotify_fake.py::test_create_playlist_then_chunked_append_preserves_order`, `test_ytmusic_fake.py::test_hundred_item_chunking_round_trip` |
| Edge rows (`null` item, local file, episode, unowned/403, `artists: []`) | `test_spotify_fake.py::test_edge_rows_null_local_and_episode`, `test_unowned_playlist_contents_are_403_in_modern_and_readable_in_legacy`, `test_ytmusic_fake.py::test_required_song_variations_are_present`, `test_song_rows_never_carry_null_or_string_artists` |
| Both profiles | `test_modern_uses_items_everywhere_and_404s_on_tracks`, `test_legacy_uses_tracks_everywhere_and_404s_on_items`, `test_search_limit_rules_per_profile` |
| Token endpoint | `test_authorization_code_exchange_with_pkce`, `test_authorization_code_failures`, `test_refresh_grant_and_optional_rotation`, `test_unsupported_grant_and_invalid_client`, `test_expired_access_token_forces_exactly_one_refresh` |
