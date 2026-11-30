"""Music Assistant HTTP JSON-RPC client."""

from __future__ import annotations

import logging
import re
import uuid
from typing import Any

import httpx

logger = logging.getLogger(__name__)


class MusicAssistantError(Exception):
    """Raised when Music Assistant returns an error response."""


class NoArtistMatch(MusicAssistantError):
    """No result is by the artist named after "by"; the "by" is part of the title."""


# MA search result keys, and the media type each holds.
RESULT_KEYS = {"artist": "artists", "album": "albums", "playlist": "playlists", "track": "tracks"}
ALL_MEDIA_TYPES = ["track", "album", "artist", "playlist"]
# An exact name match is most likely meant as the broadest thing with that name:
# "play glass animals" means the artist, "play classic rock" the playlist.
_EXACT_ORDER = ("artist", "playlist", "album", "track")
# Without an exact match keep upstream's original order.
_LOOSE_ORDER = ("track", "album", "playlist", "artist")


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


def _match_level(item: dict[str, Any], wanted: str, by_artist: str | None) -> int:
    """3: name and artist match, 2: exact name, 1: partial name, 0: none."""
    name = normalize(item.get("name") or "")
    if not name or not wanted:
        return 0
    if name == wanted:
        if by_artist and by_artist in _artist_names(item):
            return 3
        return 2
    if wanted in name or name in wanted:
        return 1
    return 0


class MusicAssistantClient:
    def __init__(self, base_url: str, token: str, timeout: float = 20.0) -> None:
        self._api_url = f"{base_url.rstrip('/')}/api"
        self._token = token
        self._client = httpx.Client(timeout=timeout)

    def close(self) -> None:
        self._client.close()

    def command(self, name: str, args: dict[str, Any] | None = None) -> Any:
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
        result = self.command("players/all")
        return result or []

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
        self.command("player_queues/play_media", args)

    def pause(self, queue_id: str) -> None:
        self.command("player_queues/pause", {"queue_id": queue_id})

    def play(self, queue_id: str) -> None:
        self.command("player_queues/play", {"queue_id": queue_id})

    def stop(self, queue_id: str) -> None:
        self.command("player_queues/stop", {"queue_id": queue_id})

    def next_track(self, queue_id: str) -> None:
        self.command("player_queues/next", {"queue_id": queue_id})

    def previous_track(self, queue_id: str) -> None:
        self.command("player_queues/previous", {"queue_id": queue_id})

    def resolve_player(
        self,
        room: str | None,
        *,
        default_player_id: str,
        aliases: dict[str, str],
    ) -> tuple[str, str]:
        """Return (player_id, display_name)."""
        if not room:
            players = self.list_players()
            for player in players:
                if player.get("player_id") == default_player_id:
                    return (
                        default_player_id,
                        player.get("display_name") or player.get("name") or default_player_id,
                    )
            return default_player_id, default_player_id

        key = room.strip().lower()
        if key in aliases:
            player_id = aliases[key]
            players = self.list_players()
            for player in players:
                if player.get("player_id") == player_id:
                    return player_id, player.get("display_name") or player.get("name") or player_id
            return player_id, player_id

        players = self.list_players()
        for player in players:
            display = (player.get("display_name") or player.get("name") or "").lower()
            player_id = player.get("player_id", "")
            if key in display or key in player_id.lower():
                return player_id, player.get("display_name") or player.get("name") or player_id

        raise MusicAssistantError(f"No Music Assistant player matched '{room}'")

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

        best: tuple[tuple[int, int, int], dict[str, Any], str] | None = None
        for mtype in types:
            items = search_result.get(RESULT_KEYS[mtype]) or []
            for index, item in enumerate(items):
                if not isinstance(item, dict) or not item.get("uri"):
                    continue
                level = _match_level(item, wanted, artist)
                order = _EXACT_ORDER if level >= 2 else _LOOSE_ORDER
                # Lower sorts first: higher match level, then type order, then MA's own ranking.
                key = (-level, order.index(mtype), index)
                if best is None or key < best[0]:
                    best = (key, item, mtype)

        if artist and (best is None or best[0][0] != -3):
            raise NoArtistMatch(f"nothing named {query!r} by {by_artist!r}")
        if best is None:
            raise MusicAssistantError("No playable results found for that request")
        _, item, mtype = best
        label = item.get("name") or item["uri"]
        if mtype in ("track", "album"):
            artists = [a.get("name") for a in item.get("artists") or [] if isinstance(a, dict)]
            if artists and artists[0]:
                label = f"{label} by {artists[0]}"
        return item["uri"], label, (mtype == "artist" and artist_radio)
