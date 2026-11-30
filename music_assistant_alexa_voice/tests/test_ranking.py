"""pick_media ranking."""

import pytest

from app.ma_client import MusicAssistantClient, MusicAssistantError, NoArtistMatch, normalize

pick = MusicAssistantClient("http://ma.invalid", "token").pick_media


def item(name, uri, artist=None):
    out = {"name": name, "uri": uri}
    if artist:
        out["artists"] = [{"name": artist}]
    return out


GLASS = {
    "tracks": [item("Heat Waves", "spotify://track/heat", "Glass Animals"),
               item("Glass Animals", "spotify://track/ga-song", "Someone Else")],
    "albums": [item("Dreamland", "spotify://album/dream", "Glass Animals")],
    "artists": [item("Glass Animals", "spotify://artist/ga")],
    "playlists": [item("This Is Glass Animals", "spotify://playlist/this")],
}


def test_exact_artist_beats_exact_track():
    assert pick(GLASS, "glass animals")[:2] == ("spotify://artist/ga", "Glass Animals")


def test_exact_track_name():
    assert pick(GLASS, "heat waves") == ("spotify://track/heat", "Heat Waves by Glass Animals", False)


def test_playlist_beats_track_with_same_name():  # upstream issue #4
    result = {
        "tracks": [item("Classic Rock", "spotify://track/cr", "Band")],
        "playlists": [item("Classic Rock", "spotify://playlist/cr")],
    }
    assert pick(result, "classic rock")[0] == "spotify://playlist/cr"


def test_typed_request_only_considers_that_type():
    assert pick(GLASS, "glass animals", media_type="playlist")[0] == "spotify://playlist/this"


def test_loose_match_keeps_upstream_order():
    result = {
        "tracks": [item("Something Else", "spotify://track/x", "A")],
        "artists": [item("Another", "spotify://artist/y")],
    }
    assert pick(result, "nothing matches")[0] == "spotify://track/x"


def test_by_artist_prefers_that_artists_item():
    result = {"tracks": [item("Heat Waves", "spotify://track/cover", "Cover Band"),
                         item("Heat Waves", "spotify://track/heat", "Glass Animals")]}
    assert pick(result, "heat waves", by_artist="glass animals")[0] == "spotify://track/heat"


def test_by_artist_without_match_raises():
    result = {"tracks": [item("Stand", "spotify://track/stand", "R.E.M.")]}
    with pytest.raises(NoArtistMatch):
        pick(result, "stand", by_artist="me")


def test_artist_radio_flag():
    assert pick(GLASS, "glass animals", artist_radio=True)[2] is True
    assert pick(GLASS, "glass animals")[2] is False


def test_no_results_raises():
    with pytest.raises(MusicAssistantError):
        pick({}, "anything")


def test_normalize():
    assert normalize("The  Beatles!") == "beatles"
    assert normalize("AC/DC") == "ac dc"
