"""Application configuration."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_ha_options() -> dict[str, object]:
    options_path = Path("/data/options.json")
    if not options_path.exists():
        return {}
    try:
        with options_path.open(encoding="utf-8") as handle:
            data = json.load(handle)
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _option(options: dict[str, object], *keys: str, default: str = "") -> str:
    for key in keys:
        if key in options and options[key] is not None:
            value = options[key]
            return str(value).strip()
    return default


def _load_json_map(raw: str | None, name: str, *, lower_keys: bool) -> dict[str, str]:
    if not raw:
        return {}
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"{name} must be valid JSON") from exc
    if not isinstance(parsed, dict):
        raise ValueError(f"{name} must be a JSON object")
    return {(str(k).lower() if lower_keys else str(k)): str(v) for k, v in parsed.items()}


def _load_player_aliases(raw: str | None) -> dict[str, str]:
    return _load_json_map(raw, "PLAYER_ALIASES", lower_keys=True)


def _flag(raw: str, default: bool) -> bool:
    if not raw:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    ma_url: str
    ma_token: str
    default_player_id: str
    player_aliases: dict[str, str] = field(default_factory=dict)
    skill_verify_requests: bool = True
    port: int = 5000
    # Alexa skill ID (amzn1.ask.skill...). When set, requests for any other skill are rejected.
    skill_id: str = ""
    # Alexa deviceId -> MA player_id, so "play X" plays on the Echo you spoke to.
    device_map: dict[str, str] = field(default_factory=dict)
    # Serve the / and /players debug pages (they list every MA player, unauthenticated).
    debug_pages: bool = True
    # Play artists as an MA radio (similar artists) instead of the artist's own tracks.
    artist_radio: bool = False

    @classmethod
    def from_env(cls) -> "Settings":
        options = _load_ha_options()

        ma_url = _option(options, "ma_url") or os.environ.get(
            "MA_URL", "http://d5369777-music-assistant:8095"
        )
        ma_url = ma_url.rstrip("/")

        ma_token = _option(options, "ma_token") or os.environ.get("MA_TOKEN", "")
        default_player_id = _option(options, "default_player_id") or os.environ.get(
            "DEFAULT_PLAYER_ID", ""
        )
        aliases_raw = _option(options, "player_aliases") or os.environ.get("PLAYER_ALIASES")
        port_raw = _option(options, "port") or os.environ.get("PORT", "5000")
        verify_raw = _option(options, "skill_verify_requests") or os.environ.get(
            "SKILL_VERIFY_REQUESTS", "true"
        )
        skill_id = _option(options, "skill_id") or os.environ.get("SKILL_ID", "")
        device_map_raw = _option(options, "device_map") or os.environ.get("DEVICE_MAP")
        debug_raw = _option(options, "debug_pages") or os.environ.get("DEBUG_PAGES", "")
        artist_radio_raw = _option(options, "artist_radio") or os.environ.get("ARTIST_RADIO", "")

        if not ma_token:
            raise ValueError("MA_TOKEN is required")
        if not default_player_id:
            raise ValueError("DEFAULT_PLAYER_ID is required")

        return cls(
            ma_url=ma_url,
            ma_token=ma_token,
            default_player_id=default_player_id,
            player_aliases=_load_player_aliases(aliases_raw),
            skill_verify_requests=_flag(verify_raw, True),
            port=int(port_raw),
            skill_id=skill_id.strip(),
            device_map=_load_json_map(device_map_raw, "DEVICE_MAP", lower_keys=False),
            debug_pages=_flag(debug_raw, True),
            artist_radio=_flag(artist_radio_raw, False),
        )
