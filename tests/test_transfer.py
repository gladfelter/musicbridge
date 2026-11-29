import pytest

from musicbridge import transfer
from musicbridge.db import Library
from musicbridge.models import Track
from musicbridge.providers import demo as demo_mod
from musicbridge.providers.demo import DemoProvider


@pytest.fixture
def providers(demo_env):
    demo_mod.reset_state()
    return DemoProvider(name="ytmusic"), DemoProvider(name="spotify")


def test_transfer_plan_matches_everything_and_preserves_order(providers):
    ytm, spotify = providers
    playlist = ytm.get_playlist("Shoegaze")
    plan = transfer.plan_transfer(playlist, spotify)
    assert len(plan.matches) == len(playlist.tracks)
    assert len(plan.matched) == len(playlist.tracks)
    assert [m.source.title for m in plan.matches] == [t.title for t in playlist.tracks]
    assert [m.target.title for m in plan.matched] == [
        "Copper Lantern",
        "Glass Corridor (Remastered 2019)",
        "Ninth Street Bloom",
        "Undertow Cathedral",
    ]


def test_transfer_execute_writes_in_source_order(providers):
    ytm, spotify = providers
    playlist = ytm.get_playlist("Shoegaze")
    plan = transfer.plan_transfer(playlist, spotify, name="Shared")
    created = transfer.execute_transfer(plan, spotify)
    assert created.name == "Shared"
    written = spotify.get_playlist(created.ref)
    assert [t.title for t in written.tracks] == [m.target.title for m in plan.matched]


def test_transfer_reports_unmatched_tracks(providers):
    ytm, spotify = providers
    from musicbridge.models import Playlist, PlaylistRef

    salt = ytm.search(Track(title="Salt Window", artists=("Ivy & the Long Mile",)), limit=1)[0]
    playlist = Playlist(ref=PlaylistRef(name="One Missing", provider="ytmusic", provider_id="demo-ytmusic-x"), tracks=[salt])
    plan = transfer.plan_transfer(playlist, spotify, name="One Missing")
    assert len(plan.matches) == 1
    assert plan.unmatched, "Salt Window is intentionally absent from the demo Spotify catalog"
    assert plan.counts()["none"] == 1


def test_transfer_uses_cached_resolutions_on_second_run(providers):
    ytm, spotify = providers
    library = Library()
    playlist = ytm.get_playlist("Shoegaze")
    first = transfer.plan_transfer(playlist, spotify, library=library)
    second = transfer.plan_transfer(playlist, spotify, library=library)
    assert all(m.method == "cached" for m in second.matches)
    assert [m.target.provider_id for m in first.matched] == [m.target.provider_id for m in second.matched]
    library.close()


def test_report_csv_contains_every_decision(providers, tmp_path):
    ytm, spotify = providers
    plan = transfer.plan_transfer(ytm.get_playlist("Shoegaze"), spotify)
    path = transfer.write_report(plan, tmp_path / "report.csv")
    lines = path.read_text().strip().splitlines()
    assert lines[0].startswith("position,status,confidence")
    assert len(lines) == len(plan.matches) + 1


def test_execute_refuses_empty_playlist(providers):
    ytm, spotify = providers
    playlist = ytm.get_playlist("Shoegaze")
    plan = transfer.TransferPlan(source=playlist, target_name="Empty")
    with pytest.raises(ValueError):
        transfer.execute_transfer(plan, spotify)


def test_confidence_bands():
    from musicbridge.models import MatchResult

    source = Track(title="A", artists=("B",))
    target = Track(title="A", artists=("B",), provider="spotify", provider_id="1")
    assert MatchResult(source, target, 1.0, "isrc").confidence == "high"
    assert MatchResult(source, target, 0.85, "search").confidence == "medium"
    assert MatchResult(source, target, 0.7, "search").confidence == "low"
    assert MatchResult(source, None, 0.0, "none").confidence == "none"


def test_diff_order_flags_positional_drift():
    from musicbridge.models import Track

    expected = ["One", "Two", "Three"]
    actual = [Track(title="One", artists=("A",)), Track(title="Three", artists=("A",)), Track(title="Two", artists=("A",))]
    problems = transfer.diff_order(expected, actual)
    assert [index for index, _, _ in problems] == [1, 2]


def test_format_plan_mentions_counts_and_review_items(providers):
    ytm, spotify = providers
    from musicbridge.models import MatchResult, Playlist, PlaylistRef

    playlist = Playlist(ref=PlaylistRef(name="P", provider="ytmusic", provider_id="p"), tracks=[])
    plan = transfer.TransferPlan(source=playlist, target_name="copy")
    source = Track(title="Salt Window", artists=("Ivy & the Long Mile",))
    plan.matches = [MatchResult(source=source, target=None, score=0.3, method="none")]
    text = transfer.format_plan(plan)
    assert "Matched: 0/1" in text
    assert "Needs your eye" in text
    assert "Salt Window" in text
