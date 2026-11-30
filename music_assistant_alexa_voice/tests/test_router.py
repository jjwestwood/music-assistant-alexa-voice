"""Router behaviour against a fake Music Assistant."""

from __future__ import annotations

import pytest

from app.config import Settings
from app.ma_client import MusicAssistantClient, MusicAssistantError
from app.skill.router import AlexaSkillRouter

PLAYERS = [
    {"player_id": "echo-studio", "name": "Jonathan's Echo Studio", "provider": "alexa--abc"},
    {"player_id": "kitchen", "name": "Kitchen", "provider": "alexa--abc"},
    {"player_id": "sonos", "name": "Lounge Sonos", "provider": "sonos--1"},
    {"player_id": "upf877", "name": "[TV] Living room", "provider": "chromecast"},
    {"player_id": "Living room Dot", "name": "Living room Dot", "provider": "alexa"},
]


class FakeMA(MusicAssistantClient):
    def __init__(self, results, library=None):
        self.results = results
        self.library = library or {}
        self.library_queries: list[str] = []
        self.searches: list[tuple[str, list[str] | None]] = []
        self.played: list[tuple[str, str, bool]] = []

    def list_players(self):
        return PLAYERS

    def search(self, query, limit=5, media_types=None):
        self.searches.append((query, media_types))
        return self.results.get(query, {})

    def random_album(self):
        return {"name": "Hold Your Colour", "uri": "library://album/42",
                "artists": [{"name": "Pendulum"}]}

    def library_search(self, query, media_types=None, limit=50):
        self.library_queries.append(query)
        return self.library.get(query, {})

    def play_media(self, queue_id, media, *, radio_mode=False):
        self.played.append((queue_id, media, radio_mode))


class NowExecutor:
    def submit(self, fn):
        fn()


def settings(**kw):
    base = dict(ma_url="http://ma", ma_token="t", default_player_id="echo-studio")
    base.update(kw)
    return Settings(**base)


def request(intent, query=None, device="dev-kitchen"):
    slots = {"Query": {"name": "Query", "value": query}} if query else {}
    return {
        "context": {"System": {"device": {"deviceId": device}}},
        "request": {"type": "IntentRequest", "intent": {"name": intent, "slots": slots}},
    }


def song(name, artist, uri):
    return {"name": name, "uri": uri, "artists": [{"name": artist}]}


RESULTS = {
    "glass animals": {"artists": [{"name": "Glass Animals", "uri": "sp://artist/ga"}],
                      "tracks": [song("Heat Waves", "Glass Animals", "sp://track/heat")]},
    "love in the dark": {"tracks": [song("Love in the Dark", "Adele", "sp://track/litd")]},
    "stand": {"tracks": [song("Stand", "R.E.M.", "sp://track/stand")]},
    "stand by me": {"tracks": [song("Stand by Me", "Ben E. King", "sp://track/sbm")]},
    "heat waves": {"tracks": [song("Heat Waves", "Glass Animals", "sp://track/heat")]},
    "something in the way": {"tracks": [song("Something in the Way", "Nirvana", "sp://track/sitw")]},
    "stand by me": {"tracks": [song("Stand by Me", "Ben E. King", "sp://track/sbm")]},
}


LIBRARY = {
    "slipknot John": {"playlists": [{"name": "Slipknot Jon", "uri": "library://playlist/313",
                                     "provider": "library"}]},
}
RESULTS["slipknot John"] = {"playlists": [
    {"name": "Slipknot John", "uri": "sp://playlist/stranger", "provider": "spotify"},
    {"name": "Slipknot Jon", "uri": "sp://playlist/catalogue-copy", "provider": "spotify"},
]}


def make(**kw):
    ma = FakeMA(RESULTS, LIBRARY)
    return AlexaSkillRouter(settings(**kw), ma, executor=NowExecutor()), ma


def test_play_artist_on_default_echo_is_silent():
    router, ma = make()
    response = router.handle(request("PlayMusicIntent", "glass animals"))
    assert ma.played == [("echo-studio", "sp://artist/ga", False)]
    assert "outputSpeech" not in response["response"]
    assert response["response"]["shouldEndSession"] is True


def test_device_map_routes_to_the_echo_you_spoke_to():
    router, ma = make(device_map={"dev-kitchen": "kitchen"})
    router.handle(request("PlayMusicIntent", "glass animals"))
    assert ma.played[0][0] == "kitchen"


def test_non_alexa_player_gets_a_spoken_confirmation():
    router, ma = make(default_player_id="sonos")
    response = router.handle(request("PlayMusicIntent", "heat waves"))
    assert response["response"]["outputSpeech"]["text"] == "Playing Heat Waves by Glass Animals."


def test_room_in_query_routes_to_that_player():
    router, ma = make()
    router.handle(request("PlayMusicIntent", "glass animals in the kitchen"))
    assert ma.played == [("kitchen", "sp://artist/ga", False)]


def test_title_containing_in_is_not_a_room():
    router, ma = make()
    router.handle(request("PlayMusicIntent", "love in the dark"))
    assert ma.played == [("echo-studio", "sp://track/litd", False)]


def test_by_artist_split():
    router, ma = make()
    router.handle(request("PlayMusicIntent", "heat waves by glass animals"))
    assert ma.searches[0] == ("heat waves", ["track", "album"])
    assert ma.played == [("echo-studio", "sp://track/heat", False)]


def test_by_inside_a_title_falls_back_to_the_whole_phrase():
    router, ma = make()
    router.handle(request("PlayMusicIntent", "stand by me"))
    assert ma.played == [("echo-studio", "sp://track/sbm", False)]


def test_typed_intent_searches_one_type():
    router, ma = make()
    router.handle(request("PlayArtistIntent", "glass animals"))
    assert ma.searches == [("glass animals", ["artist"])]


def test_artist_radio_setting():
    router, ma = make(artist_radio=True)
    router.handle(request("PlayMusicIntent", "glass animals"))
    assert ma.played == [("echo-studio", "sp://artist/ga", True)]


def test_nothing_found_is_spoken():
    router, ma = make()
    response = router.handle(request("PlayMusicIntent", "zzzz"))
    assert "couldn't" in response["response"]["outputSpeech"]["text"]
    assert ma.played == []


def test_controls_use_the_mapped_player():
    router, ma = make(device_map={"dev-kitchen": "kitchen"})
    calls = []
    ma.pause = lambda queue_id: calls.append(queue_id)
    router.handle(request("AMAZON.PauseIntent"))
    assert calls == ["kitchen"]


def test_own_library_playlist_beats_a_strangers_exact_match():
    # Alexa heard "slipknot John"; the playlist in the library is "Slipknot Jon".
    router, ma = make()
    router.handle(request("PlayMusicIntent", "slipknot John"))
    assert ma.library_queries == ["slipknot John"]
    assert ma.played == [("echo-studio", "library://playlist/313", False)]


def test_room_prefers_the_echo_over_a_tv_with_the_same_room_name():
    router, ma = make()
    router.handle(request("PlayMusicIntent", "glass animals in the living room"))
    assert ma.played == [("Living room Dot", "sp://artist/ga", False)]


def test_room_with_the_and_partial_player_name():
    router, ma = make(default_player_id="kitchen")
    router.handle(request("PlayMusicIntent", "glass animals on the echo studio"))
    assert ma.played == [("echo-studio", "sp://artist/ga", False)]


def test_room_alias_is_normalised():
    router, ma = make(player_aliases={"the bedroom": "echo-studio"})
    router.handle(request("PlayMusicIntent", "glass animals in the bedroom"))
    assert ma.played == [("echo-studio", "sp://artist/ga", False)]


@pytest.mark.parametrize("phrase", ["something", "Something!", "some music", "surprise me"])
def test_vague_request_plays_a_random_album(phrase):
    router, ma = make()
    router.handle(request("PlayMusicIntent", phrase))
    assert ma.searches == []
    assert ma.played == [("echo-studio", "library://album/42", False)]


def test_vague_request_with_a_room():
    router, ma = make()
    router.handle(request("PlayMusicIntent", "something in the kitchen"))
    assert ma.played == [("kitchen", "library://album/42", False)]


def test_vague_request_spoken_confirmation_on_non_alexa_player():
    router, ma = make(default_player_id="sonos")
    response = router.handle(request("PlayMusicIntent", "anything"))
    assert response["response"]["outputSpeech"]["text"] == (
        "Playing a random album: Hold Your Colour by Pendulum."
    )


def test_typed_intent_is_never_vague():
    router, ma = make()
    router.handle(request("PlaySongIntent", "something"))
    assert ma.searches == [("something", ["track"])]



# -- regressions from the 2026-11-30 review ---------------------------------------------------

def test_something_in_the_way_is_a_song_not_a_vague_request():
    router, ma = make()
    response = router.handle(request("PlayMusicIntent", "something in the way"))
    assert ma.played == [("echo-studio", "sp://track/sitw", False)]
    assert "outputSpeech" not in response["response"]


def test_room_is_taken_from_the_last_in():
    router, ma = make()
    router.handle(request("PlayMusicIntent", "love in the dark in the kitchen"))
    assert ma.played == [("kitchen", "sp://track/litd", False)]


def test_by_artist_splits_at_the_last_by():
    router, ma = make()
    ma.results["stand by me"] = {"tracks": [song("Stand by Me", "Ben E. King", "sp://track/sbm")]}
    router.handle(request("PlayMusicIntent", "stand by me by ben e king"))
    assert ma.searches[0] == ("stand by me", ["track", "album"])
    assert ma.played == [("echo-studio", "sp://track/sbm", False)]


def test_by_artist_is_not_beaten_by_a_library_item_by_someone_else():
    router, ma = make()
    ma.library["heat waves"] = {"tracks": [{"name": "Heat Waves", "uri": "library://track/9",
                                            "provider": "library",
                                            "artists": [{"name": "Someone Else"}]}]}
    router.handle(request("PlayMusicIntent", "heat waves by glass animals"))
    assert ma.played == [("echo-studio", "sp://track/heat", False)]


@pytest.mark.parametrize("intent,method", [
    ("AMAZON.PauseIntent", "pause"), ("AMAZON.StopIntent", "stop"),
    ("NextTrackIntent", "next_track"), ("AMAZON.ResumeIntent", "play"),
])
def test_controls_on_an_echo_are_silent(intent, method):
    router, ma = make()
    calls = []
    setattr(ma, method, lambda queue_id: calls.append(queue_id))
    response = router.handle(request(intent))
    assert calls == ["echo-studio"]
    assert "outputSpeech" not in response["response"]


def test_controls_on_other_players_are_spoken():
    router, ma = make(default_player_id="sonos")
    ma.pause = lambda queue_id: None
    response = router.handle(request("AMAZON.PauseIntent"))
    assert response["response"]["outputSpeech"]["text"] == "Paused."


def test_launch_survives_music_assistant_errors():
    router, ma = make()

    def down():
        raise RuntimeError("MA unreachable")

    ma.list_players = down
    body = {"request": {"type": "LaunchRequest"}}
    assert "couldn't reach" in router.handle(body)["response"]["outputSpeech"]["text"]


def test_launch_names_the_player():
    router, ma = make()
    text = router.handle({"request": {"type": "LaunchRequest"}})["response"]["outputSpeech"]["text"]
    assert text == "Ready. Ask me to play something on Jonathan's Echo Studio."
