"""URL checks shared by HTTP retrieval and browser interception."""

import asyncio
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import httpcore
import httpx

from app.models.document import EngineError


def _blocked() -> EngineError:
    return EngineError("blocked", "Destination is not permitted.")


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address)
    if str(ip) == "168.63.129.16":  # Azure platform virtual IP
        return False
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped:
            return _public(str(ip.ipv4_mapped))
        if (
            ip.sixtofour
            or ip.teredo
            or ip.is_site_local
            or ip in ipaddress.ip_network("64:ff9b::/96")
        ):
            return False
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_loopback)


def checked_url(value: str, base: str | None = None) -> str:
    """Normalize the authority only. DNS is checked at connection time."""
    if not value or any(ord(c) < 32 for c in value) or "\\" in value:
        raise _blocked()
    try:
        absolute = urljoin(base, value) if base else value
        parts = urlsplit(absolute)
        if "@" in parts.netloc or parts.port == 0:
            raise _blocked()
        url = httpx.URL(absolute)
        host = url.raw_host.decode("ascii").rstrip(".")
        if url.scheme not in {"http", "https"} or not host or "%" in host:
            raise _blocked()
        if host == "localhost" or host.endswith((".localhost", ".local", ".internal")):
            raise _blocked()
        try:
            ipaddress.ip_address(host)
        except ValueError:
            # Reject ambiguous short, octal and hexadecimal IPv4 spellings.
            try:
                socket.inet_aton(host)
            except OSError:
                pass
            else:
                raise _blocked()
        else:
            if not _public(host):
                raise _blocked()
        return str(url.copy_with(fragment=None))
    except (ValueError, httpx.InvalidURL):
        raise _blocked() from None


def origin(url: str) -> tuple[str, str, int | None]:
    parsed = httpx.URL(url)
    return parsed.scheme, parsed.host, parsed.port


class PublicNetwork(httpcore.AnyIOBackend):
    """Pin a validated address while the pool retains the original TLS host."""

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        answers = await asyncio.get_running_loop().getaddrinfo(host, port, type=socket.SOCK_STREAM)
        addresses = list(dict.fromkeys(item[4][0] for item in answers))
        if not addresses or not all(_public(ip) for ip in addresses):
            raise _blocked()
        # Some Windows installations have IPv6 DNS but no IPv6 route.
        addresses.sort(key=lambda ip: ":" in ip)
        for index, address in enumerate(addresses):
            try:
                return await super().connect_tcp(
                    address, port, timeout, local_address, socket_options
                )
            except httpcore.ConnectError:
                if index == len(addresses) - 1:
                    raise
