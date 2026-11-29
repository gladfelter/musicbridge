"""Fixtures for the fake self-check tests.

``tests/fakes`` is added to the import path so every test can import the fakes as
``tests.fakes.*``; the ``serve`` fixture starts a :class:`FakeServer` (and an
``httpx.Client`` pointed at it) and tears both down at the end of the test.
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator

import httpx
import pytest

PROJECT_ROOT = Path(__file__).resolve().parents[2]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tests.fakes.server import Fake, FakeServer  # noqa: E402  (after sys.path fix)

BEARER = {"Authorization": "Bearer test-token"}


@dataclass
class Served:
    """A fake, the loopback server hosting it, and a client pointed at it."""

    fake: Fake
    server: FakeServer
    client: httpx.Client

    @property
    def base_url(self) -> str:
        return self.server.base_url


@pytest.fixture
def serve() -> Iterator[Callable[..., Served]]:
    """Factory: ``serve(fake)`` -> :class:`Served`, cleaned up after the test."""
    servers: list[FakeServer] = []
    clients: list[httpx.Client] = []

    def _serve(fake: Fake, *, headers: dict[str, str] | None = BEARER) -> Served:
        server = FakeServer(fake).start()
        servers.append(server)
        # Loopback is plain HTTP; skipping TLS-context setup keeps per-test client
        # creation at ~0.4 ms instead of ~30 ms (spec §7.5 runtime budget).
        client = httpx.Client(
            base_url=server.base_url, headers=headers or {}, timeout=5.0, verify=False
        )
        clients.append(client)
        return Served(fake=fake, server=server, client=client)

    yield _serve
    for client in clients:
        client.close()
    for server in servers:
        server.close()


def json_of(response: httpx.Response) -> Any:
    """Parsed body, with the status code in the assertion message."""
    assert response.headers.get("content-type", "").startswith("application/json"), (
        f"non-JSON response {response.status_code}: {response.text[:200]!r}"
    )
    return response.json()
