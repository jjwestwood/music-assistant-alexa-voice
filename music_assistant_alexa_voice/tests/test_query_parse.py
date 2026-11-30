"""Room and artist splitting."""

from app.skill.query_parse import room_splits, split_by_artist, split_query_and_room


def test_room_splits_last_first():
    assert room_splits("love in the dark in the kitchen") == [
        ("love in the dark", "kitchen"), ("love", "dark in the kitchen")]
    assert room_splits("glass animals on the echo studio") == [("glass animals", "echo studio")]
    assert room_splits("heat waves") == []


def test_split_query_and_room_uses_the_last_split():
    assert split_query_and_room("love in the dark in the kitchen") == ("love in the dark", "kitchen")
    assert split_query_and_room("heat waves") == ("heat waves", None)


def test_split_by_artist_uses_the_last_by():
    assert split_by_artist("stand by me by ben e king") == ("stand by me", "ben e king")
    assert split_by_artist("stand by me") == ("stand", "me")
    assert split_by_artist("heat waves") == ("heat waves", None)
