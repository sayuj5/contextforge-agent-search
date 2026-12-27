"""Compact, reproducible row selections for long tables with repeated headers."""

from __future__ import annotations

import re
from collections import Counter

from app.models.document import Document, Evidence
from app.services.relevance import has_live_instruction
from app.utils.text_processing import (
    estimate_tokens,
    make_slice_id,
    merge_warnings,
    query_terms,
    tokenize_for_search,
    truncate_at_boundary,
)

_PART = re.compile(r"tbl-(\d+)(?:_p\d+)?-[0-9a-f]+")
_VIEW = re.compile(r"rows/(\d{1,10})/(\d{1,6}(?:,\d{1,6}){0,7})/[0-9a-f]{16}")


def _table(document: Document, group: str):
    """Flatten one source table. Decline to combine different headers or notes."""
    rows = []
    header = notes = None
    for ev in document["slices"]:
        part = _PART.fullmatch(ev["slice_id"])
        if not part or part[1] != group:
            continue
        lines = ev["content"].splitlines()
        divider = next((i for i, line in enumerate(lines) if line.startswith("| ---")), None)
        if not divider:
            return None
        prefix = lines[: divider + 1]
        rest = lines[divider + 1 :]
        count = next((i for i, line in enumerate(rest) if not line.startswith("|")), len(rest))
        suffix = rest[count:]
        if header is not None and (header != prefix or notes != suffix):
            return None
        header, notes = prefix, suffix
        rows.extend((ev, row) for row in rest[:count])
    return (header, rows, notes) if rows else None


def _view(document: Document, group: str, table, selected: list[int]) -> Evidence:
    header, rows, notes = table
    picked = [rows[n] for n in selected]
    first = picked[0][0]
    text = "\n".join([*header, *(line for _, line in picked), *notes])
    indices = ",".join(map(str, selected))
    digest = make_slice_id(
        url=document["url"], locator=group, kind="table", heading_path=indices, content=text
    ).rsplit("-", 1)[-1]
    labels = []
    for _, line in picked:
        cells = [c.strip() for c in line.strip("|").split(" | ")]
        label = next((v for v in cells[:3] if sum(c.isalpha() for c in v) >= 2), cells[0])
        labels.append(truncate_at_boundary(label, 30))
    return {
        **first,
        "title": truncate_at_boundary(", ".join(labels), 90),
        "slice_id": f"rows/{group}/{indices}/{digest}",
        "content": text,
        "tokens": estimate_tokens(text),
        "warnings": merge_warnings(*(ev["warnings"] for ev, _ in picked)),
    }


def resolve_rows(document: Document, slice_id: str) -> Evidence | None:
    """Reconstruct solely from the current scoped document, never the last query."""
    match = _VIEW.fullmatch(slice_id)
    if not match:
        return None
    table = _table(document, match[1])
    indices = [int(n) for n in match[2].split(",")]
    if not table or indices != sorted(set(indices)) or indices[-1] >= len(table[1]):
        return None
    if any(has_live_instruction(table[1][i][0]) for i in indices):
        return None
    view = _view(document, match[1], table, indices)
    return view if view["slice_id"] == slice_id else None


def focused_rows(document: Document, first_id: str, query: str) -> Evidence | None:
    part = _PART.fullmatch(first_id)
    if not part or not query.strip():
        return None
    table = _table(document, part[1])
    if not table:
        return None
    headers, rows, _ = table
    terms = set(query_terms(query))
    context = set(tokenize_for_search(" ".join(headers)))
    normalized = " " + " ".join(tokenize_for_search(query)) + " "
    exact = []
    financial = any(line.startswith("| Item |") for line in headers)
    resource_table = any(re.match(r"\| (?:resource|feature|cpus?) \|", line, re.I) for line in headers)
    hits = []
    for ev, row in rows:
        if has_live_instruction(ev):
            hits.append(set())
            continue
        cells = row.strip("|").split(" | ")
        if financial:
            if not any(re.search(r"\d", value) for value in cells[1:]):
                hits.append(set())
                continue
            # A printed note reference can share the label column. Keep
            # the letter in the returned evidence, omit it only for matching.
            cells = [re.sub(r"\s+[A-Z]$", "", cells[0].strip())]
        elif resource_table:
            # Long quota descriptions often repeat the product name. They
            # should not cause a generic product query to select a single row.
            cells = cells[:1]
        else:
            cells = [c for c in cells[:3] if len(c) <= 100]
        labels = set(tokenize_for_search(" ".join(cells)))
        hits.append({t for t in terms & (labels - context) if len(t) >= 3 and not t.isdigit()})
        for cell in cells:
            label = tokenize_for_search(re.sub(r"\[[^\]]*\]", "", cell))
            if not label or not set(label) - context or not any(len(t) >= 3 for t in label):
                continue
            if financial and len(label) == 1 and label[0] in {"assets", "liabilities", "equity"}:
                continue
            if " " + " ".join(label) + " " in normalized:
                exact.append((len(hits) - 1, set(label)))
    frequency = Counter(t for hit in hits for t in hit)
    # Common category labels and repeated dates don't identify a requested row.
    relevant = [i for i, hit in enumerate(hits) if any(frequency[t] <= 2 for t in hit)]
    if exact:
        unique = [i for i, label in exact if not any(label < other for _, other in exact)]
        choices = sorted(set(unique))
        # Partial labels still matter in a comparison, e.g. an abbreviated
        # line item alongside a fully spelled out one.
        if financial and len(choices) == 1:
            extras = [i for i in relevant if len(hits[i]) >= 2 and not (hits[i] & hits[choices[0]])]
            choices = sorted(set(choices + extras))
        if 1 <= len(choices) <= 6:
            relevant = choices
    if not exact and relevant:
        # A partial label can be less specific, e.g. several amounts ending in "net".
        best = max(len(hits[i]) for i in relevant)
        relevant = [i for i in relevant if len(hits[i]) >= max(1, best - 1)]
    if not relevant and resource_table and len(rows) <= 8 and sum(len(line) for _, line in rows) <= 900:
        if not any(has_live_instruction(ev) for ev, _ in rows):
            return _view(document, part[1], table, list(range(len(rows))))
    if not 1 <= len(relevant) <= 6:
        return None
    return _view(document, part[1], table, relevant)
