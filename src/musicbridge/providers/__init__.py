"""Provider factory. `MUSICBRIDGE_DEMO=1` swaps in the offline demo backend."""

from __future__ import annotations

import os

from ..config import Config
from .base import NotAuthenticated, Provider, ProviderError, require
from .demo import DemoProvider, demo_provider
from .spotify import SpotifyProvider
from .ytmusic import YTMusicProvider

__all__ = [
    "Provider",
    "ProviderError",
    "NotAuthenticated",
    "require",
    "get_provider",
    "demo_mode",
    "DemoProvider",
    "SpotifyProvider",
    "YTMusicProvider",
    "demo_provider",
]


def demo_mode() -> bool:
    return os.environ.get("MUSICBRIDGE_DEMO", "").lower() in ("1", "true", "yes", "on")


def get_provider(name: str, cfg: Config | None = None) -> Provider:
    cfg = cfg or Config.load()
    name = name.lower().strip()
    if demo_mode():
        if name not in ("spotify", "ytmusic"):
            raise ProviderError(f"unknown provider {name!r} (expected spotify or ytmusic)")
        return demo_provider(name)
    if name == "spotify":
        return SpotifyProvider.from_config(cfg)
    if name in ("ytmusic", "yt-music", "youtube"):
        return YTMusicProvider(cfg)
    raise ProviderError(f"unknown provider {name!r} (expected spotify or ytmusic)")
