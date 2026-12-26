"""Member A interface implementation: SSRF-safe crawler, discovery, and page fetching."""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import quote_plus, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from app.config import MAX_PAGE_BYTES, MAX_REDIRECTS
from app.models import Account, Candidate, EngineError, Page, WarningItem
from app.security import validate_url, validate_url_async
from app.services.freshness import normalize_date_str

_USER_AGENT = "ContextForge/0.1 (+https://github.com/sayuj5/contextforge-agent-search)"


@dataclass
class _LoopClientState:
    client: httpx.AsyncClient
    active_requests: int = 0
    closing: bool = False


_loop_clients: dict[int, _LoopClientState] = {}


def _new_async_client() -> httpx.AsyncClient:
    return httpx.AsyncClient(
        headers={"User-Agent": _USER_AGENT, "Accept": "text/html,application/xhtml+xml,*/*;q=0.8"},
        follow_redirects=False,
    )


@asynccontextmanager
async def _borrow_client() -> AsyncIterator[httpx.AsyncClient]:
    """Borrow an AsyncClient bound to the current event loop, tracking active requests."""
    loop_id = id(asyncio.get_running_loop())
    state = _loop_clients.get(loop_id)
    if state is None or state.client.is_closed or state.closing:
        state = _LoopClientState(client=_new_async_client())
        _loop_clients[loop_id] = state

    state.active_requests += 1
    try:
        yield state.client
    finally:
        state.active_requests -= 1
        if state.closing and state.active_requests == 0 and not state.client.is_closed:
            await state.client.aclose()
            if _loop_clients.get(loop_id) is state:
                _loop_clients.pop(loop_id, None)


async def close_crawler() -> None:
    """Close shared crawler HTTP client for the current loop once active requests drain."""
    try:
        loop_id = id(asyncio.get_running_loop())
    except RuntimeError:
        return
    state = _loop_clients.get(loop_id)
    if state is None:
        return
    state.closing = True
    if state.active_requests == 0:
        if not state.client.is_closed:
            await state.client.aclose()
        if _loop_clients.get(loop_id) is state:
            _loop_clients.pop(loop_id, None)


def _remaining_timeout(deadline: float | None) -> float:
    if deadline is None:
        return 10.0
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise EngineError(
            code="deadline_exceeded",
            message="Request deadline exceeded before network fetch",
            status_code=504,
        )
    return min(rem, 15.0)


def _build_auth_kwargs(account: Account) -> dict[str, object]:
    headers = dict(account.headers)
    if account.bearer_token and "authorization" not in {k.lower() for k in headers}:
        headers["Authorization"] = f"Bearer {account.bearer_token}"
    return {"headers": headers, "cookies": dict(account.cookies)}


async def _fetch_with_safe_redirects(
    url: str,
    *,
    account: Account,
    deadline: float | None,
) -> tuple[httpx.Response, str]:
    current_url = await validate_url_async(url)
    auth_kwargs = _build_auth_kwargs(account)

    async with _borrow_client() as client:
        for _ in range(MAX_REDIRECTS + 1):
            timeout = _remaining_timeout(deadline)
            try:
                resp = await client.get(
                    current_url,
                    timeout=timeout,
                    headers=auth_kwargs["headers"],  # type: ignore[arg-type]
                    cookies=auth_kwargs["cookies"],  # type: ignore[arg-type]
                )
            except httpx.TimeoutException as exc:
                raise EngineError(
                    code="fetch_timeout",
                    message=f"Timed out fetching {current_url}",
                    status_code=504,
                ) from exc
            except httpx.HTTPError as exc:
                raise EngineError(
                    code="fetch_failed",
                    message=f"Network error fetching {current_url}: {type(exc).__name__}",
                    status_code=502,
                ) from exc

            if resp.is_redirect and "location" in resp.headers:
                next_raw = urljoin(current_url, resp.headers["location"])
                current_url = await validate_url_async(next_raw)
                continue
            return resp, current_url

    raise EngineError(
        code="too_many_redirects",
        message=f"Exceeded maximum redirects ({MAX_REDIRECTS})",
        status_code=502,
    )


def _extract_date_from_html(soup: BeautifulSoup, headers: dict[str, str]) -> str | None:
    meta_selectors = [
        ("meta", {"property": "article:published_time"}),
        ("meta", {"property": "article:modified_time"}),
        ("meta", {"name": "date"}),
        ("meta", {"name": "pubdate"}),
        ("meta", {"name": "last-modified"}),
    ]
    for tag_name, attrs in meta_selectors:
        tag = soup.find(tag_name, attrs=attrs)
        if tag and tag.get("content"):
            norm = normalize_date_str(str(tag["content"]))
            if norm:
                return norm

    time_tag = soup.find("time")
    if time_tag:
        dt_val = time_tag.get("datetime") or time_tag.get_text(strip=True)
        norm = normalize_date_str(str(dt_val))
        if norm:
            return norm

    last_mod = headers.get("last-modified") or headers.get("Last-Modified")
    if last_mod:
        return normalize_date_str(last_mod)
    return None


def _looks_like_login_page(status_code: int, final_url: str, html: str) -> bool:
    if status_code in {401, 403}:
        return True
    lowered_url = final_url.lower()
    if any(tok in lowered_url for tok in ("/login", "/signin", "/sign-in", "/auth")):
        return True
    lowered_html = html[:8000].lower()
    if 'type="password"' in lowered_html or "type='password'" in lowered_html:
        return True
    return False


def _build_search_target(search_url: str, query: str) -> str:
    validated = validate_url(search_url)
    if "{query}" in validated:
        return validate_url(validated.replace("{query}", quote_plus(query)))
    parsed = urlparse(validated)
    sep = "&" if parsed.query else "?"
    if "q=" not in parsed.query and "query=" not in parsed.query:
        return validate_url(f"{validated}{sep}q={quote_plus(query)}")
    return validated


async def discover(
    *,
    search_url: str,
    query: str,
    account: Account,
    deadline: float | None = None,
) -> list[Candidate]:
    """Discover candidates from a supplied search_url.

    Matches Member A shared interface contract:
        discover(*, search_url, query, account, deadline)
    """
    target_url = _build_search_target(search_url, query)
    page = await fetch_page(url=target_url, account=account, deadline=deadline)
    if page.requires_auth:
        raise EngineError(
            code="auth_required",
            message="Supplied search source requires authentication",
            status_code=401,
            warnings=page.warnings,
        )

    soup = BeautifulSoup(page.html, "lxml")
    candidates: list[Candidate] = []
    seen: set[str] = set()
    for anchor in soup.find_all("a", href=True):
        href = str(anchor["href"]).strip()
        if not href or href.startswith("#") or href.startswith("javascript:"):
            continue
        abs_url = urljoin(page.final_url, href)
        try:
            safe_url = validate_url(abs_url)
        except EngineError:
            continue
        if safe_url in seen or safe_url == page.final_url:
            continue
        title = " ".join(anchor.get_text(" ", strip=True).split())
        if len(title) < 3:
            continue
        seen.add(safe_url)
        parent_text = " ".join(anchor.parent.get_text(" ", strip=True).split()) if anchor.parent else ""
        snippet = parent_text[:300] if parent_text != title else ""
        candidates.append(
            Candidate(
                url=safe_url,
                title=title[:200],
                snippet=snippet,
                date=page.date,
                source_type="supplied_source",
                metadata={"search_url": search_url},
            )
        )
        if len(candidates) >= 30:
            break

    return candidates


async def fetch_page(
    *,
    url: str,
    account: Account,
    deadline: float | None = None,
) -> Page:
    """Fetch a single web page with SSRF, redirect, auth, and partial-content handling.

    Matches Member A shared interface contract:
        fetch_page(*, url, account, deadline)
    """
    resp, final_url = await _fetch_with_safe_redirects(url, account=account, deadline=deadline)

    if resp.status_code in {404, 410}:
        raise EngineError(
            code="not_found",
            message=f"Target URL returned HTTP {resp.status_code}",
            status_code=404,
        )

    warnings: list[WarningItem] = []
    raw_bytes = resp.content
    partial = False
    if len(raw_bytes) > MAX_PAGE_BYTES:
        raw_bytes = raw_bytes[:MAX_PAGE_BYTES]
        partial = True
        warnings.append(
            WarningItem(
                code="partial_content",
                message=f"Page exceeded {MAX_PAGE_BYTES} bytes and was truncated.",
                severity="warning",
            )
        )

    content_type = resp.headers.get("content-type", "text/html").split(";")[0].strip().lower()
    html = raw_bytes.decode(resp.encoding or "utf-8", errors="replace")

    requires_auth = _looks_like_login_page(resp.status_code, final_url, html)
    if requires_auth:
        warnings.append(
            WarningItem(
                code="login_required",
                message="Target page appears to require authentication or login.",
                severity="warning",
                details={"status_code": resp.status_code},
            )
        )

    soup = BeautifulSoup(html, "lxml")
    title = " ".join(soup.title.get_text(" ", strip=True).split()) if soup.title else final_url
    text = " ".join(soup.get_text(" ", strip=True).split())
    headers_dict = {k.lower(): v for k, v in resp.headers.items()}
    date_str = _extract_date_from_html(soup, headers_dict)

    return Page(
        url=validate_url(url),
        final_url=final_url,
        status_code=resp.status_code,
        title=title,
        html=html,
        text=text,
        content_type=content_type,
        date=date_str,
        headers=headers_dict,
        warnings=warnings,
        partial=partial,
        requires_auth=requires_auth,
        account_id=account.account_id,
    )
