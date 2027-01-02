"""Talk to the BlendStead coordinator with the standard library only (no bpy here).

Everything in this module may run on a background thread.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import os
import random
import socket
import ssl
import struct
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

USER_AGENT = "BlendStead-Blender/0.6"


class FarmError(Exception):
    pass


# --------------------------------------------------------------------------- HTTPS trust


def normalize_fingerprint(value: str) -> str:
    return value.replace(":", "").replace(" ", "").strip().lower()


def _pinned_context(host: str, port: int, fingerprint: str) -> ssl.SSLContext:
    """Trust exactly the certificate the coordinator presents, if its SHA-256 matches."""
    pem = ssl.get_server_certificate((host, port), timeout=10)
    got = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest()
    if got != normalize_fingerprint(fingerprint):
        raise FarmError(
            f"the coordinator's certificate ({got[:16]}...) does not match the fingerprint in the "
            "add-on preferences. If antivirus HTTPS scanning is on, exclude the coordinator from it."
        )
    ctx = ssl.create_default_context(cadata=pem)
    ctx.check_hostname = False
    ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
    return ctx


def is_local_address(host: str) -> bool:
    """Loopback, private-range or .local addresses: the LAN, not the internet."""
    if host.endswith(".local") or host == "localhost" or "." not in host:
        return True
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        try:
            addr = ipaddress.ip_address(socket.gethostbyname(host))
        except OSError:
            return False
    return addr.is_private or addr.is_loopback or addr.is_link_local


# --------------------------------------------------------------------------- client


class Farm:
    def __init__(self, url: str, token: str, cert_sha256: str = "", timeout: float = 30.0):
        url = url.strip().rstrip("/")
        if not url:
            raise FarmError("set the coordinator URL in the add-on preferences (or press Find)")
        if "://" not in url:
            url = "http://" + url
        self.url = url
        self.token = token.strip()
        self.timeout = timeout
        parsed = urllib.parse.urlparse(url)
        self._ctx: ssl.SSLContext | None = None
        if parsed.scheme == "https":
            if cert_sha256.strip():
                self._ctx = _pinned_context(parsed.hostname or "localhost", parsed.port or 443, cert_sha256)
            else:
                self._ctx = ssl.create_default_context()

    # --- plumbing ---
    def _open(self, method: str, path: str, body: bytes | None = None, *, auth: bool = True,
              content_type: str | None = None, timeout: float | None = None):
        headers = {"User-Agent": USER_AGENT}
        if auth:
            if not self.token:
                raise FarmError("set the farm token in the add-on preferences")
            headers["Authorization"] = f"Bearer {self.token}"
        if content_type:
            headers["Content-Type"] = content_type
        req = urllib.request.Request(self.url + path, data=body, method=method, headers=headers)
        try:
            return urllib.request.urlopen(req, timeout=timeout or self.timeout, context=self._ctx)
        except urllib.error.HTTPError as exc:
            try:
                detail = json.loads(exc.read() or b"{}").get("detail", exc.reason)
            except ValueError:
                detail = exc.reason
            if exc.code == 401:
                detail = "the farm token was not accepted; copy it again from the coordinator"
            raise FarmError(f"{detail}" if isinstance(detail, str) else json.dumps(detail)) from exc
        except (urllib.error.URLError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise FarmError(f"cannot reach the coordinator at {self.url}: {reason}") from exc

    def request(self, method: str, path: str, payload=None, **kw):
        body = json.dumps(payload).encode() if payload is not None else None
        with self._open(method, path, body, content_type="application/json" if body else None, **kw) as resp:
            data = resp.read()
        return json.loads(data) if data else None

    # --- API ---
    def health(self) -> dict:
        with self._open("GET", "/api/health", auth=False, timeout=5) as resp:
            return json.loads(resp.read())

    def workers(self) -> list[dict]:
        return self.request("GET", "/api/workers")

    def upload(self, path: str, main_blend: str | None, progress=None, cancelled=None) -> dict:
        size = os.path.getsize(path)
        digest = hashlib.sha256()
        with open(path, "rb") as f:
            while block := f.read(1 << 20):
                digest.update(block)
        info = self.request("POST", "/api/uploads", {
            "filename": os.path.basename(path), "size": size, "sha256": digest.hexdigest()})
        have = set(info["received"])
        with open(path, "rb") as f:
            for n in range(info["chunk_count"]):
                if cancelled and cancelled():
                    raise FarmError("cancelled")
                if n not in have:
                    f.seek(n * info["chunk_size"])
                    chunk = f.read(info["chunk_size"])
                    for attempt in range(3):
                        try:
                            self._open("PUT", f"/api/uploads/{info['id']}/chunks/{n}", chunk,
                                       content_type="application/octet-stream", timeout=120).close()
                            break
                        except FarmError:
                            if attempt == 2:
                                raise
                            time.sleep(2 * (attempt + 1))
                if progress:
                    progress(min((n + 1) * info["chunk_size"], size) / size)
        return self.request("POST", f"/api/uploads/{info['id']}/complete", {"main_blend": main_blend},
                            timeout=300)

    def project(self, project_id: str) -> dict:
        return self.request("GET", f"/api/projects/{project_id}")

    def submit(self, job: dict) -> dict:
        worker_os = job.get("worker_os", "any")
        if worker_os != "any":
            try:
                health = self.health()
            except (FarmError, ValueError, AttributeError) as exc:
                raise FarmError("Cannot verify coordinator OS restriction support; "
                                "no render job was submitted.") from exc
            caps = health.get("capabilities") if isinstance(health, dict) else None
            if not isinstance(caps, dict) or caps.get("worker_os") is not True:
                raise FarmError("Coordinator does not advertise worker_os support. "
                                "Upgrade the coordinator or choose Any OS.")
        response = self.request("POST", "/api/jobs", job, timeout=120)
        if worker_os != "any":
            settings = response.get("settings") if isinstance(response, dict) else None
            if not isinstance(settings, dict) or settings.get("worker_os") != worker_os:
                job_id = response.get("id", "unknown") if isinstance(response, dict) else "unknown"
                raise FarmError(f"Coordinator did not confirm the requested worker OS "
                                f"(job ID: {job_id}). A job may already exist; inspect the farm "
                                "before retrying.")
        return response

    def job(self, job_id: str) -> dict:
        return self.request("GET", f"/api/jobs/{job_id}")

    def outputs(self, job_id: str) -> list[dict]:
        return self.request("GET", f"/api/jobs/{job_id}/outputs")

    def copy_settings(self) -> dict:
        return self.request("GET", "/api/storage/copy")

    def control(self, job_id: str, action: str) -> dict:
        return self.request("POST", f"/api/jobs/{job_id}/{action}")

    def download_zip(self, job_id: str, dest: str, progress=None) -> str:
        return self._fetch(f"/api/jobs/{job_id}/download.zip", dest, progress)

    def download_output(self, job_id: str, output_id: str, dest: str, progress=None) -> str:
        return self._fetch(f"/api/jobs/{job_id}/outputs/{output_id}", dest, progress)

    def _fetch(self, path: str, dest: str, progress=None) -> str:
        part = dest + ".part"
        with self._open("GET", path, timeout=300) as resp, open(part, "wb") as f:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            while block := resp.read(1 << 20):
                f.write(block)
                done += len(block)
                if progress and total:
                    progress(done / total)
        os.replace(part, dest)
        return dest

    def dashboard_url(self, job_id: str | None = None) -> str:
        return f"{self.url}/jobs/{job_id}" if job_id else self.url + "/"


# --------------------------------------------------------------------------- mDNS discovery
#
# A minimal one-shot mDNS query (RFC 6762) for _blendstead._tcp.local, so the
# add-on needs no zeroconf package. Responders answer a query sent from a
# normal (non-5353) port directly back to that port.

SERVICE = "_blendstead._tcp.local"
MDNS = ("224.0.0.251", 5353)
T_A, T_PTR, T_TXT, T_SRV = 1, 12, 16, 33


@dataclass
class Found:
    name: str
    port: int = 0
    addresses: list[str] = field(default_factory=list)
    props: dict[str, str] = field(default_factory=dict)
    target: str = ""

    @property
    def scheme(self) -> str:
        return "https" if self.props.get("tls") == "1" else "http"

    @property
    def urls(self) -> list[str]:
        return [f"{self.scheme}://{a}:{self.port}" for a in self.addresses]


def _encode_name(name: str) -> bytes:
    return b"".join(bytes([len(p)]) + p.encode() for p in name.strip(".").split(".")) + b"\0"


def build_query(qid: int) -> bytes:
    return struct.pack("!HHHHHH", qid, 0, 1, 0, 0, 0) + _encode_name(SERVICE) + struct.pack("!HH", T_PTR, 1)


def _read_name(data: bytes, pos: int) -> tuple[str, int]:
    labels, end, jumps = [], None, 0
    while True:
        length = data[pos]
        if length & 0xC0 == 0xC0:  # compression pointer
            if end is None:
                end = pos + 2
            pos = ((length & 0x3F) << 8) | data[pos + 1]
            jumps += 1
            if jumps > 32:
                raise ValueError("name loop")
            continue
        pos += 1
        if length == 0:
            break
        labels.append(data[pos:pos + length].decode("utf-8", "replace"))
        pos += length
    return ".".join(labels), end if end is not None else pos


def parse_response(data: bytes) -> list[tuple[str, int, bytes, int]]:
    """Every record in a DNS message as (name, type, rdata, rdata offset)."""
    _id, _flags, qd, an, ns, ar = struct.unpack("!HHHHHH", data[:12])
    pos = 12
    for _ in range(qd):
        _, pos = _read_name(data, pos)
        pos += 4
    out = []
    for _ in range(an + ns + ar):
        name, pos = _read_name(data, pos)
        rtype, _cls, _ttl, rdlen = struct.unpack("!HHIH", data[pos:pos + 10])
        pos += 10
        out.append((name, rtype, data[pos:pos + rdlen], pos))
        pos += rdlen
    return out


def _collect(messages: list[bytes]) -> list[Found]:
    services: dict[str, Found] = {}
    hosts: dict[str, list[str]] = {}
    for data in messages:
        try:
            records = parse_response(data)
        except (ValueError, IndexError, struct.error):
            continue
        for name, rtype, rdata, offset in records:
            key = name.lower()
            if rtype == T_PTR and key == SERVICE:
                inst, _ = _read_name(data, offset)
                services.setdefault(inst.lower(), Found(inst))
            elif rtype == T_SRV:
                _prio, _weight, port = struct.unpack("!HHH", rdata[:6])
                target, _ = _read_name(data, offset + 6)
                f = services.setdefault(key, Found(name))
                f.port, f.target = port, target.lower()
            elif rtype == T_TXT:
                f = services.setdefault(key, Found(name))
                i = 0
                while i < len(rdata):
                    n = rdata[i]
                    entry = rdata[i + 1:i + 1 + n].decode("utf-8", "replace")
                    i += 1 + n
                    k, _, v = entry.partition("=")
                    if k:
                        f.props[k] = v
            elif rtype == T_A and len(rdata) == 4:
                hosts.setdefault(key, []).append(socket.inet_ntoa(rdata))
    found = []
    for key, f in services.items():
        if not key.endswith(SERVICE) or not f.port:
            continue
        f.addresses = sorted(set(hosts.get(f.target, [])))
        if f.addresses:
            found.append(f)
    return found


def discover(timeout_s: float = 2.5) -> list[Found]:
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 255)
        sock.bind(("", 0))
        sock.settimeout(0.25)
        sock.sendto(build_query(random.randint(1, 0xFFFF)), MDNS)
        messages, deadline = [], time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            try:
                data, _addr = sock.recvfrom(9000)
                messages.append(data)
            except TimeoutError:
                if messages and _collect(messages):
                    break  # answered; stop early
            except OSError:
                break
        return _collect(messages)
    finally:
        sock.close()


def find_coordinator(timeout_s: float = 2.5) -> tuple[str, str] | None:
    """(url, certificate fingerprint or "") of the first coordinator that answers."""
    for found in discover(timeout_s):
        fp = found.props.get("sha256", "")
        for url in found.urls:
            try:
                Farm(url, "", fp).health()
                return url, fp
            except (FarmError, OSError):
                continue
    return None
