"""Optional HTTPS: a self-signed certificate made on first run.

Clients trust it by its SHA-256 fingerprint (``BLENDSTEAD_CERT_SHA256``), which the
coordinator prints at start-up and advertises over mDNS, so no certificate
authority or per-machine install is needed. A certificate from your own CA can
be used instead with ``--cert`` / ``--key``.
"""

from __future__ import annotations

import datetime as dt
import ipaddress
import os
import socket
from pathlib import Path

CERT_FILE = "cert.pem"
KEY_FILE = "key.pem"


def ensure_self_signed(folder: Path, extra_names: list[str] | None = None) -> tuple[Path, Path]:
    """Return (cert, key) in ``folder``, creating them if they do not exist yet."""
    cert_path, key_path = folder / CERT_FILE, folder / KEY_FILE
    if cert_path.is_file() and key_path.is_file():
        return cert_path, key_path

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    from blendstead_core.discovery import local_ipv4_addresses

    host = socket.gethostname().split(".")[0]
    dns = sorted({host, f"{host}.local", "localhost", *(extra_names or [])})
    ips = {"127.0.0.1"}
    try:
        ips.update(local_ipv4_addresses(include_virtual=True))
    except Exception:
        pass
    key = ec.generate_private_key(ec.SECP256R1())
    # The display name has a 64-character limit. Keep full DNS names in the SAN.
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "BlendStead")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=3650))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.DNSName(d) for d in dns] + [x509.IPAddress(ipaddress.ip_address(i)) for i in sorted(ips)]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=True, key_cert_sign=True, crl_sign=False, content_commitment=False,
                          key_encipherment=False, data_encipherment=False, key_agreement=False,
                          encipher_only=False, decipher_only=False),
            critical=True,
        )
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
        .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(key.public_key()), critical=False)
        .sign(key, hashes.SHA256())
    )
    folder.mkdir(parents=True, exist_ok=True)
    fd = os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                  serialization.NoEncryption()))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    return cert_path, key_path


def fingerprint(cert_path: Path) -> str:
    """SHA-256 of the certificate (DER), as lowercase hex, the form clients pin."""
    from blendstead_core.net import pem_fingerprint

    return pem_fingerprint(cert_path.read_text(encoding="ascii"))
