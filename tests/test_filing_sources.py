"""Offline checks for the public filing index and original statement labels."""

import time

import pytest
from bs4 import BeautifulSoup

from app.services import catalogs, filings
from app.services.inspection_service import build_document, make_outline
from app.services.table_views import focused_rows, resolve_rows

DIRECTORY = "Name,Symbol\nRiver,RVR\nRiver Pine,RVPI\n"
FILING = "/river-pine/sec-reports-10k/0000000010-25-000123/"
INDEX = f"""<div class="report-text"><h2>Annual Report 2024</h2>
<a href="https://unrelated.invalid/annual-reports/other.pdf">Ad</a>
<a href="{FILING}">View</a></div>"""
TEXT = """<div class="sec-filing-container"><div>Consolidated Balance Sheets</div>
<div>In millions of dollars</div><table>
<tr><td>January 5, 2024</td><td>January 6, 2023</td></tr>
<tr><td>Assets</td></tr>
<tr><td>Cash &amp; equivalents</td><td>$</td><td>512</td><td></td><td>$</td><td>423</td></tr>
<tr><td>Inventories</td><td>14.7</td><td>12.3</td></tr>
<tr><td>Other</td><td>—</td><td>8</td></tr>
<tr><td>Total current assets</td><td>526.7</td><td>443.3</td></tr>
<tr><td>Other assets</td><td>3</td><td>4</td></tr>
<tr><td>Total assets</td><td>529.7</td><td>447.3</td></tr></table></div>"""


def test_resolve_issuer_and_period_independently():
    assert filings.issuer(DIRECTORY, "River Pine Corp FY2024 inventory") == "river-pine"
    assert filings.issuer(DIRECTORY, "Mountain Corp FY2024 inventory") is None
    assert filings.filing_link(INDEX, "river-pine", "2024", pdf=False) == filings.BASE + FILING
    assert filings.filing_link(INDEX, "river-pine", "2025", pdf=False) is None
    assert filings.filing_link(INDEX, "river-pine", "2024", pdf=True) is None
    assert filings.filing_link(INDEX, "river", "2024", pdf=False) is None


@pytest.mark.asyncio
async def test_statement_units_and_row_alignment(monkeypatch):
    async def read(url, deadline):
        if "?download=csv" in url:
            return DIRECTORY
        if url.endswith("/annual-reports-10k/"):
            return INDEX
        assert url == filings.BASE + FILING
        return TEXT

    monkeypatch.setattr(catalogs, "_read", read)
    monkeypatch.setattr(catalogs, "_catalog", read)
    monkeypatch.setattr(filings, "_statements", {})
    deadline = time.monotonic() + 10
    results = await catalogs.lookup("River Pine FY2024 Form 10-K", deadline)
    html = filings.prepared(results[0]["url"])
    assert html and "—" in html and "Cash &amp; equivalents" in html
    doc = await build_document(
        page=dict(html=html, url=results[0]["url"], text="", warnings=[], date=None), deadline=deadline
    )
    query = "Inventories and total current assets"
    entries = await make_outline(document=doc, query=query, deadline=deadline)
    ev = focused_rows(doc, entries["outline"][0]["slice_id"], query)
    assert ev and resolve_rows(doc, ev["slice_id"]) == ev
    assert "In millions" in ev["content"] and "2024 | 2023" in ev["content"]
    assert "Inventories | 14.7 | 12.3" in ev["content"]
    assert "Total current assets | 526.7 | 443.3" in ev["content"]
    assert "Other assets" not in ev["content"]


@pytest.mark.parametrize(
    "invalid",
    [
        TEXT.replace("2023", "2024"),
        TEXT.replace("Total assets", "Schedules"),
        TEXT.replace("Balance Sheets", "Management discussion"),
        TEXT.replace("sec-filing-container", "ad"),
    ],
)
def test_no_statement_from_ambiguous_tables(invalid):
    assert filings.statement_html(BeautifulSoup(invalid, "lxml")) is None


@pytest.mark.asyncio
async def test_missing_statement_falls_back_to_published_exhibit(monkeypatch):
    async def read(url, deadline):
        if "?download=csv" in url:
            return DIRECTORY
        if url.endswith("/annual-reports-10k/"):
            return INDEX
        if url.endswith("/annual-reports/"):
            return INDEX.replace(FILING, "/annual-reports/117.ar.en.2024.pdf")
        return "<p>These statements are incorporated by reference.</p>"

    monkeypatch.setattr(catalogs, "_read", read)
    monkeypatch.setattr(catalogs, "_catalog", read)
    monkeypatch.setattr(filings, "_statements", {})
    found = await catalogs.lookup("River Pine FY2024 annual report", time.monotonic() + 10)
    assert found[0]["url"].endswith("/annual-reports/117.ar.en.2024.pdf")


@pytest.mark.asyncio
async def test_announcement_date_isolated_from_version_history():
    body = (
        "<h1>Example 3.1 release notes</h1><p>May 6, 2023</p><p>"
        + "Earlier features from 2021-01-09. " * 35
        + "</p>"
    )
    t = time.monotonic() + 5
    doc = await build_document(
        page=dict(html=body, url="https://example.org/notes", text="", date=None, warnings=[]), deadline=t
    )
    info = await make_outline(document=doc, query="latest release dates", deadline=t)
    ev = next(s for s in doc["slices"] if s["slice_id"] == info["outline"][0]["slice_id"])
    assert ev["date"] == "2023-05-06" and "2021" not in ev["content"]
    assert any("2021" in s["content"] for s in doc["slices"])
