"""URL validation and SSRF protection for everything the importer fetches.

Every request hop (including each redirect and every sub-request the headless
browser makes) is checked: http/https only, no embedded credentials, and the
host must resolve exclusively to public unicast addresses. Loopback, private
(RFC 1918 / ULA), link-local (incl. 169.254.169.254 cloud metadata), CGNAT,
multicast and reserved ranges are rejected.

Residual risk, documented in docs/SECURITY.md: DNS answers can change between
our check and the socket connect (rebinding). The window is small, and the
importer only runs on the user's own machine.
"""

from __future__ import annotations

import functools
import ipaddress
import socket
from urllib.parse import urlsplit, urlunsplit


class UnsafeURLError(ValueError):
    pass


ALLOWED_SCHEMES = {"http", "https"}
BLOCKED_PORTS = {22, 23, 25, 110, 143, 445, 3306, 5432, 6379, 11211, 27017, 11434}


def normalize_url(url: str) -> str:
    url = url.strip()
    if "://" not in url:
        url = "https://" + url
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower().rstrip(".")
    netloc = host
    if parts.port:
        netloc += f":{parts.port}"
    path = parts.path or "/"
    return urlunsplit((scheme, netloc, path, parts.query, ""))  # fragments never reach the server


def _ip_is_public(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip in ipaddress.ip_network("100.64.0.0/10"):
        return False  # carrier-grade NAT
    return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast
                                 or ip.is_reserved or ip.is_unspecified)


@functools.lru_cache(maxsize=512)
def _resolve(host: str, port: int) -> tuple[str, ...]:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    return tuple(sorted({i[4][0] for i in infos}))


def validate_url(url: str, allow_private: bool = False) -> str:
    """Return the normalised URL or raise :class:`UnsafeURLError`."""
    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        raise UnsafeURLError(f"Only http and https URLs are allowed (got '{parts.scheme}').")
    if parts.username or parts.password:
        raise UnsafeURLError("URLs with embedded credentials are not allowed.")
    host = (parts.hostname or "").rstrip(".")
    if not host:
        raise UnsafeURLError("URL has no host.")
    try:
        port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    except ValueError as e:
        raise UnsafeURLError("Invalid port.") from e
    if port in BLOCKED_PORTS and not allow_private:
        raise UnsafeURLError(f"Port {port} is not allowed.")
    if allow_private:
        return normalize_url(url)
    if host.lower() in ("localhost", "localhost.localdomain") or host.lower().endswith((".localhost", ".local", ".internal")):
        raise UnsafeURLError("Local network addresses are not allowed.")
    try:
        literal = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        literal = None
    if literal is not None:
        if not _ip_is_public(literal):
            raise UnsafeURLError("Private, loopback and link-local addresses are not allowed.")
        return normalize_url(url)
    try:
        addrs = _resolve(host.lower(), port)
    except socket.gaierror as e:
        raise UnsafeURLError(f"Could not resolve host '{host}'.") from e
    if not addrs:
        raise UnsafeURLError(f"Host '{host}' has no addresses.")
    for a in addrs:
        if not _ip_is_public(ipaddress.ip_address(a.split("%")[0])):
            raise UnsafeURLError(f"Host '{host}' resolves to a non-public address ({a}); refusing to connect.")
    return normalize_url(url)


def same_site(a: str, b: str) -> bool:
    ha = (urlsplit(a).hostname or "").lower().removeprefix("www.")
    hb = (urlsplit(b).hostname or "").lower().removeprefix("www.")
    return ha == hb
