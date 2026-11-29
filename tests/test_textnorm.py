from musicbridge.textnorm import (
    clean_artist,
    clean_title,
    identity_key,
    primary_artist,
    split_artists,
    strip_accents,
)


def test_clean_title_drops_remaster_noise():
    assert clean_title("Glass Corridor (Remastered 2019)") == "glass corridor"
    assert clean_title("Glass Corridor - Remastered") == "glass corridor"
    assert clean_title("Glass Corridor [2011 Remaster]") == "glass corridor"
    assert clean_title("Pale Receiver - Live at Kenmore Hall") == "pale receiver"


def test_clean_title_keeps_meaningful_parentheticals():
    assert clean_title("(Don't Fear) The Reaper") == "don t fear the reaper"
    # A title whose parenthetical is the song name must not vanish entirely
    assert clean_title("Song (Reprise)") == "song"


def test_clean_title_normalises_accents_and_punctuation():
    assert clean_title("Rue des Lumières") == "rue des lumieres"
    assert clean_title("Small Hours, Long Table") == "small hours long table"
    assert strip_accents("Beyoncé") == "Beyonce"


def test_primary_artist_handles_collaborations():
    assert primary_artist("Ivy & the Long Mile") == "ivy the long mile"
    assert primary_artist("Cato Mercer feat. Niloufar Rahimi") == "cato mercer"
    assert primary_artist("Cato Mercer, Niloufar Rahimi") == "cato mercer"


def test_split_artists():
    assert split_artists("Cato Mercer feat. Niloufar Rahimi") == ("Cato Mercer", "Niloufar Rahimi")
    # "&" is intentionally not a separator: it is part of many single artist names.
    assert split_artists("Ivy & the Long Mile") == ("Ivy & the Long Mile",)


def test_clean_artist_strips_topic_channels():
    assert clean_artist("Marlowe Vane - Topic") == "marlowe vane"


def test_identity_key_is_platform_independent():
    a = identity_key("Glass Corridor (Remastered 2019)", ("Marlowe Vane",))
    b = identity_key("Glass Corridor", ("Marlowe Vane",))
    c = identity_key("Glass Corridor", ("Marlowe Vane", "Guest Rapper"))
    assert a == b == c
    assert a != identity_key("Glass Corridor", ("Someone Else",))
