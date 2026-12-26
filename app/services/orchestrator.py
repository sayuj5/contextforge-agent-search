"""Orchestration layer coordinating discovery, ranking, caching, inspection, and limits."""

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
from app.crawler import discover, fetch_page
from app.inspector import build_document, make_outline, open_slice
from app.models import (
    Account,
    Document,
    EngineError,
    FindRequest,
    FindResponse,
    InspectRequest,
    InspectResponse,
    OpenRequest,
    OpenResponse,
    WarningItem,
)
from app.security import validate_url_async
from app.services.cache import document_cache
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


async def run_find(
    req: FindRequest,
    *,
    account: Account | None = None,
    deadline: float | None = None,
) -> FindResponse:
    """Orchestrate POST /find: validate, discover (supplied or public), rank, and cap."""
    active_deadline = _make_deadline(deadline)
    active_account = account or Account()
    max_age_days = req.freshness.max_age_days if req.freshness else None
    warnings: list[WarningItem] = []

    if req.source is not None:
        # Supplied source search URL: NEVER fall back to public search on failure
        safe_search_url = await validate_url_async(req.source.search_url)
        candidates = await discover(
            search_url=safe_search_url,
            query=req.query,
            account=active_account,
            deadline=active_deadline,
        )
    else:
        candidates = await public_discover(
            query=req.query,
            role=req.role,
            max_age_days=max_age_days,
            deadline=active_deadline,
        )

    ranked = await rank(
        candidates=candidates,
        query=req.query,
        role=req.role,
        max_age_days=max_age_days,
        deadline=active_deadline,
    )
    ranked = ranked[:MAX_FIND_RESULTS]

    if not ranked and candidates:
        warnings.append(
            WarningItem(
                code="filtered_by_freshness",
                message="All discovered candidates were filtered out by freshness constraints.",
                severity="info",
            )
        )

    response = FindResponse(results=ranked, warnings=warnings)
    while _json_byte_size(response) > MAX_FIND_RESPONSE_BYTES and response.results:
        response.results.pop()

    if _json_byte_size(response) > MAX_FIND_RESPONSE_BYTES:
        raise EngineError(
            code="response_too_large",
            message="Response exceeds maximum byte limit",
            status_code=500,
        )
    return response


async def get_or_fetch_document(
    *,
    url: str,
    account: Account,
    deadline: float,
) -> Document:
    """Shared document retrieval helper for /inspect and /open with account-isolated caching."""
    safe_url = await validate_url_async(url)
    cached = await document_cache.get_document(account.account_id, safe_url)
    if cached is not None:
        return cached

    page = await fetch_page(url=safe_url, account=account, deadline=deadline)
    doc = await build_document(page=page, deadline=deadline)

    stale_warn = check_outdated_warning(doc.date)
    if stale_warn is not None:
        doc.warnings.append(stale_warn)

    await document_cache.set_document(account.account_id, safe_url, doc)
    return doc


async def run_inspect(
    req: InspectRequest,
    *,
    account: Account | None = None,
    deadline: float | None = None,
) -> InspectResponse:
    """Orchestrate POST /inspect: fetch/cache document, build outline, enforce byte limit."""
    active_deadline = _make_deadline(deadline)
    active_account = account or Account()

    doc = await get_or_fetch_document(
        url=req.url,
        account=active_account,
        deadline=active_deadline,
    )
    outline = await make_outline(
        document=doc,
        query=req.query or "",
        deadline=active_deadline,
    )
    outline = outline[:MAX_OUTLINE_ENTRIES]

    response = InspectResponse(outline=outline, warnings=list(doc.warnings))
    while _json_byte_size(response) > MAX_INSPECT_RESPONSE_BYTES and response.outline:
        response.outline.pop()

    if _json_byte_size(response) > MAX_INSPECT_RESPONSE_BYTES:
        raise EngineError(
            code="response_too_large",
            message="Inspect response exceeds maximum byte limit",
            status_code=500,
        )

    return response


async def run_open(
    req: OpenRequest,
    *,
    account: Account | None = None,
    deadline: float | None = None,
) -> OpenResponse:
    """Orchestrate POST /open: fetch/cache document and extract exact slice independent of query."""
    active_deadline = _make_deadline(deadline)
    active_account = account or Account()

    doc = await get_or_fetch_document(
        url=req.url,
        account=active_account,
        deadline=active_deadline,
    )
    evidence = await open_slice(
        document=doc,
        slice_id=req.slice_id,
        deadline=active_deadline,
    )

    warnings = list(doc.warnings)
    content = evidence.content
    response = OpenResponse(
        slice_id=evidence.slice_id,
        kind=evidence.kind,
        content=content,
        date=evidence.date or doc.date,
        warnings=warnings,
    )

    if _json_byte_size(response) > MAX_OPEN_RESPONSE_BYTES:
        warnings.append(
            WarningItem(
                code="slice_truncated",
                message="Slice content exceeded 262,144-byte response limit and was truncated.",
                severity="warning",
            )
        )
        overhead = _json_byte_size(
            OpenResponse(
                slice_id=evidence.slice_id,
                kind=evidence.kind,
                content="",
                date=evidence.date or doc.date,
                warnings=warnings,
            )
        )
        budget = max(0, MAX_OPEN_RESPONSE_BYTES - overhead)
        encoded = content.encode("utf-8")[:budget]
        truncated_content = encoded.decode("utf-8", errors="ignore")
        response = OpenResponse(
            slice_id=evidence.slice_id,
            kind=evidence.kind,
            content=truncated_content,
            date=evidence.date or doc.date,
            warnings=warnings,
        )

    return response
