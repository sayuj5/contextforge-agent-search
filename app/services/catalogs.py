"""Resolve public citations and published indexes, without guessing document contents."""

from __future__ import annotations

import asyncio
import json
import re
import sys
from datetime import date
from urllib.parse import urlencode, urljoin, urlsplit

from bs4 import BeautifulSoup

from app.models.document import Candidate
from app.services.crawler_service import _budget, _Session
from app.utils.text_processing import extract_iso_date, query_terms
from app.utils.url_utils import checked_url

_REPORTS = "https://www.annualreports.com"
_CASE = re.compile(r"\b(\d{1,4})\s+(U\.?\s*S\.?|F\.?\s*(?:2d|3d|4th)?)\s+(\d{1,4})\b", re.I)
_STANDARD = re.compile(r"\b(RFC|PEP)[- #]*(\d{1,5})\b", re.I)
_FINANCIAL = re.compile(
    r"\b(?:10[\s-]?k|annual report|balance sheets?|financial statements?|fiscal year)\b", re.I
)


async def _read(url: str, deadline: float) -> str:
    async with _budget(deadline):
        resource = await _Session(url, deadline).request(url)
        return resource.decode()


def _item(url: str, title: str, snippet: str = "") -> Candidate:
    return Candidate(
        url=checked_url(url),
        title=" ".join(title.split())[:220],
        snippet=" ".join(snippet.split())[:500],
        date=None,
    )


async def _reference(url: str, label: str, deadline: float) -> list[Candidate]:
    html = await _read(url, deadline)
    soup = BeautifulSoup(html[:50000], "lxml")
    title = soup.select_one("title, .parties, h1, h2")
    if not title:
        return []
    name = title.get_text(" ", strip=True)
    if not name or re.search(r"not found|access denied|just a moment", name, re.I):
        return []
    item = _item(
        url,
        f"{label} - {name}" if label.lower() not in name.lower() else name,
        soup.get_text(" ", strip=True)[:500],
    )
    if "release notes" in name.lower():
        first = soup.select_one("h1 + p, h2 + p")
        if first:
            item["date"] = extract_iso_date(first.get_text(" ", strip=True))
    return [item]


def _issuer_words(value: str) -> list[str]:
    omit = {
        "per",
        "from",
        "according",
        "the",
        "fiscal",
        "year",
        "net",
        "inc",
        "corp",
        "company",
        "corporation",
        "co",
        "ltd",
        "plc",
        "form",
        "report",
        "annual",
        "fy",
        "assets",
        "balance",
        "sheets",
        "sheet",
        "consolidated",
        "financial",
        "statements",
        "total",
        "current",
        "inventory",
        "inventories",
        "equipment",
        "property",
        "plant",
        "goodwill",
        "filing",
        "tax",
        "deferred",
        "cash",
        "what",
        "find",
        "show",
        "sec",
        "data",
        "statement",
        "for",
    }
    return [w for w in re.findall(r"[a-z]{2,}", value.lower()) if w not in omit]


async def _reports(query: str, deadline: float) -> list[Candidate]:
    years = re.findall(r"(?:19|20)\d{2}", query)
    words = _issuer_words(query)
    # Recognize a legal company name even in the middle of a long question.
    named = re.search(r"\b((?:[A-Z][\w&.-]* ){1,5})(?:Corp(?:oration)?|Inc|Ltd|Company|PLC)\b", query)
    if named and _issuer_words(named[1]):
        words = _issuer_words(named[1])
    if not words or not years:
        return []
    fiscal = re.search(r"\b(?:FY|fiscal year)\s*((?:19|20)\d{2})", query, re.I)
    year = fiscal[1] if fiscal else max(years)
    search = _REPORTS + "/Companies?" + urlencode({"search": words[0]})
    index = BeautifulSoup(await _read(search, deadline), "lxml")
    choices = []
    for a in index.select('a[href^="/Company/"]'):
        name = a.get_text(" ", strip=True)
        terms = set(_issuer_words(name))
        matches = len(set(words) & terms)
        if matches:
            choices.append((matches / len(terms), matches, name, a["href"]))
    if not choices:
        # The company index also resolves trading symbols to expanded legal names.
        links = index.select('a[href^="/Company/"]')
        if len(links) != 1 or not re.search(rf"\b{re.escape(words[0].upper())}\b", query):
            return []
        choices.append((0, 0, links[0].get_text(" ", strip=True), links[0]["href"]))
    _, _, issuer, path = max(choices)
    company = BeautifulSoup(await _read(_REPORTS + path, deadline), "lxml")
    for a in company.select("a[href]"):
        url = urljoin(_REPORTS, a["href"])
        if urlsplit(url).netloc != urlsplit(_REPORTS).netloc:
            continue
        if re.search(rf"[_-]{year}\.pdf$", url, re.I):
            return [_item(url, f"{issuer} {year} Annual Report", company.get_text(" ", strip=True)[:300])]
    return []


async def _peps(query: str, deadline: float) -> list[Candidate]:
    payload = json.loads(await _read("https://peps.python.org/api/peps.json", deadline))
    terms = set(query_terms(query)) - {"python", "pep", "proposal", "enhancement"}
    found = []
    for p in payload.values():
        if p.get("status") not in {"Final", "Accepted", "Active", "Provisional"}:
            continue
        overlap = terms.intersection(query_terms(p["title"]))
        if overlap:
            item = _item(p["url"], f"PEP {p['number']} - {p['title']}", p["status"])
            found.append((len(overlap), item))
    return [item for _, item in sorted(found, key=lambda x: -x[0])[:5]]


async def _index(url: str, query: str, deadline: float) -> list[Candidate]:
    soup = BeautifulSoup(await _read(url, deadline), "lxml")

    def keywords(text: str) -> set[str]:
        return {w.removesuffix("s") for w in query_terms(text) if len(w) > 1 and not w.isdigit()}

    terms = keywords(query) - {"postgresql", "iana", "registry", "documentation"}
    found = {}
    for a in soup.select("a[href]"):
        name = a.get_text(" ", strip=True)
        link = urljoin(url, a["href"]).split("#")[0]
        if urlsplit(link).netloc != urlsplit(url).netloc or link == url:
            continue
        labels = keywords(name)
        overlap = terms.intersection(labels)
        if overlap and not link.endswith((".csv", ".xml", ".pdf")):
            found.setdefault(link, (len(overlap) + len(overlap) / len(labels), _item(link, name)))
    best = max((score for score, _ in found.values()), default=0)
    return [item for score, item in found.values() if score == best][:5]


_HISTORIES = {
    "go": "https://go.dev/doc/devel/release",
    "ruby": "https://www.ruby-lang.org/en/downloads/releases/",
    "sqlite": "https://www.sqlite.org/chronology.html",
    "django": "https://www.djangoproject.com/download/",
}


async def _release_history(product: str, query: str, deadline: float) -> list[Candidate]:
    """Read official release indexes. Preserve dated source links, excluding previews."""
    url = _HISTORIES[product]
    soup = BeautifulSoup(await _read(url, deadline), "lxml")
    if not soup.title:
        return []
    index = _item(url, soup.title.get_text(" ", strip=True))
    if product == "go":
        return [index]  # Stable dates and notes are on the same page.
    if product == "django":
        # Project pages list the latest patch per series. Resolve the initial notes.
        series = []
        for a in soup.select('li a[href*="/releases/"]'):
            match = re.search(r"/releases/(\d+\.\d+)(?:\.\d+)?/$", a["href"])
            if not match or match[1] in series:
                continue
            if "lts" in query.lower() and "lts" not in a.find_parent("li").get_text().lower():
                continue
            series.append(match[1])
        for row in soup.select("tr"):
            cells = [c.get_text(" ", strip=True) for c in row.select("td")]
            if len(cells) < 2 or not re.fullmatch(r"\d+\.\d+\.\d+", cells[1]):
                continue
            version = cells[1].rsplit(".", 1)[0]
            if "lts" in query.lower() and "lts" not in cells[0].lower():
                continue
            if version not in series:
                series.append(version)
        series.sort(key=lambda s: tuple(map(int, s.split("."))), reverse=True)
        versions = re.findall(r"\b\d+\.\d+\b", query)
        selected = [v for v in series if v in versions] if versions else series[:4]
        notes = await asyncio.gather(
            *(
                _reference(f"https://docs.djangoproject.com/en/{v}/releases/{v}/", f"Django {v}", deadline)
                for v in selected[:4]
            ),
            return_exceptions=True,
        )
        cutoff = extract_iso_date(query) or date.today().isoformat()
        return [
            item
            for batch in notes
            if isinstance(batch, list)
            for item in batch
            if not item["date"] or item["date"] <= cutoff
        ] or [index]

    cutoff = extract_iso_date(query) or date.today().isoformat()
    major = re.search(r"\b(\d+)\.[xX]\b", query)
    versions = re.findall(r"\b\d+\.\d+\.\d+\b", query)
    entries = []
    for row in soup.select("tr"):
        text = row.get_text(" ", strip=True)
        version = re.search(r"\b(\d+)\.(\d+)\.(\d+)(?![.\w-])", text)
        published = extract_iso_date(text)
        link = row.select_one('a[href*="/news/"], a[href*="releaselog/"]')
        if not version or not link or not published or published > cutoff:
            continue
        if versions and version[0] not in versions:
            continue
        if major and major[1] != version[1]:
            continue
        if not versions and int(version[3]) != 0:
            continue
        target = urljoin(url, link["href"])
        if urlsplit(target).hostname != urlsplit(url).hostname:
            continue
        item = _item(target, f"{product.title()} {version[0]} release notes", text)
        item["date"] = published
        entries.append(item)
    entries.sort(key=lambda item: item["date"] or "", reverse=True)
    return entries[:5] or [index]


async def lookup(query: str, deadline: float) -> list[Candidate]:
    """Use exact references when available, otherwise search relevant source catalogs."""
    refs = []
    for match in _CASE.finditer(query):
        volume, reporter, page = match.groups()
        series = re.sub(r"[.\s]", "", reporter).lower()
        url = f"https://static.case.law/{series}/{int(volume)}/html/{int(page):04d}-01.html"
        refs.append((url, match[0]))
    for kind, n in _STANDARD.findall(query):
        url = (
            f"https://www.rfc-editor.org/rfc/rfc{int(n)}.html"
            if kind.upper() == "RFC"
            else f"https://peps.python.org/pep-{int(n):04d}/"
        )
        refs.append((url, f"{kind.upper()} {int(n)}"))
    if refs:
        results = await asyncio.gather(
            *(_reference(u, n, deadline) for u, n in refs[:4]), return_exceptions=True
        )
        return [x for batch in results if isinstance(batch, list) for x in batch]
    if re.search(r"\b(?:release[ds]?|versions?|series|changelog|lts)\b", query, re.I):
        for name in _HISTORIES:
            if re.search(rf"\b{name}\b", query, re.I):
                return await _release_history(name, query, deadline)
    if re.search(r"\bpython\b", query, re.I):
        for name in re.findall(r"\b[a-z][a-z0-9_]*(?:\.[a-z_]\w*)*\b", query.lower()):
            if name in sys.stdlib_module_names and len(name) > 1:
                return await _reference(f"https://docs.python.org/3/library/{name}.html", name, deadline)
    if _FINANCIAL.search(query):
        return await _reports(query, deadline)
    if re.search(r"\bpep[s]?\b|python enhancement proposal", query, re.I):
        return await _peps(query, deadline)
    if re.search(r"\bIANA\b", query, re.I):
        return await _index("https://www.iana.org/protocols", query, deadline)
    pg = re.search(r"\bpostgres(?:ql)?\s*(\d{1,2})?\b", query, re.I)
    if pg:
        version = pg[1] or "current"
        return await _index(f"https://www.postgresql.org/docs/{version}/datatype.html", query, deadline)
    return []
