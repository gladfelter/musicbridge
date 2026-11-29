import pytest

from musicbridge.db import Library
from musicbridge.discover import discover, gather, rank
from musicbridge.providers import demo as demo_mod
from musicbridge.providers.demo import DemoProvider
from musicbridge.textnorm import identity_key


@pytest.fixture
def provider(demo_env):
    demo_mod.reset_state()
    return DemoProvider(name="ytmusic")


def test_discovery_returns_ranked_candidates_without_seeds(provider):
    seeds = provider.get_playlist("Shoegaze").tracks
    result = discover(seeds, provider, limit=10, use_local=False)
    assert result.ranked
    assert len(result.ranked) <= 10
    seed_keys = {identity_key(t.title, t.artists) for t in seeds}
    assert not seed_keys & {identity_key(t.title, t.artists) for t in result.ranked}


def test_discovery_respects_artist_cap(provider):
    seeds = provider.get_playlist("Shoegaze").tracks
    result = discover(seeds, provider, limit=20, use_local=False, max_per_artist=1)
    artists = [t.artists[0] for t in result.ranked]
    assert len(artists) == len(set(artists))


def test_discovery_excludes_given_tracks(provider):
    seeds = provider.get_playlist("Shoegaze").tracks
    banned = provider.search(type(seeds[0])(title="Salt Window", artists=("Ivy & the Long Mile",)), limit=1)
    result = discover(seeds, provider, limit=20, use_local=False, exclude=banned)
    assert not {identity_key(t.title, t.artists) for t in banned} & {
        identity_key(t.title, t.artists) for t in result.ranked
    }


def test_ranking_prefers_popular_when_weights_say_so(provider):
    seeds = provider.get_playlist("Shoegaze").tracks
    bucket = gather(seeds, provider, per_seed=15, use_lastfm=False, use_local=False)
    popularity_ranked = rank(bucket, limit=5, similarity_weight=0.0, popularity_weight=1.0, max_per_artist=99)
    assert len(popularity_ranked) == 5
    pops = [c.popularity for c in popularity_ranked]
    assert pops == sorted(pops, reverse=True)


def test_local_co_occurrence_contributes(provider):
    library = Library()
    seeds = provider.get_playlist("Shoegaze").tracks[:1]
    library.upsert_playlist(provider.get_playlist("Shoegaze"))
    library.conn.commit()
    bucket = gather(seeds, provider, library=library, per_seed=5, use_lastfm=False, use_local=True)
    sources = {source for candidate in bucket.values() for source in candidate.sources}
    assert "playlist-cooccurrence" in sources
    library.close()


def test_write_then_iterate(provider, demo_env):
    """The core iteration loop: discover -> write -> use the new playlist as next seeds."""
    from musicbridge.providers.demo import DemoProvider as DP

    spotify = DP(name="spotify")
    seeds = provider.get_playlist("Shoegaze").tracks
    first = discover(seeds, provider, limit=6, use_local=False)
    created = spotify.create_playlist(
        "Iteration 1", [provider.search(t, limit=1)[0] for t in first.ranked if provider.search(t, limit=1)]
    )
    written = spotify.get_playlist(created.ref)
    assert len(written.tracks) >= 4

    second = discover(written.tracks, spotify, limit=6, use_local=False)
    assert second.ranked
    assert not {identity_key(t.title, t.artists) for t in written.tracks} & {
        identity_key(t.title, t.artists) for t in second.ranked
    }
