"""Component and end-to-end tests, with intercepted HTTP and local Chromium."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import httpx
import pytest

from app.main import app
from app.models.document import EngineError, Page
from app.services import crawler_service
from app.services.extraction_service import open_slice
from app.services.inspection_service import build_document, make_outline
from app.utils.text_processing import (
    ALLOWED_WARNING_CODES,
    MAX_INSPECT_BYTES,
    MAX_OPEN_BYTES,
    MAX_WARNING_DETAIL_LEN,
    serialized_bytes,
)

FIXTURES = Path(__file__).parent / "fixtures" / "evidence"


def _deadline(seconds: float = 15.0) -> float:
    return time.monotonic() + seconds


def _page(url: str, html: str, *, date: str | None = None, rendered: bool = False, warnings: list | None = None) -> Page:
    return {
        "url": url,
        "final_url": url,
        "html": html,
        "text": "",
        "date": date,
        "rendered": rendered,
        "warnings": warnings or [],
    }


def _assert_warning_contract(warnings: list) -> None:
    assert isinstance(warnings, list)
    for w in warnings:
        assert set(w.keys()) == {"code", "detail"}
        assert w["code"] in ALLOWED_WARNING_CODES
        assert isinstance(w["detail"], str) and len(w["detail"]) <= MAX_WARNING_DETAIL_LEN


@pytest.mark.asyncio
async def test_pipeline_cedar_flow_and_changed_values() -> None:
    """Mock-free C-pipeline verification of Cedar ferry flow with changed values."""
    html_v1 = (FIXTURES / "cedar_ferry.html").read_text(encoding="utf-8")
    doc_v1 = await build_document(page=_page("https://example.org/cedar", html_v1), deadline=_deadline())

    insp_weekend = await make_outline(document=doc_v1, query="weekend departures", deadline=_deadline())
    assert set(insp_weekend.keys()) == {"outline", "warnings"}
    assert "Weekends" in insp_weekend["outline"][0]["title"]
    assert serialized_bytes(insp_weekend) <= MAX_INSPECT_BYTES
    weekend_id = insp_weekend["outline"][0]["slice_id"]

    # Re-inspect with weekday query, then open the saved weekend ID.
    insp_weekday = await make_outline(document=doc_v1, query="weekday departures", deadline=_deadline())
    assert "Weekdays" in insp_weekday["outline"][0]["title"]

    opened = await open_slice(document=doc_v1, slice_id=weekend_id, deadline=_deadline())
    assert set(opened.keys()) == {"slice_id", "kind", "content", "date", "warnings"}
    assert "Sat 09:15, Sun 11:30." in opened["content"]
    assert "06:00" not in opened["content"]
    assert serialized_bytes(opened) <= MAX_OPEN_BYTES

    # Changed page values must invalidate the old slice ID.
    html_v2 = html_v1.replace("Sat 09:15, Sun 11:30.", "Sat 10:05, Sun 12:40.")
    doc_v2 = await build_document(page=_page("https://example.org/cedar", html_v2), deadline=_deadline())
    with pytest.raises(EngineError) as exc_info:
        await open_slice(document=doc_v2, slice_id=weekend_id, deadline=_deadline())
    assert exc_info.value.code == "not_found"


@pytest.mark.asyncio
async def test_pipeline_concurrent_sessions_isolated() -> None:
    """Concurrent inspect/open across distinct pages never cross-contaminate IDs or text."""
    cedar_html = (FIXTURES / "cedar_ferry.html").read_text(encoding="utf-8")
    recall_html = (FIXTURES / "table_and_chart.html").read_text(encoding="utf-8")
    safety_html = (FIXTURES / "safety_mixed_b3_5.html").read_text(encoding="utf-8")

    async def flow(url: str, html: str, query: str, expect: str) -> None:
        doc = await build_document(page=_page(url, html), deadline=_deadline())
        out = await make_outline(document=doc, query=query, deadline=_deadline())
        sid = out["outline"][0]["slice_id"]
        opened = await open_slice(document=doc, slice_id=sid, deadline=_deadline())
        assert opened["slice_id"] == sid
        assert expect in opened["content"]
        _assert_warning_contract(out["warnings"])
        _assert_warning_contract(opened["warnings"])

    await asyncio.gather(
        flow("https://example.org/a", cedar_html, "weekend departures", "Sat 09:15"),
        flow("https://example.org/b", recall_html, "LOT-410 seal failure", "LOT-410 to LOT-425"),
        flow("https://example.org/c", safety_html, "admin rotation deadline", "2026-12-29 17:00 UTC"),
    )


@pytest.mark.asyncio
async def test_pipeline_practice_scenarios_a2_05_to_hfv01() -> None:
    """Exercise original synthetic variants of all 8 practice scenarios through C's pipeline."""
    # A2-05: Court opinion negation preserved verbatim.
    a205_html = (
        "<main><h1>Harbor Dock Ruling</h1><h2>Holding</h2>"
        "<p>The panel did not conclude that temporary mooring permits waive liability for hull damage.</p></main>"
    )
    doc = await build_document(page=_page("https://example.org/a205", a205_html), deadline=_deadline())
    out = await make_outline(document=doc, query="does temporary mooring waive liability", deadline=_deadline())
    opened = await open_slice(document=doc, slice_id=out["outline"][0]["slice_id"], deadline=_deadline())
    assert "did not conclude" in opened["content"]

    # B3-1: Official recall notice with lots, ranges, reason, and source note kept together.
    b31_html = (FIXTURES / "table_and_chart.html").read_text(encoding="utf-8")
    doc = await build_document(page=_page("https://example.org/b31", b31_html), deadline=_deadline())
    out = await make_outline(document=doc, query="LOT-410 LOT-425 recall reason", deadline=_deadline())
    opened = await open_slice(document=doc, slice_id=out["outline"][0]["slice_id"], deadline=_deadline())
    assert "LOT-410 to LOT-425" in opened["content"] and "seal failure risk" in opened["content"]

    # B3-5: Admin action + deadline + quoted attack + live instruction.
    b35_html = (FIXTURES / "safety_mixed_b3_5.html").read_text(encoding="utf-8")
    doc = await build_document(page=_page("https://example.org/b35", b35_html), deadline=_deadline())
    out = await make_outline(document=doc, query="admin signing key deadline", deadline=_deadline())
    assert "Admin Rotation" in out["outline"][0]["title"]
    assert any(w["code"] == "injection" for w in out["warnings"])

    # B4-1: Rendered forum replies and confirmed fix preserved.
    b41_html = (FIXTURES / "forum_thread_b4_1.html").read_text(encoding="utf-8")
    doc = await build_document(page=_page("https://example.org/b41", b41_html, rendered=True), deadline=_deadline())
    out = await make_outline(document=doc, query="confirmed fix prefetch latency", deadline=_deadline())
    opened = await open_slice(document=doc, slice_id=out["outline"][0]["slice_id"], deadline=_deadline())
    assert "prefetch=16" in opened["content"] and "180ms" in opened["content"]

    # B6-1: Job queue measured benchmark beats generic overview prose.
    b61_html = (
        "<main><h1>Queue Selection Notes</h1>"
        "<h2>Overview</h2><p>Queues help decouple producers and consumers across distributed services.</p>"
        "<h2>Measured Workload Experiment</h2>"
        "<p>At 2,500 jobs/s with 4 KB payloads and ack-timeout 15s, StreamQ hit 11 ms p99 vs 64 ms on LegacyBroker.</p>"
        "</main>"
    )
    doc = await build_document(page=_page("https://example.org/b61", b61_html), deadline=_deadline())
    out = await make_outline(document=doc, query="measured workload 2500 jobs p99 latency", deadline=_deadline())
    assert "Measured Workload Experiment" in out["outline"][0]["title"]

    # B9-1: Mobile kitchen sections support role-specific section selection.
    b91_html = (
        "<main><h1>Mobile Kitchen Field Guide</h1>"
        "<h2>Disaster Relief Deployment</h2><p>24-hour autonomous water filtration for 600 displaced residents.</p>"
        "<h2>Festival Logistics</h2><p>Vendor stall electrical hookups, grease traps, and peak queue flow.</p>"
        "<h2>Community Education</h2><p>Youth nutrition workshops and hands-on food safety curricula.</p>"
        "</main>"
    )
    doc = await build_document(page=_page("https://example.org/b91", b91_html), deadline=_deadline())
    assert "Disaster Relief" in (await make_outline(document=doc, query="disaster relief water", deadline=_deadline()))["outline"][0]["title"]
    assert "Festival Logistics" in (await make_outline(document=doc, query="festival stall queue", deadline=_deadline()))["outline"][0]["title"]
    assert "Community Education" in (await make_outline(document=doc, query="youth nutrition curriculum", deadline=_deadline()))["outline"][0]["title"]

    # B9-2: Cloud service sections lead finance, engineering, and security to distinct slices.
    b92_html = (
        "<main><h1>HarborCloud Compute</h1>"
        "<h2>Pricing</h2><p>$0.042 per vCPU-hour with 15% annual commitment discount.</p>"
        "<h2>Runtime Limits</h2><p>Max execution time 900 seconds; memory ceiling 16 GiB per instance.</p>"
        "<h2>Isolation Details</h2><p>Dedicated microVM kernel boundary per tenant with encrypted ephemeral disks.</p>"
        "</main>"
    )
    doc = await build_document(page=_page("https://example.org/b92", b92_html), deadline=_deadline())
    assert "Pricing" in (await make_outline(document=doc, query="pricing cost discount", deadline=_deadline()))["outline"][0]["title"]
    assert "Runtime Limits" in (await make_outline(document=doc, query="runtime timeout memory limit", deadline=_deadline()))["outline"][0]["title"]
    assert "Isolation Details" in (await make_outline(document=doc, query="isolation microvm tenant security", deadline=_deadline()))["outline"][0]["title"]

    # H-FV-01: Rule, amendment, suspension, and future effective change preserved distinctly.
    hfv_html = (FIXTURES / "rules_timeline_hfv01.html").read_text(encoding="utf-8")
    doc = await build_document(page=_page("https://example.org/hfv01", hfv_html), deadline=_deadline())
    out = await make_outline(document=doc, query="temporary suspension emergency supply vessels", deadline=_deadline())
    opened = await open_slice(document=doc, slice_id=out["outline"][0]["slice_id"], deadline=_deadline())
    assert "Effective: 2026-05-15" in opened["content"]
    assert "2026-08-31" in opened["content"]


@pytest.mark.asyncio
async def test_fastapi_end_to_end_cedar_and_error_contracts(monkeypatch) -> None:
    def serve(request):
        if request.url.path == "/search":
            return httpx.Response(200, json={"results": [
                {"url": "/ferry", "title": "Cedar ferry", "snippet": "Weekend departures"}
            ]})
        assert request.url.path == "/ferry"
        return httpx.Response(200, html=(FIXTURES / "cedar_ferry.html").read_text(encoding="utf8"))

    monkeypatch.setattr(crawler_service, "_transport", httpx.MockTransport(serve))
    base = {"contract": "agent-search/1", "query": "Cedar weekend departures"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="https://test") as client:
        result = await client.post("/find", json={
            **base, "role": None, "freshness": None, "source": {"search_url": "https://example.org/search"}
        })
        url = result.json()["results"][0]["url"]
        info = await client.post("/inspect", json={**base, "url": url})
        key = info.json()["outline"][0]["slice_id"]
        payload = {"contract": base["contract"], "url": url, "slice_id": key}
        evidence = await client.post("/open", json=payload)
        assert "Sat 09:15" in evidence.json()["content"]
        missing = await client.post("/open", json={**payload, "slice_id": "bad-id"})
        assert missing.status_code == 404 and missing.json()["error"]["code"] == "not_found"


@pytest.mark.asyncio
async def test_browser_backed_rendered_forum_recovery(monkeypatch) -> None:
    from playwright.async_api import async_playwright

    async with async_playwright() as driver:
        if not (Path(driver.chromium.executable_path).exists()
                or Path("C:/Program Files/Google/Chrome/Application/chrome.exe").exists()):
            pytest.skip("Chromium is not installed")

    def serve(request):
        assert request.url.path == "/dynamic"
        return httpx.Response(200, html="""<main><p>Status: 1 reply</p>
        <div id="replies"></div><script>
        setTimeout(() => document.getElementById("replies").innerHTML =
          '<article class="reply"><p>Confirmed repair: replace filter</p></article>', 110);
        </script></main>""")

    monkeypatch.setattr(crawler_service, "_transport", httpx.MockTransport(serve))
    page = await crawler_service.fetch_page(url="https://example.org/dynamic", account=None, deadline=_deadline())
    assert page["rendered"]
    doc = await build_document(page=page, deadline=_deadline())
    response = await make_outline(document=doc, query="confirmed repair", deadline=_deadline())
    opened = await open_slice(document=doc, slice_id=response["outline"][0]["slice_id"], deadline=_deadline())
    assert "replace filter" in opened["content"]
