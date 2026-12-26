"""Sayuj: Source-free public discovery service."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from urllib.parse import parse_qs, quote, unquote, urlparse

import httpx
from bs4 import BeautifulSoup

from app.models.document import Candidate, EngineError
from app.security import validate_url_async
from app.services import catalogs
from app.services.crawler_service import USER_AGENT
from app.utils.text_processing import query_terms

logger = logging.getLogger(__name__)


def _remaining_seconds(deadline: float | None) -> float:
    if deadline is None:
        return 8.0
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise EngineError("internal", "Search deadline exceeded before discovery could run.")
    return min(rem, 13.0)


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
            safe_url = await validate_url_async(target)
        except EngineError:
            continue
        title = " ".join(link.get_text(" ", strip=True).split())
        snippet_el = item.select_one(".result__snippet")
        snippet = " ".join(snippet_el.get_text(" ", strip=True).split()) if snippet_el else ""
        if title:
            candidates.append(
                {
                    "url": safe_url,
                    "title": title,
                    "snippet": snippet,
                    "date": None,
                }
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
        slug = quote(title.replace(" ", "_"), safe="()_,-")
        url = f"https://en.wikipedia.org/wiki/{slug}"
        raw_snippet = str(item.get("snippet", ""))
        snippet = " ".join(BeautifulSoup(raw_snippet, "lxml").get_text(" ", strip=True).split())
        timestamp = None  # Last edit time is not the publication date.
        try:
            safe_url = await validate_url_async(url)
        except EngineError:
            continue
        candidates.append(
            {
                "url": safe_url,
                "title": f"{title} - Wikipedia",
                "snippet": snippet,
                "date": timestamp,
            }
        )
    return candidates


def _focus(query: str) -> str:
    """Shorten long natural-language questions for full-text search recall."""
    words = [
        w
        for w in query_terms(query)
        if w
        not in {
            "according",
            "what",
            "which",
            "who",
            "where",
            "when",
            "list",
            "find",
            "provide",
            "give",
            "report",
            "number",
            "first",
            "second",
            "please",
            "cite",
            "source",
            "state",
            "table",
            "official",
            "total",
            "how",
            "many",
            "does",
            "did",
            "were",
        }
    ]
    if len(words) > 4 and words[0].isdigit() and len(words[0]) == 4:
        # Event names are frequently followed by a statistic and competitor.
        for i, word in enumerate(words[1:6], 1):
            if word in {"statistics", "results", "rankings", "standings", "population"} and i >= 3:
                return " ".join(words[:i])
    return " ".join(words[:5])


async def public_discover(
    *,
    query: str,
    role: str | None = None,
    max_age_days: int | None = None,
    deadline: float | None = None,
) -> list[Candidate]:
    """Discover public web candidates when no source.search_url is provided."""
    timeout = _remaining_seconds(deadline)
    effective_query = query
    if role and role.strip().lower() not in {"", "general", "default"}:
        role_hint = role.strip().lower()
        if any(tok in role_hint for tok in ("developer", "engineer")) and "docs" not in query.lower():
            effective_query = f"{query} documentation"

    end = time.monotonic() + timeout
    # Never pass private URLs, account details or opaque handles to a search service.
    if re.search(r"https?://|@\S+\.\w+|\S{45,}|(?:password|cookie|token)\s*[:=]", query, re.I):
        return []
    try:
        async with asyncio.timeout(min(9.0, timeout * 0.75)):
            primary = await catalogs.lookup(query, end)
        if primary:
            return primary
    except (EngineError, TimeoutError, ValueError, KeyError, TypeError):
        logger.debug("Public catalog unavailable")

    remaining = end - time.monotonic()
    if remaining <= 0.15:
        return []
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    async with httpx.AsyncClient(headers=headers, follow_redirects=False) as client:
        calls = [
            _search_wikipedia(client, query, remaining),
            _search_duckduckgo(client, effective_query, min(3, remaining)),
        ]
        focus = _focus(query)
        if focus and focus != query.lower():
            calls.append(_search_wikipedia(client, focus, remaining))
        tasks = [asyncio.create_task(c) for c in calls]
        try:
            await asyncio.wait(tasks, timeout=remaining)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)

    unique: dict[str, Candidate] = {}
    for batch in results:
        if isinstance(batch, list):
            for candidate in batch:
                unique.setdefault(candidate["url"], candidate)
        else:
            logger.debug("Public search unavailable (%s)", type(batch).__name__)
    # Reduce incidental mentions when the main providers return weak matches.
    terms = set(query_terms(query))
    return [
        item
        for item in unique.values()
        if not terms
        or len(terms.intersection(query_terms(item["title"] + " " + item["snippet"])))
        >= min(3, max(1, len(terms) // 3))
    ]
