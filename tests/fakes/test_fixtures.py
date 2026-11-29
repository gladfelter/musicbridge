"""Self-checks for the shared fixture catalog (spec §2.7, §7.1)."""

from __future__ import annotations

import json
from pathlib import Path

from tests.fakes.catalog import DATA_PATH, SPARSE_TITLES, load_catalog, slug

SOURCE_CATALOG = Path(__file__).resolve().parents[2] / "src" / "musicbridge" / "data" / "demo_catalog.json"


def test_snapshot_matches_the_project_catalog() -> None:
    assert DATA_PATH.is_file(), "fixture data must live in tests/fakes/data/"
    snapshot = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    if not SOURCE_CATALOG.is_file():  # pragma: no cover - layout guard
        return
    source = json.loads(SOURCE_CATALOG.read_text(encoding="utf-8"))
    assert snapshot == source, (
        "tests/fakes/data/demo_catalog.json is a snapshot of "
        "src/musicbridge/data/demo_catalog.json; re-copy it after editing the catalog"
    )


def test_catalog_ids_are_deterministic_and_unique() -> None:
    first = load_catalog()
    second = load_catalog()
    assert [track.isrc for track in first] == [track.isrc for track in second]
    assert len({track.spotify_id for track in first}) == len(first)
    assert len({track.video_id for track in first}) == len(first)
    assert first[0].spotify_id == "trk-DEMO00000001"
    assert first[0].video_id == "yt-copper-lantern"
    assert first[0].artist_id == "art-marlowe-vane"
    assert first[0].album_id == "alb-slow-transit"
    assert slug("Ivy & the Long Mile") == "ivy-the-long-mile"


def test_platform_variants_are_exposed() -> None:
    tracks = {track.title: track for track in load_catalog()}
    assert tracks["Glass Corridor"].spotify_title == "Glass Corridor (Remastered 2019)"
    assert tracks["Hazel Static"].ytmusic_title == "Hazel Static (Official Audio)"
    assert tracks["Copper Lantern"].spotify_title == "Copper Lantern"


def test_sparse_catalog_drops_exactly_the_named_tracks() -> None:
    full = load_catalog()
    sparse = load_catalog(sparse=True)
    assert len(full) - len(sparse) == len(SPARSE_TITLES)
    assert not {track.title for track in sparse} & set(SPARSE_TITLES)
