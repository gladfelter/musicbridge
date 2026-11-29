"""Integration-test fakes for the four external surfaces musicbridge talks to.

| Surface | Fake | Seam |
|---|---|---|
| Spotify Web API + Accounts | :class:`SpotifyFake` | loopback HTTP/JSON |
| YouTube Music | :class:`YTMusicFake` | ``ytmusicapi.YTMusic`` method level |
| last.fm | :class:`LastfmFake` | loopback HTTP/JSON |
| Google OAuth device flow | :class:`GoogleOAuthFake` | loopback HTTP/JSON |

Typical use::

    from tests.fakes import FakeServer, SpotifyFake, fake_env

    with FakeServer(SpotifyFake()) as server:
        ...  # server.base_url, server.requests

    with fake_env(spotify=SpotifyFake()) as env:
        assert env["MUSICBRIDGE_SPOTIFY_API_BASE"].endswith("/v1")

If a fake and the client disagree, the contract sources — not the client — decide;
see ``tests/fakes/CONTRACT-NOTES.md``.
"""

from .catalog import CatalogTrack, load_catalog
from .google_oauth_fake import GoogleOAuthFake
from .lastfm_fake import LastfmFake
from .server import ENV_VARS, Fake, FakeResponse, FakeServer, fake_env, json_response
from .spotify_fake import SpotifyFake
from .ytmusic_fake import YTMusicFake

__all__ = [
    "ENV_VARS",
    "CatalogTrack",
    "Fake",
    "FakeResponse",
    "FakeServer",
    "GoogleOAuthFake",
    "LastfmFake",
    "SpotifyFake",
    "YTMusicFake",
    "fake_env",
    "json_response",
    "load_catalog",
]
