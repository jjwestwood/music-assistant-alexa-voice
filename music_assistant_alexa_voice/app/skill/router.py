"""Alexa intent routing."""

from __future__ import annotations

import logging
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from app.config import Settings
from app.ma_client import (
    MusicAssistantClient,
    MusicAssistantError,
    NoArtistMatch,
    NothingFound,
    merge_results,
    normalize,
)
from app.skill.alexa import (
    empty_response,
    get_device_id,
    get_intent_name,
    get_session_attributes,
    get_slot_value,
    speech_response,
    with_session_attributes,
)
from app.skill.query_parse import room_splits, split_by_artist

logger = logging.getLogger(__name__)

# Intents that name the media type explicitly search only that type.
TYPED_PLAY_INTENTS = {
    "PlayArtistIntent": "artist",
    "PlayAlbumIntent": "album",
    "PlayPlaylistIntent": "playlist",
    "PlaySongIntent": "track",
}

# Playback controls: intent -> (MA client method, confirmation for non-Alexa players).
CONTROL_INTENTS = {
    "AMAZON.PauseIntent": ("pause", "Paused."),
    "AMAZON.ResumeIntent": ("play", "Resuming playback."),
    "AMAZON.StopIntent": ("stop", "Stopped."),
    "AMAZON.CancelIntent": ("stop", "Stopped."),
    "NextTrackIntent": ("next_track", "Skipping to the next track."),
    "PreviousTrackIntent": ("previous_track", "Going back to the previous track."),
}

# Requests that name nothing in particular play a random album from the library.
VAGUE_QUERIES = {
    "something", "anything", "music", "some music", "any music", "something good",
    "something random", "anything random", "random", "random music", "a random album",
    "random album", "an album", "any album", "some songs", "a song", "whatever",
    "surprise me", "something else", "some tunes", "tunes",
}

# Commands for a named room ("stop in the kitchen" said to the Office Echo):
# intent -> (MA client method, question when no room was heard, confirmation).
ROOM_INTENTS = {
    "PlayInRoomIntent": ("play", "Which room should I play in?", "Playing on {player}."),
    "StopInRoomIntent": ("stop", "Which room should I stop?", "Stopping {player}."),
    "PauseInRoomIntent": ("pause", "Which room should I pause?", "Pausing {player}."),
}

# Said inside an open conversation ("Ready..." -> "cancel"), these only end it: the music
# already playing is left alone. "Ask jarvis to stop" (a new session) still stops playback.
END_CONVERSATION_INTENTS = {"AMAZON.StopIntent", "AMAZON.CancelIntent"}

# Rooms guessed from inside a query that are never a room on their own: "elephant in the room"
# is a song, not a request for the Living room Dot.
IMPLICIT_ROOM_IGNORED = {"room"}

# Players whose MA provider plays through Alexa itself. Starting playback on one
# makes MA send the Echo its own "ask music assistant to play audio" command, so
# this skill must not talk over it.
ALEXA_PROVIDER_PREFIX = "alexa"


class AlexaSkillRouter:
    def __init__(
        self,
        settings: Settings,
        ma: MusicAssistantClient,
        executor: ThreadPoolExecutor | None = None,
        control_executor: ThreadPoolExecutor | None = None,
    ) -> None:
        self._settings = settings
        self._ma = ma
        # Alexa waits about 8 s for an answer; starting playback on an Echo can take
        # longer (MA resumed the Kitchen Echo in ~6 s, more when Amazon throttles), so MA
        # calls run after the reply has been sent. Controls get their own pool, so a stop is
        # never queued behind plays that may each wait up to 90 s for MA.
        self._executor = executor or ThreadPoolExecutor(max_workers=2, thread_name_prefix="play")
        self._control_executor = control_executor or executor or ThreadPoolExecutor(
            max_workers=2, thread_name_prefix="control"
        )

    def handle(self, body: dict[str, Any]) -> dict[str, Any]:
        request = body.get("request") or {}
        request_type = request.get("type")
        session_attributes = get_session_attributes(body)
        default_player_id = self._default_player_for(body)
        intent_name = get_intent_name(body)

        if request_type == "SessionEndedRequest":
            return empty_response()
        self._log_request(body, request_type, intent_name, default_player_id)

        try:
            if request_type == "LaunchRequest":
                player_id, player_name = self._ma.resolve_player(
                    None,
                    default_player_id=default_player_id,
                    aliases=self._settings.player_aliases,
                )
                session_attributes["active_player_id"] = player_id
                return with_session_attributes(
                    speech_response(
                        f"Ready. Ask me to play something on {player_name}.", end_session=False
                    ),
                    session_attributes,
                )
        except Exception:
            logger.exception("Launch request failed")
            return speech_response("Sorry, I couldn't reach Music Assistant.")

        if not intent_name:
            return speech_response("Sorry, I didn't understand that.")

        active_player_id = session_attributes.get("active_player_id") or default_player_id

        try:
            if intent_name == "PlayMusicIntent":
                return self._play_music(body, session_attributes, active_player_id, None)
            if intent_name in TYPED_PLAY_INTENTS:
                return self._play_music(
                    body, session_attributes, active_player_id, TYPED_PLAY_INTENTS[intent_name]
                )
            if intent_name in ROOM_INTENTS:
                return self._control_in_room(body, session_attributes, active_player_id, intent_name)
            if intent_name in END_CONVERSATION_INTENTS and not self._is_new_session(body):
                return empty_response()
            if intent_name in CONTROL_INTENTS:
                command, spoken = CONTROL_INTENTS[intent_name]
                self._send_control(command, active_player_id)
                if self._is_alexa_player(active_player_id):
                    # MA relays the command to the Echo by voice; do not talk over it.
                    return with_session_attributes(empty_response(), session_attributes)
                return with_session_attributes(speech_response(spoken), session_attributes)
            if intent_name == "AMAZON.HelpIntent":
                return speech_response(
                    "You can say play Fleetwood Mac, play the album Rumours, play the playlist "
                    "Chill, play jazz in the kitchen, stop in the kitchen, pause, resume, stop, "
                    "next, or previous.",
                    end_session=False,
                )
            if intent_name == "AMAZON.FallbackIntent":
                return speech_response("Sorry, I didn't catch that. Try asking me to play something.")
        except NothingFound as exc:
            logger.warning("Intent %s found nothing: %s", intent_name, exc)
            # The query actually searched: "heat waves", not the slot "heat waves in the kitchen".
            return with_session_attributes(
                speech_response(f"I couldn't find {exc.query} just now. Try again in a moment."),
                session_attributes,
            )
        except MusicAssistantError as exc:
            logger.warning("Intent %s failed: %s", intent_name, exc)
            return with_session_attributes(
                speech_response(f"Sorry, I couldn't do that. {exc}"),
                session_attributes,
            )
        except Exception:
            logger.exception("Unexpected Alexa intent failure: %s", intent_name)
            return with_session_attributes(
                speech_response("Sorry, something went wrong talking to Music Assistant."),
                session_attributes,
            )

        return speech_response("Sorry, I didn't understand that.")

    # -- helpers -------------------------------------------------------------

    @staticmethod
    def _log_request(
        body: dict[str, Any], request_type: str | None, intent_name: str | None, player_id: str
    ) -> None:
        """One line per request, so misheard or unmatched requests can be diagnosed."""
        slots = ((body.get("request") or {}).get("intent") or {}).get("slots") or {}
        heard = {name: slot.get("value") for name, slot in slots.items()
                 if isinstance(slot, dict) and slot.get("value")}
        device = get_device_id(body) or ""
        logger.info(
            "Alexa %s %s heard=%s device=...%s player=%s",
            request_type, intent_name or "-", heard, device[-6:], player_id,
        )

    def _default_player_for(self, body: dict[str, Any]) -> str:
        """The MA player paired with the Echo that heard the request, else the default."""
        device_id = get_device_id(body)
        if device_id and device_id in self._settings.device_map:
            return self._settings.device_map[device_id]
        if device_id:
            logger.info("Alexa device %s is not in DEVICE_MAP; using the default player", device_id)
        return self._settings.default_player_id

    def _search(self, query: str, media_types: list[str] | None) -> dict[str, Any]:
        """Library first (the user's own items, misheard names allowed), then the catalogue."""
        return merge_results(
            self._ma.library_search(query, media_types),
            self._ma.search(query, media_types=media_types),
        )

    def _is_alexa_player(self, player_id: str) -> bool:
        try:
            player = self._ma.get_player(player_id) or {}
        except Exception:
            return False
        provider = str(player.get("provider") or "")
        return provider.startswith(ALEXA_PROVIDER_PREFIX)

    @staticmethod
    def _is_new_session(body: dict[str, Any]) -> bool:
        """False only inside an open conversation (a follow-up to "Ready..." or a question)."""
        return (body.get("session") or {}).get("new", True) is not False

    def _run_later(
        self, done: str, failed: str, func: Any, *args: Any, executor: Any = None, **kwargs: Any
    ) -> None:
        """Run an MA call after the reply has been sent (Echos can take longer than Alexa waits)."""
        def run() -> None:
            try:
                func(*args, **kwargs)
                logger.info("%s", done)
            except Exception:
                logger.exception("%s", failed)

        (executor or self._executor).submit(run)

    def _start_playback(self, player_id: str, uri: str, radio_mode: bool) -> None:
        self._run_later(
            f"Started {uri} on {player_id}",
            f"play_media failed for {uri} on {player_id}",
            self._ma.play_media, player_id, uri, radio_mode=radio_mode,
        )

    def _play_music(
        self,
        body: dict[str, Any],
        session_attributes: dict[str, Any],
        active_player_id: str,
        media_type: str | None,
    ) -> dict[str, Any]:
        query = get_slot_value(body, "Query")
        room = get_slot_value(body, "Room")
        if not query:
            return with_session_attributes(
                speech_response("What would you like me to play?", end_session=False),
                session_attributes,
            )

        player_id = player_name = None
        whole_phrase = None  # set when the room was guessed from inside the query
        if room:
            player_id, player_name = self._ma.resolve_player(
                room,
                default_player_id=active_player_id,
                aliases=self._settings.player_aliases,
            )
        else:
            # "love in the dark in the kitchen": try the last "in"/"on" first and use the first
            # split whose room is a real player; otherwise the whole phrase is the query.
            for head, candidate in room_splits(query):
                if normalize(candidate) in IMPLICIT_ROOM_IGNORED:
                    continue
                try:
                    player_id, player_name = self._ma.resolve_player(
                        candidate,
                        default_player_id=active_player_id,
                        aliases=self._settings.player_aliases,
                        whole_words=True,
                    )
                except MusicAssistantError:
                    logger.info("Room %r matches no player", candidate)
                    continue
                whole_phrase = query
                query, room = head, candidate
                break
        if player_id is None:
            player_id, player_name = self._ma.resolve_player(
                None,
                default_player_id=active_player_id,
                aliases=self._settings.player_aliases,
            )

        # Checked after the room, so "something in the way" (a song) is searched, not vague.
        if media_type is None and normalize(query) in VAGUE_QUERIES:
            return self._play_random_album(body, player_id, player_name, room, session_attributes)

        search_types = [media_type] if media_type else None
        prefetched = None
        if whole_phrase is not None:
            # "dancing in the kitchen" may be a song rather than a room: if the whole phrase is a
            # title from the library or a well-known song, play that on the default player.
            whole = self._search(whole_phrase, search_types)
            if self._ma.has_known_title(whole, whole_phrase, media_type):
                logger.info("%r is a known title; not a request for room %r", whole_phrase, room)
                query, room, prefetched = whole_phrase, None, whole
                player_id, player_name = self._ma.resolve_player(
                    None,
                    default_player_id=active_player_id,
                    aliases=self._settings.player_aliases,
                )

        by_artist = None
        if media_type in (None, "track", "album"):
            title, by_artist = split_by_artist(query)
            if by_artist:
                query = title
                search_types = [media_type] if media_type else ["track", "album"]
                prefetched = None

        if room:
            logger.info("Room %r -> %s", room, player_id)
        try:
            search_result = (
                prefetched if prefetched is not None else self._search(query, search_types)
            )
            uri, label, radio_mode = self._ma.pick_media(
                search_result,
                query,
                media_type=media_type,
                by_artist=by_artist,
                artist_radio=self._settings.artist_radio,
            )
        except NoArtistMatch:
            # "stand by me" is a title: search the whole phrase.
            query = f"{query} by {by_artist}"
            search_result = self._search(query, [media_type] if media_type else None)
            uri, label, radio_mode = self._ma.pick_media(
                search_result,
                query,
                media_type=media_type,
                artist_radio=self._settings.artist_radio,
            )
        logger.info("Query %r on %s -> %s (%s)", query, player_id, uri, label)
        self._start_playback(player_id, uri, radio_mode)
        session_attributes["active_player_id"] = player_id

        if self._stay_quiet(body, player_id, room):
            # MA is about to send this Echo its own command; stay silent so it is not talked over.
            return with_session_attributes(empty_response(), session_attributes)
        if room:
            text = f"Playing {label} on {player_name}."
        else:
            text = f"Playing {label}."
        return with_session_attributes(speech_response(text), session_attributes)

    def _play_random_album(
        self,
        body: dict[str, Any],
        player_id: str,
        player_name: str,
        room: str | None,
        session_attributes: dict[str, Any],
    ) -> dict[str, Any]:
        album = self._ma.random_album()
        if album is None:
            raise MusicAssistantError("There are no albums in your library to choose from")
        label = album.get("name") or album["uri"]
        artists = [a.get("name") for a in album.get("artists") or [] if isinstance(a, dict)]
        if artists and artists[0]:
            label = f"{label} by {artists[0]}"
        logger.info("Vague request on %s -> random album %s (%s)", player_id, album["uri"], label)
        self._start_playback(player_id, album["uri"], False)
        session_attributes["active_player_id"] = player_id
        if self._stay_quiet(body, player_id, room):
            return with_session_attributes(empty_response(), session_attributes)
        where = f" on {player_name}" if room else ""
        return with_session_attributes(
            speech_response(f"Playing a random album{where}: {label}."), session_attributes
        )

    def _control_in_room(
        self,
        body: dict[str, Any],
        session_attributes: dict[str, Any],
        active_player_id: str,
        intent_name: str,
    ) -> dict[str, Any]:
        """ "play / stop / pause in the kitchen": the command goes to that room's player."""
        command, question, confirmation = ROOM_INTENTS[intent_name]
        room = get_slot_value(body, "Room")
        if not room:
            return with_session_attributes(
                speech_response(question, end_session=False), session_attributes
            )

        player_id, player_name = self._ma.resolve_player(
            room,
            default_player_id=active_player_id,
            aliases=self._settings.player_aliases,
        )
        logger.info("%s in room %r -> %s", command, room, player_id)
        self._send_control(command, player_id)
        session_attributes["active_player_id"] = player_id
        if self._stay_quiet(body, player_id, room):
            # MA relays the command to this same Echo by voice; do not talk over it.
            return with_session_attributes(empty_response(), session_attributes)
        # Another room (or a player MA does not reach by voice): say what was done.
        return with_session_attributes(
            speech_response(confirmation.format(player=player_name)), session_attributes
        )

    def _own_player(self, body: dict[str, Any]) -> str | None:
        """The MA player paired with the Echo that heard the request, if it is paired."""
        return self._settings.device_map.get(get_device_id(body) or "")

    def _stay_quiet(self, body: dict[str, Any], player_id: str, room: str | None) -> bool:
        """True when MA's voice hand-off goes to the Echo that is about to answer.

        That is an Alexa-provider player which is this Echo, or, for an unpaired Echo, the
        default player when no room was named. Another room's Echo gets a spoken confirmation.
        """
        if not self._is_alexa_player(player_id):
            return False
        own = self._own_player(body)
        if own is None:
            return not room
        return player_id == own

    def _send_control(self, command: str, player_id: str) -> None:
        """A playback command, after the reply, on the control pool (never behind slow plays)."""
        self._run_later(
            f"{command} sent to {player_id}",
            f"{command} failed on {player_id}",
            getattr(self._ma, command),
            player_id,
            executor=self._control_executor,
        )
