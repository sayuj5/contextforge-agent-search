"""Offline cold-start and source failover tests."""

import asyncio
import time
from collections import OrderedDict

import pytest
from bs4 import BeautifulSoup

from app.models.document import EngineError
from app.services import catalogs, filings
from tests.test_filing_sources import TEXT


@pytest.mark.asyncio
async def test_concurrent_directory_and_cancellation(monkeypatch):
    entered, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def read(url, deadline):
        calls.append(url)
        entered.set()
        await release.wait()
        return "Name,Symbol\nCoast,CO"

    monkeypatch.setattr(catalogs, "_INDEX_CACHE", OrderedDict())
    monkeypatch.setattr(catalogs, "_read", read)
    url = "https://example.org/directory"
    end = time.monotonic() + 5
    first = asyncio.create_task(catalogs._catalog(url, end))
    await entered.wait()
    others = [asyncio.create_task(catalogs._catalog(url, end)) for _ in range(5)]
    with pytest.raises(TimeoutError):
        await catalogs._catalog(url, time.monotonic() + 0.02)
    first.cancel()
    with pytest.raises(asyncio.CancelledError):
        await first
    release.set()
    assert len(set(await asyncio.gather(*others))) == 1
    assert calls == [url, url]


@pytest.mark.asyncio
async def test_secondary_directory_has_its_own_budget(monkeypatch):
    deadline = time.monotonic() + 12

    async def primary(query, year, end):
        assert end <= deadline - 2
        raise EngineError("internal", "Timed out")

    async def read(url, end):
        assert end == deadline
        if "/Companies?" in url:
            return '<a href="/Company/coast">Coast</a>'
        return '<a href="/reports/coast_2019.pdf">2019</a>'

    monkeypatch.setattr(catalogs, "_indexed_filing", primary)
    monkeypatch.setattr(catalogs, "_read", read)
    result = await catalogs._reports("Coast 2019 annual report", deadline)
    assert result[0]["url"].endswith("/reports/coast_2019.pdf")


def test_fast_statement_keeps_exact_source_columns():
    body = "<table><tr><td>Unrelated</td></tr></table>" * 120 + TEXT
    assert filings._extract_statement(body) == filings.statement_html(BeautifulSoup(body, "lxml"))
