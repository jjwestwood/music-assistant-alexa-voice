"""AlexaRequestVerifier against a throwaway CA standing in for Amazon's chain."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta, timezone

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID
from cryptography.x509.verification import Store

from app.verify import AlexaRequestVerifier, VerificationFailed, validate_cert_url

NOW = datetime(2026, 11, 30, 12, 0, tzinfo=timezone.utc)
URL = "https://s3.amazonaws.com/echo.api/echo-api-cert-13.pem"
SKILL = "amzn1.ask.skill.test"


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(cn):
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _ca(name, key, issuer_name, issuer_key, issuer_pub):
    return (
        x509.CertificateBuilder()
        .subject_name(_name(name))
        .issuer_name(issuer_name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=365))
        .not_valid_after(NOW + timedelta(days=3650))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(False, False, False, False, False, True, True, False, False), critical=True
        )
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_pub), critical=False
        )
        .sign(issuer_key, hashes.SHA256())
    )


def _leaf(key, issuer, issuer_key, dns="echo-api.amazon.com", not_after=None):
    return (
        x509.CertificateBuilder()
        .subject_name(_name(dns))
        .issuer_name(issuer.subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - timedelta(days=30))
        .not_valid_after(not_after or NOW + timedelta(days=300))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(True, False, True, False, False, False, False, False, False), critical=True
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()),
            critical=False,
        )
        .sign(issuer_key, hashes.SHA256())
    )


class Pki:
    def __init__(self):
        self.root_key = _key()
        self.root = _ca("Test Root", self.root_key, _name("Test Root"), self.root_key,
                        self.root_key.public_key())
        self.int_key = _key()
        self.inter = _ca("Test Intermediate", self.int_key, self.root.subject, self.root_key,
                         self.root_key.public_key())
        self.leaf_key = _key()
        self.leaf = _leaf(self.leaf_key, self.inter, self.int_key)

    def chain_pem(self, leaf=None):
        certs = [leaf or self.leaf, self.inter]
        return b"".join(c.public_bytes(serialization.Encoding.PEM) for c in certs)

    def sign(self, body: bytes, key=None) -> str:
        sig = (key or self.leaf_key).sign(body, padding.PKCS1v15(), hashes.SHA256())
        return base64.b64encode(sig).decode()


@pytest.fixture(scope="module")
def pki():
    return Pki()


def _body(timestamp=NOW, app_id=SKILL):
    return {
        "context": {"System": {"application": {"applicationId": app_id}}},
        "request": {"type": "LaunchRequest", "timestamp": timestamp.strftime("%Y-%m-%dT%H:%M:%SZ")},
    }


def _verifier(pki, skill_id=SKILL, chain=None, store=None):
    return AlexaRequestVerifier(
        skill_id,
        fetch_chain=lambda url: chain or pki.chain_pem(),
        trust_store=store or Store([pki.root]),
        now=lambda: NOW,
    )


def _request(pki, body=None, key=None):
    body = body or _body()
    raw = json.dumps(body).encode()
    headers = {"SignatureCertChainUrl": URL, "Signature-256": pki.sign(raw, key)}
    return headers, raw, body


def test_valid_request_passes(pki):
    _verifier(pki).verify(*_request(pki))


def test_tampered_body_is_rejected(pki):
    headers, raw, body = _request(pki)
    with pytest.raises(VerificationFailed, match="signature"):
        _verifier(pki).verify(headers, raw + b" ", body)


def test_signature_from_another_key_is_rejected(pki):
    with pytest.raises(VerificationFailed, match="signature"):
        _verifier(pki).verify(*_request(pki, key=_key()))


def test_missing_headers_are_rejected(pki):
    _, raw, body = _request(pki)
    with pytest.raises(VerificationFailed, match="missing"):
        _verifier(pki).verify({}, raw, body)


def test_stale_timestamp_is_rejected(pki):
    with pytest.raises(VerificationFailed, match="timestamp"):
        _verifier(pki).verify(*_request(pki, _body(timestamp=NOW - timedelta(seconds=151))))


def test_other_skill_is_rejected(pki):
    with pytest.raises(VerificationFailed, match="different skill"):
        _verifier(pki).verify(*_request(pki, _body(app_id="amzn1.ask.skill.other")))


def test_skill_id_check_is_skipped_when_unset(pki):
    _verifier(pki, skill_id="").verify(*_request(pki, _body(app_id="amzn1.ask.skill.other")))


def test_untrusted_root_is_rejected(pki):
    other = Pki()
    with pytest.raises(VerificationFailed, match="chain rejected"):
        _verifier(pki, store=Store([other.root])).verify(*_request(pki))


def test_wrong_domain_is_rejected(pki):
    leaf = _leaf(pki.leaf_key, pki.inter, pki.int_key, dns="evil.example.com")
    with pytest.raises(VerificationFailed, match="chain rejected"):
        _verifier(pki, chain=pki.chain_pem(leaf)).verify(*_request(pki))


def test_expired_certificate_is_rejected(pki):
    leaf = _leaf(pki.leaf_key, pki.inter, pki.int_key, not_after=NOW - timedelta(days=1))
    with pytest.raises(VerificationFailed, match="chain rejected"):
        _verifier(pki, chain=pki.chain_pem(leaf)).verify(*_request(pki))


@pytest.mark.parametrize(
    "url",
    [
        "https://s3.amazonaws.com/echo.api/echo-api-cert.pem",
        "https://s3.amazonaws.com:443/echo.api/echo-api-cert.pem",
        "https://S3.AMAZONAWS.COM/echo.api/../echo.api/echo-api-cert.pem",
    ],
)
def test_valid_cert_urls(url):
    validate_cert_url(url)


@pytest.mark.parametrize(
    "url",
    [
        "http://s3.amazonaws.com/echo.api/echo-api-cert.pem",
        "https://s3.amazonaws.com/EcHo.aPi/echo-api-cert.pem",
        "https://s3.amazonaws.com/invalid.path/echo-api-cert.pem",
        "https://s3.amazonaws.com/echo.api/../invalid.path/echo-api-cert.pem",
        "https://notamazon.com/echo.api/echo-api-cert.pem",
        "https://s3.amazonaws.com:563/echo.api/echo-api-cert.pem",
    ],
)
def test_invalid_cert_urls(url):
    with pytest.raises(VerificationFailed):
        validate_cert_url(url)


def test_certifi_trust_store_loads():
    from app.verify import _load_trust_store

    assert _load_trust_store() is not None


def test_cheap_checks_run_before_any_download(pki):
    fetched = []
    v = AlexaRequestVerifier(SKILL, fetch_chain=lambda url: fetched.append(url) or pki.chain_pem(),
                             trust_store=Store([pki.root]), now=lambda: NOW)
    for body in (_body(app_id="amzn1.ask.skill.other"), _body(timestamp=NOW - timedelta(hours=1))):
        headers, raw, _ = _request(pki, body)
        with pytest.raises(VerificationFailed):
            v.verify(headers, raw, body)
    assert fetched == []


def test_failed_url_is_not_fetched_again(pki):
    fetched = []

    def broken(url):
        fetched.append(url)
        raise OSError("404")

    v = AlexaRequestVerifier(SKILL, fetch_chain=broken, trust_store=Store([pki.root]), now=lambda: NOW)
    for _ in range(3):
        with pytest.raises(VerificationFailed):
            v.verify(*_request(pki))
    assert len(fetched) == 1


def test_valid_chain_is_cached(pki):
    fetched = []
    v = AlexaRequestVerifier(SKILL, fetch_chain=lambda url: fetched.append(url) or pki.chain_pem(),
                             trust_store=Store([pki.root]), now=lambda: NOW)
    v.verify(*_request(pki))
    v.verify(*_request(pki))
    assert len(fetched) == 1
