"""Member C interface implementation: document construction, outline, and slice extraction."""

from __future__ import annotations

import hashlib
import re
import time

from bs4 import BeautifulSoup, Tag

from app.config import MAX_OUTLINE_ENTRIES
from app.models import Document, EngineError, Evidence, OutlineEntry, Page, SliceKind, WarningItem
from app.security import isolate_untrusted_text

_TOKEN_RE = re.compile(r"\S+")


def _check_deadline(deadline: float | None) -> None:
    if deadline is not None and time.monotonic() > deadline:
        raise EngineError(
            code="deadline_exceeded",
            message="Document inspection deadline exceeded",
            status_code=504,
        )


def _estimate_tokens(text: str) -> int:
    if not text:
        return 0
    return max(1, int(len(_TOKEN_RE.findall(text)) * 1.3))


def _stable_slice_id(url: str, kind: SliceKind, index: int, title: str) -> str:
    prefix = {"section": "sec", "table": "tbl", "chart": "cht"}[kind]
    raw = f"{url}|{kind}|{index}|{title.strip().lower()}".encode()
    digest = hashlib.sha256(raw).hexdigest()[:12]
    return f"{prefix}_{digest}"


def _extract_table_markdown(table: Tag) -> str:
    rows: list[str] = []
    for tr in table.find_all("tr"):
        cells = [" ".join(cell.get_text(" ", strip=True).split()) for cell in tr.find_all(["th", "td"])]
        if any(cells):
            rows.append(" | ".join(cells))
    return "\n".join(rows)


async def build_document(*, page: Page, deadline: float | None = None) -> Document:
    """Build a structured Document with stable slices and prompt-injection isolation.

    Matches Member C shared interface contract:
        build_document(*, page, deadline)
    """
    _check_deadline(deadline)

    warnings = list(page.warnings)
    soup = BeautifulSoup(page.html or page.text, "lxml")

    for hidden in soup.select("script, style, noscript, template, [hidden], [aria-hidden='true']"):
        hidden.decompose()

    slices: list[Evidence] = []
    injection_found = False

    # 1. Extract tables
    for idx, table in enumerate(soup.find_all("table")):
        raw_table = _extract_table_markdown(table)
        if not raw_table:
            continue
        clean_table, injected = isolate_untrusted_text(raw_table)
        injection_found = injection_found or injected
        caption = table.find("caption")
        title = " ".join(caption.get_text(" ", strip=True).split()) if caption else f"Table {idx + 1}"
        slice_id = _stable_slice_id(page.url, "table", idx, title)
        slices.append(
            Evidence(
                slice_id=slice_id,
                kind="table",
                title=title[:160],
                content=clean_table,
                tokens=_estimate_tokens(clean_table),
                date=page.date,
            )
        )

    # 2. Extract charts (canvas, svg with title/aria-label, or figure with chart class)
    chart_idx = 0
    for el in soup.find_all(["canvas", "svg", "figure"]):
        classes = " ".join(el.get("class", [])).lower()
        aria_label = str(el.get("aria-label", "")).strip()
        is_chart = (
            el.name == "canvas"
            or "chart" in classes
            or "graph" in classes
            or "chart" in aria_label.lower()
            or "graph" in aria_label.lower()
        )
        if not is_chart:
            continue
        desc = aria_label or " ".join(el.get_text(" ", strip=True).split()) or f"Chart {chart_idx + 1}"
        clean_desc, injected = isolate_untrusted_text(desc)
        injection_found = injection_found or injected
        title = clean_desc[:120]
        slice_id = _stable_slice_id(page.url, "chart", chart_idx, title)
        slices.append(
            Evidence(
                slice_id=slice_id,
                kind="chart",
                title=title,
                content=clean_desc,
                tokens=_estimate_tokens(clean_desc),
                date=page.date,
            )
        )
        chart_idx += 1

    # 3. Extract heading-delimited sections
    headings = soup.find_all(["h1", "h2", "h3", "h4"])
    if headings:
        for idx, heading in enumerate(headings):
            sec_title = " ".join(heading.get_text(" ", strip=True).split()) or f"Section {idx + 1}"
            parts: list[str] = []
            for sib in heading.next_siblings:
                if isinstance(sib, Tag):
                    if sib.name in {"h1", "h2", "h3", "h4"}:
                        break
                    if sib.name == "table":
                        continue
                    txt = " ".join(sib.get_text(" ", strip=True).split())
                    if txt:
                        parts.append(txt)
            body = "\n".join(parts).strip() or sec_title
            clean_body, injected = isolate_untrusted_text(body)
            injection_found = injection_found or injected
            clean_title, title_inj = isolate_untrusted_text(sec_title)
            injection_found = injection_found or title_inj
            slice_id = _stable_slice_id(page.url, "section", idx, clean_title)
            slices.append(
                Evidence(
                    slice_id=slice_id,
                    kind="section",
                    title=clean_title[:160],
                    content=clean_body,
                    tokens=_estimate_tokens(clean_body),
                    date=page.date,
                )
            )
    else:
        fallback_text = " ".join(soup.get_text(" ", strip=True).split()) or page.text
        if fallback_text:
            clean_body, injected = isolate_untrusted_text(fallback_text)
            injection_found = injection_found or injected
            title = page.title or "Main Content"
            slice_id = _stable_slice_id(page.url, "section", 0, title)
            slices.append(
                Evidence(
                    slice_id=slice_id,
                    kind="section",
                    title=title[:160],
                    content=clean_body,
                    tokens=_estimate_tokens(clean_body),
                    date=page.date,
                )
            )

    if injection_found:
        warnings.append(
            WarningItem(
                code="prompt_injection_detected",
                message="Untrusted instruction-like content was detected and neutralized.",
                severity="warning",
            )
        )

    content_hash = hashlib.sha256((page.html or page.text).encode("utf-8", errors="replace")).hexdigest()
    return Document(
        url=page.url,
        final_url=page.final_url,
        title=page.title,
        date=page.date,
        account_id=page.account_id,
        slices=slices,
        warnings=warnings,
        content_hash=content_hash,
    )


async def make_outline(
    *,
    document: Document,
    query: str = "",
    deadline: float | None = None,
) -> list[OutlineEntry]:
    """Generate a navigable outline of document slices, optionally prioritizing query matches.

    Matches Member C shared interface contract:
        make_outline(*, document, query, deadline)
    """
    _check_deadline(deadline)
    q_tokens = set(re.findall(r"[a-z0-9]+", (query or "").lower()))

    def _relevance(ev: Evidence) -> tuple[int, int]:
        if not q_tokens:
            return (0, 0)
        hay = set(re.findall(r"[a-z0-9]+", f"{ev.title} {ev.content[:400]}".lower()))
        return (-len(q_tokens & hay), 0)

    ordered = sorted(document.slices, key=_relevance) if q_tokens else document.slices
    return [
        OutlineEntry(
            slice_id=ev.slice_id,
            kind=ev.kind,
            title=ev.title,
            tokens=ev.tokens,
        )
        for ev in ordered[:MAX_OUTLINE_ENTRIES]
    ]


async def open_slice(
    *,
    document: Document,
    slice_id: str,
    deadline: float | None = None,
) -> Evidence:
    """Retrieve the exact Evidence slice by slice_id, independent of query.

    Matches Member C shared interface contract:
        open_slice(*, document, slice_id, deadline)
    """
    _check_deadline(deadline)
    for ev in document.slices:
        if ev.slice_id == slice_id:
            return ev
    raise EngineError(
        code="slice_not_found",
        message=f"Slice '{slice_id}' not found in document '{document.url}'",
        status_code=404,
    )
