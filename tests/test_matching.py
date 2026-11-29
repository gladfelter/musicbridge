from musicbridge.matching import resolve, score_pair, version_tags
from musicbridge.models import Track


def t(title, artists=("Marlowe Vane",), **kwargs):
    return Track(title=title, artists=artists, **kwargs)


def test_isrc_short_circuits():
    score, reason = score_pair(t("Totally Different", isrc="US1234567890"), t("Other Name", isrc="US1234567890"))
    assert score == 1.0
    assert reason == "isrc"


def test_remastered_variant_matches_high():
    source = t("Glass Corridor", duration_ms=271000)
    candidate = t("Glass Corridor (Remastered 2019)", duration_ms=271000)
    result = resolve(source, [candidate])
    assert result.matched
    assert result.score > 0.95
    assert result.confidence == "high"


def test_live_version_is_penalised():
    studio = t("Pale Receiver", duration_ms=302000)
    live = t("Pale Receiver - Live at Kenmore Hall", duration_ms=302000)
    score_live, _ = score_pair(studio, live)
    studio_dup = t("Pale Receiver", duration_ms=302000)
    score_same, _ = score_pair(studio, studio_dup)
    assert score_live < score_same
    assert version_tags(live) == {"live"}


def test_wrong_artist_does_not_match():
    source = t("Copper Lantern")
    candidate = t("Copper Lantern", artists=("Completely Different Band",))
    result = resolve(source, [candidate])
    assert result.score < 0.78


def test_duration_mismatch_lowers_score():
    source = t("Night Cargo", duration_ms=255000)
    similar = t("Night Cargo", duration_ms=257000)
    longer = t("Night Cargo", duration_ms=420000)
    assert score_pair(source, similar)[0] > score_pair(source, longer)[0]


def test_resolve_picks_best_candidate_and_reports_runner_up():
    source = t("Ninth Street Bloom", artists=("Ivy & the Long Mile",), duration_ms=258000)
    candidates = [
        t("Ninth Street Bloom", artists=("Cover Band",), duration_ms=300000),
        t("Ninth Street Bloom", artists=("Ivy & the Long Mile",), duration_ms=258000),
        t("Unrelated Song", artists=("Ivy & the Long Mile",)),
    ]
    result = resolve(source, candidates)
    assert result.matched
    assert result.target is not None
    assert result.target.artists == ("Ivy & the Long Mile",)
    assert result.runner_up is not None


def test_resolve_returns_none_when_nothing_is_close():
    source = t("Copper Lantern")
    result = resolve(source, [t("Zebra Jazz Odyssey", artists=("Nobody",))])
    assert not result.matched
    assert result.method == "none"


def test_no_candidates():
    result = resolve(t("Anything"), [])
    assert not result.matched
    assert result.score == 0.0
