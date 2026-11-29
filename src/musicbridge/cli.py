"""musicbridge command line interface.

Design rule: every command must be safe to run repeatedly, must print something
useful when run by a human, and must support `--json` for agent consumption.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import asdict
from pathlib import Path
from typing import Any, Sequence

from . import __version__, auth, config, db, history, transfer
from .discover import DiscoveryResult, discover, format_result
from .models import Playlist, Track
from .providers import ProviderError, get_provider
from .providers.base import NotAuthenticated, Provider, require
from .similarity import LastFM
from .textnorm import compact

OTHER = {"spotify": "ytmusic", "ytmusic": "spotify"}


# --------------------------------------------------------------------------- #
# output helpers
# --------------------------------------------------------------------------- #
def _print(message: str = "") -> None:
    print(message, flush=True)


def _emit_json(payload: Any) -> None:
    print(json.dumps(payload, indent=2, default=str), flush=True)


def _table(rows: Sequence[Sequence[Any]], headers: Sequence[str], widths: Sequence[int] | None = None) -> str:
    rows = [[("" if cell is None else str(cell)) for cell in row] for row in rows]
    headers = list(headers)
    if widths is None:
        widths = []
        for index, header in enumerate(headers):
            longest = max([len(header)] + [len(row[index]) for row in rows]) if rows else len(header)
            widths.append(min(longest, 60))
    lines = ["  ".join(header[: width].ljust(width) for header, width in zip(headers, widths)).rstrip()]
    lines.append("  ".join("-" * width for width in widths))
    for row in rows:
        lines.append("  ".join(cell[: width].ljust(width) for cell, width in zip(row, widths)).rstrip())
    return "\n".join(lines)


def _duration(ms: int | None) -> str:
    if not ms:
        return "  -  "
    seconds = int(ms / 1000)
    return f"{seconds // 60}:{seconds % 60:02d}"


def _ask(prompt: str, *, default: str | None = None, secret: bool = False) -> str:
    suffix = f" [{default}]" if default else ""
    if secret:
        import getpass

        value = getpass.getpass(f"{prompt}{suffix}: ")
    else:
        value = input(f"{prompt}{suffix}: ")
    value = value.strip()
    return value or (default or "")


def _provider(name: str, cfg: config.Config) -> Provider:
    return get_provider(name, cfg)


# --------------------------------------------------------------------------- #
# auth / setup
# --------------------------------------------------------------------------- #
SPOTIFY_STEPS = """\
Spotify setup (one time, ~3 minutes)

1. Open https://developer.spotify.com/dashboard and log in.
   (The dashboard account needs an active Premium subscription.)
2. Create app:
     App name        musicbridge
     App description personal playlist transfer
     Redirect URI    {redirect}
     API/SDK         Web API
3. Open the app's Settings and copy the Client ID.
4. Paste it below. No client secret is needed — musicbridge uses PKCE.
5. Your Spotify user must be allowlisted under Settings → Users Management
   (development mode apps allow up to 5 users).
"""

YTMUSIC_STEPS = """\
YouTube Music setup (one time, ~5 minutes)

musicbridge uses Google's OAuth device flow, so there is no browser redirect to
register and no cookie pasting.

1. Open https://console.cloud.google.com/ and pick (or create) a project.
2. APIs & Services → Library → enable "YouTube Data API v3".
3. APIs & Services → OAuth consent screen → External → fill app name + emails,
   then add your own Google account under "Test users".
4. APIs & Services → Credentials → Create credentials → OAuth client ID →
   Application type: "TVs and Limited Input devices".
5. Copy the Client ID and Client secret.
"""


def cmd_setup(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    targets = ["spotify", "ytmusic"] if args.provider in (None, "all") else [args.provider]
    if "spotify" in targets:
        _print(SPOTIFY_STEPS.format(redirect=cfg.spotify_redirect_uri))
        if not args.non_interactive:
            client_id = args.spotify_client_id or _ask("Spotify Client ID", default=cfg.spotify_client_id)
            if client_id:
                cfg.spotify_client_id = client_id
                cfg.save()
                _print(f"saved client id to {config.credential_path('config.json')}")
            port = _ask("Redirect port", default=str(cfg.spotify_redirect_port))
            if port.isdigit() and int(port) != cfg.spotify_redirect_port:
                cfg.spotify_redirect_port = int(port)
                cfg.save()
                _print(f"redirect URI is now {cfg.spotify_redirect_uri} — update it in the dashboard too")
        if args.auth:
            return cmd_auth_spotify(argparse.Namespace(**{**vars(args), "url_file": None, "no_browser": False}))
    if "ytmusic" in targets:
        _print("")
        _print(YTMUSIC_STEPS)
        if not args.non_interactive:
            client_id = args.ytmusic_client_id or _ask("Google OAuth Client ID", default=cfg.ytmusic_client_id)
            secret = args.ytmusic_client_secret or _ask("Google OAuth Client secret", secret=True)
            if client_id and secret:
                cfg.ytmusic_client_id = client_id
                cfg.ytmusic_client_secret = secret
                cfg.save()
                _print(f"saved Google OAuth client to {config.credential_path('config.json')}")
        if args.auth:
            return cmd_auth_ytmusic(argparse.Namespace(**{**vars(args), "url_file": None, "no_browser": False}))
    if args.auth:
        _print("")
        _print("Next: `musicbridge auth spotify` and `musicbridge auth ytmusic`.")
    return 0


def cmd_auth_spotify(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    if getattr(args, "client_id", None):
        cfg.spotify_client_id = args.client_id
        cfg.save()
    if getattr(args, "port", None):
        cfg.spotify_redirect_port = int(args.port)
        cfg.save()
    if not cfg.spotify_client_id:
        if args.non_interactive:
            _print("error: no Spotify client id. Re-run without --non-interactive, or run `musicbridge setup spotify`.")
            return 2
        client_id = _ask("Spotify Client ID")
        if not client_id:
            _print("error: a client id is required")
            return 2
        cfg.spotify_client_id = client_id
        cfg.save()

    _print(f"Redirect URI (must match the dashboard exactly): {cfg.spotify_redirect_uri}")
    attempted_open = []

    def on_url(url: str) -> None:
        _print("")
        _print("Confirm the connection in your browser:")
        _print(f"  {url}")
        _print("")
        if args.url_file:
            Path(args.url_file).write_text(url, encoding="utf-8")
        _print(f"Waiting for the callback on 127.0.0.1:{cfg.spotify_redirect_port} …")
        attempted_open.append(url)

    try:
        auth.spotify_connect(
            cfg,
            on_url=on_url,
            open_browser_flag=not getattr(args, "no_browser", False),
            timeout=float(getattr(args, "timeout", 300)),
        )
    except auth.AuthError as exc:
        _print(f"error: {exc}")
        return 1
    _print(f"Spotify connected — token stored at {auth.spotify_token_path()}")
    provider = get_provider("spotify", cfg)
    try:
        me = provider.whoami()
        _print(f"Signed in as {me['account']} ({me.get('product', 'unknown plan')})")
    except ProviderError as exc:
        _print(f"warning: connected, but reading the profile failed: {exc}")
    return 0


def cmd_auth_ytmusic(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    if getattr(args, "browser", False):
        _print(
            "Browser-header auth: open https://music.youtube.com in a browser where you are signed in,\n"
            "open DevTools → Network → any POST to music.youtube.com → right click → Copy as cURL,\n"
            "then paste the whole request headers block below and finish with a line containing only 'EOF'.\n"
            "These headers grant full account access — they are stored 0600 in your config dir."
        )
        lines = []
        while True:
            try:
                line = input()
            except EOFError:
                break
            if line.strip() == "EOF":
                break
            lines.append(line)
        path = auth.ytmusic_browser_headers("\n".join(lines))
        _print(f"saved browser auth to {path}")
        return 0

    if getattr(args, "client_id", None):
        cfg.ytmusic_client_id = args.client_id
        cfg.save()
    if getattr(args, "client_secret", None):
        cfg.ytmusic_client_secret = args.client_secret
        cfg.save()
    if not (cfg.ytmusic_client_id and cfg.ytmusic_client_secret):
        if args.non_interactive:
            _print(
                "error: no Google OAuth client configured. Run `musicbridge setup ytmusic` (guided) or pass "
                "--client-id/--client-secret."
            )
            return 2
        cfg.ytmusic_client_id = _ask("Google OAuth Client ID")
        cfg.ytmusic_client_secret = _ask("Google OAuth Client secret", secret=True)
        cfg.save()

    def on_url(url: str) -> None:
        _print("")
        _print("Confirm the connection in your browser:")
        _print(f"  {url}")
        _print("")
        if args.url_file:
            Path(args.url_file).write_text(url, encoding="utf-8")
        _print("Waiting for Google to confirm the device code …")

    try:
        auth.ytmusic_connect(
            cfg.ytmusic_client_id or "",
            cfg.ytmusic_client_secret or "",
            on_url=on_url,
            open_browser_flag=not getattr(args, "no_browser", False),
        )
    except auth.AuthError as exc:
        _print(f"error: {exc}")
        return 1
    _print(f"YouTube Music connected — token stored at {auth.ytmusic_oauth_path()}")
    provider = get_provider("ytmusic", cfg)
    try:
        me = provider.whoami()
        _print(f"Signed in as {me.get('account') or me.get('id')}")
    except ProviderError as exc:
        _print(f"warning: connected, but reading the account failed: {exc}")
    return 0


def cmd_logout(args: argparse.Namespace) -> int:
    removed = []
    for name in (args.provider,) if args.provider != "all" else ("spotify", "ytmusic"):
        for filename in ("spotify_token.json", "ytmusic_oauth.json", "ytmusic_headers.json"):
            if name == "spotify" and not filename.startswith("spotify"):
                continue
            if name == "ytmusic" and filename.startswith("spotify"):
                continue
            path = config.credential_path(filename)
            if path.exists():
                path.unlink()
                removed.append(str(path))
    _print("\n".join(removed) if removed else "nothing to remove")
    return 0


# --------------------------------------------------------------------------- #
# status / config
# --------------------------------------------------------------------------- #
def cmd_status(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    payload: dict[str, Any] = {"version": __version__, "demo": _demo(), "providers": {}, "library": {}}
    for name in ("spotify", "ytmusic"):
        entry: dict[str, Any] = {"connected": False}
        try:
            provider = get_provider(name, cfg)
            entry["connected"] = provider.is_authenticated()
            if entry["connected"]:
                try:
                    entry.update(provider.whoami())
                except Exception as exc:  # noqa: BLE001
                    entry["error"] = str(exc)
        except Exception as exc:  # noqa: BLE001
            entry["error"] = str(exc)
        payload["providers"][name] = entry

    library = db.Library()
    try:
        summary = library.summary()
        counts = library.conn.execute(
            "SELECT (SELECT COUNT(*) FROM tracks) tracks, (SELECT COUNT(*) FROM playlists) playlists,"
            " (SELECT COUNT(*) FROM plays) plays, (SELECT COUNT(DISTINCT artists) FROM tracks) artists"
        ).fetchone()
        payload["library"] = {"path": str(library.path), "summary": summary, **dict(counts)}
    finally:
        library.close()
    payload["config"] = {
        "dir": str(config.config_dir()),
        "spotify_client_id": config.mask(cfg.spotify_client_id),
        "spotify_redirect_uri": cfg.spotify_redirect_uri,
        "ytmusic_client_id": config.mask(cfg.ytmusic_client_id),
        "lastfm": bool(cfg.lastfm_api_key),
    }
    if args.json:
        _emit_json(payload)
        return 0
    _print(f"musicbridge {__version__}" + ("  [demo mode]" if payload["demo"] else ""))
    for name, entry in payload["providers"].items():
        if entry["connected"]:
            _print(f"  {name:<8} connected as {entry.get('account')} ({entry.get('auth') or entry.get('product') or 'ok'})")
        else:
            _print(f"  {name:<8} not connected — `musicbridge auth {name}`")
    _print(f"  library  {payload['library']['summary']}")
    if not cfg.lastfm_api_key:
        _print("  lastfm   no api key (optional: `musicbridge config set lastfm_api_key <key>`)")
    return 0


def cmd_config(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    if args.action == "list":
        payload = asdict(cfg)
        payload.pop("extra", None)
        payload.update(cfg.extra)
        if args.json:
            _emit_json(payload)
            return 0
        for key, value in payload.items():
            if any(token in key for token in ("secret", "key")) and value:
                value = config.mask(str(value))
            _print(f"{key} = {value}")
        return 0
    if args.action == "get":
        payload = asdict(cfg)
        payload.update(cfg.extra)
        value = payload.get(args.key)
        _print(json.dumps(value) if args.json else str(value))
        return 0 if value is not None else 1
    # set
    if not args.key:
        _print("error: `config set` needs a key and a value")
        return 2
    raw = args.value
    if not raw and not args.json:
        _print("error: `config set` needs a value")
        return 2
    current = getattr(cfg, args.key, None)
    if isinstance(current, bool):
        value: Any = raw.lower() in ("1", "true", "yes", "on")
    elif isinstance(current, int):
        value = int(raw)
    elif isinstance(current, float):
        value = float(raw)
    else:
        value = raw
    if args.key in config.Config.__dataclass_fields__ and args.key != "extra":
        setattr(cfg, args.key, value)
    else:
        cfg.extra[args.key] = value
    path = cfg.save()
    _print(f"{args.key} = {value}  ({path})")
    return 0


def _demo() -> bool:
    from .providers import demo_mode

    return demo_mode()


# --------------------------------------------------------------------------- #
# playlists
# --------------------------------------------------------------------------- #
def cmd_playlists(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    names = [args.provider] if args.provider else ["spotify", "ytmusic"]
    rows: list[list[Any]] = []
    payload: dict[str, Any] = {}
    for name in names:
        try:
            provider = require(get_provider(name, cfg), name)
            refs = provider.list_playlists(limit=args.limit)
        except ProviderError as exc:
            payload[name] = {"error": str(exc)}
            if not args.json:
                _print(f"{name}: {exc}")
            continue
        payload[name] = [ref.to_dict() for ref in refs]
        for ref in refs:
            rows.append([name, ref.name, ref.track_count, ref.provider_id, "public" if ref.public else ("private" if ref.public is False else "")])
    if args.json:
        _emit_json(payload)
        return 0
    if rows:
        _print(_table(rows, ["platform", "name", "tracks", "id", "visibility"], [8, 40, 6, 34, 8]))
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    provider = require(get_provider(args.provider, cfg), args.provider)
    playlist = provider.get_playlist(args.playlist)
    if args.csv:
        import csv

        path = Path(args.csv)
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(["position", "title", "artists", "album", "duration_s", "isrc", "id", "url"])
            for index, track in enumerate(playlist.tracks, start=1):
                writer.writerow(
                    [
                        index,
                        track.title,
                        track.artist_str,
                        track.album or "",
                        int(track.duration_ms / 1000) if track.duration_ms else "",
                        track.isrc or "",
                        track.provider_id or "",
                        track.url or "",
                    ]
                )
        _print(f"wrote {len(playlist.tracks)} tracks to {path}")
    if args.json:
        _emit_json(
            {
                "playlist": playlist.ref.to_dict(),
                "description": playlist.description,
                "tracks": [track.to_dict() for track in playlist.tracks],
            }
        )
        return 0
    _print(f"{playlist.name}  [{playlist.provider}]  {len(playlist.tracks)} tracks  {playlist.ref.url or ''}")
    if playlist.description:
        _print(compact(playlist.description, 160))
    rows = [
        [index, _duration(track.duration_ms), track.title, track.artist_str, track.album or ""]
        for index, track in enumerate(playlist.tracks[: args.limit], start=1)
    ]
    _print(_table(rows, ["#", "time", "title", "artist", "album"], [4, 5, 40, 26, 26]))
    if len(playlist.tracks) > args.limit:
        _print(f"… {len(playlist.tracks) - args.limit} more (raise --limit)")
    return 0


# --------------------------------------------------------------------------- #
# transfer
# --------------------------------------------------------------------------- #
def _load_source_playlist(args: argparse.Namespace, cfg: config.Config) -> tuple[Provider, Playlist]:
    source_name = args.source
    source = require(get_provider(source_name, cfg), source_name)
    if args.playlist_id:
        playlist = source.get_playlist(args.playlist_id)
    elif args.playlist:
        playlist = source.get_playlist(args.playlist)
    else:
        raise ProviderError("provide --playlist <name> (or --playlist-id <id>)")
    return source, playlist


def cmd_transfer(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    if not args.source:
        if not args.to:
            _print("error: give --from, --to, or both (e.g. --from ytmusic --to spotify)")
            return 2
        args.source = OTHER[args.to]
    target_name = args.to or OTHER[args.source]
    if target_name == args.source:
        _print("error: --to must differ from --from")
        return 2
    try:
        source_provider, playlist = _load_source_playlist(args, cfg)
        target = require(get_provider(target_name, cfg), target_name)
    except (ProviderError, NotAuthenticated) as exc:
        _print(f"error: {exc}")
        return 2

    if not args.json:
        _print(f"Reading {playlist.provider} / {playlist.name} ({len(playlist.tracks)} tracks) …")

    library = db.Library()
    try:
        plan = transfer.plan_transfer(
            playlist,
            target,
            name=args.name or playlist.name,
            library=library,
            accept=args.accept,
            review=args.review,
            use_cache=not args.no_cache,
            progress=None if (args.json or args.quiet) else _progress,
        )
        plan.target_name = args.name or playlist.name
        library.upsert_playlist(playlist)
        library.conn.commit()
        if args.report:
            path = transfer.write_report(plan, args.report)
            if not args.json:
                _print(f"report: {path}")
        if args.json:
            _emit_json(
                {
                    "source": playlist.ref.to_dict(),
                    "target_provider": target.name,
                    "counts": plan.counts(),
                    "matches": [match.to_dict() for match in plan.matches],
                }
            )
            return 0
        _print("")
        _print(transfer.format_plan(plan))
        if args.dry_run:
            _print("")
            _print("dry run — nothing written. Re-run without --dry-run to create the playlist.")
            return 0
        if not plan.target_tracks():
            _print("error: no tracks matched; refusing to create an empty playlist")
            return 1
        created = transfer.execute_transfer(plan, target, public=args.public)
        library.upsert_playlist(created)
        library.conn.commit()
        _print("")
        _print(f"created {target.name} playlist {created.name!r} with {len(created.tracks)} tracks")
        if created.ref.url:
            _print(f"  {created.ref.url}")
        return 0
    except (ProviderError, NotAuthenticated, ValueError) as exc:
        _print(f"error: {exc}")
        return 1
    finally:
        library.close()


def _progress(index: int, total: int, track: Track) -> None:
    if index == 1 or index % 10 == 0 or index == total:
        print(f"  matching {index}/{total}: {compact(track.title, 44)}", flush=True)


# --------------------------------------------------------------------------- #
# discover
# --------------------------------------------------------------------------- #
def _parse_seed_text(text: str) -> Track:
    for separator in (" - ", " – ", " — ", "\t"):
        if separator in text:
            artist, title = text.split(separator, 1)
            return Track(title=title.strip(), artists=(artist.strip(),))
    return Track(title=text.strip())


def cmd_discover(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    library = db.Library()
    lastfm = LastFM.from_config(cfg)
    seeds: list[Track] = []
    try:
        if args.playlist or args.playlist_id:
            source = require(get_provider(args.source or args.write_to or "ytmusic", cfg), args.source or "ytmusic")
            playlist = source.get_playlist(args.playlist_id or args.playlist)
            seeds.extend(playlist.tracks)
            if not args.json:
                _print(f"seeds: {len(seeds)} tracks from {source.name} / {playlist.name}")
        for text in args.seed or []:
            seeds.append(_parse_seed_text(text))
        if not seeds:
            _print("error: give seeds with --playlist, or one or more --seed 'Artist - Title'")
            return 2

        # Resolve free-text seeds onto the discovery provider when needed.
        discovery_provider_name = args.source or args.write_to or "ytmusic"
        provider = require(get_provider(discovery_provider_name, cfg), discovery_provider_name)
        resolved_seeds: list[Track] = []
        for seed in seeds:
            if seed.provider_id:
                resolved_seeds.append(seed)
                continue
            candidates = provider.search(seed, limit=5)
            if candidates:
                best = candidates[0]
                resolved_seeds.append(best)
                if not args.json:
                    _print(f"  seed {seed.title!r} → {best.title} — {best.artist_str}")
            else:
                resolved_seeds.append(seed)

        exclude: list[Track] = []
        if args.exclude_playlist:
            for name in args.exclude_playlist:
                try:
                    exclude.extend(provider.get_playlist(name).tracks)
                except ProviderError as exc:
                    _print(f"warning: could not load exclude playlist {name!r}: {exc}")

        result = discover(
            resolved_seeds,
            provider,
            library=library,
            lastfm=lastfm,
            limit=args.count,
            per_seed=args.per_seed,
            use_lastfm=not args.no_lastfm,
            use_local=not args.no_local,
            exclude=exclude,
            similarity_weight=args.similarity_weight,
            popularity_weight=args.popularity_weight,
            max_per_artist=args.max_per_artist,
        )
        if args.json:
            _emit_json(result.to_dict())
        else:
            _print("")
            _print(format_result(result))

        if args.write_to and not args.dry_run:
            target = require(get_provider(args.write_to, cfg), args.write_to)
            written = _write_discovered(result, target, args, library)
            if written:
                if args.json:
                    _emit_json({"written": written.to_dict()})
                else:
                    _print("")
                    _print(f"created {target.name} playlist {written.name!r} with {len(written.tracks)} tracks")
                    if written.ref.url:
                        _print(f"  {written.ref.url}")
            else:
                _print("warning: nothing to write after matching against the target catalog")
        elif args.write_to and args.dry_run:
            _print("")
            _print("dry run — nothing written")
        return 0
    except (ProviderError, NotAuthenticated) as exc:
        _print(f"error: {exc}")
        return 2
    finally:
        library.close()
        lastfm.close()


def _write_discovered(
    result: DiscoveryResult,
    target: Provider,
    args: argparse.Namespace,
    library: db.Library,
) -> Playlist | None:
    from .matching import resolve

    tracks: list[Track] = []
    for track in result.ranked:
        if track.provider == target.name and track.provider_id:
            tracks.append(track)
            continue
        candidates = target.search(track, limit=8)
        match = resolve(track, candidates, accept=args.accept, review=args.review)
        if match.matched and match.target:
            tracks.append(match.target)
            library.set_resolution(track, match.target, match.score, match.method)
    library.conn.commit()
    if not tracks:
        return None
    name = args.name or f"Discovery {len(tracks)}"
    description = "Seed-based discovery from musicbridge"
    created = target.create_playlist(name, tracks, description=description, public=args.public)
    library.upsert_playlist(created)
    library.conn.commit()
    return created


# --------------------------------------------------------------------------- #
# sync / import
# --------------------------------------------------------------------------- #
def cmd_sync(args: argparse.Namespace) -> int:
    cfg = config.Config.load()
    names = ["spotify", "ytmusic"] if args.provider == "all" else [args.provider]
    library = db.Library()
    payload: dict[str, Any] = {}
    try:
        for name in names:
            try:
                provider = require(get_provider(name, cfg), name)
            except ProviderError as exc:
                payload[name] = {"error": str(exc)}
                if not args.json:
                    _print(f"{name}: {exc}")
                continue
            if not args.json:
                _print(f"syncing {name} …")
            summary = history.sync_provider(
                library,
                provider,
                include_history=not args.no_history,
                include_liked=not args.no_liked,
                include_playlists=not args.no_playlists,
                history_limit=args.history_limit,
                playlist_limit=args.playlist_limit,
                progress=None if args.json or args.quiet else (lambda message: print(f"  {message}", flush=True)),
            )
            payload[name] = summary
            if not args.json:
                _print(
                    f"  {summary['playlists']} playlists, {summary['tracks']} tracks seen, "
                    f"{summary['plays']} new plays"
                )
                for error in summary["errors"][:5]:
                    _print(f"  ! {error}")
        if args.json:
            _emit_json(payload)
        else:
            _print("")
            _print(library.summary())
        return 0
    finally:
        library.close()


def cmd_import(args: argparse.Namespace) -> int:
    library = db.Library()
    try:
        if args.what == "spotify-history":
            result = history.import_spotify_history(library, args.paths)
        elif args.what == "google-takeout":
            result = history.import_google_takeout(library, args.paths)
        else:
            _print(f"error: unknown import kind {args.what!r}")
            return 2
        library.conn.commit()
        if args.json:
            _emit_json(result.as_dict())
        else:
            _print(result.summary())
            _print(library.summary())
        return 0 if not result.errors or result.inserted else 1
    except FileNotFoundError as exc:
        _print(f"error: {exc}")
        return 2
    finally:
        library.close()


# --------------------------------------------------------------------------- #
# local library
# --------------------------------------------------------------------------- #
def cmd_search(args: argparse.Namespace) -> int:
    library = db.Library()
    try:
        rows = library.search(" ".join(args.query), limit=args.limit, provider=args.provider)
        payload = [dict(row) for row in rows]
        if args.json:
            _emit_json(payload)
            return 0
        if not payload:
            _print("no matches. Try `musicbridge sync` or `musicbridge import spotify-history <dir>` first.")
            return 0
        _print(
            _table(
                [
                    [
                        row["title"],
                        row["artists"],
                        row["album"] or "",
                        row["provider"],
                        _duration(row["duration_ms"]),
                        row["plays"],
                    ]
                    for row in payload
                ],
                ["title", "artist", "album", "src", "time", "plays"],
                [36, 24, 24, 8, 5, 5],
            )
        )
        return 0
    finally:
        library.close()


def cmd_sql(args: argparse.Namespace) -> int:
    library = db.Library()
    try:
        payload = library.query(" ".join(args.query), params=())
        if args.json:
            _emit_json(payload)
            return 0
        if not payload:
            _print("(no rows)")
            return 0
        headers = list(payload[0].keys())
        rows = [[row.get(column) for column in headers] for row in payload[: args.limit]]
        _print(_table(rows, headers))
        if len(payload) > args.limit:
            _print(f"… {len(payload) - args.limit} more rows")
        return 0
    except db.LibraryError as exc:
        _print(f"error: {exc}")
        return 2
    finally:
        library.close()


def cmd_stats(args: argparse.Namespace) -> int:
    library = db.Library()
    try:
        payload = library.stats(days=args.days)
        if args.json:
            _emit_json(payload)
            return 0
        totals = payload["totals"]
        window = f"last {args.days} days" if args.days else "all time"
        _print(f"Listening stats — {window}")
        _print(
            f"  {totals.get('plays', 0):,} plays · {totals.get('minutes', 0):,.0f} minutes · "
            f"{totals.get('tracks', 0):,} tracks · {totals.get('artists', 0):,} artists"
        )
        if payload["top_artists"]:
            _print("")
            _print("Top artists")
            _print(
                _table(
                    [[row["artist"], row["plays"], row["minutes"]] for row in payload["top_artists"]],
                    ["artist", "plays", "minutes"],
                    [34, 7, 8],
                )
            )
        if payload["top_tracks"]:
            _print("")
            _print("Top tracks")
            _print(
                _table(
                    [[row["title"], row["artists"], row["plays"]] for row in payload["top_tracks"]],
                    ["title", "artist", "plays"],
                    [36, 26, 6],
                )
            )
        return 0
    finally:
        library.close()


def cmd_export(args: argparse.Namespace) -> int:
    library = db.Library()
    try:
        path = db.dump_json(library, Path(args.path))
        _print(f"exported {library.summary()} → {path}")
        return 0
    finally:
        library.close()


def cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[tuple[str, bool, str]] = []
    checks.append(("python", sys.version_info >= (3, 11), sys.version.split()[0]))
    try:
        import sqlite3

        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE t USING fts5(a)")
        checks.append(("sqlite fts5", True, sqlite3.sqlite_version))
    except Exception as exc:  # noqa: BLE001
        checks.append(("sqlite fts5", False, str(exc)))
    for module in ("httpx", "rapidfuzz", "ytmusicapi"):
        try:
            __import__(module)
            checks.append((module, True, ""))
        except Exception as exc:  # noqa: BLE001
            checks.append((module, False, str(exc)))
    cfg = config.Config.load()
    checks.append(("config dir", config.config_dir().exists(), str(config.config_dir())))
    checks.append(("library db", config.db_path().parent.exists(), str(config.db_path())))
    checks.append(("spotify client id", bool(cfg.spotify_client_id), config.mask(cfg.spotify_client_id)))
    checks.append(("spotify token", auth.spotify_token_path().exists(), str(auth.spotify_token_path())))
    checks.append(("ytmusic oauth", auth.ytmusic_oauth_path().exists(), str(auth.ytmusic_oauth_path())))
    checks.append(("lastfm key", bool(cfg.lastfm_api_key), config.mask(cfg.lastfm_api_key)))
    if args.json:
        _emit_json([{"check": name, "ok": ok, "detail": detail} for name, ok, detail in checks])
        return 0
    for name, ok, detail in checks:
        mark = "ok  " if ok else "FAIL"
        _print(f"  [{mark}] {name:<18} {detail}")
    return 0 if all(ok for name, ok, _ in checks if name not in ("spotify client id", "spotify token", "ytmusic oauth", "lastfm key")) else 1


# --------------------------------------------------------------------------- #
# demo
# --------------------------------------------------------------------------- #
def cmd_demo(args: argparse.Namespace) -> int:
    from .providers import demo

    if args.action == "reset":
        demo.reset_state()
        _print("demo state reset")
        return 0
    demo.reset_state()
    library = db.Library()
    try:
        for name in ("ytmusic", "spotify"):
            provider = demo.demo_provider(name)
            for ref in provider.list_playlists():
                library.upsert_playlist(provider.get_playlist(ref))
            library.record_plays(provider.recent_plays(limit=80), provider=name)
        library.conn.commit()
        _print("demo library seeded")
        _print(library.summary())
        _print("next: export MUSICBRIDGE_DEMO=1 and try")
        _print("  musicbridge transfer --from ytmusic --playlist 'Shoegaze Starter' --to spotify --dry-run")
        _print("  musicbridge discover --source ytmusic --playlist 'Shoegaze Starter' --count 12 --dry-run")
        return 0
    finally:
        library.close()


# --------------------------------------------------------------------------- #
# argument parsing
# --------------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="musicbridge",
        description="Multi-account music management: transfer playlists between YouTube Music and "
        "Spotify, discover similar tracks, and keep a fast local library of your history.",
    )
    parser.add_argument("--version", action="version", version=f"musicbridge {__version__}")
    parser.add_argument("--demo", action="store_true", help="use the offline demo backend (no credentials)")
    parser.add_argument("--db", help="path to the library database")
    parser.add_argument("--config-dir", help="override the config directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("setup", help="guided onboarding (client ids + OAuth)")
    p.add_argument("provider", nargs="?", choices=["spotify", "ytmusic", "all"])
    p.add_argument("--spotify-client-id")
    p.add_argument("--ytmusic-client-id")
    p.add_argument("--ytmusic-client-secret")
    p.add_argument("--non-interactive", action="store_true")
    p.add_argument("--auth", action="store_true", help="continue straight into the OAuth flow")
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("auth", help="connect an account")
    auth_sub = p.add_subparsers(dest="provider", required=True)
    sp = auth_sub.add_parser("spotify", help="Spotify PKCE browser flow")
    sp.add_argument("--client-id")
    sp.add_argument("--port", type=int)
    sp.add_argument("--no-browser", action="store_true")
    sp.add_argument("--timeout", type=float, default=300)
    sp.add_argument("--url-file", help="write the confirmation URL here as soon as it is ready")
    sp.add_argument("--non-interactive", action="store_true")
    sp.set_defaults(func=cmd_auth_spotify)
    yp = auth_sub.add_parser("ytmusic", help="Google OAuth device flow (or --browser headers)")
    yp.add_argument("--client-id")
    yp.add_argument("--client-secret")
    yp.add_argument("--browser", action="store_true", help="paste music.youtube.com request headers instead")
    yp.add_argument("--no-browser", action="store_true")
    yp.add_argument("--url-file")
    yp.add_argument("--non-interactive", action="store_true")
    yp.set_defaults(func=cmd_auth_ytmusic)

    p = sub.add_parser("logout", help="delete stored tokens")
    p.add_argument("provider", nargs="?", default="all", choices=["all", "spotify", "ytmusic"])
    p.set_defaults(func=cmd_logout)

    p = sub.add_parser("status", help="connection + library status")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("config", help="get/set/list settings")
    p.add_argument("action", choices=["get", "set", "list"])
    p.add_argument("key", nargs="?")
    p.add_argument("value", nargs="?")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_config)

    p = sub.add_parser("playlists", help="list playlists from a platform")
    p.add_argument("--provider", choices=["spotify", "ytmusic"])
    p.add_argument("--limit", type=int)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_playlists)

    p = sub.add_parser("show", help="show one playlist")
    p.add_argument("playlist")
    p.add_argument("--provider", default="ytmusic", choices=["spotify", "ytmusic"])
    p.add_argument("--limit", type=int, default=100)
    p.add_argument("--csv")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("transfer", help="copy a playlist to the other platform, in order")
    p.add_argument("--from", dest="source", choices=["spotify", "ytmusic"])
    p.add_argument("--to", dest="to", choices=["spotify", "ytmusic"])
    p.add_argument("--playlist", help="playlist name (exact or unique substring)")
    p.add_argument("--playlist-id", help="playlist id")
    p.add_argument("--name", help="name for the new playlist")
    p.add_argument("--public", action="store_true", help="make the new playlist public")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--report", help="write a CSV report of every match decision")
    p.add_argument("--accept", type=float, default=0.78)
    p.add_argument("--review", type=float, default=0.66)
    p.add_argument("--no-cache", action="store_true", help="ignore cached cross-platform matches")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_transfer)

    p = sub.add_parser("discover", help="build a similar-tracks playlist from seeds")
    p.add_argument("--source", choices=["spotify", "ytmusic"], help="platform that provides radio + search")
    p.add_argument("--playlist", help="use this playlist as the seed set")
    p.add_argument("--playlist-id")
    p.add_argument("--seed", action="append", help="'Artist - Title' (repeatable)")
    p.add_argument("--exclude-playlist", action="append", help="do not suggest tracks from this playlist")
    p.add_argument("--count", type=int, default=25)
    p.add_argument("--per-seed", type=int, default=15)
    p.add_argument("--max-per-artist", type=int, default=2)
    p.add_argument("--similarity-weight", type=float, default=0.6)
    p.add_argument("--popularity-weight", type=float, default=0.4)
    p.add_argument("--write-to", choices=["spotify", "ytmusic"])
    p.add_argument("--name")
    p.add_argument("--public", action="store_true")
    p.add_argument("--dry-run", action="store_true")
    p.add_argument("--no-lastfm", action="store_true")
    p.add_argument("--no-local", action="store_true")
    p.add_argument("--accept", type=float, default=0.78)
    p.add_argument("--review", type=float, default=0.66)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_discover)

    p = sub.add_parser("sync", help="pull playlists, liked songs and history into the local library")
    p.add_argument("--provider", default="all", choices=["all", "spotify", "ytmusic"])
    p.add_argument("--history-limit", type=int, default=500)
    p.add_argument("--playlist-limit", type=int)
    p.add_argument("--no-history", action="store_true")
    p.add_argument("--no-liked", action="store_true")
    p.add_argument("--no-playlists", action="store_true")
    p.add_argument("--json", action="store_true")
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_sync)

    p = sub.add_parser("import", help="import full-history exports")
    p.add_argument("what", choices=["spotify-history", "google-takeout"])
    p.add_argument("paths", nargs="+")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_import)

    p = sub.add_parser("search", help="search the local library (FTS5)")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=25)
    p.add_argument("--provider", choices=["spotify", "ytmusic"])
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_search)

    p = sub.add_parser("sql", help="run a read-only SQL query against the library")
    p.add_argument("query", nargs="+")
    p.add_argument("--limit", type=int, default=50)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_sql)

    p = sub.add_parser("stats", help="listening statistics")
    p.add_argument("--days", type=int)
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("export", help="dump the whole library to JSON")
    p.add_argument("path")
    p.set_defaults(func=cmd_export)

    p = sub.add_parser("doctor", help="check the environment")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=cmd_doctor)

    p = sub.add_parser("demo", help="seed or reset the offline demo library")
    p.add_argument("action", choices=["seed", "reset"])
    p.set_defaults(func=cmd_demo)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.demo:
        os.environ["MUSICBRIDGE_DEMO"] = "1"
        if not args.db:
            args.db = str(config.data_dir() / "demo.db")
    if args.config_dir:
        os.environ["MUSICBRIDGE_CONFIG_DIR"] = str(Path(args.config_dir).expanduser())
    if args.db:
        os.environ["MUSICBRIDGE_DB"] = str(Path(args.db).expanduser())
    try:
        return int(args.func(args) or 0)
    except NotAuthenticated as exc:
        _print(f"error: {exc}")
        return 2
    except ProviderError as exc:
        _print(f"error: {exc}")
        return 1
    except KeyboardInterrupt:
        _print("\naborted")
        return 130
    except BrokenPipeError:  # piping into head/less
        try:
            sys.stdout.close()
        finally:
            return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
