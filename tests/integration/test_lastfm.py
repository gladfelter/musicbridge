"""Integration tests: last.fm client against the last.fm fake.

last.fm is optional enrichment, so the bar is "never break a transfer": every failure
mode must degrade to no signal instead of raising.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
import pytest

from musicbridge.models import Track
from musicbridge.similarity import LastFM

from tests.fakes.lastfm_fake import LastfmFake
from tests.fakes.server import FakeServer


@pytest.fixture
def fake():
    instance = LastfmFake(api_key="demo-lastfm-key")
    with FakeServer(instance):
        yield instance


@pytest.fixture
def lastfm(fake, monkeypatch):
    monkeypatch.setenv("MUSICBRIDGE_LASTFM_BASE", f"{fake.base_url}/2.0/")
    client = LastFM("demo-lastfm-key", client=httpx.Client(timeout=10))
    yield client
    client.close()


def seed_track() -> Track:
    return Track(title="Copper Lantern", artists=("Marlowe Vane",))


def test_similar_returns_mapped_tracks(lastfm, fake):
    similar = lastfm.similar(seed_track(), limit=5)
    assert similar
    assert all(track.title and track.artists for track in similar)
    assert all(track.provider is None for track in similar), "last.fm results carry no provider id"
    methods = {params.get("method") for params in fake.request_params}
    assert "track.getSimilar" in methods


def test_popularity_is_normalised_zero_to_one(lastfm, fake):
    value = lastfm.popularity(seed_track())
    assert value is not None
    assert 0.0 <= value <= 1.0
    assert {params.get("method") for params in fake.request_params} == {"track.getInfo"}


def test_unknown_track_yields_no_popularity(lastfm):
    assert lastfm.popularity(Track(title="Not In The Catalog", artists=("Nobody",))) is None


def test_invalid_api_key_disables_without_raising(monkeypatch, fake):
    monkeypatch.setenv("MUSICBRIDGE_LASTFM_BASE", f"{fake.base_url}/2.0/")
    client = LastFM("wrong-key", client=httpx.Client(timeout=10))
    assert client.similar(seed_track()) == []
    assert client.popularity(seed_track()) is None
    assert client.available is False  # disabled after the first rejected call
    client.close()


def test_unavailable_mode_is_a_no_op(monkeypatch, fake):
    monkeypatch.setenv("MUSICBRIDGE_LASTFM_BASE", f"{fake.base_url}/2.0/")
    client = LastFM(None, client=httpx.Client(timeout=10))
    assert client.available is False
    assert client.similar(seed_track()) == []
    assert fake.requests == []
    client.close()


def test_rate_limit_degrades_quietly_and_does_not_poison_the_cache(lastfm, fake):
    fake.rate_limit(times=1)
    assert lastfm.similar(seed_track()) == []
    # Following calls still work once the fake stops rate limiting: a transient failure
    # must not be cached as "this track has no similar tracks".
    assert lastfm.similar(seed_track())


def test_enrich_popularity_returns_keyed_map(lastfm):
    tracks = [seed_track(), Track(title="Glass Corridor", artists=("Marlowe Vane",))]
    values = lastfm.enrich_popularity(tracks, limit=5)
    assert values
    assert all(0.0 <= value <= 1.0 for value in values.values())
