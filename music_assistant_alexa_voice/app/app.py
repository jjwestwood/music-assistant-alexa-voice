"""Flask application entrypoint."""

from __future__ import annotations

import html
import json
import logging

from flask import Flask, Response, abort, jsonify, request

from app.config import Settings
from app.ma_client import MusicAssistantClient
from app.skill.router import AlexaSkillRouter
from app.verify import AlexaRequestVerifier, VerificationFailed

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s %(message)s",
)

settings = Settings.from_env()
ma_client = MusicAssistantClient(settings.ma_url, settings.ma_token)
router = AlexaSkillRouter(settings, ma_client)
verifier = AlexaRequestVerifier(settings.skill_id) if settings.skill_verify_requests else None

logger = logging.getLogger(__name__)
if verifier is None:
    logger.warning("SKILL_VERIFY_REQUESTS is off: /alexa accepts unsigned requests. Use only for local testing.")
elif not settings.skill_id:
    logger.warning("SKILL_ID is not set: any Alexa skill could send requests here. Set it to your skill's ID.")

app = Flask(__name__)


@app.before_request
def _debug_pages_switch() -> None:
    if not settings.debug_pages and request.endpoint in {"index", "players"}:
        abort(404)


def _list_players_payload() -> tuple[dict, int]:
    """Return (body, status) for the players debug list."""
    try:
        player_list = ma_client.list_players()
        simplified = [
            {
                "player_id": player.get("player_id"),
                "name": player.get("display_name") or player.get("name"),
            }
            for player in player_list
        ]
        return {"players": simplified}, 200
    except Exception as exc:
        return {"error": str(exc)}, 500


@app.get("/")
def index() -> Response:
    """Ingress Open Web UI lands on /. Relative links keep HA ingress prefix intact."""
    payload, status = _list_players_payload()
    if "error" in payload:
        err = html.escape(str(payload["error"]))
        body = (
            "<!DOCTYPE html><html><head><meta charset=utf-8>"
            "<title>Music Assistant Alexa Voice</title></head><body>"
            "<h1>Music Assistant Alexa Voice</h1>"
            f"<p>Could not list players: <code>{err}</code></p>"
            "<p>Check <code>ma_url</code> / <code>ma_token</code> in add-on options.</p>"
            '<p><a href="health">health</a> · <a href="players">players (JSON)</a></p>'
            "</body></html>"
        )
        return Response(body, status=status, mimetype="text/html")

    rows = "".join(
        "<tr>"
        f"<td>{html.escape(str(p.get('name') or ''))}</td>"
        f"<td><code>{html.escape(str(p.get('player_id') or ''))}</code></td>"
        "</tr>"
        for p in payload.get("players", [])
    )
    body = (
        "<!DOCTYPE html><html><head><meta charset=utf-8>"
        "<title>Music Assistant Alexa Voice</title>"
        "<style>"
        "body{font-family:system-ui,sans-serif;margin:2rem;line-height:1.4}"
        "table{border-collapse:collapse}td,th{border:1px solid #ccc;padding:.4rem .75rem;text-align:left}"
        "code{font-size:.95em}"
        "</style></head><body>"
        "<h1>Music Assistant Alexa Voice</h1>"
        "<p>MA connectivity OK. Copy a <code>player_id</code> into "
        "<code>default_player_id</code> or <code>player_aliases</code>.</p>"
        f"<table><thead><tr><th>Name</th><th>player_id</th></tr></thead>"
        f"<tbody>{rows or '<tr><td colspan=2>No players found</td></tr>'}</tbody></table>"
        '<p><a href="health">health</a> · <a href="players">players (JSON)</a></p>'
        "</body></html>"
    )
    return Response(body, status=200, mimetype="text/html")


@app.post("/alexa")
def alexa() -> tuple[dict, int]:
    raw_body = request.get_data(cache=False)
    try:
        body = json.loads(raw_body)
    except ValueError:
        return jsonify({"error": "invalid JSON"}), 400
    if not isinstance(body, dict):
        return jsonify({"error": "invalid request"}), 400

    if verifier is not None:
        try:
            verifier.verify(request.headers, raw_body, body)
        except VerificationFailed as exc:
            # Behind the reverse proxy remote_addr is the proxy; X-Real-IP is the caller (log only).
            client = request.headers.get("X-Real-IP") or request.remote_addr
            logger.warning("Rejected Alexa request from %s: %s", client, exc)
            return jsonify({"error": "request verification failed"}), 400

    try:
        response = router.handle(body)
    except Exception:
        logger.exception("Unhandled error answering an Alexa request")
        response = {
            "version": "1.0",
            "response": {
                "outputSpeech": {"type": "PlainText", "text": "Sorry, something went wrong."},
                "shouldEndSession": True,
            },
        }
    return jsonify(response), 200


@app.get("/health")
def health() -> tuple[dict[str, str], int]:
    return jsonify({"status": "ok"}), 200


@app.get("/players")
def players() -> tuple[dict, int]:
    """Debug endpoint to list MA players and verify connectivity."""
    payload, status = _list_players_payload()
    return jsonify(payload), status
