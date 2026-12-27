"""Source and network regressions, using synthetic local records."""

import ssl
import time

import pytest

from app.services import catalogs, crawler_service, discovery
from app.services.source_extracts import select_extract
from tests.test_linked_evidence import document


def test_verified_context_shared_by_connection_pool(monkeypatch):
    seen = {}
    monkeypatch.setattr(
        crawler_service.httpcore, "AsyncConnectionPool", lambda **options: seen.update(options)
    )
    crawler_service._Transport()
    assert seen["ssl_context"].verify_mode == ssl.CERT_REQUIRED
    assert seen["ssl_context"].check_hostname


@pytest.mark.asyncio
async def test_only_linked_mission_history_on_same_site(monkeypatch):
    url = "https://en.wikipedia.org/wiki/Nova_Telescope"
    pages = {
        url: '<table class="infobox"><tr><td><a href="https://nova.example.edu/">Website</a></td></tr></table>',
        "https://nova.example.edu/about/": '<a href="https://external.example.org/">Naming Nova</a><a href="name.html">Naming Nova</a>',
        "https://nova.example.edu/about/name.html": "<p>The Nova Telescope was named in honor of Mira Nova, a musician.</p>",
    }

    async def read(key, end):
        return pages[key]

    monkeypatch.setattr(catalogs, "_catalog", read)
    result = await discovery._mission_history(
        {"url": url, "title": "Nova Telescope - Wikipedia"}, time.monotonic() + 6
    )
    assert result["url"] == "https://nova.example.edu/about/name.html"
    doc = await document(pages[result["url"]], result["url"])
    view = select_extract(doc, "namesake")
    assert "Mira Nova" in view["content"]
    assert view == select_extract(doc, requested_id=view["slice_id"])


@pytest.mark.asyncio
async def test_old_accepted_markers_are_not_a_confirmed_resolution():
    doc = await document(
        "<h1>Door squeaks</h1><p>Does a solution exist?</p>"
        "<h2>Discussion</h2><p>Reply 1: Old accepted answer. Use wax.</p>"
        "<p>Reply 2: Marked accepted. Add oil.</p>"
    )
    result = select_extract(doc, "which fix worked?")
    assert (
        "solution exist" in result["content"]
        and "wax" not in result["content"]
        and "oil" not in result["content"]
    )


@pytest.mark.asyncio
async def test_plain_quota_prose_binds_amount_to_units():
    doc = await document(
        "<h1>Limits</h1><table><tr><th>Resource</th><th>Quota</th></tr>"
        "<tr><td>Function memory allocation</td><td>8 MB to 3,210 MB</td></tr></table>",
        "https://docs.aws.amazon.com/lambda/latest/dg/gettingstarted-limits.html",
    )
    result = select_extract(doc, "function memory")
    assert "|" not in result["content"] and "3210 MB" in result["content"] and "8 MB" in result["content"]
    assert result == select_extract(doc, requested_id=result["slice_id"])


@pytest.mark.asyncio
async def test_staff_label_stays_with_single_numbered_post():
    doc = await document("<h1>Water under door</h1><h2>More replies</h2><p>Nothing posted yet.</p>")
    sample = doc["slices"][0]
    doc["slices"] = [
        {
            **sample,
            "content": "Pat, staff\n\nYesterday\n\nReply 3. It is not wood rot. The cause is a worn seal. Fit a new seal.",
        },
        {**sample, "content": "Alex\n\nReply 4. The handle did not help."},
        {**sample, "content": "Kim\n\nReply 5. New seal fixed it. Thank you."},
    ]
    result = select_extract(doc, "which fix worked?")
    assert all(
        t in result["content"] for t in ("staff", "Reply 3", "worn seal", "Fit a new seal", "fixed it")
    )
    assert "It is not wood rot" in result["content"] and "handle" not in result["content"]
    assert result == select_extract(doc, requested_id=result["slice_id"])


@pytest.mark.asyncio
async def test_official_attribution_has_to_name_both_subject_and_person(monkeypatch):
    person = {"url": "https://en.wikipedia.org/wiki/Eli_Stone"}
    profile = "https://example.nasa.gov/research/stone.html"
    pages = {
        person["url"]: f'<a href="{profile}">Eli Stone</a>',
        profile: "<title>Eli Stone</title><p>The Mira observatory was named after Eli Stone.</p>",
    }

    async def read(url, deadline):
        return pages[url]

    monkeypatch.setattr(catalogs, "_catalog", read)
    end = time.monotonic() + 3
    assert await discovery._official_attribution(person, "nova", end) is None
    item = await discovery._official_attribution(person, "mira", end)
    assert item and item["url"] == profile
    doc = await document(pages[profile], profile)
    result = select_extract(doc, "namesake")
    assert "named after Eli Stone" in result["content"]
    assert result == select_extract(doc, requested_id=result["slice_id"])
