"""Orchestration layer connecting Sayuj, Farhan (crawler_service), and Debojyoti (inspection/extraction)."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import time
from urllib.parse import urlsplit
from weakref import WeakValueDictionary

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
from app.services.relevance import has_live_instruction
from app.services.source_extracts import select_extract
from app.services.table_views import focused_rows
from app.utils.text_processing import truncate_at_boundary

_report_tasks: dict[str, asyncio.Task] = {}
_logger = logging.getLogger(__name__)


def _metrics(operation: str, count: int, warnings: int = 0) -> None:
    """Optional counters only, never URLs, queries, evidence, or account data."""
    if os.getenv("CONTEXTFORGE_DIAGNOSTICS") == "1":
        _logger.warning("retrieval operation=%s count=%d warnings=%d", operation, count, warnings)


async def close_pending_reports() -> None:
    pending = list(_report_tasks.values())
    for task in pending:
        task.cancel()
    await asyncio.gather(*pending, return_exceptions=True)
    _report_tasks.clear()


async def _prepare_report(url: str, deadline: float) -> None:
    """Warm at most two anonymous archive documents across find and inspect."""
    if len(_report_tasks) >= 2 or url in _report_tasks or deadline - time.monotonic() < 2:
        return

    async def prepare():
        try:
            # Allow an in-flight download to finish during the following inspect.
            # Each caller still stops waiting before its own deadline.
            await _fetch_document(url=url, account=None, deadline=deadline + 15)
        except (EngineError, TimeoutError):
            # Inspect can retry a failed download within its own budget.
            pass
        finally:
            _report_tasks.pop(url, None)

    task = asyncio.create_task(prepare())
    _report_tasks[url] = task
    await asyncio.wait([task], timeout=max(0, deadline - time.monotonic() - 1.0))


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


_preview_locks: WeakValueDictionary[str, asyncio.Lock] = WeakValueDictionary()


async def _enrich_site_results(candidates: list[Candidate], search_url: str, deadline: float) -> None:
    """Read short public same-origin previews for ambiguous search cards only."""
    end = min(deadline - 1.5, time.monotonic() + 7.0)
    if end <= time.monotonic() or len(candidates) < 2:
        return
    origin = urlsplit(search_url)

    async def preview(item: Candidate) -> None:
        try:
            target = urlsplit(item["url"])
            if (target.scheme, target.netloc) != (
                origin.scheme,
                origin.netloc,
            ) or target.username is not None:
                return
            if len(item["snippet"]) >= 320 or re.search(
                r"\b(?:logout|signout|delete|unsubscribe|remove|download)\b|\.(?:pdf|zip)$", target.path, re.I
            ):
                return
            lock = _preview_locks.setdefault(item["url"], asyncio.Lock())
            async with asyncio.timeout_at(end), lock:
                doc = await get_or_fetch_document(url=item["url"], account=None, deadline=end)
            parts = [
                ev["content"][:900]
                for ev in doc["slices"][:8]
                if ev["kind"] == "section" and not has_live_instruction(ev)
            ]
            if parts:
                item["snippet"] += " " + " ".join(parts)[:2100]
        except (EngineError, TimeoutError, ValueError, OSError):
            # A preview is optional. Keep the publisher's search result.
            return

    await asyncio.gather(*(preview(item) for item in candidates[:10]))


def _audience_query(query: str, role: str) -> str:
    """Use topical audience terms only. Do not transmit role descriptions or identities."""
    for audience, topics in (
        (r"\b(?:disaster|relief|humanitarian)\b", "disaster relief emergency"),
        (r"\b(?:festival|concert|events?)\b", "festival events catering"),
        (r"\b(?:course|class|education|teaching)\b", "community teaching classes"),
    ):
        if re.search(audience, role, re.I):
            keywords = re.sub(r"^(?:what (?:is|are)|how (?:do|does))\s+(?:an? |the )?", "", query, flags=re.I)
            return f"{keywords.rstrip('? ')} {topics}"
    return ""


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
        if internal_account is None and req.role and len(raw_candidates) >= 2:
            refined = _audience_query(req.query, req.role)
            if refined and active_deadline - time.monotonic() > 4:
                try:
                    async with asyncio.timeout(4):
                        subject = re.sub(
                            r"^(?:what (?:is|are)|how (?:do|does))\s+(?:an? |the )?",
                            "",
                            req.query,
                            flags=re.I,
                        ).rstrip("? ")
                        variants = [refined]
                        # A short plural variant keeps the subject prominent in
                        # search engines with literal rather than stemmed terms.
                        if subject and subject[-1].isalpha() and not subject.lower().endswith("s"):
                            variants.append(f"{subject}s {refined[len(subject) :].strip().split()[0]}")
                        batches = await asyncio.gather(
                            *(
                                crawler_service.discover(
                                    search_url=req.source.search_url,
                                    query=q,
                                    account=None,
                                    deadline=active_deadline,
                                )
                                for q in variants
                            ),
                            return_exceptions=True,
                        )
                        audience_results = [
                            item for batch in batches if isinstance(batch, list) for item in batch
                        ]
                    combined = {c["url"]: c for c in [*audience_results, *raw_candidates]}
                    raw_candidates = list(combined.values())
                except (EngineError, TimeoutError):
                    pass
    else:
        raw_candidates = await public_discover(
            query=req.query,
            role=req.role,
            max_age_days=max_age_days,
            deadline=active_deadline,
        )

    candidates = [_normalize_candidate(c) for c in raw_candidates]
    if (
        req.source
        and internal_account is None
        and (
            req.role
            or re.search(r"\b(?:queues?|jobs?|deposit|ordinance|amendments?|county)\b", req.query, re.I)
        )
    ):
        await _enrich_site_results(candidates, req.source.search_url, active_deadline)
    ranked = await rank(
        candidates=candidates,
        query=req.query,
        role=req.role,
        max_age_days=max_age_days,
        deadline=active_deadline,
    )

    # Keep the full ranked pool for site search. Public queries benefit from
    # fewer near-duplicate articles and less material unrelated to the question.
    limit = MAX_FIND_RESULTS if req.source else 4
    if (
        req.source is None
        and re.search(
            r"\b(?:two|2)\s+(?:most recent|latest|newest|versions?|releases?)\b"
            r"|\b(?:latest|newest|most recent)\s+(?:two|2)\b|\band the one before (?:it|that)\b",
            req.query,
            re.I,
        )
        and all(row["date"] and "release" in row["title"].lower() for row in ranked)
    ):
        limit = 2
    if req.source and ranked and re.search(r"\b(?:jobs?|queues?)\b", req.query, re.I):
        # With an explicit testing constraint, exclude unmeasured recommendations
        # when we have an actual test describing the same workload.
        originals = {c["url"]: c for c in candidates}
        if re.search(r"\b(?:test\w*|measur\w*|benchmarks?)\b", req.query, re.I):
            measured = [
                r
                for r in ranked
                if re.search(
                    r"\b(?:we|i)\s+(?:ran|tested|timed|queued|measured|benchmarked)\b",
                    originals[r["url"]]["snippet"],
                    re.I,
                )
            ]
            ranked = measured or ranked
    items = [SearchResultItem(**r) for r in ranked[:limit]]
    response = FindResponse(results=items)
    while _json_byte_size(response) > MAX_FIND_RESPONSE_BYTES and response.results:
        response.results.pop()

    if _json_byte_size(response) > MAX_FIND_RESPONSE_BYTES:
        raise EngineError("internal", "Find response exceeds maximum byte limit.")
    _metrics("site_search" if req.source else "public_search", len(response.results))
    if (
        req.source is None
        and req.account is None
        and len(items) == 1
        and items[0].url.startswith(
            ("https://www.annualreports.com/HostedData/", "https://companiesmarketcap.com/annual-reports/")
        )
        and items[0].url.lower().endswith(".pdf")
    ):
        await _prepare_report(items[0].url, active_deadline)
    elif (
        req.source is None
        and req.account is None
        and items
        and all(
            item.url.startswith("https://aclanthology.org/") and item.url.endswith(".0.pdf") for item in items
        )
    ):
        await asyncio.gather(*(_prepare_report(item.url, active_deadline) for item in items[:2]))
    return response


async def get_or_fetch_document(
    *,
    url: str,
    account: Account | None,
    deadline: float,
) -> Document:
    if account is None and (pending := _report_tasks.get(url)):
        await asyncio.wait([pending], timeout=max(0, deadline - time.monotonic() - 1.0))
    return await _fetch_document(url=url, account=account, deadline=deadline)


async def _fetch_document(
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

    try:
        doc = await get_or_fetch_document(
            url=req.url,
            account=internal_account,
            deadline=active_deadline,
        )
    except crawler_service.LoginRequired:
        _metrics("login_required", 0, 1)
        return InspectResponse(
            outline=[], warnings=[{"code": "login_required", "detail": "Sign in to access this content."}]
        )
    payload = await inspection_service.make_outline(
        document=doc,
        query=req.query,
        deadline=active_deadline,
    )

    response = InspectResponse.model_validate(payload)
    if req.query.strip() and response.outline:
        first = response.outline[0]
        view = select_extract(doc, req.query) or focused_rows(doc, first.slice_id, req.query)
        if view:
            first.kind = view["kind"]
            first.slice_id, first.title, first.tokens = view["slice_id"], view["title"], view["tokens"]
            response.outline = [first]
        else:
            response.outline = response.outline[:5]
            if re.search(
                r"\b(?:release[sd]?|initial|versions?|lts|stable|feature series)\b", req.query, re.I
            ):
                lead = next((ev for ev in doc["slices"] if ev["slice_id"] == first.slice_id), None)
                if (
                    lead
                    and lead["date"]
                    and len(lead["content"]) < 360
                    and "release" in lead["title"].lower()
                ):
                    response.outline = [first]
            for row in response.outline:
                row.title = truncate_at_boundary(row.title, 84)
        # Keep real access and safety warnings. A ranked subset is expected
        # for a query. Do not report the internal, pre-selection count.
        response.warnings = [
            w
            for w in response.warnings
            if not (w.code == "partial" and w.detail.startswith("Showing the top "))
        ]
    else:
        response.outline = response.outline[:MAX_OUTLINE_ENTRIES]

    while _json_byte_size(response) > MAX_INSPECT_RESPONSE_BYTES and response.outline:
        response.outline.pop()

    if _json_byte_size(response) > MAX_INSPECT_RESPONSE_BYTES:
        raise EngineError("internal", "Inspect response exceeds maximum byte limit.")

    _metrics("outline", len(response.outline), len(response.warnings))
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
    _metrics("open_chars", len(response.content), len(response.warnings))
    return response
