"""Document construction and query-ranked outlining for ContextForge.

Converts a crawled `Page` into a deterministic, reusable `Document` without
making any network requests. All IDs are source-order anchored and SHA-256
fingerprinted so they remain stable across processes and independent of query
or presentation order.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any, Literal

from bs4 import BeautifulSoup, Comment, NavigableString, Tag

from app.models.document import Document, EngineError, Evidence, Page, WarningItem
from app.services.relevance import refine_score
from app.services.safety_service import (
    assess_slice_safety,
    extract_hidden_text_directives,
    is_hidden_element,
)
from app.utils.text_processing import (
    DEFAULT_SLICE_CHARS,
    MAX_INSPECT_BYTES,
    MAX_OUTLINE_ITEMS,
    MAX_SLICE_CHARS,
    MAX_TABLE_SLICE_CHARS,
    MAX_TITLE_LEN,
    check_deadline,
    clean_single_line,
    collapse_inline_ws,
    estimate_tokens,
    extract_entities,
    extract_iso_date,
    extract_query_phrases,
    is_safe_public_text,
    make_slice_id,
    merge_warnings,
    normalize_date_str,
    normalize_text,
    pick_evidence_date,
    query_terms,
    safe_serialized_bytes,
    sanitize_warning,
    tokenize_for_search,
    truncate_at_boundary,
)

Kind = Literal["section", "table", "chart"]

_DROP_ALWAYS = frozenset({"script", "style", "noscript", "template", "iframe", "object", "embed"})
_BOILERPLATE_TAGS = frozenset({"nav", "menu", "menuitem"})
_BOILERPLATE_ROLES = frozenset(
    {"navigation", "banner", "menu", "menubar", "toolbar", "search", "dialog", "alertdialog"}
)
_BOILERPLATE_TOKENS = (
    "cookie-banner",
    "cookie-consent",
    "breadcrumb",
    "site-nav",
    "main-nav",
    "top-nav",
    "sidebar-nav",
    "sidebar-menu",
    "share-buttons",
    "social-share",
    "skip-link",
    "skip-to-content",
    "advertisement",
    "ad-banner",
)

_HEADING_TAGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_BLOCK_WRAPPERS = frozenset(
    {"main", "article", "section", "div", "body", "html", "form", "fieldset", "details", "dd", "li"}
)
_POST_CLASS_HINTS = ("post", "reply", "comment", "forum-post", "thread-post", "message-body", "answer")
_CALLOUT_CLASS_HINTS = ("note", "callout", "warning", "alert", "notice", "disclaimer", "exception", "footnote")
_FOOTNOTE_START_RE = re.compile(
    r"^(?:note|notes|footnote|footnotes|exception|exceptions|condition|conditions|"
    r"effective|disclaimer|source|caveat|important|warning|\*|†|‡|\[\d+\])(?:\s|:|\.)?",
    re.IGNORECASE,
)
_CHART_HINT_RE = re.compile(
    r"\b(?:chart|graph|plot|histogram|diagram|bar\s+chart|line\s+chart|pie\s+chart|"
    r"scatter|heatmap|sparkline|figure\s+\d+|fig\.\s*\d+)\b",
    re.IGNORECASE,
)
_TABLE_QUERY_RE = re.compile(
    r"\b(?:table|price|pricing|cost|fee|schedule|departure|timetable|lot|range|limit|"
    r"quota|compare|comparison|version|spec|matrix|rate|metric|benchmark|population|medals?|standings|totals?|balance|revenue|registry)\b",
    re.IGNORECASE,
)
_CHART_QUERY_RE = re.compile(
    r"\b(?:chart|graph|plot|figure|trend|visual|diagram)\b",
    re.IGNORECASE,
)


@dataclass
class _DraftSlice:
    locator: str
    kind: Kind
    heading_path: tuple[str, ...]
    title: str
    content: str
    explicit_date: str | None = None
    is_quoted_context: bool = False
    extra_warnings: list[WarningItem] = field(default_factory=list)


def _make_soup(html: str) -> BeautifulSoup:
    try:
        return BeautifulSoup(html, "lxml")
    except Exception:
        return BeautifulSoup(html, "html.parser")


def _class_str(tag: Tag) -> str:
    cls = tag.get("class")
    if isinstance(cls, list):
        return " ".join(str(c).lower() for c in cls)
    if isinstance(cls, str):
        return cls.lower()
    return ""


def _attr_id(tag: Tag) -> str:
    val = tag.get("id")
    return val.lower() if isinstance(val, str) else ""


def _is_boilerplate_tag(tag: Tag, *, inside_content: bool = False) -> bool:
    name = tag.name or ""
    if name in _BOILERPLATE_TAGS:
        return True
    role = (tag.get("role") or "").strip().lower() if isinstance(tag.get("role"), str) else ""
    if role in _BOILERPLATE_ROLES:
        return True
    cls_id = f"{_class_str(tag)} {_attr_id(tag)}"
    if any(tok in cls_id for tok in _BOILERPLATE_TOKENS):
        return True
    if name == "header":
        # Keep headers inside articles/posts/sections (they carry author, title, date).
        if inside_content and (tag.find_parent("article") or _is_post_container(tag.parent)):
            return False
        if tag.find("h1") and len(tag.find_all("a")) <= 3:
            return False
        if tag.find("nav") or len(tag.find_all("a")) >= 4:
            return True
    if name == "footer":
        # Keep footnotes/conditions/dates inside article/main/table/figure.
        text = clean_single_line(tag.get_text(" ", strip=True))
        if inside_content and (tag.find_parent("article") or _FOOTNOTE_START_RE.match(text)):
            return False
        if len(tag.find_all("a")) >= 4 or any(
            kw in text.lower() for kw in ("copyright", "privacy policy", "terms of service", "all rights reserved")
        ):
            return True
    if name == "aside":
        # Keep callouts/notes/warnings; drop sidebar/ad/menu asides.
        if any(hint in cls_id for hint in _CALLOUT_CLASS_HINTS):
            return False
        if role == "note":
            return False
        if tag.find("nav") or len(tag.find_all("a")) >= 4 or "sidebar" in cls_id or "menu" in cls_id:
            return True
    return False


def _is_post_container(node: Any) -> bool:
    if not isinstance(node, Tag):
        return False
    if node.name == "article":
        return True
    if node.has_attr("data-post-id") or node.has_attr("data-comment-id") or node.has_attr("data-reply-to"):
        return True
    cls = _class_str(node).split()
    return any(tok in _POST_CLASS_HINTS for tok in cls)


def _select_content_root(soup: BeautifulSoup) -> Tag:
    """Prefer <main>, then <article>(s), then role=main, with a sensible fallback."""
    primary = soup.select_one(".devsite-article-body, article.docs-content, #main-col-body")
    if primary and primary.find(["p", "table", "h1", "h2"]):
        return primary
    main_tag = soup.find("main")
    if isinstance(main_tag, Tag):
        if clean_single_line(main_tag.get_text(" ", strip=True)) or main_tag.find(["table", "figure", "pre"]):
            return main_tag

    articles = [a for a in soup.find_all("article") if isinstance(a, Tag)]
    if len(articles) == 1:
        return articles[0]
    if len(articles) > 1:
        # Use the lowest common ancestor when multiple articles exist (e.g., forum thread).
        ancestors = list(articles[0].parents)
        for anc in ancestors:
            if isinstance(anc, Tag) and anc.name not in ("[document]",) and all(anc in a.parents for a in articles):
                return anc

    role_main = soup.find(attrs={"role": "main"})
    if isinstance(role_main, Tag) and clean_single_line(role_main.get_text(" ", strip=True)):
        return role_main

    # Fallback: prefer body, or the root soup.
    if isinstance(soup.body, Tag):
        return soup.body
    return soup


def _extract_doc_title(soup: BeautifulSoup, root: Tag) -> str:
    h1 = root.find("h1")
    if isinstance(h1, Tag):
        t = clean_single_line(h1.get_text(" ", strip=True))
        if t:
            return truncate_at_boundary(t, MAX_TITLE_LEN)
    if soup.title and soup.title.string:
        t = clean_single_line(soup.title.string)
        if t:
            return truncate_at_boundary(t, MAX_TITLE_LEN)
    return ""


def _release_dateline(content: str) -> str | None:
    """Accept dates tied to a versioned release heading or its byline only."""
    heading, _, body = content.partition("\n")
    if len(heading) > 150 or not re.search(r"\b\d+\.\d+", heading):
        return None
    if not re.search(r"\brelease(?:d| notes)?\b", heading, re.I):
        return None
    if published := extract_iso_date(heading):
        return published
    # Short author/date lines occur above the first paragraph. Never
    # promote a date from a compatibility list or an example in the body.
    for line in body.strip().splitlines()[:3]:
        if not line.strip():
            break
        if len(line) > 125:
            break
        if re.match(r"^(?:posted by\b|published\b|on\b|\d|[a-z]{3,9}\s+\d|.+,\s+on behalf of\b)", line, re.I):
            if published := extract_iso_date(line):
                return published
        elif len(line) > 70 or line.endswith("."):
            break
    return None


def _extract_page_meta_date(soup: BeautifulSoup) -> str | None:
    meta_names = (
        ("property", "article:published_time"),
        ("property", "article:modified_time"),
        ("name", "pubdate"),
        ("name", "publish-date"),
        ("name", "published"),
        ("name", "date"),
        ("name", "dc.date"),
        ("itemprop", "datePublished"),
    )
    for attr, val in meta_names:
        tag = soup.find("meta", attrs={attr: val})
        if isinstance(tag, Tag) and isinstance(tag.get("content"), str):
            iso = normalize_date_str(tag["content"])
            if iso:
                return iso
    return None


def _extract_time_attr(tag: Tag) -> str | None:
    t = tag.find("time")
    if isinstance(t, Tag):
        dt = t.get("datetime")
        if isinstance(dt, str):
            iso = normalize_date_str(dt)
            if iso:
                return iso
        iso = normalize_date_str(t.get_text(" ", strip=True))
        if iso:
            return iso
    return None


def _extract_inline_text(node: Tag | NavigableString) -> str:
    """Extract inline wording faithfully while preserving code, negation, units, and breaks."""
    parts: list[str] = []

    def walk(cur: Any) -> None:
        if isinstance(cur, Comment):
            return
        if isinstance(cur, NavigableString):
            parts.append(str(cur))
            return
        if not isinstance(cur, Tag):
            return
        name = cur.name or ""
        if name in _DROP_ALWAYS or is_hidden_element(cur):
            return
        if name == "a" and set(_class_str(cur).split()) & {"page-label","pilcrow","footnotemark","headerlink"}:
            return
        if name == "abbr" and cur.find_parent("th") and cur.get("title"):
            label = cur.get_text(strip=True)
            expanded = clean_single_line(str(cur["title"]))
            if label and 0 < len(expanded) < 45 and label != expanded:
                parts.append(f"{label} ({expanded})")
                return
        if name == "br":
            parts.append("\n")
            return
        if name == "img":
            alt = cur.get("alt")
            if isinstance(alt, str) and alt.strip():
                parts.append(f" {alt.strip()} ")
            return
        if name == "q":
            inner = clean_single_line("".join(cur.get_text(" ", strip=False)))
            if inner:
                parts.append(f'"{inner}"')
            return
        if name == "sup":
            inner = clean_single_line(cur.get_text("", strip=True))
            if inner:
                if inner.startswith("[") and inner.endswith("]"):
                    parts.append(inner)
                else:
                    parts.append(f"[{inner}]")
            return
        for child in cur.children:
            walk(child)

    walk(node)
    return collapse_inline_ws("".join(parts))


def _format_list(tag: Tag, depth: int = 0) -> str:
    lines: list[str] = []
    indent = "  " * depth
    if tag.name == "dl":
        term = ""
        for child in tag.children:
            if not isinstance(child, Tag):
                continue
            if child.name == "dt":
                term = _extract_inline_text(child)
            elif child.name == "dd":
                defn = _extract_inline_text(child)
                if term and defn:
                    lines.append(f"{indent}{term}: {defn}")
                elif defn:
                    lines.append(f"{indent}{defn}")
                term = ""
        if term:
            lines.append(f"{indent}{term}")
        return "\n".join(lines)

    ordered = tag.name == "ol"
    try:
        start_num = int(tag.get("start", 1)) if ordered else 1
    except (TypeError, ValueError):
        start_num = 1
    idx = start_num
    for child in tag.children:
        if not isinstance(child, Tag) or child.name != "li":
            continue
        nested_lists: list[str] = []
        item_parts: list[str] = []
        for sub in child.children:
            if isinstance(sub, Tag) and sub.name in ("ul", "ol", "dl"):
                nested = _format_list(sub, depth + 1)
                if nested:
                    nested_lists.append(nested)
            else:
                txt = _extract_inline_text(sub) if isinstance(sub, (Tag, NavigableString)) else ""
                if txt:
                    item_parts.append(txt)
        body = " ".join(p for p in item_parts if p).strip()
        marker = f"{idx}." if ordered else "-"
        if body:
            lines.append(f"{indent}{marker} {body}")
        for nested in nested_lists:
            lines.append(nested)
        if ordered:
            idx += 1
    return "\n".join(lines)


def _expand_table_grid(rows: list[Tag]) -> list[list[tuple[str, bool]]]:
    """Expand colspan/rowspan into a rectangular grid of (cell_text, is_header)."""
    grid: list[list[tuple[str, bool]]] = []
    # Map (row_idx, col_idx) -> (text, is_header) carried over from spans.
    occupied: dict[tuple[int, int], tuple[str, bool]] = {}

    for r_idx, tr in enumerate(rows):
        cells = [c for c in tr.find_all(["th", "td"], recursive=False)]
        if not cells:
            continue
        row_out: list[tuple[str, bool]] = []
        c_idx = 0
        for cell in cells:
            while (r_idx, c_idx) in occupied:
                row_out.append(occupied.pop((r_idx, c_idx)))
                c_idx += 1
            text = clean_single_line(_extract_inline_text(cell))
            is_hdr = cell.name == "th"
            try:
                colspan = max(1, min(int(cell.get("colspan", 1)), 64))
            except (TypeError, ValueError):
                colspan = 1
            try:
                rowspan = max(1, min(int(cell.get("rowspan", 1)), 64))
            except (TypeError, ValueError):
                rowspan = 1
            for dr in range(rowspan):
                for dc in range(colspan):
                    if dr == 0:
                        row_out.append((text, is_hdr))
                    else:
                        occupied[(r_idx + dr, c_idx + dc)] = (text, is_hdr)
            c_idx += colspan
        # Drain any trailing rowspanned cells for this row.
        while (r_idx, c_idx) in occupied:
            row_out.append(occupied.pop((r_idx, c_idx)))
            c_idx += 1
        grid.append(row_out)
    # Normalize width across rows.
    max_cols = max((len(r) for r in grid), default=0)
    for r in grid:
        if len(r) < max_cols:
            r.extend([("", False)] * (max_cols - len(r)))
    return grid


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").strip()


def _table_to_chunks(
    table: Tag,
    *,
    heading_path: tuple[str, ...],
    base_locator: str,
    neighbor_note: str = "",
) -> list[_DraftSlice]:
    """Convert an HTML table into one or more header-preserving table slices."""
    caption_tag = table.find("caption", recursive=False)
    caption = clean_single_line(caption_tag.get_text(" ", strip=True)) if isinstance(caption_tag, Tag) else ""
    if not caption and isinstance(table.get("aria-label"), str):
        caption = clean_single_line(table["aria-label"])

    thead_rows: list[Tag] = []
    tbody_rows: list[Tag] = []
    tfoot_rows: list[Tag] = []
    for child in table.children:
        if not isinstance(child, Tag):
            continue
        if child.name == "thead":
            thead_rows.extend(r for r in child.find_all("tr", recursive=False))
        elif child.name == "tbody":
            tbody_rows.extend(r for r in child.find_all("tr", recursive=False))
        elif child.name == "tfoot":
            tfoot_rows.extend(r for r in child.find_all("tr", recursive=False))
        elif child.name == "tr":
            tbody_rows.append(child)

    all_rows = thead_rows + tbody_rows
    if not all_rows:
        return []

    grid = _expand_table_grid(all_rows)
    if not grid or max((len(r) for r in grid), default=0) == 0:
        return []

    header_row_count = len(thead_rows)
    if header_row_count == 0:
        # Detect leading header rows consisting exclusively of <th> cells.
        for row in grid:
            if any(txt for txt, _ in row) and all((is_h or not txt) for txt, is_h in row):
                header_row_count += 1
            else:
                break
        if header_row_count == len(grid):
            header_row_count = max(0, len(grid) - 1)

    # Some published statements use ordinary cells for a row of period labels.
    if not header_row_count and len(grid) > 1:
        periods = sum(bool(re.fullmatch(r"(?:FY\s*)?(?:19|20)\d{2}", v.strip(), re.I)) for v, _ in grid[0])
        if periods >= 2:
            header_row_count = 1
    header_grid = grid[:header_row_count]
    data_grid = grid[header_row_count:]
    col_count = len(grid[0])

    # Merge multi-row headers into single readable column headers (preserving group context).
    col_headers: list[str] = []
    for c in range(col_count):
        parts: list[str] = []
        for h_row in header_grid:
            val = h_row[c][0].strip()
            if val and (not parts or parts[-1].lower() != val.lower()):
                parts.append(val)
        col_headers.append(" / ".join(parts) if parts else f"Col {c + 1}")

    footer_notes: list[str] = []
    for tr in tfoot_rows:
        txt = clean_single_line(_extract_inline_text(tr))
        if txt:
            footer_notes.append(txt)
    if neighbor_note:
        footer_notes.append(neighbor_note)
    footer_block = "\n".join(f"Note: {n}" for n in footer_notes)

    header_lines: list[str] = []
    if caption:
        header_lines.append(f"Table: {caption}")
    if header_grid:
        header_lines.append("| " + " | ".join(_escape_cell(h) for h in col_headers) + " |")
        header_lines.append("| " + " | ".join("---" for _ in col_headers) + " |")

    def _format_row(row: list[tuple[str, bool]]) -> str:
        return "| " + " | ".join(_escape_cell(txt) for txt, _ in row) + " |"

    formatted_data_rows = [_format_row(r) for r in data_grid if any(txt.strip() for txt, _ in r)]
    if not formatted_data_rows and not header_grid and not caption:
        return []

    prefix_text = "\n".join(header_lines)
    base_title = caption or (heading_path[-1] if heading_path else "Table")
    if caption and heading_path and heading_path[-1].lower() not in caption.lower():
        base_title = f"{heading_path[-1]} — {caption}"
    base_title = truncate_at_boundary(base_title, MAX_TITLE_LEN - 14)

    # Split large tables into coherent row groups with repeated headers.
    chunks: list[list[str]] = []
    # Wide tables need fewer rows to keep repeated context affordable.
    rows_per_group = 3 if col_count >= 5 and len(formatted_data_rows) > 10 else 6
    current_rows: list[str] = []
    current_len = 0
    reserve_footer = len(footer_block) + 2 if footer_block else 0
    row_budget = max(320, MAX_TABLE_SLICE_CHARS - len(prefix_text) - reserve_footer)

    if not formatted_data_rows:
        chunks.append([])
    else:
        for r_line in formatted_data_rows:
            if current_rows and (len(current_rows) >= rows_per_group or current_len + len(r_line) + 1 > row_budget):
                chunks.append(current_rows)
                current_rows = [r_line]
                current_len = len(r_line)
            else:
                current_rows.append(r_line)
                current_len += len(r_line) + 1
        if current_rows:
            chunks.append(current_rows)

    explicit_date = _extract_time_attr(table)
    out: list[_DraftSlice] = []
    total = len(chunks)
    for idx, row_group in enumerate(chunks, start=1):
        lines = list(header_lines)
        lines.extend(row_group)
        if footer_block:
            lines.append(footer_block)
        content = "\n".join(line for line in lines if line).strip()
        if not content:
            continue
        locator = f"{base_locator}_p{idx:02d}" if total > 1 else base_locator
        title = base_title
        if total > 1:
            # Label the actual rows, even for ranked tables whose first cell is a number.
            labels = []
            for line in row_group:
                cells = [cell.strip() for cell in line.strip("|").split(" | ") if cell.strip()]
                if cells:
                    label = cells[0]
                    if len(cells) > 1 and not any(c.isalpha() for c in label):
                        label += " " + next((v for v in cells[1:4] if sum(c.isalpha() for c in v) > 1), cells[1])
                    labels.append(truncate_at_boundary(label, 27))
            title = f"{truncate_at_boundary(base_title, 55)} ({idx}/{total}) " + ", ".join(labels)
        out.append(
            _DraftSlice(
                locator=locator,
                kind="table",
                heading_path=heading_path,
                title=truncate_at_boundary(title, MAX_TITLE_LEN),
                content=content,
                explicit_date=explicit_date,
                is_quoted_context=False,
            )
        )
    return out


def _is_chart_figure(fig: Tag) -> bool:
    """Detect chart/graph figures without guessing visual content."""
    if fig.find("canvas"):
        return True
    if fig.find("svg"):
        return True
    figcaption = fig.find("figcaption")
    cap_text = clean_single_line(figcaption.get_text(" ", strip=True)) if isinstance(figcaption, Tag) else ""
    aria = clean_single_line(fig.get("aria-label") or "") if isinstance(fig.get("aria-label"), str) else ""
    cls = _class_str(fig)
    if any(tok in cls for tok in ("chart", "graph", "plot", "figure-chart")):
        return True
    if _CHART_HINT_RE.search(cap_text) or _CHART_HINT_RE.search(aria):
        return True
    img = fig.find("img")
    if isinstance(img, Tag):
        alt = clean_single_line(img.get("alt") or "") if isinstance(img.get("alt"), str) else ""
        if _CHART_HINT_RE.search(alt) or _CHART_HINT_RE.search(_class_str(img)):
            return True
    return False


def _extract_chart_slice(
    fig: Tag,
    *,
    soup: BeautifulSoup,
    heading_path: tuple[str, ...],
    locator: str,
) -> _DraftSlice | None:
    """Represent a chart strictly from accessible labels, text, or accompanying data."""
    parts: list[str] = []
    warnings: list[WarningItem] = []

    figcaption = fig.find("figcaption")
    caption = clean_single_line(figcaption.get_text(" ", strip=True)) if isinstance(figcaption, Tag) else ""
    if caption:
        parts.append(f"Chart: {caption}")

    # Collect aria-label and aria-describedby text.
    label_candidates: list[str] = []
    for node in [fig, *fig.find_all(["canvas", "svg", "img", "div"], attrs={"aria-label": True})]:
        if isinstance(node, Tag) and isinstance(node.get("aria-label"), str):
            val = clean_single_line(node["aria-label"])
            if val and val not in label_candidates and val != caption:
                label_candidates.append(val)
    for node in [fig, *fig.find_all(True, attrs={"aria-describedby": True})]:
        if isinstance(node, Tag) and isinstance(node.get("aria-describedby"), str):
            for ref_id in node["aria-describedby"].split():
                target = soup.find(id=ref_id)
                if isinstance(target, Tag):
                    val = clean_single_line(target.get_text(" ", strip=True))
                    if val and val not in label_candidates:
                        label_candidates.append(val)
    for lbl in label_candidates:
        parts.append(f"Label: {lbl}")

    # Image alt text (no value inference).
    for img in fig.find_all("img"):
        if isinstance(img, Tag) and isinstance(img.get("alt"), str):
            alt = clean_single_line(img["alt"])
            if alt and alt not in label_candidates and alt != caption:
                parts.append(f"Alt: {alt}")

    # SVG accessible title/desc/text.
    has_structured_data = False
    for svg in fig.find_all("svg"):
        if not isinstance(svg, Tag):
            continue
        svg_title = svg.find("title")
        if isinstance(svg_title, Tag):
            st = clean_single_line(svg_title.get_text(" ", strip=True))
            if st and st != caption and st not in label_candidates:
                parts.append(f"Title: {st}")
        svg_desc = svg.find("desc")
        if isinstance(svg_desc, Tag):
            sd = clean_single_line(svg_desc.get_text(" ", strip=True))
            if sd:
                parts.append(f"Description: {sd}")
        svg_texts = [
            clean_single_line(t.get_text(" ", strip=True))
            for t in svg.find_all("text")
            if isinstance(t, Tag)
        ]
        svg_texts = [t for t in svg_texts if t]
        if svg_texts:
            parts.append("SVG labels: " + ", ".join(svg_texts))
            if any(re.search(r"\d", t) for t in svg_texts):
                has_structured_data = True

    # Accompanying data table inside the figure.
    data_table = fig.find("table")
    if isinstance(data_table, Tag):
        tbl_chunks = _table_to_chunks(
            data_table,
            heading_path=heading_path,
            base_locator=f"{locator}_t",
        )
        if tbl_chunks:
            has_structured_data = True
            for tc in tbl_chunks:
                parts.append(tc.content)

    # Check if image/canvas chart lacks accessible numeric data.
    is_image_or_canvas = bool(fig.find(["img", "canvas"]))
    if not has_structured_data and (is_image_or_canvas or fig.find("svg")):
        warnings.append(
            {
                "code": "partial",
                "detail": "Chart is image-only or lacks accessible data; underlying values were not inferred.",
            }
        )
        if not parts:
            parts.append("Chart image with no accessible labels or underlying data.")

    if not parts:
        return None

    title_base = caption or (label_candidates[0] if label_candidates else "Chart")
    if heading_path and heading_path[-1].lower() not in title_base.lower():
        title_base = f"{heading_path[-1]} — {title_base}"
    return _DraftSlice(
        locator=locator,
        kind="chart",
        heading_path=heading_path,
        title=truncate_at_boundary(title_base, MAX_TITLE_LEN),
        content="\n".join(parts),
        explicit_date=_extract_time_attr(fig),
        extra_warnings=warnings,
    )


def _split_long_text(text: str, target: int = DEFAULT_SLICE_CHARS, hard_max: int = MAX_SLICE_CHARS) -> list[str]:
    """Split oversized text cleanly at paragraph, line, sentence, or word boundaries."""
    clean = normalize_text(text).strip()
    if len(clean) <= hard_max and len(clean) <= target:
        return [clean] if clean else []

    paragraphs = [p.strip() for p in re.split(r"\n{2,}", clean) if p.strip()]
    if len(paragraphs) <= 1:
        paragraphs = [p.strip() for p in clean.split("\n") if p.strip()]

    chunks: list[str] = []
    current: list[str] = []
    cur_len = 0

    def flush() -> None:
        nonlocal current, cur_len
        if current:
            chunks.append("\n\n".join(current) if len(current) > 1 else current[0])
            current = []
            cur_len = 0

    for para in paragraphs:
        if len(para) <= target:
            sep = 2 if current else 0
            if current and cur_len + sep + len(para) > target:
                flush()
            current.append(para)
            cur_len += len(para) + (2 if len(current) > 1 else 0)
            continue

        flush()
        if "\n" in para:
            # Preserve column alignment and avoid joining adjacent physical rows.
            chunks.extend(_split_long_text(para.replace("\n", "\n\n"), target, hard_max))
            continue
        # Paragraph itself exceeds target: split on sentence boundaries first.
        sentences = re.split(r"(?<=[.!?])\s+", para)
        sent_buf: list[str] = []
        sent_len = 0
        for sent in sentences:
            if len(sent) <= target:
                sep = 1 if sent_buf else 0
                if sent_buf and sent_len + sep + len(sent) > target:
                    chunks.append(" ".join(sent_buf))
                    sent_buf = [sent]
                    sent_len = len(sent)
                else:
                    sent_buf.append(sent)
                    sent_len += sep + len(sent)
            else:
                if sent_buf:
                    chunks.append(" ".join(sent_buf))
                    sent_buf = []
                    sent_len = 0
                # Final fallback: word boundary slices.
                start = 0
                while start < len(sent):
                    end = min(len(sent), start + target)
                    if end < len(sent):
                        sp = sent.rfind(" ", start + target // 2, end)
                        if sp > start:
                            end = sp
                    piece = sent[start:end].strip()
                    if piece:
                        chunks.append(piece)
                    start = end if end > start else start + target
        if sent_buf:
            chunks.append(" ".join(sent_buf))
    flush()
    return [c for c in chunks if c.strip()]


def _format_heading_title(heading_path: tuple[str, ...], fallback: str = "Content") -> str:
    if not heading_path:
        return truncate_at_boundary(fallback, MAX_TITLE_LEN)
    if len(heading_path) == 1:
        return truncate_at_boundary(heading_path[0], MAX_TITLE_LEN)
    # Show parent + leaf heading for clear provenance (e.g., "Cedar ferry — Weekends").
    joined = f"{heading_path[0]} — {heading_path[-1]}" if len(heading_path) == 2 else f"{heading_path[-2]} — {heading_path[-1]}"
    return truncate_at_boundary(joined, MAX_TITLE_LEN)


def _extract_post_header(post: Tag) -> tuple[str, str | None]:
    """Extract author/reply/accepted-answer metadata for forum posts."""
    meta_parts: list[str] = []
    author = post.find(attrs={"data-author": True})
    if isinstance(author, Tag) and author.get("data-author"):
        meta_parts.append(f"Author: {clean_single_line(str(author['data-author']))}")
    elif isinstance(post.get("data-author"), str) and post["data-author"].strip():
        meta_parts.append(f"Author: {clean_single_line(post['data-author'])}")
    else:
        auth_el = post.find(class_=re.compile(r"author|username|poster", re.IGNORECASE))
        if isinstance(auth_el, Tag):
            at = clean_single_line(auth_el.get_text(" ", strip=True))
            if at and len(at) <= 80:
                meta_parts.append(f"Author: {at}")

    reply_to = post.get("data-reply-to")
    if isinstance(reply_to, str) and reply_to.strip():
        meta_parts.append(f"Reply to: {clean_single_line(reply_to)}")

    post_id = post.get("data-post-id") or post.get("data-comment-id") or post.get("id")
    if isinstance(post_id, str) and post_id.strip():
        meta_parts.append(f"Post: {clean_single_line(post_id)}")

    cls = _class_str(post)
    if (
        set(cls.split()) & {"accepted", "confirmed", "solution", "verified", "accepted-answer", "is-solution"}
        or any(str(post.get(a, "")).lower() in ("true", "yes", "1")
               for a in ("data-accepted", "data-solved", "data-solution"))
    ):
        meta_parts.append("Status: confirmed/accepted")

    dt = _extract_time_attr(post)
    if dt:
        meta_parts.append(f"Date: {dt}")
    return (" | ".join(meta_parts), dt)


def _extract_blocks_from_html(
    soup: BeautifulSoup,
    root: Tag,
    doc_title: str,
    deadline: float,
) -> list[_DraftSlice]:
    """Walk the chosen content root in exact source order, preventing duplicates."""
    drafts: list[_DraftSlice] = []
    heading_stack: list[tuple[int, str]] = []
    # Current buffered section items: list of (text, is_quoted, explicit_date)
    buf_items: list[str] = []
    buf_heading: tuple[str, ...] = ()
    buf_quoted = False
    buf_date: str | None = None
    seq = 0

    def current_heading_path() -> tuple[str, ...]:
        if heading_stack:
            return tuple(text for _, text in heading_stack)
        if doc_title:
            return (doc_title,)
        return ()

    def next_locator() -> str:
        nonlocal seq
        seq += 1
        return f"{seq:04d}"

    def flush_section(*, force_title: str = "") -> None:
        nonlocal buf_items, buf_heading, buf_quoted, buf_date
        if not buf_items:
            return
        heading_text = buf_heading[-1] if buf_heading else ""
        body_text = "\n\n".join(item for item in buf_items if item.strip()).strip()
        if not body_text:
            buf_items = []
            buf_quoted = False
            buf_date = None
            return

        # Include leaf heading line so opened slices remain self-contained evidence.
        if heading_text and not body_text.lower().startswith(heading_text.lower()):
            full_text = f"{heading_text}\n{body_text}"
        else:
            full_text = body_text

        base_title = force_title or _format_heading_title(buf_heading, fallback=doc_title or "Section")
        # Keep version metadata separate from feature and compatibility prose.
        dateline = _release_dateline(full_text)
        if dateline and len(full_text) > 360:
            lines = full_text.splitlines(keepends=True)
            boundary = next((i + 1 for i, line in enumerate(lines[:4]) if extract_iso_date(line) == dateline), 0)
            if boundary:
                chunks = ["".join(lines[:boundary]).strip(), *_split_long_text("".join(lines[boundary:]))]
            else:
                chunks = _split_long_text(full_text)
        # Keep short normative sections intact across a paragraph boundary.
        elif re.match(r"^\d+(?:\.\d+)+\.", heading_text) and len(full_text) <= 2150:
            chunks = [full_text]
        else:
            chunks = _split_long_text(full_text)
        total = len(chunks)
        base_loc = next_locator()
        for idx, chunk in enumerate(chunks, start=1):
            loc = f"{base_loc}_p{idx:02d}" if total > 1 else base_loc
            title = f"{truncate_at_boundary(base_title, MAX_TITLE_LEN - 12)} (part {idx}/{total})" if total > 1 else base_title
            drafts.append(
                _DraftSlice(
                    locator=loc,
                    kind="section",
                    heading_path=buf_heading,
                    title=truncate_at_boundary(title, MAX_TITLE_LEN),
                    content=chunk,
                    explicit_date=buf_date,
                    is_quoted_context=buf_quoted,
                )
            )
        buf_items = []
        buf_quoted = False
        buf_date = None

    def append_text_item(text: str, *, quoted: bool = False, explicit_date: str | None = None) -> None:
        nonlocal buf_heading, buf_quoted, buf_date
        cleaned = text.strip()
        if not cleaned:
            return
        path = current_heading_path()
        if buf_items and path != buf_heading:
            flush_section()
        if not buf_items:
            buf_heading = path
        buf_items.append(cleaned)
        if explicit_date and not buf_date:
            buf_date = explicit_date
        if quoted and len(buf_items) == 1:
            buf_quoted = True
        elif not quoted:
            # Mixed live + quoted section must be evaluated as mixed, not purely quoted.
            buf_quoted = False

    def peek_neighbor_footnote(tag: Tag) -> tuple[str, Tag | None]:
        """Attach an immediately following note/footnote directly tied to a table or chart."""
        sib = tag.next_sibling
        while sib is not None:
            if isinstance(sib, Comment):
                sib = sib.next_sibling
                continue
            if isinstance(sib, NavigableString):
                if not str(sib).strip():
                    sib = sib.next_sibling
                    continue
                return ("", None)
            if isinstance(sib, Tag):
                if sib.name in ("p", "div", "small"):
                    cls = _class_str(sib)
                    txt = _extract_inline_text(sib)
                    if txt and len(txt) <= 400 and (
                        any(h in cls for h in _CALLOUT_CLASS_HINTS) or _FOOTNOTE_START_RE.match(txt)
                    ):
                        return (txt, sib)
            return ("", None)
        return ("", None)

    consumed: set[int] = set()

    def walk(node: Any, *, inside_post: bool = False) -> None:
        check_deadline(deadline)
        if isinstance(node, Comment):
            return
        if isinstance(node, NavigableString):
            txt = collapse_inline_ws(str(node))
            if txt:
                append_text_item(txt, quoted=False)
            return
        if not isinstance(node, Tag):
            return
        if id(node) in consumed:
            return
        name = node.name or ""
        if name in _DROP_ALWAYS or is_hidden_element(node):
            return
        if _is_boilerplate_tag(node, inside_content=bool(heading_stack or drafts or buf_items)):
            return

        # Headings establish section boundaries.
        if name in _HEADING_TAGS:
            level = _HEADING_TAGS[name]
            title_txt = clean_single_line(_extract_inline_text(node))
            if title_txt:
                flush_section()
                while heading_stack and heading_stack[-1][0] >= level:
                    heading_stack.pop()
                heading_stack.append((level, title_txt))
            return

        # Tables become independent table slices with preserved headers and footnotes.
        if name == "table":
            flush_section()
            note_txt, note_tag = peek_neighbor_footnote(node)
            if note_tag is not None:
                consumed.add(id(note_tag))
            tbl_slices = _table_to_chunks(
                node,
                heading_path=current_heading_path(),
                base_locator=next_locator(),
                neighbor_note=note_txt,
            )
            drafts.extend(tbl_slices)
            return

        # Figures containing charts/images/SVGs/canvas become chart slices (no inferred values).
        if name == "figure" and _is_chart_figure(node):
            flush_section()
            chart_slice = _extract_chart_slice(
                node,
                soup=soup,
                heading_path=current_heading_path(),
                locator=next_locator(),
            )
            if chart_slice is not None:
                drafts.append(chart_slice)
            return

        # Standalone SVG/canvas charts outside <figure>.
        if name in ("svg", "canvas"):
            flush_section()
            fake_lbl = clean_single_line(node.get("aria-label") or "") if isinstance(node.get("aria-label"), str) else ""
            svg_title = node.find("title") if name == "svg" else None
            svg_desc = node.find("desc") if name == "svg" else None
            parts = []
            if isinstance(svg_title, Tag):
                parts.append(f"Title: {clean_single_line(svg_title.get_text(' ', strip=True))}")
            if isinstance(svg_desc, Tag):
                parts.append(f"Description: {clean_single_line(svg_desc.get_text(' ', strip=True))}")
            if fake_lbl:
                parts.append(f"Label: {fake_lbl}")
            warnings: list[WarningItem] = []
            svg_texts = [clean_single_line(t.get_text(" ", strip=True)) for t in node.find_all("text")] if name == "svg" else []
            svg_texts = [t for t in svg_texts if t]
            if svg_texts:
                parts.append("SVG labels: " + ", ".join(svg_texts))
            if not any(re.search(r"\d", t) for t in svg_texts):
                warnings.append(
                    {
                        "code": "partial",
                        "detail": "Chart is image-only or lacks accessible data; underlying values were not inferred.",
                    }
                )
            if not parts:
                parts.append("Chart image with no accessible labels or underlying data.")
            drafts.append(
                _DraftSlice(
                    locator=next_locator(),
                    kind="chart",
                    heading_path=current_heading_path(),
                    title=_format_heading_title(current_heading_path(), fallback="Chart"),
                    content="\n".join(parts),
                    extra_warnings=warnings,
                )
            )
            return

        # Standalone chart <img> with chart-like alt/class outside <figure>.
        if name == "img":
            alt = clean_single_line(node.get("alt") or "") if isinstance(node.get("alt"), str) else ""
            if alt and (_CHART_HINT_RE.search(alt) or _CHART_HINT_RE.search(_class_str(node))):
                flush_section()
                drafts.append(
                    _DraftSlice(
                        locator=next_locator(),
                        kind="chart",
                        heading_path=current_heading_path(),
                        title=truncate_at_boundary(alt, MAX_TITLE_LEN),
                        content=f"Chart: {alt}",
                        extra_warnings=[
                            {
                                "code": "partial",
                                "detail": "Chart is image-only or lacks accessible data; underlying values were not inferred.",
                            }
                        ],
                    )
                )
            return

        # Preformatted code preserves exact whitespace and characters.
        if name == "pre":
            raw_code = normalize_text(node.get_text()).strip("\n")
            if raw_code.strip():
                append_text_item(raw_code, quoted=False)
            return

        # Quotations stay verbatim and marked as quoted context for safety distinction.
        if name == "blockquote":
            raw_quote = _extract_inline_text(node)
            cite_attr = node.get("cite")
            cite_tag = node.find("cite")
            attrib = ""
            if isinstance(cite_tag, Tag):
                attrib = clean_single_line(cite_tag.get_text(" ", strip=True))
            elif isinstance(cite_attr, str) and cite_attr.strip():
                attrib = clean_single_line(cite_attr)
            if raw_quote:
                quoted_lines = "\n".join(f"> {ln}" for ln in raw_quote.split("\n"))
                if attrib and attrib.lower() not in raw_quote.lower():
                    quoted_lines = f"{quoted_lines}\n— {attrib}"
                # Keep a short lead-in ending with ":" attached to the quote for provenance.
                keep_with_intro = (
                    bool(buf_items)
                    and len(buf_items) == 1
                    and len(buf_items[0]) <= 240
                    and buf_items[0].rstrip().endswith(":")
                )
                if keep_with_intro:
                    append_text_item(quoted_lines, quoted=True, explicit_date=_extract_time_attr(node))
                    flush_section()
                else:
                    flush_section()
                    append_text_item(quoted_lines, quoted=True, explicit_date=_extract_time_attr(node))
                    flush_section()
            return

        # Keep a definition and its constraints in the same slice. A neighboring
        # setting can have a different minimum, maximum and error condition.
        if name == "dl" and len(node.find_all("dt", recursive=False)) > 1:
            pairs = node.find_all(["dt", "dd"], recursive=False)
            pairs = [p for p in pairs if p.name == "dt" or p.get_text(strip=True)]
            if all(p.name == ("dd" if i % 2 else "dt") for i, p in enumerate(pairs)) and len(pairs) % 2 == 0:
                flush_section()
                for term, desc in zip(pairs[::2], pairs[1::2], strict=True):
                    label = _extract_inline_text(term)
                    text = clean_single_line(" ".join(_extract_inline_text(c) for c in desc.children))
                    append_text_item(f"{label} {text}".strip())
                    flush_section(force_title=label or "Definition")
                return

        # Lists preserve bullets, numbering, and definition labels.
        if name in ("ul", "ol") and (node.find(["h2", "h3", "table", "article"]) or node.find(_is_post_container)):
            # Some tab controls contain complete articles inside list items.
            for child in node.children:
                walk(child, inside_post=inside_post)
            return
        if name in ("ul", "ol", "dl"):
            list_txt = _format_list(node)
            if list_txt:
                append_text_item(list_txt, quoted=False)
            return

        # Paragraphs.
        if name == "p":
            txt = _extract_inline_text(node)
            if txt:
                if node.find_parent("article", class_="opinion"):
                    flush_section()
                    txt = clean_single_line(txt)
                elif node.find_parent("section", id=re.compile(r"^section-\d")):
                    txt = clean_single_line(txt)
                # Don't discard a genuine deadline that happens to be adjacent
                # to a separate instruction aimed at the reading agent.
                if assess_slice_safety(content=txt, is_quoted_context=False):
                    flush_section()
                    append_text_item(txt, quoted=False, explicit_date=_extract_time_attr(node))
                    flush_section()
                else:
                    append_text_item(txt, quoted=False, explicit_date=_extract_time_attr(node))
            return

        # Case reporters mark majority, concurring and dissenting opinions.
        # Avoid attaching page numbers to words across printed page breaks.
        if name == "article" and "opinion" in _class_str(node).split():
            flush_section()
            opinion = str(node.get("data-type") or "court").replace("_", " ").title()
            heading_stack.append((6, f"{opinion} opinion"))
            for child in node.children:
                walk(child, inside_post=True)
            flush_section()
            heading_stack.pop()
            return

        # Forum post/reply containers stay separated as coherent sections without duplication.
        if not inside_post and _is_post_container(node):
            # Only treat as a single post if it doesn't merely wrap multiple child posts.
            nested_posts = [c for c in node.find_all(_is_post_container, recursive=True) if c is not node]
            if nested_posts:
                # Emit direct non-post children before descending into nested replies.
                flush_section()
                meta_line, dt = _extract_post_header(node)
                for child in node.children:
                    if isinstance(child, Tag) and child in nested_posts:
                        flush_section()
                        walk(child, inside_post=False)
                    else:
                        if meta_line and not buf_items and not isinstance(child, Tag):
                            continue
                        if isinstance(child, Tag) and any(np in child.descendants for np in nested_posts):
                            walk(child, inside_post=False)
                        else:
                            if meta_line and not buf_items:
                                append_text_item(meta_line, explicit_date=dt)
                                meta_line = ""
                            walk(child, inside_post=True)
                flush_section()
                return

            flush_section()
            meta_line, dt = _extract_post_header(node)
            if meta_line:
                append_text_item(meta_line, explicit_date=dt)
            for child in node.children:
                walk(child, inside_post=True)
            flush_section()
            return

        # Keep container blocks recursive so nested headings/tables/lists stay separated.
        if "-" in name and node.find(["h1", "h2", "h3", "p", "table"]):
            for child in node.children:
                walk(child, inside_post=inside_post)
            return
        if name in _BLOCK_WRAPPERS or name in ("header", "footer", "aside", "figure", "figcaption", "address"):
            for child in node.children:
                walk(child, inside_post=inside_post)
            return

        # Fallback for unexpected inline/custom tags with text.
        txt = _extract_inline_text(node)
        if txt:
            append_text_item(txt, quoted=False)

    walk(root)
    flush_section()
    return drafts


def _extract_blocks_from_plain_text(text: str, deadline: float) -> list[_DraftSlice]:
    """Fallback builder when a Page supplies text without HTML."""
    check_deadline(deadline)
    cleaned = normalize_text(text).strip()
    if not cleaned:
        return []
    chunks = _split_long_text(cleaned)
    drafts: list[_DraftSlice] = []
    total = len(chunks)
    for idx, chunk in enumerate(chunks, start=1):
        check_deadline(deadline)
        first_line = clean_single_line(chunk.split("\n", 1)[0])
        title = truncate_at_boundary(first_line or f"Section {idx}", MAX_TITLE_LEN - 12)
        if total > 1:
            title = f"{title} (part {idx}/{total})"
        drafts.append(
            _DraftSlice(
                locator=f"{idx:04d}",
                kind="section",
                heading_path=(),
                title=truncate_at_boundary(title, MAX_TITLE_LEN),
                content=chunk,
            )
        )
    return drafts


def _disambiguate_titles(drafts: list[_DraftSlice]) -> list[_DraftSlice]:
    """Ensure repeated headings remain readable while keeping IDs locator-anchored."""
    counts = Counter(d.title.lower() for d in drafts)
    seen: Counter[str] = Counter()
    for d in drafts:
        key = d.title.lower()
        if counts[key] > 1:
            seen[key] += 1
            base = truncate_at_boundary(d.title, MAX_TITLE_LEN - 10)
            d.title = f"{base} ({seen[key]})"
    return drafts


async def build_document(*, page: Page, deadline: float) -> Document:
    """Build a deterministic, reusable Document from a supplied Page without network I/O."""
    check_deadline(deadline)
    url = str(page.get("url") or "")
    raw_html = page.get("html") or ""
    raw_text = page.get("text") or ""

    if not is_safe_public_text(raw_html) or not is_safe_public_text(raw_text):
        raise EngineError("unsupported", "Passage cannot be safely represented as text.")

    incoming_warnings = [w for item in (page.get("warnings") or []) if (w := sanitize_warning(item)) is not None]
    page_date = normalize_date_str(page.get("date"))
    hidden_warnings: list[WarningItem] = []

    drafts: list[_DraftSlice] = []
    doc_title = ""
    if raw_html.strip():
        soup = _make_soup(raw_html)
        hidden_warnings = extract_hidden_text_directives(soup)
        if not page_date:
            page_date = _extract_page_meta_date(soup)
        root = _select_content_root(soup)
        # Prize pages put related recipients and navigation before the actual
        # biography. Keep the name, dates and motivation in the same section.
        if url.startswith("https://www.nobelprize.org/prizes/") and "/facts/" in url:
            born = soup.select_one(".content .born-date")
            if born and (identity := born.find_parent(class_="content")):
                root = identity
        doc_title = _extract_doc_title(soup, root)
        drafts = _extract_blocks_from_html(soup, root, doc_title, deadline)
        if not drafts and raw_text.strip():
            drafts = _extract_blocks_from_plain_text(raw_text, deadline)
    elif raw_text.strip():
        drafts = _extract_blocks_from_plain_text(raw_text, deadline)

    drafts = _disambiguate_titles(drafts)

    slices: list[Evidence] = []
    for d in drafts:
        check_deadline(deadline)
        if not is_safe_public_text(d.content):
            raise EngineError("unsupported", "Passage cannot be safely represented as text.")
        content = d.content.strip()
        if url.startswith("https://peps.python.org/") and d.kind == "table" and doc_title:
            content = f"{doc_title}\n{content}"
        if edition := re.fullmatch(r"https://aclanthology.org/(\d{4})\.([a-z]+)-[a-z]+\.0\.pdf", url):
            content = f"{edition[2].upper()} {edition[1]} — {d.title}\n{content}"
        if not content:
            continue
        heading_path_str = " > ".join(d.heading_path)
        slice_id = make_slice_id(
            url=url,
            locator=d.locator,
            kind=d.kind,
            heading_path=heading_path_str,
            content=content,
        )
        slice_date = pick_evidence_date(
            explicit_date=d.explicit_date or _release_dateline(content),
            content=content,
            page_date=page_date,
        )
        safety_warnings = assess_slice_safety(
            content=content,
            is_quoted_context=d.is_quoted_context,
        )
        slice_warnings = merge_warnings(d.extra_warnings, safety_warnings)
        slices.append(
            {
                "slice_id": slice_id,
                "kind": d.kind,
                "title": truncate_at_boundary(d.title or "Section", MAX_TITLE_LEN),
                "tokens": estimate_tokens(content),
                "content": content,
                "date": slice_date,
                "warnings": slice_warnings,
            }
        )

    page_warnings = merge_warnings(incoming_warnings, hidden_warnings)
    if not slices:
        page_warnings = merge_warnings(
            page_warnings,
            [{"code": "partial", "detail": "No extractable content was found on this page."}],
        )

    return {
        "url": url,
        "title": doc_title,
        "slices": slices,
        "warnings": page_warnings,
    }


def _score_slice(
    ev: Evidence,
    *,
    terms: list[str],
    phrases: list[str],
    entities: list[str],
    wants_table: bool,
    wants_chart: bool,
    term_df: dict[str, int],
    total_docs: int,
    avg_len: float,
) -> float:
    """Deterministic BM25-inspired lexical scorer over title and full content (incl. cells)."""
    if not terms and not phrases and not entities:
        return 0.0

    title_norm = normalize_text(ev["title"]).lower()
    content_norm = normalize_text(ev["content"]).lower()
    title_tokens = tokenize_for_search(title_norm)
    content_tokens = tokenize_for_search(content_norm)

    title_tf = Counter(title_tokens)
    content_tf = Counter(content_tokens)
    doc_len = max(1, len(content_tokens))

    k1 = 1.2
    b = 0.75
    norm_factor = k1 * (1.0 - b + b * (doc_len / max(1.0, avg_len)))

    score = 0.0
    matched_terms = 0
    for term in terms:
        df = term_df.get(term, 0)
        idf = math.log((total_docs - df + 0.5) / (df + 0.5) + 1.0)
        t_freq = title_tf.get(term, 0)
        c_freq = content_tf.get(term, 0)

        # Also support morphological prefix matching (e.g., "weekend" <-> "weekends").
        if t_freq == 0 and len(term) >= 4:
            t_freq = sum(cnt for tok, cnt in title_tf.items() if tok.startswith(term) or (len(tok) >= 4 and term.startswith(tok)))
            if t_freq > 0:
                t_freq = min(t_freq, 1) * 0.75  # type: ignore[assignment]
        if c_freq == 0 and len(term) >= 4:
            c_freq = sum(cnt for tok, cnt in content_tf.items() if tok.startswith(term) or (len(tok) >= 4 and term.startswith(tok)))
            if c_freq > 0:
                c_freq = min(c_freq, 2) * 0.65  # type: ignore[assignment]

        if t_freq > 0 or c_freq > 0:
            matched_terms += 1
        if t_freq > 0:
            score += idf * 2.6 * ((t_freq * (k1 + 1.0)) / (t_freq + 0.8))
        if c_freq > 0:
            score += idf * ((c_freq * (k1 + 1.0)) / (c_freq + norm_factor))

    # Coverage bonus when multiple query terms appear together.
    if terms and matched_terms > 0:
        score += 1.5 * (matched_terms / len(terms))

    # Exact phrase match boost (quoted phrases and bigrams).
    for phrase in phrases:
        if phrase in title_norm:
            score += 3.5
        elif phrase in content_norm:
            score += 2.0

    # Entity / code / version / date match boost.
    for ent in entities:
        if ent in title_norm:
            score += 3.0
        elif ent in content_norm:
            score += 1.8

    # Prefer the row that actually identifies the requested entity or code.
    # Repeated headers and captions should not outrank the matching row.
    if ev["kind"] == "table":
        row_terms = set()
        for line in content_norm.splitlines():
            if line.startswith("|"):
                row_terms.update(tokenize_for_search(" ".join(line.split("|")[1:4])))
        for term in row_terms.intersection(terms):
            rarity = math.log((total_docs + 1) / (1 + term_df.get(term, 0)))
            score += (3.5 if term.isdigit() else 3.0) * min(5.0, rarity)
    if re.search(r"\b(?:references|external links|bibliography|see also)\b", title_norm):
        score *= 0.35

    if re.search(r"\b(?:accepted answer|confirmed fix|solved by|verified solution|status: confirmed/accepted)\b", content_norm):
        score += 5.0
    if re.search(r"\bsignatures?\b", content_norm[:110]) and "signature" not in terms:
        score *= 0.3
    if ev["kind"] == "section" and re.search(
        r"\b(?:previous|prev)\b.{0,90}\bnext\b|supported versions:", content_norm, re.S
    ):
        score *= 0.25
    # Gentle kind hint only when lexical match already exists.
    if score > 0:
        if wants_table and ev["kind"] == "table":
            score += 3.0
        if wants_chart and ev["kind"] == "chart":
            score += 0.6

    return score


async def make_outline(*, document: Document, query: str, deadline: float) -> dict:
    """Return the public /inspect payload ordered by query relevance without mutating Document."""
    check_deadline(deadline)
    slices = list(document.get("slices") or [])
    base_warnings = merge_warnings(
        list(document.get("warnings") or []),
        *(list(s.get("warnings") or []) for s in slices),
    )

    clean_query = (query or "").strip()
    if clean_query and slices:
        # Page names and citation numbers help locate a document, but inside it
        # they bias the ranking towards mastheads and navigation.
        focus = re.sub(r"\b(?:RFC|PEP)[- #]*\d+\b", " ", clean_query, flags=re.I)
        page_title = re.split(r" - Wikipedia$|\s+[|]\s+", document.get("title", ""))[0]
        if len(page_title.split()) >= 2:
            focus = re.sub(re.escape(page_title), " ", focus, flags=re.I)
        # Strip product/version prefixes repeated in documentation navigation.
        prefix = re.match(r"^\s*[\w.-]+\s+\d+(?:\.\d+)*\b", focus)
        if prefix and prefix[0].strip().lower() in page_title.lower().replace(": documentation:", ""):
            focus = focus[prefix.end():]
        if document["url"].lower().endswith(".pdf"):
            focus = re.sub(r"\b(?:[\w&-]+\s+)(?:inc|corporation|corp|company|ltd)\b\.?", " ", focus, flags=re.I)
            focus = re.sub(r"\b(?:FY\s*\d{4}|(?:form\s+)?10-?k)\b", " ", focus, flags=re.I)
        focus = re.sub(r"\b\d+\s+(?:U\.?\s*S\.?|F\.?\s*(?:2d|3d|4th)?)\s+\d+\b", " ", focus, flags=re.I)
        if not query_terms(focus):
            focus = clean_query
        terms = query_terms(focus)
        phrases = extract_query_phrases(focus)
        entities = extract_entities(focus)
        wants_table = bool(_TABLE_QUERY_RE.search(clean_query))
        wants_chart = bool(_CHART_QUERY_RE.search(clean_query))

        term_df: dict[str, int] = {}
        doc_lens: list[int] = []
        for ev in slices:
            check_deadline(deadline)
            toks = tokenize_for_search(f"{ev['title']} {ev['content']}")
            doc_lens.append(max(1, len(toks)))
            tok_set = set(toks)
            for term in terms:
                if term in tok_set or (
                    len(term) >= 4
                    and any(tok.startswith(term) or (len(tok) >= 4 and term.startswith(tok)) for tok in tok_set)
                ):
                    term_df[term] = term_df.get(term, 0) + 1

        total_docs = len(slices)
        avg_len = sum(doc_lens) / max(1, total_docs)

        release_query = re.search(
            r"\b(?:releases?|released|versions?|changelog|stable|lts|feature series|minor series)\b",
            clean_query,
            re.I,
        )
        cutoff = extract_iso_date(clean_query)
        # Inspect does not receive the user's role. A publisher's document
        # path still distinguishes a pricing page from a security or quota page.
        path = document["url"].split("?", 1)[0].lower().split("/")
        context = clean_query
        if "pricing" in path:
            context += " pricing free requests minimum charge"
        elif any(p.startswith(("security", "securing")) or "encryption" in p for p in path):
            context += " security isolation encryption"
        elif any("limits" in p or "quotas" in p for p in path):
            context += " quota memory cpu time"
        scored: list[tuple[float, int, Evidence]] = []
        for idx, ev in enumerate(slices):
            check_deadline(deadline)
            sc = _score_slice(
                ev,
                terms=terms,
                phrases=phrases,
                entities=entities,
                wants_table=wants_table,
                wants_chart=wants_chart,
                term_df=term_df,
                total_docs=total_docs,
                avg_len=avg_len,
            )
            sc = refine_score(sc, ev, context, terms, idx, term_df, total_docs)
            if sc < 0:
                continue
            if "pricing" in path and ev["kind"] == "table":
                subject = re.sub(r"\s+\(\d+\)$", "", ev["title"]).strip().lower()
                if subject in path:
                    sc += 40
            if cutoff and re.search(r"\b(?:amend\w*|law|rent|rules?|effective|limit|as of|deposit)\b", clean_query, re.I):
                effective = re.search(r"\b(?:effective|in force|applies from|takes effect)\b(.{1,43})", ev["content"], re.I)
                if effective and (starts := extract_iso_date(effective[1])):
                    sc = sc * 0.02 if starts > cutoff else sc + 12
            if release_query:
                dateline = _release_dateline(ev["content"])
                published = dateline or extract_iso_date(ev["title"]) or extract_iso_date(ev["content"][:180])
                if published and cutoff and published > cutoff:
                    sc *= 0.05
                elif dateline:
                    sc += 55
                elif published and re.search(r"\d+\.\d+", ev["title"]):
                    sc += 8
                if re.search(r"\b(?:recent news|latest news|related posts)\b", ev["title"], re.I):
                    sc *= 0.1
            scored.append((sc, idx, ev))
        # Sort by descending score, then original source order for strict determinism.
        scored.sort(key=lambda item: (-item[0], item[1]))
        # Retain safety warnings, but do not recommend live instructions.
        # Quoted research examples remain addressable.
        ordered = [item[2] for item in scored if item[0] >= 0]
    else:
        ordered = slices

    truncated_count = False
    limit = 20 if clean_query else MAX_OUTLINE_ITEMS
    if len(ordered) > limit:
        ordered = ordered[:limit]
        truncated_count = True

    outline: list[dict[str, Any]] = [
        {
            "slice_id": str(ev["slice_id"]),
            "kind": ev["kind"],
            "title": truncate_at_boundary(str(ev["title"]), MAX_TITLE_LEN),
            "tokens": max(0, int(ev["tokens"])),
        }
        for ev in ordered
    ]

    warnings = list(base_warnings)
    if truncated_count:
        warnings = merge_warnings(
            warnings,
            [{"code": "partial", "detail": f"Showing the top {limit} of {len(slices)} entries."}],
        )

    # Reserve byte budget for a truncation warning before trimming tail entries.
    trunc_warning: WarningItem = {
        "code": "partial",
        "detail": "Outline truncated to fit response byte limit.",
    }
    truncated_bytes = False
    while safe_serialized_bytes({"outline": outline, "warnings": warnings}) > MAX_INSPECT_BYTES:
        if not truncated_bytes:
            warnings = merge_warnings(warnings, [trunc_warning])
            truncated_bytes = True
        if not outline:
            break
        outline.pop()

    # Final safety guard in case warnings alone push over budget.
    while outline and safe_serialized_bytes({"outline": outline, "warnings": warnings}) > MAX_INSPECT_BYTES:
        outline.pop()

    if len(outline) == 0 and truncated_bytes and warnings:
        while safe_serialized_bytes({"outline": outline, "warnings": warnings}) > MAX_INSPECT_BYTES and len(warnings) > 1:
            warnings.pop()

    return {
        "outline": outline,
        "warnings": warnings,
    }
