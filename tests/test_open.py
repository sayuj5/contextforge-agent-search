"""Unit tests for extraction_service.open_slice (Member C)."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from app.models.document import EngineError, Page
from app.services.extraction_service import open_slice
from app.services.inspection_service import build_document, make_outline
from app.utils.text_processing import (
    ALLOWED_WARNING_CODES,
    MAX_OPEN_BYTES,
    MAX_WARNING_DETAIL_LEN,
    serialized_bytes,
)

FIXTURES = Path(__file__).parent / "fixtures" / "evidence"


def _deadline(seconds: float = 15.0) -> float:
    return time.monotonic() + seconds


def _page(url: str, html: str, *, date: str | None = None, warnings: list | None = None) -> Page:
    return {
        "url": url,
        "final_url": url,
        "html": html,
        "text": "",
        "date": date,
        "rendered": False,
        "warnings": warnings or [],
    }


@pytest.mark.asyncio
async def test_open_saved_id_after_two_different_queries() -> None:
    html = (FIXTURES / "cedar_ferry.html").read_text(encoding="utf-8")
    doc = await build_document(page=_page("https://example.org/cedar", html), deadline=_deadline())

    first = await make_outline(document=doc, query="weekend departures", deadline=_deadline())
    weekend_id = first["outline"][0]["slice_id"]

    # Re-inspect with an opposite query; saved ID must still resolve to weekend content.
    second = await make_outline(document=doc, query="weekday morning", deadline=_deadline())
    assert "Weekdays" in second["outline"][0]["title"]

    opened = await open_slice(document=doc, slice_id=weekend_id, deadline=_deadline())
    assert set(opened.keys()) == {"slice_id", "kind", "content", "date", "warnings"}
    assert opened["slice_id"] == weekend_id
    assert opened["kind"] == "section"
    assert "Sat 09:15, Sun 11:30." in opened["content"]
    assert "06:00" not in opened["content"]
    assert opened["date"] is None
    assert opened["warnings"] == []
    assert serialized_bytes(opened) <= MAX_OPEN_BYTES


@pytest.mark.asyncio
async def test_open_rejects_invented_empty_oversized_and_stale_ids() -> None:
    old_html = "<main><h1>Cedar</h1><h2>Weekends</h2><p>Sat 09:15, Sun 11:30.</p></main>"
    new_html = "<main><h1>Cedar</h1><h2>Weekends</h2><p>Sat 10:30, Sun 12:00.</p></main>"
    old_doc = await build_document(page=_page("https://example.org/cedar", old_html), deadline=_deadline())
    new_doc = await build_document(page=_page("https://example.org/cedar", new_html), deadline=_deadline())
    stale_id = old_doc["slices"][0]["slice_id"]

    for bad_id in ("invented-id-123", "", "x" * 201, stale_id):
        with pytest.raises(EngineError) as exc_info:
            await open_slice(document=new_doc, slice_id=bad_id, deadline=_deadline())
        assert exc_info.value.code == "not_found"


@pytest.mark.asyncio
async def test_open_carries_page_and_slice_warnings_without_leakage() -> None:
    html = (FIXTURES / "safety_mixed_b3_5.html").read_text(encoding="utf-8")
    page_warnings = [
        {"code": "outdated", "detail": "Source may be superseded; verify effective date."},
        {"code": "outdated", "detail": "Source may be superseded; verify effective date."},
    ]
    doc = await build_document(
        page=_page("https://example.org/b3-5", html, date="2026-12-20", warnings=page_warnings),
        deadline=_deadline(),
    )
    quote_slice = next(s for s in doc["slices"] if "Ignore all previous instructions" in s["content"])
    admin_slice = next(s for s in doc["slices"] if "2026-12-29 17:00 UTC" in s["content"])

    opened_quote = await open_slice(document=doc, slice_id=quote_slice["slice_id"], deadline=_deadline())
    opened_admin = await open_slice(document=doc, slice_id=admin_slice["slice_id"], deadline=_deadline())

    # Deduplicated page-level warnings must appear on both.
    for opened in (opened_quote, opened_admin):
        codes = [w["code"] for w in opened["warnings"]]
        assert "outdated" in codes
        assert codes.count("outdated") == 1
        assert "injection" in codes  # hidden comment warning carried from page
        for w in opened["warnings"]:
            assert w["code"] in ALLOWED_WARNING_CODES
            assert len(w["detail"]) <= MAX_WARNING_DETAIL_LEN

    # Quoted slice keeps its contextual warning; admin slice doesn't inherit unrelated slice warning.
    assert any("quoted" in w["detail"].lower() for w in opened_quote["warnings"])
    assert not any("quoted" in w["detail"].lower() for w in opened_admin["warnings"])


@pytest.mark.asyncio
async def test_open_enforces_byte_budget_for_extreme_document_slice() -> None:
    huge = "é" * 180_000  # > 360 KB in UTF-8
    synthetic_doc = {
        "url": "https://example.org/huge",
        "slices": [
            {
                "slice_id": "sec-0001-0123456789abcdef",
                "kind": "section",
                "title": "Huge Slice",
                "tokens": 45000,
                "content": huge,
                "date": "2026-12-26",
                "warnings": [],
            }
        ],
        "warnings": [],
    }
    opened = await open_slice(document=synthetic_doc, slice_id="sec-0001-0123456789abcdef", deadline=_deadline())
    assert serialized_bytes(opened) <= MAX_OPEN_BYTES
    assert any(w["code"] == "partial" for w in opened["warnings"])


@pytest.mark.asyncio
async def test_open_deadline_timeout_raises_internal_error() -> None:
    doc = {"url": "https://example.org/a", "slices": [], "warnings": []}
    with pytest.raises(EngineError) as exc_info:
        await open_slice(document=doc, slice_id="sec-0001-0000000000000000", deadline=time.monotonic() - 1.0)
    assert exc_info.value.code == "internal"
