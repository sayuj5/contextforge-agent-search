"""Sayuj: Source-free public discovery service."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from functools import lru_cache
from urllib.parse import parse_qs, quote, unquote, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup
from lxml import etree

from app.models.document import Candidate, EngineError
from app.security import validate_url_async
from app.services import catalogs
from app.services.crawler_service import USER_AGENT
from app.utils.text_processing import query_terms

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _search_tls():
    """Share public CA settings only. Each query still gets its own cookie jar."""
    return httpx.create_ssl_context()


def _remaining_seconds(deadline: float | None) -> float:
    if deadline is None:
        return 8.0
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise EngineError("internal", "Search deadline exceeded before discovery could run.")
    return min(rem, 14.5)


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


def _topic(query: str) -> str:
    """Recover a name or title from a question without losing initials or accents."""
    clean = re.sub(
        r"^(?:when|where|who|what|which|how)\s+(?:(?:is|the|was|did|were|of|name|date|year)\s+)*",
        "",
        query,
        flags=re.I,
    )
    clean = re.sub(
        r"^(?:(?:birth|death|founding|launch|opening|dedication|construction)\s+)?(?:date|year|name)\s+(?:of|for)\s+",
        "",
        clean,
        flags=re.I,
    )
    clean = re.sub(
        r"^(?:(?:(?:original|first)\s+)?(?:designer|architect|founder|namesake)\s+of\s+"
        r"|(?:(?:architect|engineer|person)\s+)?(?:designed|founded|built|established)\s+)(?:the\s+)?",
        "",
        clean,
        flags=re.I,
    )
    clean = re.sub(r"\s+open[? ]*$", "", clean, flags=re.I) if re.match(r"when did ", query, re.I) else clean
    clean = re.sub(r"^(?:who|whom|which person)\s+(?:is|was)\s+", "", clean, flags=re.I)
    clean = re.sub(r"^(?:the\s+)?(?:person|engineer|architect)\s+(?:who|whom)\s+", "", clean, flags=re.I)
    clean = re.sub(
        r"^(?:the\s+)?(?:namesake|designer|architect|founder|opening|launch)\s+(?:of|for)\s+(?:the\s+)?",
        "",
        clean,
        flags=re.I,
    )
    clean = re.sub(
        r"\b(?:originally\s+)?located (?:entirely|wholly) (?:in|within)\b",
        "entirely within",
        clean,
        flags=re.I,
    )
    candidate = re.split(
        r"(?:'s|’s)?\s+(?:was |is |were )?(?:born|birth(?:day)?|died|death|founded|founding|"
        r"dedicated|dedication|opened|opening|launch(?:ed)?|established|original designer|"
        r"named|namesake|designer|designed by|architect|biography|date of|year of|history|"
        r"first opened|birthplace|officially opened|dedication date|maiden flight|opening date|"
        r"original architect|chief engineer|name origin|construction date)\b",
        clean,
        maxsplit=1,
        flags=re.I,
    )[0].strip(" ?,\"'")
    return candidate if len(candidate) >= 3 else query


def _entity_title(query: str) -> str:
    """Resolve landmark titles surrounded by role, location or agency keywords."""
    if not re.search(
        r"\b(?:named|namesake|design\w*|architect|dedication|launch\w*|open\w*|founded)\b", query, re.I
    ):
        return ""
    match = re.search(
        r"\b(?:[A-Z][\w.-]* +){1,5}(?:Bridge|Observatory|University|Tower|Pyramid|"
        r"Telescope|Museum|Monument|River|Cathedral|Palace|Hall|Station)\b"
        r"|\b[A-Z][\w-]+ (?:of (?:the )?|d['’])[A-Z][\w-]+\b",
        query,
    )
    if match:
        return re.sub(r"^(?:(?:The|Who|When|Which|What|Give|In|For) )+", "", match[0])
    # A landmark can be described with modifiers between its name and type.
    descriptive = re.search(
        r"\b([A-Z][\w-]+) (?:[a-z-]+ ){1,3}(pyramid|tower|bridge|telescope|observatory)\b", query
    )
    return f"{descriptive[1]} {descriptive[2].title()}" if descriptive else ""


def _regional_subject(query: str) -> str:
    match = re.search(
        r"\b((?:longest|largest|tallest|highest|deepest) \w+) (?:located )?"
        r"(?:entirely|wholly) (?:within|in) ([\w -]+?)(?=\s+(?:(?:is|was) )?"
        r"(?:named|namesake|born|birth|and|who|that)\b|[?,.]|$)",
        query,
        re.I,
    )
    return f"{match[1]} entirely within {match[2]}" if match else ""


async def _titles(client: httpx.AsyncClient, query: str, timeout: float) -> list[Candidate]:
    """Resolve exact encyclopedia titles, following documented redirects only."""
    topic = _entity_title(query) or _topic(query)
    possible = [topic]
    year = re.search(r"\b(?:19|20)\d{2}\b", query)
    if (
        year
        and re.search(r"olympi\w+", query, re.I)
        and re.search(r"medals?|silver|bronze|gold", query, re.I)
    ):
        season = "Winter" if "winter" in query.lower() else "Summer"
        possible.append(f"{year[0]} {season} Olympics medal table")
    if year and re.search(r"\bFIFA World Cup\b", query, re.I):
        possible.append(f"{year[0]} FIFA World Cup")
    if year and re.search(r"\bcensus\b", query, re.I):
        countries = re.findall(r"\b(?:[A-Z][a-z]+(?: [A-Z][a-z]+)*)\b", query)
        for name in countries[:3]:
            possible.append(f"{year[0]} {name} census")
    titles = [s[0].upper() + s[1:] for s in possible if 0 < len(s) <= 125 and "|" not in s]
    if not titles:
        return []
    resp = await client.get(
        "https://en.wikipedia.org/w/api.php",
        params={
            "action": "query",
            "format": "json",
            "formatversion": 2,
            "redirects": 1,
            "titles": "|".join(titles),
            "prop": "pageprops",
            "ppprop": "disambiguation",
        },
        timeout=timeout,
    )
    resp.raise_for_status()
    matches = []
    for p in resp.json().get("query", {}).get("pages", []):
        if "missing" in p or "invalid" in p or p.get("ns") != 0 or "disambiguation" in p.get("pageprops", {}):
            continue
        title = p["title"]
        slug = quote(title.replace(" ", "_"), safe="()_,-")
        matches.append(
            Candidate(
                url=f"https://en.wikipedia.org/wiki/{slug}",
                title=title + " - Wikipedia",
                snippet="",
                date=None,
            )
        )
    return matches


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


def _leader_reference(query: str, results: list[Candidate]) -> str | None:
    """A search snippet for a runner-up can point to the entity ahead of it."""
    match = re.search(r"\b(longest|highest|largest|oldest|tallest|deepest)\s+([a-z]+)\b", query, re.I)
    if not match or re.search(r"\b(?:second|third|2nd)\b", query, re.I):
        return None
    for result in results:
        text = result["snippet"]
        if not re.search(rf"\bsecond[-\s]+{re.escape(match[0])}\b", text, re.I):
            continue
        after = re.search(r"\((?:after|behind)\s+(?:the\s+)?([^()]{2,80})\)", text, re.I)
        if after and match[2].casefold() in after[1].casefold().split():
            return after[1].strip()
    return None


def _biography_link(html: str, source: str, design: bool) -> Candidate | None:
    """Resolve an explicitly attributed name, retaining source disambiguators."""
    tree = etree.HTML(html, parser=etree.HTMLParser(no_network=True, recover=True))
    if tree is None:
        return None

    def plain(tag):
        return " ".join(" ".join(tag.itertext()).split())

    cue = r"designed by|original designer|architect" if design else r"named (?:for|after|in honou?r of)"
    field = r"architects?|designer|designed by" if design else r"named (?:for|after)|namesake"
    for node in tree.xpath("//table[contains(@class, 'infobox')]//tr") + tree.xpath("(//p)[position()<=100]"):
        text = plain(node)
        if node.tag == "tr":
            head = node.find("th")
            if head is None or not re.fullmatch(field, plain(head), re.I):
                continue
            tail = text
        elif match := re.search(rf"\b(?:{cue})\b", text, re.I):
            tail = text[match.end() : match.end() + 140].split(",")[0]
        else:
            continue
        for anchor in node.xpath(".//a[@href]"):
            name = plain(anchor)
            if name not in tail or not re.fullmatch(r"[A-Z][\w.'’-]*(?: [\w.'’-]+){1,5}", name):
                continue
            target = urlparse(urljoin(source, anchor.get("href")))
            if (target.scheme, target.netloc) != ("https", "en.wikipedia.org"):
                continue
            slug = unquote(target.path.removeprefix("/wiki/")).replace("_", " ")
            if not target.path.startswith("/wiki/") or not slug.startswith(name) or ":" in slug:
                continue
            if " " not in name or target.path == urlparse(source).path:
                continue
            return Candidate(
                url=target._replace(fragment="", query="").geturl(),
                title=slug + " - Wikipedia",
                snippet="",
                date=None,
            )
    return None


async def _official_attribution(person: Candidate, subject: str, deadline: float) -> Candidate | None:
    """Check the linked scientist profile for the agency's own attribution."""
    source = person["url"]
    name = unquote(urlparse(source).path.rsplit("/", 1)[-1]).replace("_", " ").split(" (")[0]
    if urlparse(source).hostname != "en.wikipedia.org" or len(name.split()) < 2:
        return None
    tree = etree.HTML(
        await catalogs._catalog(source, deadline), parser=etree.HTMLParser(no_network=True, recover=True)
    )
    if tree is None:
        return None
    for anchor in tree.xpath("//a[@href]"):
        link = urlparse(anchor.get("href"))
        if (
            link.scheme != "https"
            or not re.fullmatch(r"(?:[a-z0-9-]+\.)*nasa\.gov", link.netloc)
            or link.query
            or name.casefold() not in " ".join(anchor.itertext()).casefold()
        ):
            continue
        url = link._replace(fragment="").geturl()
        biography = BeautifulSoup(await catalogs._catalog(url, deadline), "lxml")
        text = " ".join(biography.get_text(" ", strip=True).split())
        found = re.search(
            rf"\b{re.escape(subject)}\b[^.?!]{{0,130}}\bnamed (?:for|after|in honou?r of) {re.escape(name)}\b",
            text,
            re.I,
        )
        if found:
            return catalogs._item(
                url,
                f"NASA — {biography.title.get_text(' ', strip=True) if biography.title else name}",
                found[0],
            )
        break
    return None


async def _mission_history(item: Candidate, end: float) -> Candidate | None:
    """Use an attributed university mission site when it offers a naming history."""
    source = item["url"]
    if urlparse(source).hostname != "en.wikipedia.org":
        return None
    html = await catalogs._catalog(source, end)
    tree = etree.HTML(html, parser=etree.HTMLParser(no_network=True, recover=True))
    if tree is None:
        return None
    title = item["title"].split(" - ")[0]
    subject = title.split()[0].casefold()
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,30}", subject):
        return None
    if person := _biography_link(html, source, False):
        try:
            limit = min(end, time.monotonic() + 7.5)
            async with asyncio.timeout_at(limit):
                if agency := await _official_attribution(person, subject, limit):
                    return agency
        except (EngineError, TimeoutError, ValueError, OSError, httpx.HTTPError):
            logger.debug("No matching attribution in agency profile")
    for link in tree.xpath("//table[contains(@class,'infobox')]//a[@href]"):
        parts = urlparse(link.get("href"))
        if parts.scheme != "https" or not re.fullmatch(
            re.escape(subject) + r"\.[a-z0-9-]+\.edu", parts.netloc
        ):
            continue
        site = f"https://{parts.netloc}/"
        index = BeautifulSoup(await catalogs._catalog(urljoin(site, "about/"), end), "lxml")
        for a in index.select("a[href]"):
            caption = a.get_text(" ", strip=True)
            if not re.fullmatch(
                rf"(?:naming {re.escape(subject)}|the name|namesake|origin of the name)", caption, re.I
            ):
                continue
            url = urljoin(urljoin(site, "about/"), a["href"])
            target = urlparse(url)
            if target.scheme != "https" or target.netloc != parts.netloc or target.query:
                continue
            detail = BeautifulSoup(await catalogs._catalog(url, end), "lxml")
            text = " ".join(detail.get_text(" ", strip=True).split())
            match = re.search(
                r"\b(?:was|is) named\b.{0,145}\b(?:in honou?r of|after|for)\b[^.]{5,125}", text, re.I
            )
            if match and title.casefold() in text.casefold():
                return catalogs._item(url, f"{title} — {caption}", match[0])
        break
    return None


async def _with_biography(items: list[Candidate], query: str, end: float) -> list[Candidate]:
    if (
        items
        and re.search(r"\bNASA\b", query, re.I)
        and re.search(r"\b(?:namesake|name origin|origin of (?:the )?name)\b", query, re.I)
        and not re.search(r"\b(?:born|birth|biography)\b", query, re.I)
    ):
        try:
            async with asyncio.timeout_at(min(end - 0.3, time.monotonic() + 10.5)):
                if history := await _mission_history(items[0], end):
                    return [history]
        except (EngineError, TimeoutError, ValueError, OSError, httpx.HTTPError):
            logger.debug("Mission naming page unavailable")
    if not re.search(r"\b(?:born|birth|biography)\b", query, re.I):
        return items
    design = bool(re.search(r"\b(?:design\w*|architect)\b", query, re.I))
    if not design and not re.search(r"\b(?:named|namesake|gave (?:his|her|their) name)\b", query, re.I):
        return items
    deadline = min(end - 0.3, time.monotonic() + 7.5)
    if deadline <= time.monotonic():
        return items
    try:
        async with asyncio.timeout_at(deadline):
            url = items[0]["url"]
            html = await catalogs._catalog(url, deadline)
            person = await asyncio.to_thread(_biography_link, html, url, design)
            if person and person["url"] not in {item["url"] for item in items}:
                return [person] if len(items) == 1 else [person, *items]
    except (EngineError, TimeoutError, ValueError, OSError, httpx.HTTPError):
        logger.debug("Linked biography unavailable")
    return items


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
        async with asyncio.timeout(
            max(0.1, timeout - 0.5)
            if catalogs._FINANCIAL.search(query)
            or re.search(r"\b(?:nobel|proceedings|front matter|postgres(?:ql)?|iana)\b", query, re.I)
            else min(9.0, timeout * 0.75)
        ):
            primary = await catalogs.lookup(query, end, role=role)
        if primary:
            return primary
    except (EngineError, TimeoutError, ValueError, KeyError, TypeError):
        logger.debug("Public catalog unavailable")

    remaining = end - time.monotonic()
    if remaining <= 0.15:
        return []
    headers = {"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"}
    async with httpx.AsyncClient(headers=headers, follow_redirects=False, verify=_search_tls()) as client:
        entity = _entity_title(query)
        if entity:
            try:
                exact = await _titles(client, entity, min(5.0, remaining))
                if len(exact) == 1:
                    return await _with_biography(exact, query, end)
            except (EngineError, httpx.HTTPError, ValueError, KeyError, TypeError):
                logger.debug("Direct title lookup unavailable")
        remaining = end - time.monotonic()
        if remaining <= 0.15:
            return []
        calls = [
            _titles(client, query, remaining),
            _search_wikipedia(client, query, remaining),
            _search_duckduckgo(client, effective_query, min(3, remaining)),
        ]
        region = _regional_subject(query)
        focus = region or entity or _topic(query)
        if region:
            calls.append(_search_wikipedia(client, '"' + region + '"', remaining))
        if focus == query:
            focus = _focus(query)
        if focus and focus != query.lower():
            calls.append(_search_wikipedia(client, focus, remaining))
        tasks = [asyncio.create_task(c) for c in calls]
        try:
            reserve = 6 if region or entity else 1.6
            await asyncio.wait(tasks, timeout=max(0.1, end - time.monotonic() - reserve))
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            results = await asyncio.gather(*tasks, return_exceptions=True)

        snippets = [x for batch in results if isinstance(batch, list) for x in batch]
        if name := _leader_reference(query, snippets):
            try:
                seconds = min(3, end - time.monotonic())
                if seconds > 0.2:
                    resolved = await _titles(client, name, seconds)
                    if resolved:
                        return await _with_biography(resolved, query, end)
            except (EngineError, httpx.HTTPError, ValueError, KeyError, TypeError):
                logger.debug("Related title unavailable")

    # An exact title is preferable to incidental mentions scattered across lists.
    if isinstance(results[0], list) and len(results[0]) == 1:
        return await _with_biography(results[0], query, end)
    unique: dict[str, Candidate] = {}
    for batch in results:
        if isinstance(batch, list):
            for candidate in batch:
                unique.setdefault(candidate["url"], candidate)
        else:
            logger.debug("Public search unavailable (%s)", type(batch).__name__)
    # Reduce incidental mentions when the main providers return weak matches.
    terms = set(query_terms(query))
    if catalogs._FINANCIAL.search(query):
        # Generic financial vocabulary alone can retrieve an unrelated issuer.
        issuer = catalogs._issuer_words(query)
        if issuer:
            unique = {
                u: item for u, item in unique.items() if issuer[0] in query_terms(item["title"] + " " + u)
            }
    return [
        item
        for item in unique.values()
        if not terms
        or len(terms.intersection(query_terms(item["title"] + " " + item["snippet"])))
        >= min(3, max(1, len(terms) // 3))
    ]
