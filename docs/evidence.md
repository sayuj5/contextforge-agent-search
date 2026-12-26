# Evidence Extraction & Safety (`docs/evidence.md`)

Owned by **Member C (Debojyoti)** — `app/services/inspection_service.py`, `app/services/extraction_service.py`, `app/services/safety_service.py`, `app/utils/text_processing.py`.

## Pipeline Overview

1. **Input**: `Page` dict from Member A (`crawler_service.fetch_page`), containing requested `url`, `final_url`, `html`, `text`, `date`, `rendered`, and `warnings`. No network requests are made in Member C's modules.
2. **`build_document(*, page, deadline) -> Document`**:
   - Scans HTML comments and hidden elements (`display:none`, `visibility:hidden`, `hidden`, `opacity:0`, `font-size:0`, `color:transparent`, `aria-hidden="true"`, off-screen styles) for directive-like text before pruning. Matches add a concise `injection` warning to `Document["warnings"]` without echoing sensitive payloads.
   - Prefers `<main>`, then `<article>` (or lowest common ancestor when multiple articles form a thread), then `[role="main"]`, falling back to `<body>`.
   - Removes `<script>`, `<style>`, `<noscript>`, `<template>`, navigation menus, cookie banners, breadcrumbs, and site chrome while preserving article headers (author/date), article footnotes, callout/exception notes, and forum reply relationships.
   - Walks blocks in source order to prevent duplicate parent/child extracts:
     - **Sections**: split cleanly at heading boundaries (`h1`–`h6`), preserving paragraphs, lists (`ul`/`ol`/`dl` with labels and numbering), preformatted code (`pre`), and verbatim quotations (`blockquote`/`q`).
     - **Tables**: emitted as `kind="table"` with `<caption>`/`aria-label`, expanded `colspan`/`rowspan` merged header context, row headers, `tfoot` and adjacent footnotes/exceptions. Oversized tables split into row groups with repeated caption and column headers.
     - **Charts**: emitted as `kind="chart"` strictly from accessible labels (`aria-label`, `aria-describedby`, `alt`, `<figcaption>`, SVG `<title>`/`<desc>`/`<text>`, or accompanying `<table>`). Image-only/canvas-only charts carry a `partial` warning and never infer values from appearance.
   - Chunks oversized sections (`> 3,200` chars target) at coherent paragraph/line/sentence/word boundaries *before* assigning IDs.
3. **Deterministic Slice IDs**:
   - Format: `<prefix>-<source_order_locator>-<sha256_16hex>`.
   - SHA-256 input combines canonical URL (fragment stripped), `kind`, source-order locator, heading path, and NFC-normalized content.
   - Stable across processes (`PYTHONHASHSEED`-independent) and unaffected by query, rank, filtering, or presentation order.
   - Changed content produces a new ID so stale IDs fail cleanly with `EngineError("not_found", ...)`.
4. **`make_outline(*, document, query, deadline) -> dict`**:
   - Does not mutate `document`.
   - Ranks slices with a transparent, deterministic BM25-inspired lexical scorer (title weight, body/table-cell TF/IDF, morphological prefix match, exact quoted phrases/bigrams, entity/version/lot/date boosts, gentle kind alignment, source-order tie-break).
   - Returns **exact public keys only**: `{"outline": [{"slice_id", "kind", "title", "tokens"}], "warnings": [...]}` — zero `content` payloads.
   - Enforces `<= 200` items and `<= 65,536` serialized UTF-8 bytes (upper-bounded against ASCII-escaping serializers), trimming tail entries and emitting a `partial` warning if truncated.
5. **`open_slice(*, document, slice_id, deadline) -> dict`**:
   - Exact ID lookup with no query or fuzzy matching. Invalid, missing, or stale IDs raise `EngineError("not_found", ...)`.
   - Returns **exact public keys only**: `{"slice_id", "kind", "content", "date", "warnings"}`.
   - Combines deduplicated page-level warnings with the opened slice's own warnings (unrelated benign slices do not inherit another slice's quoted-example or chart warning).
   - Enforces `<= 262,144` serialized UTF-8 bytes with UTF-8 codepoint-safe truncation and a `partial` warning if needed.

## Token Estimator & Limitations

`estimate_tokens(text)` in `app/utils/text_processing.py` is a fast, dependency-free heuristic:
- Counts CJK/Hangul/Kana characters individually,
- Splits alphanumeric words/identifiers (`max(1, ceil(len/4))`),
- Counts punctuation/symbol runs conservatively (`max(1, ceil(len/2))`),
- Returns `0` for empty/whitespace-only text.

Limitations: not a model tokenizer (no `tiktoken`/model download required). Expect roughly ±20–30% variance on English prose and wider drift on dense code, symbol-heavy tables, or rare scripts. **Byte limits always use `serialized_bytes` / `safe_serialized_bytes`, never `estimate_tokens`.**

## Safety Model & Limitations

`safety_service.py` treats all page content as untrusted data and distinguishes:
- **Hidden directives** (HTML comments or CSS/attribute-hidden elements matching agent-override patterns),
- **Live unquoted directives** targeting an agent/model,
- **Quoted / example directives** (inside `<blockquote>` or framed by reporting context such as "quoted verbatim", "researchers observed", or "example attack").

Legitimate quoted text is preserved verbatim with a contextual warning rather than deleted. Detection is heuristic and cannot guarantee catching every adversarial phrasing or eliminating all false positives on security documentation.

## Error Codes Raised by Member C

- `EngineError("not_found", ...)` — missing, empty, oversized, or stale `slice_id` in `open_slice`.
- `EngineError("unsupported", ...)` — passage contains unsafe binary/control data (e.g., NUL bytes) that cannot be safely represented as text.
- `EngineError("internal", ...)` — monotonic `deadline` exceeded.
