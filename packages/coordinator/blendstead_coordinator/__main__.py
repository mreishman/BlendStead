"""``blendstead-coordinator`` command."""

from __future__ import annotations

import argparse
import os
from pathlib import Path

import uvicorn

from blendstead_core.discovery import Advertiser

from . import __version__
from .app import create_app
from .config import TOKEN_FILE, Settings
from .tls import ensure_self_signed, fingerprint


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="blendstead-coordinator")
    parser.add_argument("--host", help="interface to listen on (default 0.0.0.0)")
    parser.add_argument("--port", type=int, help="port (default 8420)")
    parser.add_argument("--data-dir", type=Path, help="where the database and files live")
    parser.add_argument(
        "--show-token", action="store_true", help="print the token and exit"
    )
    parser.add_argument(
        "--https", action="store_true",
        help="serve HTTPS with a self-signed certificate made on first run (or BLENDSTEAD_HTTPS=1)",
    )
    parser.add_argument("--cert", type=Path, help="HTTPS certificate (PEM) instead of the self-signed one")
    parser.add_argument("--key", type=Path, help="private key (PEM) for --cert")
    parser.add_argument(
        "--show-cert", action="store_true", help="print the HTTPS certificate fingerprint and exit"
    )
    parser.add_argument(
        "--no-mdns", action="store_true", help="do not advertise on the LAN (workers then need a URL)"
    )
    args = parser.parse_args(argv)

    settings = Settings.load(data_dir=args.data_dir, host=args.host, port=args.port)
    if args.show_token:
        print(settings.token)
        return

    cert = args.cert or (Path(p) if (p := os.environ.get("BLENDSTEAD_TLS_CERT")) else None)
    key = args.key or (Path(p) if (p := os.environ.get("BLENDSTEAD_TLS_KEY")) else None)
    if bool(cert) != bool(key):
        parser.error("--cert and --key go together")
    wants_https = args.https or os.environ.get("BLENDSTEAD_HTTPS", "").lower() in ("1", "true", "yes")
    if not cert and (wants_https or args.show_cert):
        cert, key = ensure_self_signed(settings.data_dir / "tls")
    if args.show_cert:
        print(f"{fingerprint(cert)}  {cert}")
        return
    settings.tls_cert, settings.tls_key = cert, key
    scheme = "https" if cert else "http"
    fp = fingerprint(cert) if cert else None

    print(f"BlendStead coordinator on {scheme}://{settings.host}:{settings.port}")
    print(f"Data folder: {settings.data_dir}")
    print(f"Token file:  {settings.data_dir / TOKEN_FILE}  (or run with --show-token)")
    print(f"Dashboard:   {scheme}://localhost:{settings.port}/")
    if fp:
        print(f"Certificate: {cert}")
        print(f"  SHA-256 fingerprint: {fp}")
        print("  Workers found by mDNS trust it automatically; elsewhere set BLENDSTEAD_CERT_SHA256 to it.")
    advertiser = None
    if not args.no_mdns:
        try:
            advertiser = Advertiser(settings.port, __version__, settings.host, cert_sha256=fp)
        except Exception as exc:  # mDNS is a convenience; never block startup on it
            print(f"mDNS advertising unavailable: {exc}")
    tls = {"ssl_certfile": str(cert), "ssl_keyfile": str(key)} if cert else {}
    try:
        uvicorn.run(create_app(settings), host=settings.host, port=settings.port, log_level="info", **tls)
    finally:
        if advertiser:
            advertiser.close()


if __name__ == "__main__":
    main()
