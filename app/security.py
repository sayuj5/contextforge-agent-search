"""Security, SSRF protection, URL validation, credential redaction, and injection guards."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlparse, urlunparse

from app.config import settings
from app.models.document import EngineError

_ALLOWED_SCHEMES = {"http", "https"}
_BLOCKED_HOSTS = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "169.254.169.254",
    "0.0.0.0",
    "::1",
}

_SENSITIVE_HEADER_KEYS = {
    "authorization",
    "proxy-authorization",
    "cookie",
    "set-cookie",
    "x-api-key",
    "api-key",
    "x-auth-token",
    "x-access-token",
}

_SECRET_PATTERNS = [
    re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"),
    re.compile(r"(?i)(api[_-]?key|token|secret|password|passwd|auth)\s*[:=]\s*['\"]?[^\s'\";]+"),
]


def _is_forbidden_ip(ip_obj: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if the IP address (or its IPv4-mapped IPv6 target) is private/reserved."""
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped is not None:
        return _is_forbidden_ip(ip_obj.ipv4_mapped)
    return (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    )


def _parse_and_check_static_url(raw_url: str, *, allow_priv: bool) -> tuple[str, int, str]:
    """Validate scheme, host, credentials, and IP literal; return (host, port, normalized_url)."""
    if not raw_url or not isinstance(raw_url, str):
        raise EngineError("unsupported", "URL must be a non-empty string.")

    candidate = raw_url.strip()
    parsed = urlparse(candidate)

    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise EngineError("unsupported", "Unsupported URL scheme.")

    if not parsed.netloc or not parsed.hostname:
        raise EngineError("unsupported", "URL must include a valid host.")

    if parsed.username or parsed.password:
        raise EngineError("blocked", "URLs containing embedded credentials are not permitted.")

    host = parsed.hostname.lower().rstrip(".")
    if not allow_priv:
        if host in _BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".internal"):
            raise EngineError("blocked", "Access to local or internal hosts is blocked.")

        try:
            ip_obj = ipaddress.ip_address(host)
        except ValueError:
            ip_obj = None

        if ip_obj is not None and _is_forbidden_ip(ip_obj):
            raise EngineError("blocked", "Access to private or reserved IP addresses is blocked.")

    normalized = urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path or "/",
            parsed.params,
            parsed.query,
            "",
        )
    )
    port = parsed.port or (443 if parsed.scheme.lower() == "https" else 80)
    return host, port, normalized


def _check_resolved_infos(infos: list[tuple[object, ...]]) -> None:
    """Reject any DNS resolution result that points to a forbidden IP."""
    for info in infos:
        addr_str = str(info[4][0])  # type: ignore[index]
        resolved_ip = ipaddress.ip_address(addr_str.split("%")[0])
        if _is_forbidden_ip(resolved_ip):
            raise EngineError("blocked", "Resolved host points to a private or reserved network.")


def validate_url(raw_url: str, *, allow_private: bool | None = None) -> str:
    """Validate and normalize an HTTP(S) URL synchronously, blocking SSRF targets."""
    allow_priv = settings.allow_private_networks if allow_private is None else allow_private
    host, port, normalized = _parse_and_check_static_url(raw_url, allow_priv=allow_priv)
    if not allow_priv:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            try:
                infos = socket.getaddrinfo(host, port)
                _check_resolved_infos(infos)  # type: ignore[arg-type]
            except EngineError:
                raise
            except OSError:
                pass
    return normalized


async def validate_url_async(raw_url: str, *, allow_private: bool | None = None) -> str:
    """Validate and normalize an HTTP(S) URL without blocking the asyncio event loop."""
    allow_priv = settings.allow_private_networks if allow_private is None else allow_private
    host, port, normalized = _parse_and_check_static_url(raw_url, allow_priv=allow_priv)
    if not allow_priv:
        try:
            ipaddress.ip_address(host)
        except ValueError:
            try:
                loop = asyncio.get_running_loop()
                infos = await loop.getaddrinfo(host, port)
                _check_resolved_infos(infos)  # type: ignore[arg-type]
            except EngineError:
                raise
            except OSError:
                pass
    return normalized


def redact_secrets(text: str) -> str:
    """Redact bearer tokens, API keys, and credential assignments from logs or messages."""
    if not text:
        return text
    redacted = text
    for pattern in _SECRET_PATTERNS:
        redacted = pattern.sub(lambda m: f"{m.group(1)}[REDACTED]", redacted)
    return redacted


def sanitize_headers_for_log(headers: dict[str, str]) -> dict[str, str]:
    """Return a copy of headers with sensitive keys masked."""
    return {
        k: ("[REDACTED]" if k.lower() in _SENSITIVE_HEADER_KEYS else redact_secrets(v))
        for k, v in headers.items()
    }
