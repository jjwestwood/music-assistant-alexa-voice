"""Music Assistant HTTP JSON-RPC client."""

from __future__ import annotations

import logging
import random
import re
import threading
import time
import uuid
from difflib import SequenceMatcher
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class MusicAssistantError(Exception):
    """Raised when Music Assistant returns an error response."""


class NothingFound(MusicAssistantError):
    """Nothing found shares the requested name or is by an artist of that name."""

    def __init__(self, query: str) -> None:
        super().__init__(f"nothing found matching {query!r}")
        self.query = query


class NoArtistMatch(MusicAssistantError):
    """No result is by the artist named after "by"; the "by" is part of the title."""


# MA search result keys, and the media type each holds.
RESULT_KEYS = {"artist": "artists", "album": "albums", "playlist": "playlists", "track": "tracks"}
ALL_MEDIA_TYPES = ["track", "album", "artist", "playlist"]
# An exact name match is most likely meant as the broadest thing with that name: "play glass
# animals" means the artist. Catalogue playlists come last: most are strangers' collections, and
# "play heat waves" means the song, not someone's playlist of that name. The user's own playlists
# still win through LIBRARY_BONUS, and "play the playlist X" searches playlists only.
_EXACT_ORDER = ("artist", "album", "track", "playlist")
# Without an exact match keep upstream's original order.
_LOOSE_ORDER = ("track", "album", "playlist", "artist")
LIBRARY_ENDPOINTS = {
    "artist": "music/artists/library_items",
    "album": "music/albums/library_items",
    "playlist": "music/playlists/library_items",
    "track": "music/tracks/library_items",
}
# Names this similar count as the same name: Alexa often mishears one letter ("jon" -> "john").
FUZZY_RATIO = 0.85
# Something in the user's own library beats a stranger's exact match ("Slipknot Jon" in the
# library over someone's public "Slipknot John" playlist).
LIBRARY_BONUS = 1.0
# Spotify popularity (0-100, tracks only) above which a song counts as corroborated.
POPULAR_TRACK = 50
# A name shorter than this never counts as a partial match ("I" or "Me" is inside most queries).
MIN_PARTIAL_NAME = 4
# Starting playback on an Echo or a group can take well over the default timeout.
PLAY_MEDIA_TIMEOUT = 90.0
# Controls on an Echo go through Amazon; when Amazon throttles, MA retries for up to a minute
# (a stop took 63 s on 2 Dec 2026). Wait as long, so the log shows the real outcome.
CONTROL_TIMEOUT = 90.0
# How long the player list is reused within one request and its background playback.
PLAYERS_CACHE_SECONDS = 5.0


def normalize(text: str) -> str:
    """Lower-case, drop punctuation and a leading "the" for name comparison."""
    text = re.sub(r"[^\w\s]", " ", text.casefold())
    text = re.sub(r"\s+", " ", text).strip()
    return text[4:] if text.startswith("the ") else text


def _artist_names(item: dict[str, Any]) -> list[str]:
    names = [normalize(a.get("name") or "") for a in item.get("artists") or [] if isinstance(a, dict)]
    artist = item.get("artist")
    if isinstance(artist, dict) and artist.get("name"):
        names.append(normalize(artist["name"]))
    return [n for n in names if n]


def in_library(item: dict[str, Any]) -> bool:
    """True for library items and items with a provider mapping marked as in the library."""
    if item.get("provider") == "library":
        return True
    return any(
        isinstance(m, dict) and m.get("in_library") for m in item.get("provider_mappings") or []
    )


def _match_level(item: dict[str, Any], wanted: str, by_artist: str | None) -> float:
    """2: exact name, 1.5: near-identical name, 1: partial name, 0: none.

    Plus 1 when by_artist is given and is one of the item's artists (exact or near names only).
    """
    name = normalize(item.get("name") or "")
    if not name or not wanted:
        return 0
    if name == wanted:
        level = 2.0
    elif SequenceMatcher(None, name, wanted).ratio() >= FUZZY_RATIO:
        level = 1.5
    elif wanted in name or (len(name) >= MIN_PARTIAL_NAME and name in wanted):
        return 1
    else:
        return 0
    if by_artist and by_artist in _artist_names(item):
        level += 1
    return level


def _by_named_artist(item: dict[str, Any], mtype: str, wanted: str) -> bool:
    """True when the request names this item's artist ("glass animals" -> one of their tracks)."""
    return any(
        name == wanted or SequenceMatcher(None, name, wanted).ratio() >= FUZZY_RATIO
        for name in _credited_artists(item, mtype)
    )


def _popularity(item: dict[str, Any]) -> int:
    value = (item.get("metadata") or {}).get("popularity")
    return value if isinstance(value, int) else 0


def _credited_artists(item: dict[str, Any], mtype: str) -> set[str]:
    """The artist an item is by; for an artist item, the artist itself."""
    if mtype == "artist":
        name = normalize(item.get("name") or "")
        return {name} if name else set()
    return set(_artist_names(item))


def _identity(item: dict[str, Any]) -> set[str]:
    """IDs that identify an item across the library and providers (uri plus provider IDs)."""
    ids = {str(item["uri"])} if item.get("uri") else set()
    if item.get("provider") != "library" and item.get("item_id"):
        ids.add(f"{item.get('provider')}:{item['item_id']}")
    for mapping in item.get("provider_mappings") or []:
        if isinstance(mapping, dict) and mapping.get("item_id"):
            domain = mapping.get("provider_domain") or mapping.get("provider_instance") or ""
            ids.add(f"{domain}:{mapping['item_id']}")
    return ids


def merge_results(*results: dict[str, Any]) -> dict[str, Any]:
    """Concatenate search results per media type, keeping the order given."""
    merged: dict[str, Any] = {}
    for result in results:
        for key, items in (result or {}).items():
            if isinstance(items, list):
                merged.setdefault(key, []).extend(items)
    return merged


class MusicAssistantClient:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0) -> None:
        self._api_url = f"{base_url.rstrip('/')}/api"
        self._token = token
        self._client = httpx.Client(timeout=timeout)
        self._players: tuple[float, list[dict[str, Any]]] | None = None
        self._players_lock = threading.Lock()

    def close(self) -> None:
        self._client.close()

    def command(
        self, name: str, args: dict[str, Any] | None = None, *, timeout: float | None = None
    ) -> Any:
        payload = {
            "message_id": str(uuid.uuid4()),
            "command": name,
            "args": args or {},
        }
        response = self._client.post(
            self._api_url,
            json=payload,
            headers={
                "Authorization": f"Bearer {self._token}",
                "Content-Type": "application/json",
            },
            **({"timeout": timeout} if timeout is not None else {}),
        )
        if response.status_code in (401, 403):
            raise MusicAssistantError(
                f"Music Assistant refused the request (HTTP {response.status_code}); check MA_TOKEN"
            )
        response.raise_for_status()
        body = response.json()
        # MA 2.x HTTP may return a bare result (list/dict) or a wrapped
        # {"message_id", "result"} / error payload.
        if isinstance(body, list):
            return body
        if not isinstance(body, dict):
            return body
        if "error" in body:
            raise MusicAssistantError(body["error"])
        if "error_code" in body:
            raise MusicAssistantError(body.get("details") or body["error_code"])
        if "result" in body:
            return body.get("result")
        return body

    def list_players(self) -> list[dict[str, Any]]:
        """All players, reused for a few seconds (one request looks them up several times)."""
        now = time.monotonic()
        with self._players_lock:
            if self._players and self._players[0] > now:
                return self._players[1]
        result = self.command("players/all") or []
        with self._players_lock:
            self._players = (time.monotonic() + PLAYERS_CACHE_SECONDS, result)
        return result

    def search(
        self,
        query: str,
        limit: int = 5,
        media_types: list[str] | None = None,
    ) -> dict[str, Any]:
        return self.command(
            "music/search",
            {
                "search_query": query,
                "media_types": media_types or ALL_MEDIA_TYPES,
                "limit": limit,
            },
        ) or {}

    def library_search(
        self,
        query: str,
        media_types: list[str] | None = None,
        limit: int = 50,
    ) -> dict[str, Any]:
        """Search the MA library on the query's longest word; pick_media does the fuzzy match.

        MA's own search does not return library items whose name differs by a letter from what
        Alexa heard, so the library is fetched with a looser term.
        """
        words = [w for w in normalize(query).split() if len(w) >= 3]
        if not words:
            return {}
        term = max(words, key=len)
        out: dict[str, Any] = {}
        for mtype in media_types or ALL_MEDIA_TYPES:
            try:
                items = self.command(LIBRARY_ENDPOINTS[mtype], {"search": term, "limit": limit})
            except Exception as exc:  # the catalogue search still runs
                logger.warning("Library search for %s %r failed: %s", mtype, term, exc)
                items = []
            out[RESULT_KEYS[mtype]] = items if isinstance(items, list) else []
        return out

    def random_album(self) -> dict[str, Any] | None:
        """A random album from the user's library, for "play something"."""
        try:
            items = self.command(
                "music/recommendations/items",
                {"provider": "recommendations", "item_id": "random_albums"},
            ) or []
        except Exception as exc:
            logger.warning("Random albums row failed: %s", exc)
            items = []
        albums = [i for i in items if isinstance(i, dict) and i.get("uri")]
        if not albums:
            try:
                library = self.command(
                    "music/albums/library_items", {"limit": 50, "order_by": "random"}
                ) or []
            except Exception as exc:
                logger.warning("Library albums failed: %s", exc)
                library = []
            albums = [i for i in library if isinstance(i, dict) and i.get("uri")]
        return random.choice(albums) if albums else None

    def get_player(self, player_id: str) -> dict[str, Any] | None:
        for player in self.list_players():
            if player.get("player_id") == player_id:
                return player
        return None

    def play_media(
        self,
        queue_id: str,
        media: str,
        *,
        radio_mode: bool = False,
    ) -> None:
        args: dict[str, Any] = {"queue_id": queue_id, "media": media}
        if radio_mode:
            # Deprecated in MA 2.10 (translated to a radio playlist) but still accepted.
            args["radio_mode"] = True
        self.command("player_queues/play_media", args, timeout=PLAY_MEDIA_TIMEOUT)

    def pause(self, queue_id: str) -> None:
        self.command("player_queues/pause", {"queue_id": queue_id}, timeout=CONTROL_TIMEOUT)

    def play(self, queue_id: str) -> None:
        self.command("player_queues/play", {"queue_id": queue_id}, timeout=CONTROL_TIMEOUT)

    def stop(self, queue_id: str) -> None:
        self.command("player_queues/stop", {"queue_id": queue_id}, timeout=CONTROL_TIMEOUT)

    def next_track(self, queue_id: str) -> None:
        self.command("player_queues/next", {"queue_id": queue_id}, timeout=CONTROL_TIMEOUT)

    def previous_track(self, queue_id: str) -> None:
        self.command("player_queues/previous", {"queue_id": queue_id}, timeout=CONTROL_TIMEOUT)

    def resolve_player(
        self,
        room: str | None,
        *,
        default_player_id: str,
        aliases: dict[str, str],
        whole_words: bool = False,
    ) -> tuple[str, str]:
        """Return (player_id, display_name).

        whole_words: a partial match must consist of whole words of the player's name. Used for
        rooms guessed from inside a query, so "do" never matches "Living room Dot".
        """
        if not room:
            players = self.list_players()
            for player in players:
                if player.get("player_id") == default_player_id:
                    return (
                        default_player_id,
                        player.get("display_name") or player.get("name") or default_player_id,
                    )
            return default_player_id, default_player_id

        key = normalize(room)
        normalized_aliases = {normalize(k): v for k, v in aliases.items()}
        if key in normalized_aliases:
            player_id = normalized_aliases[key]
            player = self.get_player(player_id) or {}
            return player_id, player.get("display_name") or player.get("name") or player_id

        # Best match: exact name over partial, then Alexa players (the request came from an
        # Echo, so "living room" means the Living room Dot, not "[TV] Living room"), then
        # available players, then MA's order.
        best: tuple[tuple[int, bool, bool, int], dict[str, Any]] | None = None
        for index, player in enumerate(self.list_players()):
            display = normalize(player.get("display_name") or player.get("name") or "")
            player_id = normalize(str(player.get("player_id") or ""))
            if key and key in (display, player_id):
                rank = 0
            elif key and all(word in display.split() for word in key.split()):
                rank = 1
            elif key and not whole_words and (key in display or key in player_id):
                rank = 1
            else:
                continue
            is_alexa = str(player.get("provider") or "").startswith("alexa")
            available = player.get("available", True) is not False
            sort_key = (rank, not is_alexa, not available, index)
            if best is None or sort_key < best[0]:
                best = (sort_key, player)
        if best is not None:
            player = best[1]
            player_id = player.get("player_id", "")
            return player_id, player.get("display_name") or player.get("name") or player_id

        raise MusicAssistantError(f"No Music Assistant player matched '{room}'")

    @staticmethod
    def has_known_title(
        search_result: dict[str, Any], query: str, media_type: str | None = None
    ) -> bool:
        """True if something is named exactly `query` and is either in the user's library or a
        well-known song.

        Decides whether "dancing in the kitchen" is a title or a room. Strangers' playlists and
        obscure albums named "jazz in the kitchen" do not count, so a real room request wins.
        """
        wanted = normalize(query)
        for mtype in ((media_type,) if media_type else ALL_MEDIA_TYPES):
            for item in search_result.get(RESULT_KEYS[mtype]) or []:
                if not isinstance(item, dict) or normalize(item.get("name") or "") != wanted:
                    continue
                if in_library(item) or (mtype == "track" and _popularity(item) >= POPULAR_TRACK):
                    return True
        return False

    def pick_media(
        self,
        search_result: dict[str, Any],
        query: str = "",
        *,
        media_type: str | None = None,
        by_artist: str | None = None,
        artist_radio: bool = False,
    ) -> tuple[str, str, bool]:
        """Return (uri, label, radio_mode) for the best result.

        media_type limits the choice to one type (the user said "album", "playlist"...).
        by_artist prefers items by that artist ("play heat waves by glass animals").
        """
        wanted = normalize(query)
        artist = normalize(by_artist) if by_artist else None
        types = (media_type,) if media_type else ALL_MEDIA_TYPES

        candidates: list[tuple[dict[str, Any], str, int, float, float]] = []
        for mtype in types:
            items = search_result.get(RESULT_KEYS[mtype]) or []
            for index, item in enumerate(items):
                if not isinstance(item, dict) or not item.get("uri"):
                    continue
                level = _match_level(item, wanted, artist)
                if level == 0 and not _by_named_artist(item, mtype, wanted):
                    # Shares nothing with the request: never worth playing. When MA's Spotify
                    # search times out, such leftovers (a BBC programme for "heat waves") are all
                    # that come back.
                    continue
                score = level + (LIBRARY_BONUS if level >= 1.5 and in_library(item) else 0)
                candidates.append((item, mtype, index, level, score))

        if artist:
            # With "by <artist>" only items by that artist may win; otherwise a same-named
            # library item by someone else could outscore the one asked for.
            candidates = [c for c in candidates if c[3] >= 2.5]
            if not candidates:
                raise NoArtistMatch(f"nothing named {query!r} by {by_artist!r}")

        # Corroboration: among name matches, an item whose artist also has other matches is
        # most likely the one meant ("heat waves": three Glass Animals tracks beat one album
        # by someone else; "dreamland": Glass Animals' album beats an artist called Dreamland).
        # Only albums and tracks give support. Two artists with the same name are different
        # acts ("Duality" and "DUALITY"), and an artist item backing its own self-titled album
        # would make "play slipknot" play the album instead of the band. The library copy and
        # the catalogue copy of one item share a provider ID and count once; different
        # versions of a song (three Glass Animals "Heat Waves") still count separately.
        supporters: list[tuple[set[str], frozenset[str]]] = []
        for item, mtype, _, level, _ in candidates:
            if level < 1.5 or mtype == "artist":
                continue
            ids = _identity(item)
            if any(ids & seen for seen, _ in supporters):
                continue
            supporters.append((ids, frozenset(_credited_artists(item, mtype))))

        def support(item: dict[str, Any], mtype: str) -> int:
            mine = _credited_artists(item, mtype)
            if not mine:
                return 0
            own = _identity(item)
            return sum(1 for ids, credits in supporters if not (ids & own) and mine & credits)

        best: tuple[tuple[float, int, int, int], dict[str, Any], str, float] | None = None
        for item, mtype, index, level, score in candidates:
            order = _EXACT_ORDER if level >= 1.5 else _LOOSE_ORDER
            backing = support(item, mtype) if level >= 1.5 else 0
            if level >= 1.5 and mtype == "track" and _popularity(item) >= POPULAR_TRACK:
                # Only tracks carry popularity: a well-known song counts as one corroboration
                # ("duality" is Slipknot's song, not an obscure artist called Duality).
                backing = max(backing, 1)
            # Lower sorts first: score, corroboration, type order, then the order given.
            key = (-score, -backing, order.index(mtype), index)
            if best is None or key < best[0]:
                best = (key, item, mtype, level)

        if best is None:
            raise NothingFound(query)
        _, item, mtype, _ = best
        label = item.get("name") or item["uri"]
        if mtype in ("track", "album"):
            artists = [a.get("name") for a in item.get("artists") or [] if isinstance(a, dict)]
            if artists and artists[0]:
                label = f"{label} by {artists[0]}"
        return item["uri"], label, (mtype == "artist" and artist_radio)
