"""HTTPS settings and Blender release sources."""

from __future__ import annotations

import os
import ssl
from functools import cache
from urllib.parse import urlparse

USER_AGENT = "BlendFarm/0.2 (+local render farm)"

# Official blender.org release folder first, then official mirrors listed on
# blender.org/download/mirrors. Each must contain the same Blender{X.Y}/ folders.
# Override with BLENDFARM_BLENDER_SOURCES (comma-separated URLs).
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
    raw = os.environ.get("BLENDFARM_BLENDER_SOURCES")
    sources = [s.strip() for s in raw.split(",")] if raw else list(DEFAULT_BLENDER_SOURCES)
    return [s if s.endswith("/") else s + "/" for s in sources if s]


def allowed_blender_hosts() -> set[str]:
    return {urlparse(s).hostname or "" for s in blender_sources()}


def is_allowed_blender_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme == "https" and parsed.hostname in allowed_blender_hosts()
