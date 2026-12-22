"""Client address for throttling.

The ASGI peer address is used as-is. Uvicorn runs with ``--no-proxy-headers`` by default,
so a client cannot spoof its address with ``X-Forwarded-For``. Behind a trusted reverse
proxy, enable ``--proxy-headers --forwarded-allow-ips=<proxy ip>`` explicitly.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress

from starlette.requests import Request


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def throttle_key(ip: str) -> str:
    """IPv6 clients are bucketed by /64 (one subscriber usually owns a whole /64)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return ip
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is None:
        return str(ipaddress.ip_network(f"{addr}/64", strict=False))
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped is not None:
        return str(addr.ipv4_mapped)
    return str(addr)


def hmac_identifier(key: bytes, kind: str, value: str) -> bytes:
    """Domain-separated HMAC-SHA256 pseudonym (no raw emails/IPs stored)."""
    return hmac.new(key, f"{kind}:{value}".encode(), hashlib.sha256).digest()
