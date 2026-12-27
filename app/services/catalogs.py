"""Resolve public citations and published indexes, without guessing document contents."""

from __future__ import annotations

import asyncio
import json
import math
import re
import sys
import time
import unicodedata
from collections import Counter, OrderedDict
from datetime import date
from urllib.parse import urlencode, urljoin, urlsplit
from weakref import WeakValueDictionary

from bs4 import BeautifulSoup

from app.models.document import Candidate, EngineError
from app.services import filings
from app.services.crawler_service import _budget, _Session
from app.utils.text_processing import extract_iso_date, query_terms
from app.utils.url_utils import checked_url

_REPORTS = "https://www.annualreports.com"
_CASE = re.compile(r"\b(\d{1,4})\s+(U\.?\s*S\.?|F\.?\s*(?:2d|3d|4th)?)\s+(\d{1,4})\b", re.I)
_STANDARD = re.compile(r"\b(RFC|PEP)[- #]*(\d{1,5})\b", re.I)
_FINANCIAL = re.compile(
    r"\b(?:10[\s-]?k|annual report|balance sheets?|financial statements?|fiscal year)\b", re.I
)


_INDEX_LOCKS: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()
_INDEX_CACHE: OrderedDict[str, tuple[float, str]] = OrderedDict()


async def _catalog(url: str, deadline: float) -> str:
    """Short-lived, anonymous publisher indexes only. No user search URLs."""
    cached = _INDEX_CACHE.get(url)
    if cached and time.monotonic() < cached[0]:
        return cached[1]
    # Parallel lookups often start with the same large publisher directory.
    # Each waiter retains its own deadline and can retry after a cancelled read.
    lock = _INDEX_LOCKS.setdefault(url, asyncio.Lock())
    async with asyncio.timeout_at(deadline), lock:
        cached = _INDEX_CACHE.get(url)
        if cached and time.monotonic() < cached[0]:
            return cached[1]
        text = await _read(url, deadline)
        if 0 < len(text) <= 1_500_000:
            _INDEX_CACHE[url] = (time.monotonic() + 300, text)
            if len(_INDEX_CACHE) > 24:
                _INDEX_CACHE.popitem(last=False)
        return text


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
        "merchandise",
        "taxes",
        "liabilities",
        "depreciation",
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


async def _indexed_filing(query: str, year: str, deadline: float) -> list[Candidate]:
    """Prefer a full filing. Some issuers publish their statements in an exhibit instead."""
    directory = await _catalog(f"{filings.BASE}/?download=csv", deadline)
    slug = await asyncio.to_thread(filings.issuer, directory, query)
    if not slug:
        return []
    label = slug.replace("-", " ").title()
    unverified = []
    for pdf in (False, True):
        kind = "annual-reports" if pdf else "annual-reports-10k"
        try:
            index = await _catalog(f"{filings.BASE}/{slug}/{kind}/", deadline)
            link = filings.filing_link(index, slug, year, pdf=pdf)
            if not link:
                continue
            if not pdf:
                # Only serve the filing as statement evidence if the table is present.
                try:
                    # Do not lose the already verified index link when a
                    # slow statement preview consumes the remaining budget.
                    preview_end = deadline - 0.65
                    async with asyncio.timeout_at(preview_end):
                        prepared = await filings.prepare(link, preview_end, _read)
                    if not prepared:
                        continue
                except (EngineError, TimeoutError) as exc:
                    # The publisher already confirmed the filing URL and period.
                    # A preview timeout need not suppress a valid source. Inspect
                    # gets a fresh budget to fetch it if the alternate is absent.
                    if isinstance(exc, TimeoutError) or exc.code == "internal":
                        unverified = [_item(link, f"{label} {year} Form 10-K")]
                    if unverified and deadline - time.monotonic() < 1:
                        return unverified
                    continue
            return [_item(link, f"{label} {year} " + ("Annual Report" if pdf else "Form 10-K"))]
        except (EngineError, TimeoutError):
            continue
    return unverified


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
    if not re.search(r"\b(?:cash flow|income statements?|statement of operations)\b", query, re.I):
        try:
            # Reserve time for the independent report directory if the
            # first archive can't resolve a filing or stalls during download.
            remaining = deadline - time.monotonic()
            primary_end = deadline - min(3.5, max(0.0, remaining * 0.25))
            async with asyncio.timeout_at(primary_end):
                indexed = await _indexed_filing(query, year, primary_end)
            if indexed:
                return indexed
        except (TimeoutError, EngineError, ValueError):
            pass
    search = _REPORTS + "/Companies?" + urlencode({"search": words[0]})
    index = BeautifulSoup(await _read(search, deadline), "lxml")
    choices = []
    for a in index.select('a[href^="/Company/"]'):
        name = a.get_text(" ", strip=True)
        terms = set(_issuer_words(name))
        matches = len(set(words) & terms)
        if matches:
            choices.append((matches, matches / len(terms), name, a["href"]))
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
        if re.search(rf"[_-]{year}(?:[_-][a-z0-9-]+)?\.pdf$", url, re.I):
            return [_item(url, f"{issuer} {year} Annual Report", company.get_text(" ", strip=True)[:300])]
    return []


async def _peps(query: str, deadline: float) -> list[Candidate]:
    payload = json.loads(await _catalog("https://peps.python.org/api/peps.json", deadline))

    def topic(text: str) -> set[str]:
        tokens = set(re.findall(r"[a-z]+", text.lower()))
        return {re.sub(r"(?:ing|als?|ed|s)$", "", t) for t in tokens if len(t) > 2} - {
            "python",
            "pep",
            "propos",
            "enhancement",
            "the",
            "for",
            "and",
            "from",
            "with",
            "use",
        }

    terms = topic(query)
    if re.search(r"\b(?:obsolet\w*|remov\w*|retir\w*|deprecat\w*)\b", query, re.I) and (
        "module" in terms or "library" in terms
    ):
        terms.update({"remov", "dead", "batterie", "standard", "library"})
    if re.search(r"\balias(?:es)?\b", query, re.I) and any(
        w in terms for w in ("generic", "statement", "syntax")
    ):
        # Generic declarations are indexed under type parameters in technical indexes.
        terms.update({"parameter", "syntax", "type"})
    found = []
    for p in payload.values():
        if p.get("status") not in {"Final", "Accepted", "Active", "Provisional"}:
            continue
        overlap = terms.intersection(topic(p["title"]))
        if overlap:
            item = _item(p["url"], f"PEP {p['number']} - {p['title']}", p["status"])
            found.append((len(overlap) + len(overlap) / max(1, len(topic(p["title"]))), item))
    best = sorted(found, key=lambda x: -x[0])
    return [item for score, item in best[:2] if score >= best[0][0] * 0.85]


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
    "go": "https://go.dev/blog/all",
    "ruby": "https://www.ruby-lang.org/en/downloads/releases/",
    "sqlite": "https://www.sqlite.org/chronology.html",
    "django": "https://www.djangoproject.com/download/",
}


def _edition(items: list[Candidate], query: str) -> list[Candidate]:
    """Select one relative position only after applying the date and series filters."""
    recent = r"(?:most recent|latest|newest)"
    if not re.search(rf"\b{recent}\b", query, re.I):
        return items
    if re.search(r"\b(?:two|both|2|compare|and (?:the )?(?:one|edition|previous|prior))\b", query, re.I):
        return items
    previous = re.search(
        rf"\b(?:(?:previous|prior) to|(?:edition |release |one )?before|preceding)\s+(?:the )?{recent}\b"
        rf"|\bsecond[- ]{recent}\b",
        query,
        re.I,
    )
    return items[1:2] if previous else items[:1]


async def _release_history(product: str, query: str, deadline: float) -> list[Candidate]:
    """Read official release indexes. Preserve dated source links, excluding previews."""
    url = _HISTORIES[product]
    soup = BeautifulSoup(await _catalog(url, deadline), "lxml")
    if not soup.title:
        return []
    index = _item(url, soup.title.get_text(" ", strip=True))
    if product == "go":
        announcements = []
        cutoff = extract_iso_date(query) or date.today().isoformat()
        for a in soup.select('a[href^="/blog/go"]'):
            title = a.get_text(" ", strip=True)
            if not re.fullmatch(r"/blog/go\d+\.\d+", a["href"]):
                continue
            published = extract_iso_date(a.parent.get_text(" ", strip=True))
            if published and published <= cutoff:
                item = _item(urljoin(url, a["href"]), title)
                item["date"] = published
                announcements.append(item)
        return sorted(announcements, key=lambda x: x["date"] or "", reverse=True)[:4] or [index]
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


async def _proceedings(venue: str, deadline: float, query: str = "") -> list[Candidate]:
    base = "https://aclanthology.org"

    async def front(year: str) -> Candidate | None:
        path = f"{base}/{year}.{venue}-long.0/"
        soup = BeautifulSoup(await _catalog(path, deadline), "lxml")
        volume = soup.select_one(f'a[href="/volumes/{year}.{venue}-long/"]')
        pdf = soup.select_one('a[href$=".pdf"]')
        if not volume or not pdf or not soup.title or "front matter" not in soup.title.get_text().lower():
            return None
        url = urljoin(path, pdf["href"])
        if url == f"{base}/{year}.{venue}-long.0.pdf":
            return _item(url, f"{year} {volume.get_text(' ', strip=True)} — Front Matter")
        return None

    # The current and previous calendar years are the upper bound on
    # published annual editions. Verify both volume links and front matter
    # concurrently. Missing years (including biennial venues) need the index.
    current = date.today().year
    recent = [str(current), str(current - 1)]
    pair = await asyncio.gather(*(front(y) for y in recent), return_exceptions=True)
    if all(isinstance(item, dict) for item in pair):
        return _edition(pair, query)
    index = BeautifulSoup(await _catalog(f"{base}/venues/{venue}/", deadline), "lxml")
    years = set()
    for link in index.select('a[href^="/volumes/"]'):
        match = re.fullmatch(r"/volumes/(\d{4})\.([a-z]+)-long/", link["href"])
        if match and match[2] == venue and int(match[1]) <= current:
            years.add(match[1])
    results = await asyncio.gather(
        *(front(y) for y in _edition(sorted(years, reverse=True)[:2], query)), return_exceptions=True
    )
    return [x for x in results if isinstance(x, dict)]


def _english(field: dict | None) -> str:
    return (field or {}).get("en", "")


def _award_terms(text: str) -> set[str]:
    # Related noun and adjective endings in scientific citations.
    return {
        re.sub(r"(?:ivity|ive|ion|ing|ies|s)$", "", term) if len(term) > 6 else term
        for term in query_terms(text)
    }


def _normalized_words(text: str) -> set[str]:
    value = unicodedata.normalize("NFKD", text.casefold())
    return set(re.findall(r"[a-z]{3,}", "".join(c for c in value if not unicodedata.combining(c))))


async def _birthplace(item: Candidate, deadline: float) -> None:
    try:
        html = await _catalog(item["url"], deadline)
    except (EngineError, TimeoutError):
        return
    if birth := BeautifulSoup(html, "lxml").select_one(".born-date"):
        item["snippet"] = " ".join(birth.stripped_strings)[:300]


async def _recipient_name(person: dict, gender: str, deadline: float) -> str:
    """Use publisher metadata to narrow an ambiguous shared award, never infer from a name."""
    identifier = str(person.get("id", ""))
    if not re.fullmatch(r"\d+", identifier):
        return ""
    try:
        records = json.loads(
            await _catalog(f"https://api.nobelprize.org/2.1/laureate/{identifier}", deadline)
        )
        if isinstance(records, list) and len(records) == 1 and isinstance(records[0], dict):
            record = records[0]
            if record.get("gender") == gender:
                return _english(record.get("knownName") or record.get("fullName"))
    except (EngineError, TimeoutError, ValueError, TypeError):
        pass
    return ""


async def _awards(query: str, deadline: float) -> list[Candidate]:
    """Find awards by year, category, names and citation language in the public API."""
    catalog = json.loads(await _catalog("https://api.nobelprize.org/2.1/nobelPrizes?limit=1000", deadline))
    # A later award may be described using the subject of the first award
    # as context. Resolve the later citation, then intersect recipient IDs.
    later = re.search(r"\b(?:later|subsequent|second)\b(.+)", query, re.I)
    terms = set(query_terms(query)) - {
        "prize",
        "prizes",
        "nobel",
        "laureate",
        "laureates",
        "award",
        "born",
        "year",
        "birth",
        "first",
        "co-laureate",
        "shared",
        "winner",
        "winners",
        "date",
        "who",
        "science",
    }
    years = set(re.findall(r"\b(?:19|20)\d{2}\b", query))
    individual = re.search(r"\b(?:founder|person|individual|born|birth)\b", query, re.I)
    earliest = re.search(r"\b(?:first|earliest|inaugural)\b", query, re.I)
    # Weight distinctive citation terms above words repeated in the category
    # and the motivation. Resolve ties by year only after comparing the facts.
    prior_ids = set()
    if later:
        earlier_terms = _award_terms(query[: later.start()]) - {
            "nobel",
            "co",
            "laureat",
            "prize",
            "award",
            "physics",
        }
        for award in catalog["nobelPrizes"]:
            for person in award.get("laureates", []):
                citation = _award_terms(_english(person.get("motivation")))
                if person.get("id") and earlier_terms & citation:
                    prior_ids.add((person["id"], award["awardYear"]))
    repeat = {}
    category_words = set()
    records = []
    frequency: Counter[str] = Counter()
    for award in catalog["nobelPrizes"]:
        year = award["awardYear"]
        if years and year not in years:
            continue
        category = _english(award["category"])
        people = award.get("laureates") or []
        if not people or (individual and all("orgName" in p for p in people)):
            continue
        names = " ".join(_english(p.get("fullName") or p.get("orgName")) for p in people)
        reason = " ".join(_english(p.get("motivation")) for p in people)
        category_terms = set(query_terms(category))
        category_words.update(category_terms)
        citation = _award_terms(reason)
        frequency.update(citation)
        if later and citation & _award_terms(later[1]):
            repeat[year, category] = [
                _normalized_words(_english(p.get("knownName") or p.get("fullName")))
                for p in people
                if any(pid == p.get("id") and previous < year for pid, previous in prior_ids)
            ]
        records.append((year, category, category_terms, names, citation))
    focus = _award_terms(" ".join(sorted(terms - category_words)))
    ranked = []
    for year, category, category_terms, names, citation in records:
        name_hits = set(query_terms(names)) & terms
        reason_hits = citation & focus
        category_hit = bool(terms & category_terms)
        if category_words & terms and not category_hit:
            continue
        if not (name_hits or reason_hits or (category_hit and (years or "first" in query.lower()))):
            continue
        weight = sum(1 + math.log((len(records) + 1) / (frequency[t] + 1)) for t in sorted(reason_hits))
        score = 8 * len(name_hits) + weight + 5 * category_hit
        if repeat.get((year, category)):
            score += 24
        slug = category.lower().split()[0]
        if "medicine" in category.lower():
            slug = "medicine"
        if not re.fullmatch("[a-z]+", slug):
            continue
        url = f"https://www.nobelprize.org/prizes/{slug}/{year}/summary/"
        ranked.append((score, year, url, category, len(name_hits)))
    if not ranked:
        return []
    if earliest:
        # A named organization's first win differs from the first prize
        # awarded in an entire category.
        if not individual:
            best_name = max(row[4] for row in ranked)
            if best_name:
                ranked = [row for row in ranked if row[4] == best_name]
        ranked.sort(key=lambda row: (row[1], -row[0]))
    else:
        ranked.sort(key=lambda row: (-row[0], row[1]))
    _, year, url, category, _ = ranked[0]
    soup = BeautifulSoup(await _catalog(url, deadline), "lxml")
    facts = {}
    for link in soup.select('a[href$="/facts/"]'):
        target = urljoin(url, link["href"])
        name = link.get_text(" ", strip=True)
        if name and urlsplit(target).hostname == "www.nobelprize.org" and f"/{year}/" in target:
            facts.setdefault(target, _item(target, f"{name} - Nobel Prize {category} {year}"))
    results = list(facts.values())[:4]
    if linked := repeat.get((year, category)):
        shared = [item for item in results if _normalized_words(item["title"].split(" - ")[0]) in linked]
        if shared:
            return shared
    if len(results) > 1 and re.search(r"\b(?:birth|born|birthplace)\b", query, re.I):
        # Use birth metadata only. Death locations and later affiliations
        # can otherwise match the wrong person in the same award.
        end = min(deadline - 0.65, time.monotonic() + 9.0)
        if end > time.monotonic():
            await asyncio.gather(*(_birthplace(item, end) for item in results))
    # Resolve explicit places or names against the publisher's fact cards.
    # Keeping unrelated recipients in first position makes successive searches
    # for different people in one award indistinguishable.
    words = _normalized_words(query)
    female = bool(words & {"woman", "female", "daughter", "mother", "wife", "sister"})
    male = bool(words & {"man", "male", "son", "father", "husband", "brother"})
    if len(results) > 1 and female != male:
        # A unique match can disambiguate people. This isn't proof of kinship.
        people = next(
            (
                a.get("laureates", [])
                for a in catalog["nobelPrizes"]
                if a["awardYear"] == year and _english(a["category"]) == category
            ),
            [],
        )
        end = min(deadline - 0.25, time.monotonic() + 2.5)
        if time.monotonic() < end:
            gender = "female" if female else "male"
            names = await asyncio.gather(*(_recipient_name(p, gender, end) for p in people[:4]))
            matches = [
                i
                for i in results
                if any(
                    n and _normalized_words(n) == _normalized_words(i["title"].split(" - ")[0]) for n in names
                )
            ]
            if len(matches) == 1:
                return matches
    if len(results) > 1:
        # Match adjectival forms to place names in the publisher's birth line.
        stems = {re.sub(r"(?:t?ish|ian|ese)$", "", w) for w in words if re.search(r"(?:ish|ian|ese)$", w)}

        def location_score(item):
            birth = _normalized_words(item["snippet"])
            exact = (words - {"born", "birth", "date", "year"}) & birth
            return 2 * len(exact) + int(
                any(w.startswith(stem) for stem in stems if len(stem) >= 4 for w in birth)
            )

        places = [(location_score(i), i) for i in results]
        best_place = max(n for n, _ in places)
        if best_place:
            results = [i for n, i in places if n == best_place]
        else:
            by_name = [(len(words & _normalized_words(i["title"].split(" - ")[0])), i) for i in results]
            top = max(n for n, _ in by_name)
            if top and re.search(r"\b(?:co[- ]?laureate|shared with|alongside|other winner)\b", query, re.I):
                results = [i for n, i in by_name if n < top] or results
            elif top:
                results = [i for n, i in by_name if n == top]
    return results


# Provider documentation roots. Enumerate real publisher links rather than
# synthesizing pricing, resource limits or security claims.
_DOCS = {
    "developers.cloudflare.com": ("https://developers.cloudflare.com/workers/llms.txt", "cloudflare workers"),
    "docs.aws.amazon.com": ("https://docs.aws.amazon.com/lambda/latest/dg/llms.txt", "lambda"),
    "docs.cloud.google.com": (
        "https://docs.cloud.google.com/run/docs/overview/what-is-cloud-run",
        "cloud run",
    ),
}


async def _provider_docs(query: str, role: str, deadline: float) -> list[Candidate]:
    q = query.casefold()
    audience = role.casefold()
    for domain, (index, product) in _DOCS.items():
        if not re.search(rf"\b{re.escape(product)}\b", q):
            continue
        if product == "lambda" and not re.search(r"\b(?:aws|amazon)\b", q):
            continue
        if domain == "docs.aws.amazon.com" and re.search("finance|pricing|billing|cost", audience):
            index = "https://aws.amazon.com/lambda/"
        data = await _catalog(index, deadline)
        if index.endswith(".txt"):
            links = re.findall(r"\[([^\]\n]+)\]\((https://[^ )]+)\)", data)
        else:
            links = [
                (a.get_text(" ", strip=True), urljoin(index, a["href"]))
                for a in BeautifulSoup(data, "lxml").select("a[href]")
            ]
        finance = re.search(r"finance|billing|price|pricing|cost|budget", audience)
        security = re.search(r"security|security review|isolation|encryption", audience)
        topics = (
            ("pricing", "cost", "billing")
            if finance
            else (
                "securing environment",
                "security model",
                "security design",
                "encryption",
                "isolation",
                "security",
            )
            if security
            else ("memory limits", "limits", "quotas", "resources", "configuration")
        )
        found = {}
        for label, href in links:
            if urlsplit(href).hostname not in {domain, "aws.amazon.com", "cloud.google.com"}:
                continue
            lower = label.casefold()
            hit = next((i for i, topic in enumerate(topics) if topic in lower), None)
            if hit is None or not label:
                continue
            url = href.split("#")[0].replace("/index.md", "/")
            if url.endswith(".md"):
                url = url[:-3] + ".html"
            score = (len(topics) - hit) * 5 + (5 if lower in topics else 0)
            if lower.startswith(product + " "):
                score += 8
            if "/services/" in url or "/platform/" in url or f"/{product}/" in url:
                score += 3
            if "/jobs/" in url or "/workerpools/" in url or "/ci-cd/" in url or "managed-instances" in url:
                score -= 5
            found.setdefault(url, (score, _item(url, f"{product.title()} — {label}")))
        if found:
            best = sorted(found.values(), key=lambda v: -v[0])
            return [best[0][1]]
    return []


async def _agency_history(query: str, deadline: float) -> list[Candidate]:
    """Look for a requested agency's own event record before broad search."""
    if re.search(r"\bNASA\b", query, re.I) and re.search(r"\blaunch(?:ed)?\b", query, re.I):
        subject = re.search(
            r"\b([A-Za-z][A-Za-z0-9-]{2,30}) (?:Space |X-ray )?(?:Telescope|Observatory|Probe|Orbiter|Rover)\b",
            query,
            re.I,
        )
        if subject:
            url = f"https://science.nasa.gov/mission/{subject[1].lower()}/"
            soup = BeautifulSoup(await _catalog(url, deadline), "lxml")
            name = soup.title.get_text(" ", strip=True) if soup.title else ""
            if subject[0].lower() in name.lower() and re.search(
                r"\blaunch date\b", soup.get_text(" ", strip=True), re.I
            ):
                return [_item(url, name)]
    if re.search(r"\b(?:NPS|National Park Service)\b", query, re.I) and re.search(
        r"\bdedicat\w+\b", query, re.I
    ):
        base = "https://www.nps.gov"
        index = BeautifulSoup(await _catalog(f"{base}/aboutus/national-park-system.htm", deadline), "lxml")
        matches = {}
        for a in index.select("a[href]"):
            link = urlsplit(urljoin(base, a["href"]))
            if link.hostname not in {"nps.gov", "www.nps.gov"} or not re.fullmatch(
                r"/[a-z]{4}/(?:index.htm)?", link.path
            ):
                continue
            name = a.get_text(" ", strip=True)
            short = re.split(r"\s+National (?:Monument|Park|Historic|Memorial|Preserve|Recreation)", name)[0]
            if len(short) > 4 and re.search(rf"\b{re.escape(short)}\b", query, re.I):
                matches[link.path[:6]] = name
        if len(matches) == 1:
            park, name = next(iter(matches.items()))
            url = f"{base}{park}learn/historyculture/index.htm"
            page = BeautifulSoup(await _catalog(url, deadline), "lxml")
            text = " ".join(page.stripped_strings)
            if re.search(r"\bdedicat\w+\b[^.!?]{0,65}\b\d{4}\b", text, re.I):
                return [_item(url, f"{name} — History & Culture (National Park Service)")]
    return []


async def lookup(query: str, deadline: float, *, role: str | None = None) -> list[Candidate]:
    """Use exact references when available, otherwise search relevant source catalogs."""
    agency = await _agency_history(query, deadline)
    if agency:
        return agency
    if role:
        docs = await _provider_docs(query, role, deadline)
        if docs:
            return docs
    if re.search(r"\bnobel\b", query, re.I):
        return await _awards(query, deadline)
    venue = re.search(r"\b(ACL|EMNLP|NAACL|EACL|COLING)\b", query, re.I)
    if venue and re.search(r"proceedings|conference|papers?|accepted|front matter", query, re.I):
        return await _proceedings(venue[1].lower(), deadline, query)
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
                notes = await _release_history(name, query, deadline)
                # Make each announcement self-contained even if the caller only
                # reads titles. Do not use an index page's modification date.
                for item in notes:
                    if item["date"] and item["date"] not in item["title"]:
                        item["title"] = f"{item['title']} ({item['date']})"
                return _edition(notes, query)
    if re.search(
        r"\bpeps?\b|\baccepted python\b.{0,90}\b(?:deprecat\w*|remov\w*|retir\w*)\b|python .{0,30}proposal|proposal .{0,25}python|"
        r"\bpython\b.{0,80}\b(?:generics?|type aliases|type alias|type parameters?)\b",
        query,
        re.I,
    ):
        return await _peps(query, deadline)
    if re.search(r"\bpython\b", query, re.I):
        for name in re.findall(r"\b[a-z][a-z0-9_]*(?:\.[a-z_]\w*)*\b", query.lower()):
            if name in sys.stdlib_module_names and len(name) > 1:
                return await _reference(f"https://docs.python.org/3/library/{name}.html", name, deadline)
    if _FINANCIAL.search(query) or re.search(r"\bFY\s*\d{4}\b", query, re.I):
        return await _reports(query, deadline)
    if re.search(r"\bIANA\b", query, re.I):
        return await _index("https://www.iana.org/protocols", query, deadline)
    pg = re.search(r"\bpostgres(?:ql)?\s*(\d{1,2})?\b", query, re.I)
    if pg:
        version = pg[1] or "current"
        return await _index(f"https://www.postgresql.org/docs/{version}/datatype.html", query, deadline)
    return []
