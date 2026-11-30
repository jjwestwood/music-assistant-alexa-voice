"""MusicAssistantClient plumbing: player cache, timeouts, auth errors, random fallback."""

import httpx
import pytest

from app import ma_client
from app.ma_client import MusicAssistantClient, MusicAssistantError


def client_with(handler):
    c = MusicAssistantClient("http://ma.invalid:8095", "token")
    c._client = httpx.Client(transport=httpx.MockTransport(handler))
    return c


def test_player_list_is_cached_briefly():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, json=[{"player_id": "Office"}])

    c = client_with(handler)
    c.list_players(); c.get_player("Office"); c.resolve_player(None, default_player_id="Office", aliases={})
    assert len(calls) == 1


def test_play_media_uses_the_long_timeout():
    seen = {}

    def handler(request):
        seen["timeout"] = request.extensions.get("timeout")
        return httpx.Response(200, json={"result": None})

    client_with(handler).play_media("Office", "spotify://track/x")
    assert seen["timeout"]["read"] == ma_client.PLAY_MEDIA_TIMEOUT


def test_auth_errors_name_the_token():
    c = client_with(lambda request: httpx.Response(401, json={}))
    with pytest.raises(MusicAssistantError, match="MA_TOKEN"):
        c.list_players()


def test_random_album_fallback_asks_for_random_order():
    sent = []

    def handler(request):
        import json
        payload = json.loads(request.content)
        sent.append(payload)
        if payload["command"] == "music/recommendations/items":
            return httpx.Response(200, json=[])
        return httpx.Response(200, json=[{"name": "A", "uri": "library://album/5"}])

    album = client_with(handler).random_album()
    assert album["uri"] == "library://album/5"
    assert sent[-1]["args"].get("order_by") == "random"
