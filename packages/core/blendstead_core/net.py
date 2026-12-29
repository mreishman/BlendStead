"""HTTPS settings and Blender release sources."""

from __future__ import annotations

import os
import ssl
from functools import cache
from urllib.parse import urlparse

from . import __version__

USER_AGENT = f"BlendStead/{__version__} (+local render farm)"

# Official blender.org release folder first, then official mirrors listed on
# blender.org/download/mirrors. Each must contain the same Blender{X.Y}/ folders.
# Override with BLENDSTEAD_BLENDER_SOURCES (comma-separated URLs).
DEFAULT_BLENDER_SOURCES = (
    "https://download.blender.org/release/",
    "https://mirror.clarkson.edu/blender/release/",
    "https://mirrors.ocf.berkeley.edu/blender/release/",
    "https://ftp.halifax.rwth-aachen.de/blender/release/",
    "https://ftp.nluug.nl/pub/graphics/blender/release/",
    "https://mirrors.dotsrc.org/blender/blender-release/",
)
PRIMARY_BLENDER_HOST = "download.blender.org"


@cache
def ssl_context() -> ssl.SSLContext:
    """Verify HTTPS with the operating system's certificate store.

    This matches what browsers trust, so it keeps working on machines where
    antivirus or a proxy re-signs HTTPS traffic with a locally trusted root.
    """
    try:
        import truststore

        return truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    except ImportError:  # pragma: no cover
        return ssl.create_default_context()


def blender_sources() -> list[str]:
    raw = os.environ.get("BLENDSTEAD_BLENDER_SOURCES")
    sources = [s.strip() for s in raw.split(",")] if raw else list(DEFAULT_BLENDER_SOURCES)
    return [s if s.endswith("/") else s + "/" for s in sources if s]


def allowed_blender_hosts() -> set[str]:
    return {urlparse(s).hostname or "" for s in blender_sources()}


def is_allowed_blender_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname in allowed_blender_hosts()


# --------------------------------------------------------------------------- coordinator HTTPS
#
# A coordinator started with --https uses a self-signed certificate. Clients trust
# it by fingerprint: BLENDSTEAD_CERT_SHA256 (printed by the coordinator, advertised
# over mDNS). BLENDSTEAD_CA_CERT names a PEM file to trust instead (your own CA).

_pinned: str | None = None


class CertificateMismatch(ssl.SSLError):
    pass


def normalize_fingerprint(value: str) -> str:
    return value.replace(":", "").replace(" ", "").strip().lower()


def pem_fingerprint(pem: str) -> str:
    import hashlib

    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()


def pin_coordinator_cert(fingerprint: str | None) -> None:
    """Trust the coordinator certificate with this fingerprint (e.g. one found by mDNS)."""
    global _pinned
    _pinned = normalize_fingerprint(fingerprint) if fingerprint else None


def pinned_fingerprint() -> str | None:
    value = _pinned or os.environ.get("BLENDSTEAD_CERT_SHA256")
    return normalize_fingerprint(value) if value else None


def pinned_context(host: str, port: int, fingerprint: str, timeout: float = 10.0) -> ssl.SSLContext:
    """An SSL context that trusts exactly the certificate ``host`` presents, if its fingerprint matches.

    The certificate is fetched once and becomes the only trusted root, so later
    connections are verified by normal TLS against it. The hostname is not checked:
    the fingerprint already identifies the coordinator, whatever address is used.
    """
    pem = ssl.get_server_certificate((host, port), timeout=timeout)
    got = pem_fingerprint(pem)
    if got != normalize_fingerprint(fingerprint):
        hint = "check BLENDSTEAD_CERT_SHA256 against `blendstead-coordinator --show-cert`"
        if issuer := _foreign_issuer(pem):
            hint = (f"the certificate was issued by {issuer!r}, not by the coordinator: antivirus HTTPS "
                    "scanning or a proxy is re-signing the connection; exclude the coordinator's "
                    "address from HTTPS scanning")
        raise CertificateMismatch(
            f"{host}:{port} presented certificate {got[:16]}..., expected {fingerprint[:16]}...; {hint}"
        )
    ctx = ssl.create_default_context(cadata=pem)
    ctx.check_hostname = False
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return ctx


def coordinator_verify(url: str) -> ssl.SSLContext | bool:
    """What httpx should use as ``verify`` for a coordinator URL."""
    parsed = urlparse(url)
    if parsed.scheme != "https":
        return True
    if fp := pinned_fingerprint():
        return pinned_context(parsed.hostname or "localhost", parsed.port or 443, fp)
    if ca := os.environ.get("BLENDSTEAD_CA_CERT"):
        return ssl.create_default_context(cafile=ca)
    return ssl_context()  # a certificate the operating system already trusts


def _foreign_issuer(pem: str) -> str | None:
    """The issuer's common name if the certificate is not self-signed (so someone re-signed it)."""
    try:
        from cryptography import x509
        from cryptography.x509.oid import NameOID
    except ImportError:  # pragma: no cover - only the coordinator requires cryptography
        return None
    cert = x509.load_pem_x509_certificate(pem.encode("ascii"))
    if cert.issuer == cert.subject:
        return None
    names = cert.issuer.get_attributes_for_oid(NameOID.COMMON_NAME)
    return str(names[0].value) if names else cert.issuer.rfc4514_string()
