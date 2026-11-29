# Account setup

Two accounts, two onboarding paths. Both end with a token stored in
`~/.config/musicbridge/` (mode 0600) and a browser confirmation you perform yourself.
Nothing here needs a password typed into musicbridge.

```bash
musicbridge doctor   # what is already configured
musicbridge status   # what is connected
```

---

## Spotify

Spotify's Web API requires a registered app. As of the February 2026 policy, the
account that owns a development-mode app **must have an active Premium
subscription**, and development-mode apps may allowlist at most **5 users** — both
are fine for personal use, neither can be worked around.

### 1. Create the app

1. Open <https://developer.spotify.com/dashboard> and log in (Premium account).
2. **Create app**:
   - Name: `musicbridge`
   - Description: `personal playlist transfer`
   - Redirect URI: the exact string printed by
     `musicbridge config get spotify_redirect_uri` — by default
     `http://127.0.0.1:8899/callback`
   - API/SDK: **Web API**
3. Copy the **Client ID**. There is no client secret in this flow (PKCE), and
   musicbridge never asks for one.

Use `127.0.0.1`, not `localhost`: Spotify rejects `http` redirects except loopback IP
literals, and the redirect URI must match character for character, including the port.

### 2. Allowlist your user

In the app's **Settings → Users Management**, add the Spotify account you will
connect. Development-mode apps only accept allowlisted users.

### 3. Connect

```bash
musicbridge setup spotify --auth
# or, if the client id is already saved:
musicbridge auth spotify
```

The CLI prints an authorization URL and waits on `127.0.0.1:8899` for the callback.
Approve the scopes (playlist read/write, library read, recently played, top tracks).
On success it prints the account name and plan.

Port already in use?

```bash
musicbridge config set spotify_redirect_port 9010
# then add http://127.0.0.1:9010/callback to the app in the dashboard
```

### Scopes

`user-read-private`, `user-read-email`, `playlist-read-private`,
`playlist-read-collaborative`, `playlist-modify-private`, `playlist-modify-public`,
`user-library-read`, `user-library-modify`, `user-read-recently-played`,
`user-top-read`.

If a command fails with `403`, re-run `musicbridge auth spotify` and approve every
scope — Spotify does not let apps request a subset later.

---

## YouTube Music

The official YouTube Data API v3 cannot read your YT Music library, liked songs or
listening history — only public YouTube playlists. musicbridge therefore uses
[`ytmusicapi`](https://github.com/sigma67/ytmusicapi) against the same protocol the YT
Music web client uses. Two auth options:

### Option A — Google OAuth device flow (recommended)

No redirect URI to register, no cookie pasting: you get a URL and a short code.

1. <https://console.cloud.google.com/> → create or pick a project.
2. **APIs & Services → Library** → enable **YouTube Data API v3**.
3. **APIs & Services → OAuth consent screen** → External → fill in app name and
   emails → add your own Google account under **Test users**.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID** →
   Application type **TVs and Limited Input devices**.
5. Copy the Client ID and Client secret.
6. Run:

```bash
musicbridge setup ytmusic --auth
# or:
musicbridge auth ytmusic --client-id <id> --client-secret <secret>
```

The CLI prints `https://www.google.com/device?user_code=…`, polls Google, and stores
the refresh token. Device codes expire after ~30 minutes; re-run if it lapses.

### Option B — Browser request headers (only if you need uploads)

Device-flow tokens cannot upload audio to your library. For that:

1. Sign in at <https://music.youtube.com>.
2. DevTools → **Network** → any `POST` to `music.youtube.com` → right-click →
   **Copy as cURL** (or copy the request headers).
3. `musicbridge auth ytmusic --browser`, paste, finish with a line containing `EOF`.

Treat those headers like a password: they grant full account access. They are stored
0600 in `~/.config/musicbridge/ytmusic_headers.json`. `musicbridge logout ytmusic`
removes them.

---

## Optional: last.fm

A free API key improves discovery in two ways: a platform-neutral similarity graph,
and play counts as a "well-liked" signal for tracks where Spotify/YT Music expose no
popularity.

1. <https://www.last.fm/api/account/create> → create an API account (instant).
2. `musicbridge config set lastfm_api_key <key>`

Without it, discovery degrades gracefully to YT Music radio + your own playlists.

---

## Full listening history

The APIs only expose a sliver of history. Both platforms let you download the rest:

**Spotify** — Account → Privacy settings → *Download your data* → request
**Extended streaming history** (arrives by email, usually a few days). Unzip, then:

```bash
musicbridge import spotify-history ~/Downloads/my_spotify_data/
```

**Google** — <https://takeout.google.com> → deselect all → select **YouTube and
YouTube Music** → in its options include **history** → export. Then:

```bash
musicbridge import google-takeout "~/Downloads/Takeout/YouTube and YouTube Music/history/watch-history.json"
```

Both importers are idempotent (files are hashed; plays are unique per track +
timestamp + source), so re-importing a newer export is safe.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| `INVALID_CLIENT: Invalid redirect URI` | redirect URI in the dashboard must exactly match `musicbridge config get spotify_redirect_uri` (`127.0.0.1`, not `localhost`) |
| `invalid_client` from Google | OAuth client is not type *TVs and Limited Input devices*, or YouTube Data API v3 is not enabled |
| `unauthorized_client` on refresh | client id/secret changed since the token was issued → `musicbridge logout ytmusic`, re-auth |
| Spotify `403` on a playlist | 2026 rule: contents are readable only for playlists you own or collaborate on — copy/save it to your library first. If it *is* yours, re-auth for the playlist-read scopes |
| Port already in use | `musicbridge config set spotify_redirect_port <port>` + update the dashboard |
| `status` says connected but calls fail | stale token → `musicbridge logout <provider>` and reconnect |
| Device code expired | re-run `musicbridge auth ytmusic` |
| No playlists listed | development-mode allowlist (Spotify) or wrong Google account (YT Music) |

## Where your data lives

```
~/.config/musicbridge/config.json         client ids, ports, weights   (0600)
~/.config/musicbridge/spotify_token.json  access + refresh token       (0600)
~/.config/musicbridge/ytmusic_oauth.json  Google refresh token         (0600)
~/.config/musicbridge/ytmusic_headers.json  optional cookie auth       (0600)
~/.local/share/musicbridge/library.db     SQLite library + FTS5
```

`musicbridge export <file>` writes a plain-JSON dump; copying `library.db` is a valid
backup. Nothing is uploaded anywhere.
