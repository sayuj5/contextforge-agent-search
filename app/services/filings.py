"""Publisher-indexed 10-Ks and extraction of dated statement rows."""

from __future__ import annotations

import asyncio
import csv
import io
import re
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from html import escape

from bs4 import BeautifulSoup
from lxml import etree

from app.services.pdf_reader import _STATEMENT

BASE = "https://companiesmarketcap.com"
_YEAR = re.compile(r"\b(?:19|20)\d{2}\b")


def issuer(directory: str, query: str) -> str | None:
    """Resolve names from a public company directory without guessing a ticker."""
    tokens = re.findall(r"[a-z0-9]+", query.casefold())
    text = " " + " ".join(tokens) + " "
    matches = []
    for row in csv.DictReader(io.StringIO(directory)):
        name = row.get("Name") or ""
        parts = re.findall(r"[a-z0-9]+", name.casefold())
        if not parts:
            continue
        phrase = " ".join(parts)
        if len(phrase) >= 3 and f" {phrase} " in text:
            matches.append((len(phrase), "-".join(parts)))
        elif len(parts) == 1 and len(phrase) >= 3 and phrase == (row.get("Symbol") or "").lower():
            for i in range(len(tokens) - len(phrase) + 1):
                segment = tokens[i : i + len(phrase)]
                if (
                    all(len(t) > 2 for t in segment)
                    and "".join(t[0] for t in segment) == phrase
                    and " ".join(t.title() for t in segment) in query
                ):
                    matches.append((1, phrase))
    return max(matches)[1] if matches else None


def filing_link(index: str, issuer_slug: str, year: str, *, pdf: bool) -> str | None:
    soup = BeautifulSoup(index, "lxml")
    pattern = (
        r"/annual-reports/[a-zA-Z0-9._-]+\.pdf"
        if pdf
        else (rf"/{re.escape(issuer_slug)}/sec-reports-10k/\d{{10}}-\d{{2}}-\d{{6}}/")
    )
    for link in soup.select(".report-text a[href]"):
        if re.fullmatch(pattern, link["href"]) and year in _YEAR.findall(
            link.parent.get_text(" ", strip=True)
        ):
            return BASE + link["href"]
    return None


def statement_html(soup: BeautifulSoup) -> str | None:
    """Read the issuer's printed label and figures in their original order."""
    container = soup.select_one(".sec-filing-container")
    if not container:
        return None
    statements = []
    for table in container.select("table"):
        flat = " ".join(table.stripped_strings).lower()
        if "total assets" not in flat or "total current assets" not in flat:
            continue
        before = [s.strip() for s in table.find_all_previous(string=True, limit=9) if s.strip()]
        prefix = " ".join(reversed(before))
        heading = list(_STATEMENT.finditer(prefix))
        if not heading:
            continue
        caption = prefix[heading[-1].start() :]
        rows = []
        years = []
        headings = []
        for tr in table.select("tr"):
            cells = [" ".join(cell.stripped_strings) for cell in tr.find_all(["td", "th"], recursive=False)]
            cells = [s for s in cells if s]
            if not cells:
                continue
            if not rows and cells[0].lower().rstrip(":") not in {"assets", "current assets"}:
                headings.extend(cells)
                years.extend(_YEAR.findall(" ".join(cells)))
                continue
            rows.append(cells)
        if len(years) != 2 or len(set(years)) != 2:
            continue
        body = []
        for cells in rows:
            values = " ".join(cells[1:])
            amounts = re.findall(r"\$?\s*\(?\s*\d[\d,]*(?:\.\d+)?\s*\)?|[—–-]", values)
            if len(amounts) != len(years) or not all(
                re.fullmatch(r"[\s$€£(),.\d—–-]+", part) for part in cells[1:]
            ):
                continue
            body.append(
                "<tr>" + "".join(f"<td>{escape(x.strip())}</td>" for x in [cells[0], *amounts]) + "</tr>"
            )
        if len(body) < 5:
            continue
        label = escape(" ".join([caption, *headings]))
        headers = "".join(f"<th>{y}</th>" for y in years)
        statements.append(
            f"<table><caption>{label}</caption><thead><tr><th>Item</th>{headers}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table>"
        )
    return "".join(statements) or None


def _extract_statement(html: str) -> str | None:
    """Narrow a full HTML filing to candidate tables before building Python objects."""
    tree = etree.HTML(html, parser=etree.HTMLParser(no_network=True, recover=True))
    if tree is None:
        return None
    sections = []
    for table in tree.xpath(
        "//*[contains(concat(' ',normalize-space(@class),' '),' sec-filing-container ')]//table"
    ):
        text = " ".join(table.itertext()).casefold()
        if "total assets" not in text or "total current assets" not in text:
            continue
        context = table.xpath("preceding::text()[position() <= 9]")
        prefix = " ".join(t.strip() for t in context if t.strip())
        if not _STATEMENT.search(prefix):
            continue
        fragment = etree.tostring(table, method="html", encoding="unicode", with_tail=False)
        sections.append(f'<div class="sec-filing-container">{escape(prefix)}{fragment}</div>')
    if sections:
        statement = statement_html(BeautifulSoup("".join(sections), "lxml"))
        if statement:
            return statement
    # Preserve the full parser for uncommon layouts and malformed tables.
    return statement_html(BeautifulSoup(html, "lxml"))


# Only the normalized public statement is cached. Requests with accounts
# cannot populate or consume this cache.
_statements: OrderedDict[str, tuple[float, str]] = OrderedDict()


def prepared(url: str) -> str | None:
    value = _statements.get(url)
    return value[1] if value and value[0] > time.monotonic() else None


async def prepare(url: str, deadline: float, read: Callable[[str, float], Awaitable[str]]) -> bool:
    if prepared(url):
        return True
    html = await read(url, deadline)
    table = await asyncio.to_thread(_extract_statement, html)
    if not table or len(table) > 200_000:
        return False
    _statements[url] = (time.monotonic() + 300, table)
    if len(_statements) > 16:
        _statements.popitem(last=False)
    return True
