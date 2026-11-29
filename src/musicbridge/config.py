"""Configuration, credential storage and filesystem locations.

Layout (all overridable via environment variables):

  ``$MUSICBRIDGE_CONFIG_DIR``  (default ``$XDG_CONFIG_HOME/musicbridge``)
      config.json            non-secret settings (client ids, ports, weights)
      spotify_token.json     OAuth access/refresh token          (mode 0600)
      ytmusic_oauth.json     Google device-flow token            (mode 0600)
      ytmusic_headers.json   optional legacy cookie auth         (mode 0600)

  ``$MUSICBRIDGE_DATA_DIR``    (default ``$XDG_DATA_HOME/musicbridge``)
      library.db             SQLite library + FTS5 index
"""

from __future__ import annotations

import json
import os
import tempfile
from dataclasses import dataclass, field, asdict
from pathlib import Path
from typing import Any

SPOTIFY_REDIRECT_PATH = "/callback"
DEFAULT_REDIRECT_PORT = 8899

SPOTIFY_SCOPES = (
    "user-read-private",
    "user-read-email",
    "playlist-read-private",
    "playlist-read-collaborative",
    "playlist-modify-private",
    "playlist-modify-public",
    "user-library-read",
    "user-library-modify",
    "user-read-recently-played",
    "user-top-read",
)


def _xdg(env: str, fallback: str) -> Path:
    value = os.environ.get(env)
    base = Path(value).expanduser() if value else Path.home() / fallback
    return base / "musicbridge"


def config_dir() -> Path:
    override = os.environ.get("MUSICBRIDGE_CONFIG_DIR")
    path = Path(override).expanduser() if override else _xdg("XDG_CONFIG_HOME", ".config")
    path.mkdir(parents=True, exist_ok=True)
    try:
        path.chmod(0o700)
    except OSError:
        pass
    return path


def data_dir() -> Path:
    override = os.environ.get("MUSICBRIDGE_DATA_DIR")
    path = Path(override).expanduser() if override else _xdg("XDG_DATA_HOME", ".local/share")
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    override = os.environ.get("MUSICBRIDGE_DB")
    return Path(override).expanduser() if override else data_dir() / "library.db"


def credential_path(name: str) -> Path:
    return config_dir() / name


def read_json(path: Path, default: Any = None) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return default
    except json.JSONDecodeError as exc:  # pragma: no cover - user hand-edited file
        raise RuntimeError(f"{path} is not valid JSON: {exc}") from exc


def write_private_json(path: Path, payload: Any) -> None:
    """Atomically write JSON readable only by the current user."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-", suffix=".json")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, indent=2, sort_keys=True)
            handle.write("\n")
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


@dataclass
class Config:
    """Non-secret settings. Stored as config.json so it is safe to inspect/share."""

    spotify_client_id: str | None = None
    spotify_redirect_port: int = DEFAULT_REDIRECT_PORT
    # Google OAuth client of type "TVs and Limited Input devices" (device flow)
    ytmusic_client_id: str | None = None
    ytmusic_client_secret: str | None = None
    lastfm_api_key: str | None = None
    # discovery tuning
    similarity_weight: float = 0.6
    popularity_weight: float = 0.4
    max_tracks_per_artist: int = 2
    # transfer tuning
    match_accept: float = 0.78
    match_review: float = 0.66
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def spotify_redirect_uri(self) -> str:
        # Spotify rejects `localhost`; loopback IP literals are the supported form.
        return f"http://127.0.0.1:{self.spotify_redirect_port}{SPOTIFY_REDIRECT_PATH}"

    @classmethod
    def load(cls) -> "Config":
        raw = read_json(credential_path("config.json"), {}) or {}
        known = {f for f in cls.__dataclass_fields__ if f != "extra"}
        extra = {k: v for k, v in raw.items() if k not in known}
        cfg = cls(**{k: v for k, v in raw.items() if k in known})
        cfg.extra = extra
        return cfg

    def save(self) -> Path:
        path = credential_path("config.json")
        payload = asdict(self)
        payload.update(payload.pop("extra") or {})
        write_private_json(path, payload)
        return path


def endpoint(env_name: str, default: str) -> str:
    """Resolve an API base URL, overridable for integration tests and self-hosting."""
    return (os.environ.get(env_name) or default).rstrip("/")


def spotify_api_base() -> str:
    return endpoint("MUSICBRIDGE_SPOTIFY_API_BASE", "https://api.spotify.com/v1")


def spotify_accounts_base() -> str:
    return endpoint("MUSICBRIDGE_SPOTIFY_ACCOUNTS_BASE", "https://accounts.spotify.com")


def lastfm_base() -> str:
    return endpoint("MUSICBRIDGE_LASTFM_BASE", "https://ws.audioscrobbler.com/2.0/")


def google_device_url() -> str:
    return endpoint("MUSICBRIDGE_GOOGLE_DEVICE_URL", "https://oauth2.googleapis.com/device/code")


def google_token_url() -> str:
    return endpoint("MUSICBRIDGE_GOOGLE_TOKEN_URL", "https://oauth2.googleapis.com/token")


def mask(secret: str | None) -> str:
    if not secret:
        return "(unset)"
    return secret[:4] + "…" + secret[-2:] if len(secret) > 8 else "…"
