"""Exact slice retrieval for ContextForge (/open).

Looks up the exact saved `slice_id` inside a `Document` without any query,
fuzzy matching, or reliance on prior inspection order. Returns only the public
contract keys and enforces the 262,144-byte serialized UTF-8 ceiling.
"""

from __future__ import annotations

from app.models.document import Document, EngineError, Evidence, WarningItem
from app.services.source_extracts import select_extract
from app.services.table_views import resolve_rows
from app.utils.text_processing import (
    MAX_OPEN_BYTES,
    MAX_SLICE_ID_LEN,
    check_deadline,
    is_safe_public_text,
    merge_warnings,
    normalize_date_str,
    safe_serialized_bytes,
    truncate_utf8_bytes,
)


async def open_slice(*, document: Document, slice_id: str, deadline: float) -> dict:
    """Return the exact public /open payload for `slice_id` or raise EngineError('not_found', ...)."""
    check_deadline(deadline)

    if not isinstance(slice_id, str) or not (1 <= len(slice_id) <= MAX_SLICE_ID_LEN):
        raise EngineError("not_found", "Requested slice ID was not found.")

    target: Evidence | None = None
    for ev in document.get("slices") or []:
        check_deadline(deadline)
        if ev.get("slice_id") == slice_id:
            target = ev
            break

    if target is None and slice_id.startswith("sec-extract_"):
        view = select_extract(document, requested_id=slice_id)
        if view and view["slice_id"] == slice_id:
            target = view
    if target is None and slice_id.startswith("rows/"):
        target = resolve_rows(document, slice_id)
    if target is None:
        raise EngineError("not_found", "Requested slice ID was not found.")

    content = str(target.get("content") or "")
    if not is_safe_public_text(content):
        raise EngineError("unsupported", "Passage cannot be safely represented as text.")

    warnings = merge_warnings(
        list(document.get("warnings") or []),
        list(target.get("warnings") or []),
    )

    payload = {
        "slice_id": target["slice_id"],
        "kind": target["kind"],
        "content": content,
        "date": normalize_date_str(target.get("date")),
        "warnings": warnings,
    }

    if safe_serialized_bytes(payload) > MAX_OPEN_BYTES:
        trunc_warning: WarningItem = {
            "code": "partial",
            "detail": "Content truncated to fit response byte limit.",
        }
        warnings = merge_warnings(warnings, [trunc_warning])
        payload["warnings"] = warnings
        overhead = safe_serialized_bytes({**payload, "content": ""})
        # Conservative UTF-8 byte budget accounting for JSON escaping overhead.
        char_byte_budget = max(0, MAX_OPEN_BYTES - overhead - 128)
        payload["content"] = truncate_utf8_bytes(content, char_byte_budget)
        while payload["content"] and safe_serialized_bytes(payload) > MAX_OPEN_BYTES:
            next_limit = max(0, len(payload["content"].encode("utf-8")) - 256)
            payload["content"] = truncate_utf8_bytes(content, next_limit)

    return payload
