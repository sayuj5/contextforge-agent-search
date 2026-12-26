"""Member B: Source-free public discovery service."""

from __future__ import annotations

import asyncio
import time
from urllib.parse import parse_qs, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from app.models import Candidate, EngineError
from app.security import validate_url

_USER_AGENT = "ContextForge/0.1 (+https://github.com/sayuj5/contextforge-agent-search)"


def _remaining_seconds(deadline: float | None) -> float:
    if deadline is None:
        return 8.0
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise EngineError(
            code="deadline_exceeded",
            message="Search deadline exceeded before discovery could run",
            status_code=504,
        )
    return min(rem, 10.0)


def _extract_ddg_target(href: str) -> str | None:
    """Unwrap DuckDuckGo redirect links like //duckduckgo.com/l/?uddg=..."""
    if not href:
        return None
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    if "duckduckgo.com" in parsed.netloc and parsed.path.startswith("/l/"):
        qs = parse_qs(parsed.query)
        uddg = qs.get("uddg")
        if uddg:
            return unquote(uddg[0])
    return href


async def _search_duckduckgo(
    client: httpx.AsyncClient,
    query: str,
    timeout: float,
) -> list[Candidate]:
    """Query DuckDuckGo HTML endpoint for public web candidates."""
    resp = await client.post(
        "https://html.duckduckgo.com/html/",
        data={"q": query},
        timeout=timeout,
    )
    resp.raise_for_status()
    soup = BeautifulSoup(resp.text, "lxml")
    candidates: list[Candidate] = []
    for item in soup.select(".result")[:15]:
        link = item.select_one("a.result__a")
        if not link:
            continue
        raw_href = link.get("href", "")
        target = _extract_ddg_target(str(raw_href))
        if not target:
            continue
        try:
            safe_url = validate_url(target)
        except EngineError:
            continue
        title = " ".join(link.get_text(" ", strip=True).split())
        snippet_el = item.select_one(".result__snippet")
        snippet = " ".join(snippet_el.get_text(" ", strip=True).split()) if snippet_el else ""
        if title:
            candidates.append(
                Candidate(
                    url=safe_url,
                    title=title,
                    snippet=snippet,
                    source_type="web",
                    metadata={"provider": "duckduckgo"},
                )
            )
    return candidates


async def _search_wikipedia(
    client: httpx.AsyncClient,
    query: str,
    timeout: float,
) -> list[Candidate]:
    """Query Wikipedia MediaWiki search API for encyclopedic/reference candidates."""
    resp = await client.get(
        "https://en.wikipedia.org/w/api.php",
        params={
            "action": "query",
            "list": "search",
            "srsearch": query,
            "srlimit": 5,
            "format": "json",
            "utf8": 1,
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    payload = resp.json()
    results = payload.get("query", {}).get("search", [])
    candidates: list[Candidate] = []
    for item in results:
        title = str(item.get("title", "")).strip()
        if not title:
            continue
        slug = title.replace(" ", "_")
        url = f"https://en.wikipedia.org/wiki/{slug}"
        raw_snippet = str(item.get("snippet", ""))
        snippet = " ".join(BeautifulSoup(raw_snippet, "lxml").get_text(" ", strip=True).split())
        timestamp = str(item.get("timestamp", ""))[:10] or None
        try:
            safe_url = validate_url(url)
        except EngineError:
            continue
        candidates.append(
            Candidate(
                url=safe_url,
                title=f"{title} - Wikipedia",
                snippet=snippet,
                date=timestamp,
                source_type="reference",
                metadata={"provider": "wikipedia"},
            )
        )
    return candidates


async def public_discover(
    *,
    query: str,
    role: str | None = None,
    max_age_days: int | None = None,
    deadline: float | None = None,
) -> list[Candidate]:
    """Discover public web candidates when no source.search_url is provided.

    Matches Member B shared interface contract:
        public_discover(*, query, role, max_age_days, deadline)
    """
    timeout = _remaining_seconds(deadline)
    effective_query = query
    if role and role.strip().lower() not in {"", "general", "default"}:
        # Lightly bias discovery without distorting the core query
        role_hint = role.strip().lower()
        if role_hint in {"developer", "engineer"} and "docs" not in query.lower():
            effective_query = f"{query} documentation"

    headers = {"User-Agent": _USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    candidates: list[Candidate] = []
    async with httpx.AsyncClient(headers=headers, follow_redirects=True) as client:
        tasks = [
            _search_duckduckgo(client, effective_query, timeout),
            _search_wikipedia(client, query, timeout),
        ]
        results = await asyncio.gather(*tasks, return_exceptions=True)

    for res in results:
        if isinstance(res, list):
            candidates.extend(res)

    # Deduplicate by URL preserving order
    seen: set[str] = set()
    deduped: list[Candidate] = []
    for cand in candidates:
        if cand.url not in seen:
            seen.add(cand.url)
            deduped.append(cand)
    return deduped
