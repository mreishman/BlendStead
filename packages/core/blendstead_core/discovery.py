"""Find the coordinator on the LAN with mDNS (zeroconf), so workers need no URL.

The coordinator advertises ``_blendstead._tcp.local.``; workers browse for it.
Only the address is advertised, never the token.
"""

from __future__ import annotations

import logging
import socket
import threading
from dataclasses import dataclass

log = logging.getLogger("blendstead.discovery")

SERVICE_TYPE = "_blendstead._tcp.local."


@dataclass
class FoundCoordinator:
    name: str
    urls: list[str]  # one per advertised address; some may be virtual adapters
    version: str | None
    cert_sha256: str | None = None  # set when the coordinator uses HTTPS

    def reachable_url(self, timeout_s: float = 1.5) -> str | None:
        """First advertised address that answers /api/health from here.

        For an HTTPS coordinator the advertised certificate fingerprint is pinned
        for this process, so later clients trust that certificate.
        """
        import ssl

        import httpx

        from .net import coordinator_verify, pin_coordinator_cert

        if self.cert_sha256:
            pin_coordinator_cert(self.cert_sha256)
        for url in _same_subnet_first(self.urls):
            try:
                verify = coordinator_verify(url)
                if httpx.get(f"{url}/api/health", timeout=timeout_s, verify=verify).status_code == 200:
                    return url
            except (httpx.HTTPError, ssl.SSLError, OSError):
                continue
        return None


VIRTUAL_ADAPTER_HINTS = ("virtualbox", "hyper-v", "vethernet", "wsl", "docker", "vmware", "virtual")


def local_ipv4_addresses(include_virtual: bool = False) -> list[str]:
    """Non-loopback IPv4 addresses of this machine.

    Adapters of virtual machines and containers (VirtualBox, Hyper-V/WSL, Docker,
    VMware) are skipped: other PCs on the LAN cannot reach those addresses.
    """
    import ifaddr

    out = []
    for adapter in ifaddr.get_adapters():
        if not include_virtual and any(h in adapter.nice_name.lower() for h in VIRTUAL_ADAPTER_HINTS):
            continue
        for ip in adapter.ips:
            if isinstance(ip.ip, str) and not ip.ip.startswith(("127.", "169.254.")):
                out.append(ip.ip)
    return sorted(set(out))


def _same_subnet_first(urls: list[str]) -> list[str]:
    """Order URLs so addresses sharing a /24 with this machine come first."""
    try:
        mine = {ip.rsplit(".", 1)[0] for ip in local_ipv4_addresses(include_virtual=True)}
    except Exception:
        return urls

    def host(url: str) -> str:
        return url.split("//", 1)[1].rsplit(":", 1)[0]

    return sorted(urls, key=lambda u: host(u).rsplit(".", 1)[0] not in mine)


class Advertiser:
    """Announce the coordinator; call close() on shutdown."""

    def __init__(self, port: int, version: str, host: str = "0.0.0.0", cert_sha256: str | None = None):
        from zeroconf import ServiceInfo, Zeroconf

        addresses = local_ipv4_addresses() if host in ("0.0.0.0", "") else [host]
        addresses = [a for a in addresses if not a.startswith("127.")]
        self._zc = None
        if not addresses:
            log.info("mDNS: no LAN address to advertise")
            return
        hostname = socket.gethostname().split(".")[0]
        self.info = ServiceInfo(
            SERVICE_TYPE,
            f"BlendStead on {hostname}.{SERVICE_TYPE}",
            addresses=[socket.inet_aton(a) for a in addresses],
            port=port,
            properties={"version": version, "path": "/",
                        **({"tls": "1", "sha256": cert_sha256} if cert_sha256 else {})},
            server=f"{hostname}.local.",
        )
        self._zc = Zeroconf()
        self._zc.register_service(self.info, allow_name_change=True)
        log.info("mDNS: advertising %s on %s:%d", SERVICE_TYPE, ",".join(addresses), port)

    def close(self) -> None:
        if self._zc is not None:
            self._zc.unregister_service(self.info)
            self._zc.close()
            self._zc = None


def discover(timeout_s: float = 5.0) -> list[FoundCoordinator]:
    """Browse the LAN for coordinators; returns what answered within the timeout."""
    from zeroconf import ServiceBrowser, ServiceListener, Zeroconf

    found: dict[str, FoundCoordinator] = {}
    first = threading.Event()

    class Listener(ServiceListener):
        def add_service(self, zc: Zeroconf, type_: str, name: str) -> None:
            info = zc.get_service_info(type_, name, timeout=3000)
            if not info or not info.parsed_addresses():
                return
            addresses = sorted(info.parsed_addresses(), key=lambda a: ":" in a)  # IPv4 first
            props = {k.decode(): (v.decode() if v else None) for k, v in info.properties.items()}
            scheme = "https" if props.get("tls") == "1" else "http"
            urls = [f"{scheme}://{f'[{a}]' if ':' in a else a}:{info.port}" for a in addresses]
            found[name] = FoundCoordinator(name, urls, props.get("version"), props.get("sha256"))
            first.set()

        def update_service(self, zc: Zeroconf, type_: str, name: str) -> None:
            self.add_service(zc, type_, name)

        def remove_service(self, zc: Zeroconf, type_: str, name: str) -> None:
            found.pop(name, None)

    zc = Zeroconf()
    try:
        ServiceBrowser(zc, SERVICE_TYPE, Listener())
        if first.wait(timeout_s):
            first.wait(0.5)  # give other coordinators a moment to answer too
    finally:
        zc.close()
    return sorted(found.values(), key=lambda c: c.name)
