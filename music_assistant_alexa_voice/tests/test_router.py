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


# -- rooms guessed from inside a query (review 2 Dec 2026) ---------------------------------
# The real player names on jarvis, so word matching is tested against what Alexa will meet.
REAL_PLAYERS = [
    {"player_id": "Jonathan's Echo Studio", "name": "Jonathan's Echo Studio", "provider": "alexa"},
    {"player_id": "Kitchen", "name": "Kitchen", "provider": "alexa"},
    {"player_id": "Office", "name": "Office", "provider": "alexa"},
    {"player_id": "Living room Dot", "name": "Living room Dot", "provider": "alexa"},
    {"player_id": "Jonathan's Samsung Soundbar Q950A", "name": "Jonathan's Samsung Soundbar Q950A",
     "provider": "alexa"},
    {"player_id": "up102b411fa5a0", "name": "Samsung Soundbar Q950A", "provider": "universal_player"},
    {"player_id": "upf877b897bb68", "name": "[TV] Living room", "provider": "universal_player",
     "available": False},
    {"player_id": "upf8b95a39dc8a", "name": "[LG] webOS TV UN71006LB", "provider": "universal_player"},
    {"player_id": "b74ac6c6", "name": "Jon's bedroom TV", "provider": "chromecast--nJaSfAUj",
     "available": False},
]


class RealPlayersMA(FakeMA):
    def __init__(self, results, library=None):
        super().__init__(results, library)
        self.resumed: list[str] = []
        self.stopped: list[str] = []
        self.paused: list[str] = []

    def list_players(self):
        return REAL_PLAYERS

    def play(self, queue_id):
        self.resumed.append(queue_id)

    def stop(self, queue_id):
        self.stopped.append(queue_id)

    def pause(self, queue_id):
        self.paused.append(queue_id)


def popular(name, artist, uri, popularity=70):
    return {**song(name, artist, uri), "metadata": {"popularity": popularity}}


REAL_RESULTS = {
    "elephant": {"tracks": [song("Elephant", "Tame Impala", "sp://track/elephant")]},
    "elephant in the room": {"tracks": [song("Elephant in the Room", "Someone", "sp://track/eitr")]},
    "heat waves": {"tracks": [popular("Heat Waves", "Glass Animals", "sp://track/heat")]},
    "heat waves in the kitchen": {"tracks": [song("Heat Waves", "Glass Animals", "sp://track/heat")]},
    "dancing in the kitchen": {"tracks": [
        popular("Dancing in the Kitchen", "LANY", "sp://track/ditk")]},
    "dancing": {"tracks": [song("Dancing", "Someone", "sp://track/dancing")]},
    "jazz": {"playlists": [{"name": "Jazz Classics", "uri": "sp://playlist/jazz"}]},
    "jazz in the kitchen": {
        "playlists": [{"name": "Jazz in the Kitchen", "uri": "sp://playlist/stranger"}],
        "albums": [song("Jazz in the Kitchen", "Obscure Trio", "sp://album/obscure")]},
    "hello in the do": {"tracks": [song("Hello in the Do", "Someone", "sp://track/hitd")]},
    "hello": {"tracks": [song("Hello", "Adele", "sp://track/hello")]},
    "glass animals": {"artists": [{"name": "Glass Animals", "uri": "sp://artist/ga"}]},
}
REAL_LIBRARY = {
    "kitchen": {"albums": [{"name": "Supper in the Kitchen", "uri": "library://album/7",
                            "provider": "library"}]},
}


def make_real(**kw):
    ma = RealPlayersMA(REAL_RESULTS, REAL_LIBRARY)
    base = dict(default_player_id="Jonathan's Echo Studio")
    base.update(kw)
    return AlexaSkillRouter(settings(**base), ma, executor=NowExecutor()), ma


def test_room_is_not_guessed_from_the_word_room():
    router, ma = make_real()
    router.handle(request("PlayMusicIntent", "elephant in the room"))
    assert ma.played == [("Jonathan's Echo Studio", "sp://track/eitr", False)]


def test_guessed_room_must_be_whole_words_of_a_player_name():
    router, ma = make_real()
    router.handle(request("PlayMusicIntent", "hello in the do"))   # "do" is inside "Dot"
    assert ma.played == [("Jonathan's Echo Studio", "sp://track/hitd", False)]


def test_known_song_title_beats_a_guessed_room():
    router, ma = make_real()
    router.handle(request("PlayMusicIntent", "dancing in the kitchen"))
    assert ma.played == [("Jonathan's Echo Studio", "sp://track/ditk", False)]


def test_strangers_playlist_or_obscure_album_does_not_beat_a_room():
    router, ma = make_real()
    router.handle(request("PlayMusicIntent", "jazz in the kitchen"))
    assert ma.played == [("Kitchen", "sp://playlist/jazz", False)]


def test_library_title_beats_a_guessed_room():
    router, ma = make_real()
    ma.library["supper in the kitchen"] = REAL_LIBRARY["kitchen"]
    ma.results["supper in the kitchen"] = {}
    router.handle(request("PlayMusicIntent", "supper in the kitchen"))
    assert ma.played == [("Jonathan's Echo Studio", "library://album/7", False)]


def test_real_room_requests_still_work():
    router, ma = make_real()
    router.handle(request("PlayMusicIntent", "heat waves in the kitchen"))
    router.handle(request("PlayMusicIntent", "glass animals in the living room"))
    router.handle(request("PlayMusicIntent", "hello on the soundbar"))
    router.handle(request("PlayMusicIntent", "hello in the office"))
    assert [p[0] for p in ma.played] == [
        "Kitchen", "Living room Dot", "Jonathan's Samsung Soundbar Q950A", "Office"]


def test_explicit_room_slot_still_allows_partial_names():
    router, ma = make_real()
    body = request("PlayInRoomIntent")
    body["request"]["intent"]["slots"] = {"Room": {"name": "Room", "value": "studio"}}
    router.handle(body)
    assert ma.resumed == ["Jonathan's Echo Studio"]


# -- "play in the <room>" and ending a conversation -------------------------------------------

def room_request(room):
    body = request("PlayInRoomIntent")
    body["request"]["intent"]["slots"] = {"Room": {"name": "Room", "value": room}}
    return body


def test_play_in_room_on_an_echo_is_silent_and_runs_after_the_reply():
    submitted = []

    class LaterExecutor:
        def submit(self, fn):
            submitted.append(fn)

    ma = RealPlayersMA(REAL_RESULTS, REAL_LIBRARY)
    router = AlexaSkillRouter(settings(default_player_id="Office", device_map={"dev-kitchen": "Kitchen"}),
                              ma, executor=LaterExecutor())
    response = router.handle(room_request("kitchen"))   # said to the Kitchen Echo itself
    assert "outputSpeech" not in response["response"]
    assert ma.resumed == []          # nothing ran before the reply
    submitted[0]()
    assert ma.resumed == ["Kitchen"]


def test_play_in_room_on_other_players_is_spoken():
    router, ma = make_real()
    response = router.handle(room_request("LG webOS TV"))
    assert ma.resumed == ["upf8b95a39dc8a"]
    assert response["response"]["outputSpeech"]["text"].startswith("Playing on")


@pytest.mark.parametrize("intent", ["AMAZON.CancelIntent", "AMAZON.StopIntent"])
def test_cancel_inside_a_conversation_leaves_the_music_alone(intent):
    router, ma = make_real()
    body = request(intent)
    body["session"] = {"new": False, "attributes": {"active_player_id": "Kitchen"}}
    response = router.handle(body)
    assert ma.stopped == []
    assert response["response"]["shouldEndSession"] is True
    assert "outputSpeech" not in response["response"]


@pytest.mark.parametrize("intent", ["AMAZON.CancelIntent", "AMAZON.StopIntent"])
def test_ask_jarvis_to_stop_still_stops(intent):
    router, ma = make_real()
    body = request(intent)
    body["session"] = {"new": True}
    router.handle(body)
    assert ma.stopped == ["Jonathan's Echo Studio"]


@pytest.mark.parametrize("phrase", ["music in the kitchen", "music in kitchen"])
def test_play_music_in_a_room_plays_a_random_album_there(phrase):
    # "play music in the kitchen" reaches PlayMusicIntent ("play {Query}"), not PlayInRoomIntent.
    # Said to the Kitchen Echo itself, so it stays silent for MA's hand-off.
    router, ma = make_real(device_map={"dev-kitchen": "Kitchen"})
    response = router.handle(request("PlayMusicIntent", phrase))
    assert ma.played == [("Kitchen", "library://album/42", False)]
    assert "outputSpeech" not in response["response"]


# -- "stop / pause in the <room>" (2 Dec 2026: "ask jarvis to stop in the kitchen" from the Office
# matched PlayInRoomIntent and resumed the Kitchen instead) -------------------------------------
PAIRED = {"dev-office": "Office", "dev-kitchen": "Kitchen"}


def room_intent(intent, room, device):
    body = request(intent, device=device)
    if room:
        body["request"]["intent"]["slots"] = {"Room": {"name": "Room", "value": room}}
    return body


@pytest.mark.parametrize("intent,attr,spoken", [
    ("StopInRoomIntent", "stopped", "Stopping Kitchen."),
    ("PauseInRoomIntent", "paused", "Pausing Kitchen."),
])
def test_stop_or_pause_another_room_from_this_echo(intent, attr, spoken):
    router, ma = make_real(default_player_id="Office", device_map=PAIRED)
    response = router.handle(room_intent(intent, "kitchen", "dev-office"))
    assert getattr(ma, attr) == ["Kitchen"]
    assert ma.resumed == [] and ma.played == []
    assert response["response"]["outputSpeech"]["text"] == spoken


def test_stop_in_the_room_you_are_in_is_silent():
    router, ma = make_real(default_player_id="Office", device_map=PAIRED)
    response = router.handle(room_intent("StopInRoomIntent", "kitchen", "dev-kitchen"))
    assert ma.stopped == ["Kitchen"]
    assert "outputSpeech" not in response["response"]


def test_play_in_another_room_is_confirmed_aloud():
    router, ma = make_real(default_player_id="Office", device_map=PAIRED)
    response = router.handle(room_intent("PlayInRoomIntent", "kitchen", "dev-office"))
    assert ma.resumed == ["Kitchen"]
    assert response["response"]["outputSpeech"]["text"] == "Playing on Kitchen."


def test_stop_in_room_uses_aliases_and_partial_names():
    router, ma = make_real(default_player_id="Office", device_map=PAIRED,
                           player_aliases={"bedroom": "Jonathan's Echo Studio"})
    router.handle(room_intent("StopInRoomIntent", "bedroom", "dev-office"))
    router.handle(room_intent("StopInRoomIntent", "living room", "dev-office"))
    assert ma.stopped == ["Jonathan's Echo Studio", "Living room Dot"]


def test_stop_in_room_without_a_room_asks_which():
    router, ma = make_real(default_player_id="Office", device_map=PAIRED)
    response = router.handle(room_intent("StopInRoomIntent", None, "dev-office"))
    assert ma.stopped == []
    assert response["response"]["outputSpeech"]["text"] == "Which room should I stop?"
    assert response["response"]["shouldEndSession"] is False


def test_models_have_the_room_controls():
    import json, pathlib
    for loc in ("en-GB", "en-US"):
        model = json.loads(pathlib.Path(f"skill/interaction-model/{loc}.json").read_text())
        intents = {i["name"]: i for i in model["interactionModel"]["languageModel"]["intents"]}
        assert "stop in the {Room}" in intents["StopInRoomIntent"]["samples"]
        assert "pause in the {Room}" in intents["PauseInRoomIntent"]["samples"]
        assert not any(s.startswith(("stop", "pause")) for s in intents["PlayInRoomIntent"]["samples"])



# -- second review pass (2 Dec 2026) ---------------------------------------------------------
class HeldExecutor:
    """Collects jobs without running them: plays stuck waiting for a throttled MA."""
    def __init__(self):
        self.jobs = []

    def submit(self, fn):
        self.jobs.append(fn)


@pytest.mark.parametrize("intent,attr", [
    ("AMAZON.ResumeIntent", "resumed"), ("AMAZON.PauseIntent", "paused"),
    ("AMAZON.StopIntent", "stopped"),
])
def test_plain_controls_run_after_the_reply(intent, attr):
    held = HeldExecutor()
    ma = RealPlayersMA(REAL_RESULTS, REAL_LIBRARY)
    router = AlexaSkillRouter(settings(default_player_id="Kitchen"), ma,
                              executor=HeldExecutor(), control_executor=held)
    response = router.handle(request(intent))
    assert getattr(ma, attr) == []          # MA not called before the reply
    assert "outputSpeech" not in response["response"]
    held.jobs[0]()
    assert getattr(ma, attr) == ["Kitchen"]


def test_a_stop_is_not_queued_behind_stuck_plays():
    plays = HeldExecutor()
    ma = RealPlayersMA(REAL_RESULTS, REAL_LIBRARY)
    router = AlexaSkillRouter(settings(default_player_id="Office", device_map=PAIRED), ma,
                              executor=plays, control_executor=NowExecutor())
    router.handle(request("PlayMusicIntent", "heat waves in the kitchen", device="dev-office"))
    router.handle(request("PlayMusicIntent", "glass animals in the kitchen", device="dev-office"))
    router.handle(room_intent("StopInRoomIntent", "kitchen", "dev-office"))
    assert len(plays.jobs) == 2 and ma.played == []   # both plays still waiting
    assert ma.stopped == ["Kitchen"]                  # the stop went through anyway


def test_play_on_another_rooms_echo_is_confirmed_aloud():
    router, ma = make_real(default_player_id="Office", device_map=PAIRED)
    response = router.handle(request("PlayMusicIntent", "heat waves in the kitchen", device="dev-office"))
    assert ma.played == [("Kitchen", "sp://track/heat", False)]
    assert response["response"]["outputSpeech"]["text"] == "Playing Heat Waves by Glass Animals on Kitchen."


def test_random_album_in_another_room_is_confirmed_aloud():
    router, ma = make_real(default_player_id="Office", device_map=PAIRED)
    response = router.handle(request("PlayMusicIntent", "something in the kitchen", device="dev-office"))
    assert ma.played == [("Kitchen", "library://album/42", False)]
    assert response["response"]["outputSpeech"]["text"].startswith("Playing a random album on Kitchen")


def test_play_on_this_echo_stays_silent():
    router, ma = make_real(default_player_id="Office", device_map=PAIRED)
    for body in (request("PlayMusicIntent", "heat waves", device="dev-office"),
                 request("PlayMusicIntent", "heat waves in the kitchen", device="dev-kitchen")):
        assert "outputSpeech" not in router.handle(body)["response"]


# -- 2 Dec 2026 17:16: MA's Spotify search timed out and "heat waves in the kitchen" played a
# BBC Sounds programme that shares nothing with the request ----------------------------------
def test_leftover_results_with_no_name_match_are_never_played():
    router, ma = make_real()
    ma.results["heat waves"] = {"tracks": [
        {"name": "Farmwatch • Farm to Fork (26/07/26)", "uri": "bbc_sounds://track/p0p0gmjg",
         "artists": [{"name": "BBC Radio 4"}]}]}
    response = router.handle(request("PlayMusicIntent", "heat waves"))
    assert ma.played == []
    assert response["response"]["outputSpeech"]["text"] == (
        "I couldn't find heat waves just now. Try again in a moment.")


def test_a_track_by_the_named_artist_still_plays_without_a_name_match():
    router, ma = make_real()
    ma.results["tame impala"] = {"tracks": [song("Elephant", "Tame Impala", "sp://track/elephant")]}
    router.handle(request("PlayMusicIntent", "tame impala"))
    assert ma.played == [("Jonathan's Echo Studio", "sp://track/elephant", False)]


def test_controls_wait_as_long_as_plays_for_music_assistant():
    from app import ma_client as mc

    class Recorder(MusicAssistantClient):
        def __init__(self):
            self.timeouts = {}

        def command(self, name, args=None, *, timeout=None):
            self.timeouts[name] = timeout

    rec = Recorder()
    for method in ("pause", "play", "stop", "next_track", "previous_track"):
        getattr(rec, method)("Kitchen")
    assert set(rec.timeouts.values()) == {mc.CONTROL_TIMEOUT}
    assert mc.CONTROL_TIMEOUT >= 90


def test_nothing_found_names_the_query_searched_not_the_room():
    router, ma = make_real(device_map={"dev-office": "Office"})
    ma.results["heat waves"] = {"tracks": [
        {"name": "Farmwatch", "uri": "bbc_sounds://track/x", "artists": [{"name": "BBC Radio 4"}]}]}
    response = router.handle(request("PlayMusicIntent", "heat waves in the kitchen", device="dev-office"))
    assert ma.played == []
    assert response["response"]["outputSpeech"]["text"] == (
        "I couldn't find heat waves just now. Try again in a moment.")
