"""Orchestration layer connecting Sayuj, Farhan (crawler_service), and Debojyoti (inspection/extraction)."""

from __future__ import annotations

import json
import time

from app.config import (
    MAX_FIND_RESPONSE_BYTES,
    MAX_FIND_RESULTS,
    MAX_INSPECT_RESPONSE_BYTES,
    MAX_OPEN_RESPONSE_BYTES,
    MAX_OUTLINE_ENTRIES,
    settings,
)
from app.models.document import Account, Candidate, Document, EngineError
from app.models.requests import FindRequest, InspectRequest, OpenRequest
from app.models.responses import (
    FindResponse,
    InspectResponse,
    OpenResponse,
    SearchResultItem,
)
from app.services import crawler_service, extraction_service, inspection_service
from app.services.cache import document_cache, make_access_scope
from app.services.discovery import public_discover
from app.services.freshness import check_outdated_warning
from app.services.ranking import rank


def _make_deadline(deadline: float | None) -> float:
    return deadline if deadline is not None else time.monotonic() + settings.default_deadline_seconds


def _json_byte_size(model_obj: object) -> int:
    if hasattr(model_obj, "model_dump"):
        payload = model_obj.model_dump()  # type: ignore[attr-defined]
    else:
        payload = model_obj
    return len(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))


def _normalize_candidate(raw: Candidate) -> Candidate:
    """Convert Farhan's Candidate TypedDict at an explicit boundary, preserving nullable date."""
    return {
        "url": str(raw["url"]),
        "title": str(raw["title"]),
        "snippet": str(raw.get("snippet") or ""),
        "date": raw.get("date"),
    }


async def run_find(
    req: FindRequest,
    *,
    deadline: float | None = None,
) -> FindResponse:
    """Orchestrate POST /find: supplied-site (Farhan) or public discovery (Sayuj), then rank."""
    active_deadline = _make_deadline(deadline)
    max_age_days = req.freshness.max_age_days if req.freshness else None
    internal_account: Account | None = req.account.to_internal() if req.account else None

    if req.source is not None:
        # Never rewrite supplied search_url or fall back to public discovery on failure
        raw_candidates = await crawler_service.discover(
            search_url=req.source.search_url,
            query=req.query,
            account=internal_account,
            deadline=active_deadline,
        )
    else:
        raw_candidates = await public_discover(
            query=req.query,
            role=req.role,
            max_age_days=max_age_days,
            deadline=active_deadline,
        )

    candidates = [_normalize_candidate(c) for c in raw_candidates]
    ranked = await rank(
        candidates=candidates,
        query=req.query,
        role=req.role,
        max_age_days=max_age_days,
        deadline=active_deadline,
    )

    items = [SearchResultItem(**r) for r in ranked[:MAX_FIND_RESULTS]]
    response = FindResponse(results=items)
    while _json_byte_size(response) > MAX_FIND_RESPONSE_BYTES and response.results:
        response.results.pop()

    if _json_byte_size(response) > MAX_FIND_RESPONSE_BYTES:
        raise EngineError("internal", "Find response exceeds maximum byte limit.")
    return response


async def get_or_fetch_document(
    *,
    url: str,
    account: Account | None,
    deadline: float,
) -> Document:
    """Shared document retrieval helper for /inspect and /open with scope-isolated caching."""
    scope = make_access_scope(account)
    cached = await document_cache.get_document(scope, url)
    if cached is not None:
        return cached

    page = await crawler_service.fetch_page(
        url=url,
        account=account,
        deadline=deadline,
    )
    doc = await inspection_service.build_document(
        page=page,
        deadline=deadline,
    )

    doc_warnings = list(doc.get("warnings") or [])
    stale_warn = check_outdated_warning(page.get("date"))
    if stale_warn is not None and stale_warn not in doc_warnings:
        doc_warnings.append(stale_warn)
        doc = {**doc, "warnings": doc_warnings}

    # Never cache failed login pages
    if not any(w.get("code") == "login_required" for w in doc_warnings):
        await document_cache.set_document(scope, url, doc)
    return doc


async def run_inspect(
    req: InspectRequest,
    *,
    deadline: float | None = None,
) -> InspectResponse:
    """Orchestrate POST /inspect: fetch/build Document, run make_outline, enforce limits."""
    active_deadline = _make_deadline(deadline)
    internal_account: Account | None = req.account.to_internal() if req.account else None

    doc = await get_or_fetch_document(
        url=req.url,
        account=internal_account,
        deadline=active_deadline,
    )
    payload = await inspection_service.make_outline(
        document=doc,
        query=req.query,
        deadline=active_deadline,
    )

    response = InspectResponse.model_validate(payload)
    if len(response.outline) > MAX_OUTLINE_ENTRIES:
        response.outline = response.outline[:MAX_OUTLINE_ENTRIES]

    while _json_byte_size(response) > MAX_INSPECT_RESPONSE_BYTES and response.outline:
        response.outline.pop()

    if _json_byte_size(response) > MAX_INSPECT_RESPONSE_BYTES:
        raise EngineError("internal", "Inspect response exceeds maximum byte limit.")

    return response


async def run_open(
    req: OpenRequest,
    *,
    deadline: float | None = None,
) -> OpenResponse:
    """Orchestrate POST /open: fetch/build Document, run open_slice, enforce limits."""
    active_deadline = _make_deadline(deadline)
    internal_account: Account | None = req.account.to_internal() if req.account else None

    doc = await get_or_fetch_document(
        url=req.url,
        account=internal_account,
        deadline=active_deadline,
    )
    payload = await extraction_service.open_slice(
        document=doc,
        slice_id=req.slice_id,
        deadline=active_deadline,
    )

    response = OpenResponse.model_validate(payload)
    if _json_byte_size(response) > MAX_OPEN_RESPONSE_BYTES:
        raise EngineError("internal", "Open response exceeds maximum byte limit.")
    return response
