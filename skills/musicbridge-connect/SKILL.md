---
name: musicbridge-connect
description: First-time setup or repair of musicbridge accounts. Use when the user wants to connect Spotify or YouTube Music, has no credentials configured, sees "not connected" from `musicbridge status`, hits an OAuth error (invalid redirect URI, invalid_client, unauthorized_client, missing scope, 403 from Spotify), or needs to add a second account.
license: MIT
metadata:
  area: musicbridge
  use-case: account-connection
---

# Connecting accounts

`musicbridge` talks to two platforms with two very different auth models. Both are
guided: the user always confirms in a browser, and musicbridge never asks for a
password.

Check the current state first — never assume:

```bash
musicbridge doctor          # dependencies, DB, which credentials exist
musicbridge status --json   # per-provider connection state + library counts
```

## Spotify (OAuth 2.0 authorization code + PKCE)

The user needs a free developer app. Three facts that trip people up:

1. **The dashboard account must have Premium.** Since Feb 2026 Spotify requires an
   active Premium subscription on the account that owns a development-mode app.
2. **Development-mode apps allow at most 5 allowlisted users.** The user must add
   their own Spotify account under *Settings → Users Management*.
3. **`localhost` is rejected as a redirect URI.** Only loopback IP literals work,
   e.g. `http://127.0.0.1:8899/callback`. musicbridge prints the exact URI to paste:

```bash
musicbridge config get spotify_redirect_uri
```

Then:

```bash
musicbridge setup spotify --auth          # guided: prints steps, asks for client id, opens browser
# or, when the client id is already configured:
musicbridge auth spotify
```

The CLI prints a URL, waits on `127.0.0.1:<port>` for the callback, exchanges the
code with PKCE and stores a refresh token (mode 0600) in the config dir. In the pi
TUI the equivalent is `/mb-connect spotify`, which surfaces the URL as a
notification instead of terminal scrollback.

No client secret is needed or stored. If the port is busy:

```bash
musicbridge config set spotify_redirect_port 8899
```

…then add the matching redirect URI in the dashboard. Verify with `musicbridge status`.

## YouTube Music (Google OAuth 2.0 device flow)

The official YouTube Data API v3 **cannot** read a YT Music library, liked songs or
history, so musicbridge uses `ytmusicapi` against the same internal protocol the YT
Music web player uses. That requires a Google OAuth client of type
**"TVs and Limited Input devices"**, which gives a guided device-code URL — no
redirect URI to register, no cookie pasting.

```bash
musicbridge setup ytmusic --auth    # guided: prints Google Cloud steps, asks for id + secret
# or:
musicbridge auth ytmusic --client-id <id> --client-secret <secret>
```

Steps the user performs in Google Cloud Console: enable *YouTube Data API v3* →
configure the OAuth consent screen (External) → add themselves as a test user →
create an OAuth client of type *TVs and Limited Input devices*.

The CLI prints `https://www.google.com/device?user_code=…`, polls Google until the
code is approved, and stores a refresh token (mode 0600). Google device codes expire
after ~30 minutes; if it lapses the user just runs the command again.

If the user needs uploads (own audio files in the YT Music library), device-flow
tokens cannot do that — fall back to browser headers:

```bash
musicbridge auth ytmusic --browser   # paste music.youtube.com request headers, end with EOF
```

Warn that these headers grant full account access before they paste them.

## Housekeeping

```bash
musicbridge logout spotify       # delete stored tokens
musicbridge config list          # show settings (secrets masked)
musicbridge sync --provider all  # first pull into the local library
```

## Rules

- Never print token contents, and never write credentials into the repo or a shell
  history file. Tokens live only in `~/.config/musicbridge/` (or
  `$MUSICBRIDGE_CONFIG_DIR`), files are 0600.
- Never invent a client id/secret or pass a placeholder — the flow will fail with
  `invalid_client` and confuse the user.
- If `status` shows a provider connected but `whoami` errors, the token is stale:
  `musicbridge logout <provider>` then re-auth.
- Report what actually happened (which provider, which account, which step failed),
  not what you intended to happen.
