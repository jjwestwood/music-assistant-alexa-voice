"""Verify that an incoming request really comes from Alexa, for this skill.

Implements Amazon's requirements for skills hosted as a web service
(https://developer.amazon.com/en-US/docs/alexa/custom-skills/host-a-custom-skill-as-a-web-service.html):

1. The SignatureCertChainUrl header points at https://s3.amazonaws.com/echo.api/...
2. The certificate chain it serves is valid now, chains to a trusted root and is
   issued for echo-api.amazon.com.
3. The Signature-256 header is a valid RSA SHA-256 signature of the raw body,
   made with that certificate's key.
4. The request timestamp is within 150 seconds of now.
5. Optionally, the request's applicationId equals the configured skill ID.

Uses only the `cryptography` package (path validation via
``cryptography.x509.verification``), not ask-sdk-webservice-support, whose
``certvalidator`` dependency is unmaintained and breaks with current asn1crypto.
"""

from __future__ import annotations

import base64
import logging
import posixpath
import threading
import time
import warnings
from datetime import datetime, timezone
from typing import Any, Callable, Mapping
from urllib.parse import urlsplit

import certifi
import httpx
from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.verification import PolicyBuilder, Store, VerificationError

logger = logging.getLogger(__name__)

ECHO_API_DOMAIN = "echo-api.amazon.com"
MAX_TIMESTAMP_SKEW_SECONDS = 150
_CERT_CACHE_SECONDS = 3600
# A certificate URL that failed is not fetched again for this long, so junk requests with
# plausible URLs cannot keep the workers busy downloading.
_FAILED_CERT_CACHE_SECONDS = 60
_MAX_CACHE_ENTRIES = 64


class VerificationFailed(Exception):
    """The request is not a genuine Alexa request for this skill."""


def validate_cert_url(url: str) -> None:
    """Raise unless the URL matches Amazon's rules for SignatureCertChainUrl."""
    parts = urlsplit(url)
    if parts.scheme.lower() != "https":
        raise VerificationFailed("certificate URL is not https")
    if (parts.hostname or "").lower() != "s3.amazonaws.com":
        raise VerificationFailed("certificate URL host is not s3.amazonaws.com")
    if parts.port not in (None, 443):
        raise VerificationFailed("certificate URL port is not 443")
    path = posixpath.normpath(parts.path)
    if not path.startswith("/echo.api/"):
        raise VerificationFailed("certificate URL path is not under /echo.api/")


def _load_trust_store() -> Store:
    """certifi's roots, loaded one by one so a single malformed root cannot break them all."""
    with open(certifi.where(), "rb") as handle:
        bundle = handle.read()
    end = b"-----END CERTIFICATE-----"
    roots = []
    for block in bundle.split(end)[:-1]:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                roots.append(x509.load_pem_x509_certificate(block + end))
        except ValueError:
            continue
    return Store(roots)


def _download_chain(url: str) -> bytes:
    response = httpx.get(url, timeout=5.0, follow_redirects=False)
    response.raise_for_status()
    return response.content


class AlexaRequestVerifier:
    """Checks signature, certificate chain, timestamp and skill ID."""

    def __init__(
        self,
        skill_id: str | None,
        *,
        fetch_chain: Callable[[str], bytes] = _download_chain,
        trust_store: Store | None = None,
        now: Callable[[], datetime] = lambda: datetime.now(timezone.utc),
    ) -> None:
        self._skill_id = (skill_id or "").strip() or None
        self._fetch_chain = fetch_chain
        self._trust_store = trust_store
        self._now = now
        self._cache: dict[str, tuple[float, x509.Certificate]] = {}
        self._failed: dict[str, float] = {}
        self._lock = threading.Lock()

    def verify(self, headers: Mapping[str, str], raw_body: bytes, body: dict[str, Any]) -> None:
        """Raise VerificationFailed if the request must be rejected."""
        cert_url = headers.get("SignatureCertChainUrl")
        signature = headers.get("Signature-256")
        if not cert_url or not signature:
            raise VerificationFailed("missing SignatureCertChainUrl or Signature-256 header")

        # Cheap checks first: they need no network, and a request that fails them is rejected
        # before any certificate is downloaded. The signature check below still covers them,
        # since the signature is over the whole body.
        self._check_timestamp(body)
        self._check_skill_id(body)
        validate_cert_url(cert_url)
        leaf = self._leaf_certificate(cert_url)
        self._check_signature(leaf, signature, raw_body)

    # -- steps -------------------------------------------------------------

    def _leaf_certificate(self, url: str) -> x509.Certificate:
        now = time.monotonic()
        with self._lock:
            cached = self._cache.get(url)
            if cached and cached[0] > now:
                leaf = cached[1]
                if leaf.not_valid_after_utc > self._now():
                    return leaf
            if self._failed.get(url, 0) > now:
                raise VerificationFailed("certificate chain recently failed; not fetched again")

        try:
            certs = x509.load_pem_x509_certificates(self._fetch_chain(url))
            if not certs:
                raise ValueError("certificate chain is empty")
        except Exception as exc:  # network or parse error
            self._remember_failure(url)
            raise VerificationFailed(f"could not load certificate chain: {exc}") from exc

        leaf, intermediates = certs[0], certs[1:]
        if self._trust_store is None:
            self._trust_store = _load_trust_store()
        verifier = (
            PolicyBuilder()
            .store(self._trust_store)
            .time(self._now())
            .build_server_verifier(x509.DNSName(ECHO_API_DOMAIN))
        )
        try:
            verifier.verify(leaf, intermediates)
        except VerificationError as exc:
            self._remember_failure(url)
            raise VerificationFailed(f"certificate chain rejected: {exc}") from exc

        with self._lock:
            if len(self._cache) >= _MAX_CACHE_ENTRIES:
                self._cache.clear()
            self._cache[url] = (time.monotonic() + _CERT_CACHE_SECONDS, leaf)
        return leaf

    def _remember_failure(self, url: str) -> None:
        with self._lock:
            if len(self._failed) >= _MAX_CACHE_ENTRIES:
                now = time.monotonic()
                self._failed = {u: t for u, t in self._failed.items() if t > now}
                if len(self._failed) >= _MAX_CACHE_ENTRIES:
                    self._failed.clear()
            self._failed[url] = time.monotonic() + _FAILED_CERT_CACHE_SECONDS

    @staticmethod
    def _check_signature(leaf: x509.Certificate, signature_b64: str, raw_body: bytes) -> None:
        public_key = leaf.public_key()
        if not isinstance(public_key, rsa.RSAPublicKey):
            raise VerificationFailed("certificate key is not RSA")
        try:
            signature = base64.b64decode(signature_b64, validate=True)
            public_key.verify(signature, raw_body, padding.PKCS1v15(), hashes.SHA256())
        except (InvalidSignature, ValueError) as exc:
            raise VerificationFailed("signature does not match the request body") from exc

    def _check_timestamp(self, body: dict[str, Any]) -> None:
        raw = (body.get("request") or {}).get("timestamp")
        if not isinstance(raw, str):
            raise VerificationFailed("request has no timestamp")
        try:
            stamp = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        except ValueError as exc:
            raise VerificationFailed("request timestamp is not ISO 8601") from exc
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        skew = abs((self._now() - stamp).total_seconds())
        if skew > MAX_TIMESTAMP_SKEW_SECONDS:
            raise VerificationFailed(f"request timestamp is {int(skew)} s away from now")

    def _check_skill_id(self, body: dict[str, Any]) -> None:
        if not self._skill_id:
            return
        if application_id(body) != self._skill_id:
            raise VerificationFailed("request is for a different skill")


def application_id(body: dict[str, Any]) -> str | None:
    """Return the applicationId from context (always present) or session."""
    context_app = (((body.get("context") or {}).get("System") or {}).get("application") or {})
    session_app = ((body.get("session") or {}).get("application") or {})
    return context_app.get("applicationId") or session_app.get("applicationId")
