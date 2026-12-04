"""Which request headers the proxy passes on to the add-on (no Home Assistant imports, so it is testable)."""

from __future__ import annotations

from collections.abc import Mapping

# The add-on verifies that each request comes from Alexa: it needs Amazon's signature headers and the
# unchanged body. "Signature" is the older SHA-1 header, still sent alongside "Signature-256".
FORWARDED_HEADERS = ("Signature-256", "Signature", "SignatureCertChainUrl")


def forwarded_headers(request_headers: Mapping[str, str]) -> dict[str, str]:
    """Headers for the request to the add-on: the content type plus Amazon's signature headers."""
    headers = {"Content-Type": request_headers.get("Content-Type", "application/json")}
    for name in FORWARDED_HEADERS:
        value = request_headers.get(name)
        if value:
            headers[name] = value
    return headers
