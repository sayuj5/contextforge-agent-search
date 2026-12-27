"""Publisher-specific behaviors with synthetic content only."""

import time
from datetime import date

import pytest

from app.services import catalogs
from app.services.source_extracts import select_extract
from tests.test_linked_evidence import document


@pytest.mark.asyncio
async def test_staff_resolution_excludes_rejected_attempt():
    doc = await document(
        "<h1>Door squeaks</h1>"
        "<p>Reply 3: did oil help?</p>"
        "<p>Reply 4: staff - the cause was a bent hinge. Replace it.</p>"
        "<p>Reply 5: oil did not work.</p>"
        "<p>Reply 6: thank you, the new hinge fixed it.</p>"
    )
    result = select_extract(doc, "confirmed fix")
    assert "bent hinge" in result["content"] and "fixed it" in result["content"]
    assert "oil" not in result["content"]
    assert select_extract(doc, requested_id=result["slice_id"]) == result


@pytest.mark.asyncio
async def test_publisher_launch_field_wins_over_history_of_other_missions():
    doc = await document(
        "<title>Nova Telescope</title><h1>Nova Telescope</h1>"
        "<table><tr><td>Launch Date and Time</td><td>May 19, 1990</td></tr></table>"
        "<p>The earlier Blue Telescope was launched on May 19, 1983.</p>",
        "https://science.nasa.gov/mission/nova/",
    )
    view = select_extract(doc, "launch date")
    assert "1990" in view["content"] and "1983" not in view["content"]
    assert select_extract(doc, requested_id=view["slice_id"]) == view


@pytest.mark.asyncio
async def test_park_directory_requires_unique_entry_and_live_evidence(monkeypatch):
    async def read(url, deadline):
        if "national-park-system" in url:
            return '<a href="https://nps.gov/abcd/index.htm">Lake Gate National Monument</a><a href="https://example.org/abcd/index.htm">Other Name</a>'
        assert url == "https://www.nps.gov/abcd/learn/historyculture/index.htm"
        return "<p>The Lake Gate dedication in 1910 drew large crowds.</p>"

    monkeypatch.setattr(catalogs, "_catalog", read)
    end = time.monotonic() + 5
    assert not await catalogs._agency_history("Other Name NPS dedication", end)
    result = await catalogs._agency_history("Lake Gate NPS dedication", end)
    doc = await document(await read(result[0]["url"], end), result[0]["url"])
    view = select_extract(doc, "dedication date")
    assert "1910" in view["content"]
    assert select_extract(doc, requested_id=view["slice_id"]) == view


@pytest.mark.asyncio
async def test_skip_years_missing_from_proceedings_index(monkeypatch):
    now = date.today().year
    years = [str(now - 1), str(now - 3)]

    async def read(url, deadline):
        if "/venues/" in url:
            return "".join(f'<a href="/volumes/{y}.abc-long/">Annual meeting</a>' for y in years)
        y = url.split("/")[-2].split(".")[0]
        if y not in years:
            return "<title>Unavailable</title>"
        return (
            f'<title>Front Matter</title><a href="/volumes/{y}.abc-long/">Annual meeting</a>'
            f'<a href="/{y}.abc-long.0.pdf">Front Matter</a>'
        )

    monkeypatch.setattr(catalogs, "_catalog", read)
    items = await catalogs._proceedings("abc", time.monotonic() + 5, "edition before the most recent")
    assert len(items) == 1 and items[0]["url"].endswith(f"/{years[1]}.abc-long.0.pdf")
