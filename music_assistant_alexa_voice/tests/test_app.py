"""HTTP layer: verification on /alexa and the debug-page switch."""

from __future__ import annotations

import importlib
import json

import pytest


def load_app(monkeypatch, **env):
    base = {"MA_URL": "http://ma.invalid:8095", "MA_TOKEN": "t", "DEFAULT_PLAYER_ID": "p"}
    base.update(env)
    for key, value in base.items():
        monkeypatch.setenv(key, value)
    import app.app as module
    return importlib.reload(module)


BODY = json.dumps({"request": {"type": "SessionEndedRequest"}}).encode()


def test_unsigned_request_is_rejected(monkeypatch):
    module = load_app(monkeypatch, SKILL_VERIFY_REQUESTS="true", SKILL_ID="amzn1.ask.skill.x")
    client = module.app.test_client()
    response = client.post("/alexa", data=BODY, content_type="application/json")
    assert response.status_code == 400


def test_invalid_json_is_rejected(monkeypatch):
    module = load_app(monkeypatch, SKILL_VERIFY_REQUESTS="false")
    response = module.app.test_client().post("/alexa", data=b"{", content_type="application/json")
    assert response.status_code == 400


def test_verification_off_accepts_requests(monkeypatch):
    module = load_app(monkeypatch, SKILL_VERIFY_REQUESTS="false")
    response = module.app.test_client().post("/alexa", data=BODY, content_type="application/json")
    assert response.status_code == 200


@pytest.mark.parametrize("path", ["/", "/players"])
def test_debug_pages_can_be_switched_off(monkeypatch, path):
    module = load_app(monkeypatch, DEBUG_PAGES="false")
    assert module.app.test_client().get(path).status_code == 404
    assert module.app.test_client().get("/health").status_code == 200



def test_unexpected_router_error_still_answers_alexa(monkeypatch):
    module = load_app(monkeypatch, SKILL_VERIFY_REQUESTS="false")

    def boom(body):
        raise RuntimeError("bug")

    monkeypatch.setattr(module.router, "handle", boom)
    response = module.app.test_client().post("/alexa", data=BODY, content_type="application/json")
    assert response.status_code == 200
    assert response.get_json()["response"]["outputSpeech"]["text"] == "Sorry, something went wrong."
