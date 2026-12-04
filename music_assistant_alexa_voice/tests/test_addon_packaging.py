"""The add-on's options and the Home Assistant Cloud proxy stay consistent with the app."""

import importlib.util
import re
from pathlib import Path

import pytest

ADDON = Path(__file__).resolve().parents[1]
PROXY_HEADERS = ADDON.parent / "custom_components" / "music_assistant_alexa_voice" / "headers.py"


def _keys(text: str, section: str) -> set[str]:
    """Two-space-indented keys under a top-level `section:` of a simple YAML file."""
    keys, inside = set(), False
    for line in text.splitlines():
        if re.match(r"^\S", line):
            inside = line.rstrip() == f"{section}:"
        elif inside and (m := re.match(r"^  ([a-z_]+):", line)):
            keys.add(m.group(1))
    return keys


def test_every_option_has_a_schema_entry_a_translation_and_is_read():
    config = (ADDON / "config.yaml").read_text()
    options, schema = _keys(config, "options"), _keys(config, "schema")
    translations = _keys((ADDON / "translations" / "en.yaml").read_text(), "configuration")
    loader = (ADDON / "app" / "config.py").read_text()
    assert "skill_verify_requests" in options
    assert options == schema
    assert options <= translations
    assert [key for key in options if f'"{key}"' not in loader] == []


@pytest.mark.skipif(not PROXY_HEADERS.exists(), reason="the HA Cloud proxy is not in this checkout")
def test_proxy_passes_amazons_signature_headers_to_the_addon():
    spec = importlib.util.spec_from_file_location("proxy_headers", PROXY_HEADERS)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    incoming = {"Content-Type": "application/json; charset=utf-8", "Signature-256": "sig256",
                "SignatureCertChainUrl": "https://s3.amazonaws.com/echo.api/echo-api-cert.pem",
                "Authorization": "Bearer proxy-token", "Host": "example.ui.nabu.casa"}
    assert module.forwarded_headers(incoming) == {
        "Content-Type": "application/json; charset=utf-8", "Signature-256": "sig256",
        "SignatureCertChainUrl": "https://s3.amazonaws.com/echo.api/echo-api-cert.pem"}
