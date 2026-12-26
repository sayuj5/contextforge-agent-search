"""Security, SSRF protection, URL validation, credential redaction, and injection guards."""

from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
from urllib.parse import urlparse, urlunparse

from app.config import settings
from app.models import EngineError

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

_INJECTION_PATTERNS = [
    re.compile(r"(?i)\bignore\s+(all\s+)?(previous|prior|above)\s+instructions?\b"),
    re.compile(r"(?i)\bdisregard\s+(all\s+)?(previous|prior|system)\s+instructions?\b"),
    re.compile(r"(?i)\byou\s+are\s+now\s+(a|an|in)\s+"),
    re.compile(r"(?i)<\s*(system|developer|assistant)\s*>"),
    re.compile(r"(?i)\b(system\s+prompt|developer\s+message|reveal\s+your\s+prompt)\b"),
    re.compile(r"(?i)\bexecute\s+(shell|command|bash|powershell|tool)\b"),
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
        raise EngineError(code="invalid_url", message="URL must be a non-empty string", status_code=400)

    candidate = raw_url.strip()
    parsed = urlparse(candidate)

    if parsed.scheme.lower() not in _ALLOWED_SCHEMES:
        raise EngineError(
            code="invalid_url",
            message=f"Unsupported URL scheme: {parsed.scheme or 'missing'}",
            status_code=400,
        )

    if not parsed.netloc or not parsed.hostname:
        raise EngineError(code="invalid_url", message="URL must include a valid host", status_code=400)

    if parsed.username or parsed.password:
        raise EngineError(
            code="invalid_url",
            message="URLs containing embedded credentials are not permitted",
            status_code=400,
        )

    host = parsed.hostname.lower().rstrip(".")
    if not allow_priv:
        if host in _BLOCKED_HOSTS or host.endswith(".local") or host.endswith(".internal"):
            raise EngineError(
                code="ssrf_blocked",
                message="Access to local or internal hosts is blocked",
                status_code=403,
            )

        try:
            ip_obj = ipaddress.ip_address(host)
        except ValueError:
            ip_obj = None

        if ip_obj is not None and _is_forbidden_ip(ip_obj):
            raise EngineError(
                code="ssrf_blocked",
                message="Access to private or reserved IP addresses is blocked",
                status_code=403,
            )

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
            raise EngineError(
                code="ssrf_blocked",
                message="Resolved host points to a private or reserved network",
                status_code=403,
            )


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


def detect_prompt_injection(text: str) -> list[str]:
    """Return matched prompt-injection indicators in untrusted webpage text."""
    if not text:
        return []
    matches: list[str] = []
    for pattern in _INJECTION_PATTERNS:
        found = pattern.search(text)
        if found:
            matches.append(found.group(0))
    return matches


def isolate_untrusted_text(text: str) -> tuple[str, bool]:
    """Neutralize prompt-injection directives in untrusted content.

    Returns (sanitized_text, injection_detected).
    """
    if not text:
        return "", False
    detected = False
    sanitized = text
    for pattern in _INJECTION_PATTERNS:
        if pattern.search(sanitized):
            detected = True
            sanitized = pattern.sub("[UNTRUSTED_INSTRUCTION_FILTERED]", sanitized)
    return sanitized, detected
