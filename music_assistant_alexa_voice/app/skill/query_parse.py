"""Parse room names from free-text Alexa queries."""

from __future__ import annotations

import re

# AMAZON.SearchQuery cannot share an utterance with other slots, so room names
# may appear inside the query text, e.g. "jazz in the kitchen".


def split_query_and_room(query: str) -> tuple[str, str | None]:
    """The most likely (search_query, room): the split at the last "in"/"on"."""
    splits = room_splits(query)
    return splits[0] if splits else (query.strip(), None)


# Greedy title: split at the last "by" ("stand by me by ben e king").
_BY_ARTIST_PATTERN = re.compile(r"^(.+)\s+by\s+(.+)$", re.IGNORECASE)


def split_by_artist(query: str) -> tuple[str, str | None]:
    """Return (title, artist) for "heat waves by glass animals", else (query, None)."""
    text = query.strip()
    match = _BY_ARTIST_PATTERN.match(text)
    if not match:
        return text, None
    title, artist = match.group(1).strip(), match.group(2).strip()
    if not title or not artist:
        return text, None
    return title, artist


_ROOM_SEPARATOR = re.compile(r"\s+(?:in|on)\s+(?:the\s+)?", re.IGNORECASE)


def room_splits(query: str) -> list[tuple[str, str]]:
    """Every (search_query, room) split, last "in"/"on" first.

    "love in the dark in the kitchen" -> [("love in the dark", "kitchen"), ("love", "dark in the
    kitchen")]. The caller uses the first split whose room is a real player, so a title that
    contains "in" or "on" keeps its words.
    """
    text = query.strip()
    splits = []
    for match in reversed(list(_ROOM_SEPARATOR.finditer(text))):
        head, room = text[: match.start()].strip(), text[match.end():].strip()
        if head and room:
            splits.append((head, room))
    return splits
