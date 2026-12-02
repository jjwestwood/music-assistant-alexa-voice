"""pick_media ranking."""

import pytest

from app.ma_client import (
    MusicAssistantClient,
    MusicAssistantError,
    NoArtistMatch,
    in_library,
    merge_results,
    normalize,
)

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


def test_own_playlist_beats_track_with_same_name():  # upstream issue #4
    result = {
        "tracks": [item("Classic Rock", "spotify://track/cr", "Band")],
        "playlists": [{"name": "Classic Rock", "uri": "library://playlist/7", "provider": "library"}],
    }
    assert pick(result, "classic rock")[0] == "library://playlist/7"


def test_strangers_playlist_does_not_beat_the_song():
    result = {
        "tracks": [item("Heat Waves", "spotify://track/heat", "Glass Animals")],
        "playlists": [item("Heat Waves", "spotify://playlist/someone")],
    }
    assert pick(result, "heat waves")[0] == "spotify://track/heat"


def test_typed_request_only_considers_that_type():
    assert pick(GLASS, "glass animals", media_type="playlist")[0] == "spotify://playlist/this"


def test_loose_match_keeps_upstream_order():
    # Partial name matches only: upstream's order (track before artist) decides.
    result = {
        "tracks": [item("Love Songs Remastered", "spotify://track/x", "A")],
        "artists": [item("Love Songs Band", "spotify://artist/y")],
    }
    assert pick(result, "love songs")[0] == "spotify://track/x"


def test_no_match_at_all_is_nothing_found():
    # Changed 2 Dec 2026: a result that shares nothing with the request is never played.
    from app.ma_client import NothingFound
    result = {
        "tracks": [item("Something Else", "spotify://track/x", "A")],
        "artists": [item("Another", "spotify://artist/y")],
    }
    with pytest.raises(NothingFound):
        pick(result, "nothing matches")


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


def test_near_spelling_counts_as_a_name_match():
    # Only a catalogue "Slipknot Jon" exists; Alexa heard "john".
    result = {
        "tracks": [item("Wait and Bleed", "spotify://track/wab", "Slipknot")],
        "playlists": [item("Slipknot Jon", "spotify://playlist/jon")],
    }
    assert pick(result, "slipknot john")[0] == "spotify://playlist/jon"


def test_library_near_match_beats_catalogue_exact_match():
    result = {"playlists": [
        {"name": "Slipknot John", "uri": "spotify://playlist/stranger", "provider": "spotify"},
        {"name": "Slipknot Jon", "uri": "library://playlist/313", "provider": "library"},
    ]}
    assert pick(result, "slipknot john")[0] == "library://playlist/313"


def test_library_flag_from_provider_mappings():
    assert in_library({"provider": "library"})
    assert in_library({"provider": "spotify", "provider_mappings": [{"in_library": True}]})
    assert not in_library({"provider": "spotify", "provider_mappings": [{"in_library": None}]})


def test_library_partial_match_gets_no_bonus():
    result = {
        "albums": [item("Heat", "spotify://album/heat", "Someone")],
        "tracks": [{"name": "Heat Waves Remix Collection", "uri": "library://track/1",
                    "provider": "library"}],
    }
    assert pick(result, "heat")[0] == "spotify://album/heat"


def test_by_artist_with_near_title():
    result = {"tracks": [item("Heat Wave", "spotify://track/heat", "Glass Animals")]}
    assert pick(result, "heat waves", by_artist="glass animals")[0] == "spotify://track/heat"


def test_merge_results_keeps_order():
    merged = merge_results({"playlists": [1]}, {"playlists": [2], "tracks": [3]}, {})
    assert merged == {"playlists": [1, 2], "tracks": [3]}


def test_corroborated_song_beats_lone_album_with_same_name():
    # Live search for "heat waves", 2026-11-30.
    result = {
        "albums": [item("Heat Waves", "spotify://album/dr", "Daniel Robinson")],
        "tracks": [item("Heat Waves", "spotify://track/ga1", "Glass Animals"),
                   item("Heat Waves", "spotify://track/ga2", "Glass Animals"),
                   item("Heat Waves", "spotify://track/ga3", "Glass Animals")],
        "playlists": [item("Heat Waves", "spotify://playlist/someone")],
    }
    assert pick(result, "heat waves")[0] == "spotify://track/ga1"


def test_corroborated_album_beats_lone_artist_with_same_name():
    # Live search for "dreamland", 2026-11-30.
    result = {
        "artists": [item("Dreamland", "spotify://artist/dreamland")],
        "albums": [item("Dreamland", "spotify://album/ga1", "Glass Animals"),
                   item("Dreamland", "spotify://album/ga2", "Glass Animals"),
                   item("Dreamland", "spotify://album/bb", "Black Box")],
        "tracks": [item("Dreamland", "spotify://track/ga", "Glass Animals"),
                   item("Dreamland", "spotify://track/fox", "Fox Stevenson")],
    }
    assert pick(result, "dreamland")[0] == "spotify://album/ga1"


def test_popular_song_beats_uncorroborated_artist():
    # Live search for "duality", 2026-11-30.
    song = item("Duality", "spotify://track/duality", "Slipknot")
    song["metadata"] = {"popularity": 74}
    result = {"artists": [item("Duality", "spotify://artist/duality"),
                          item("DUALITY", "spotify://artist/duality-caps")],
              "tracks": [song]}
    assert pick(result, "duality")[0] == "spotify://track/duality"


def test_popularity_does_not_override_corroboration():
    song = item("Dreamland", "spotify://track/ga", "Glass Animals")
    song["metadata"] = {"popularity": 55}
    result = {
        "albums": [item("Dreamland", "spotify://album/ga1", "Glass Animals"),
                   item("Dreamland", "spotify://album/ga2", "Glass Animals")],
        "tracks": [song],
    }
    assert pick(result, "dreamland")[0] == "spotify://album/ga1"


def test_band_beats_its_self_titled_album():
    # Live search for "slipknot", 2026-11-30: two editions of the album "Slipknot".
    result = {
        "artists": [item("Slipknot", "spotify://artist/slipknot")],
        "albums": [item("Slipknot", "spotify://album/st", "Slipknot"),
                   item("Slipknot", "spotify://album/st-10th", "Slipknot")],
    }
    assert pick(result, "slipknot")[0] == "spotify://artist/slipknot"



def test_short_names_are_not_partial_matches():
    from app.ma_client import _match_level
    assert _match_level(item("Me", "x"), "stand by me", None) == 0
    assert _match_level(item("Stand", "x"), "stand by me", None) == 1
    assert _match_level(item("Stand by Me Forever", "x"), "stand by me", None) == 1


def test_duplicate_copies_of_one_item_count_once():
    # The same Glass Animals album returned twice (library + catalogue copy share a provider
    # ID) must not corroborate itself; Black Box's two different albums do corroborate.
    ga = {"name": "Dreamland", "uri": "spotify://album/ga", "provider": "spotify",
          "item_id": "ga", "artists": [{"name": "Glass Animals"}]}
    ga_copy = {"name": "Dreamland", "uri": "library://album/1", "provider": "library",
               "artists": [{"name": "Glass Animals"}],
               "provider_mappings": [{"provider_domain": "spotify", "item_id": "ga"}]}
    result = {"albums": [ga, ga_copy,
                         item("Dreamland", "spotify://album/bb1", "Black Box"),
                         item("Dreamland", "spotify://album/bb2", "Black Box")]}
    # Library bonus aside (the copy is in the library), compare the catalogue items only:
    uri = pick({"albums": [ga, dict(ga_copy, provider="spotify", uri="spotify://album/ga")]
                + result["albums"][2:]}, "dreamland")[0]
    assert uri == "spotify://album/bb1"


def test_different_versions_still_corroborate():
    result = {
        "albums": [item("Heat Waves", "spotify://album/dr", "Daniel Robinson")],
        "tracks": [dict(item("Heat Waves", "spotify://track/ga1", "Glass Animals"), item_id="ga1"),
                   dict(item("Heat Waves", "spotify://track/ga2", "Glass Animals"), item_id="ga2")],
    }
    assert pick(result, "heat waves")[0] == "spotify://track/ga1"
