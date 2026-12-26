"""Deterministic text, token, byte-budget, date, and ID helpers for ContextForge.

Token estimation notes
----------------------
`estimate_tokens` is a lightweight, dependency-free heuristic designed for
outline compactness rather than exact model billing. It distinguishes ASCII
words, long identifiers/numbers, punctuation bursts, and CJK/non-ASCII scripts
instead of equating tokens with UTF-8 bytes. Typical accuracy is within ~20-30%
of modern BPE tokenizers on English prose; dense code, symbol-heavy tables, and
rare scripts can drift further. Use `serialized_bytes` (never `estimate_tokens`)
to enforce HTTP response byte limits.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import time
import unicodedata
from datetime import date
from typing import Any
from urllib.parse import urlsplit, urlunsplit

from app.models.document import EngineError, WarningItem

ALLOWED_WARNING_CODES: frozenset[str] = frozenset(
    {"login_required", "not_found", "outdated", "injection", "partial", "other"}
)

MAX_INSPECT_BYTES = 65_536
MAX_OPEN_BYTES = 262_144
MAX_OUTLINE_ITEMS = 200
MAX_SLICE_ID_LEN = 200
MAX_WARNING_DETAIL_LEN = 300
MAX_TITLE_LEN = 180
DEFAULT_SLICE_CHARS = 3_200
MAX_SLICE_CHARS = 5_000
MAX_TABLE_SLICE_CHARS = 3_200

_KIND_PREFIX = {
    "section": "sec",
    "table": "tbl",
    "chart": "cht",
}

_STOPWORDS = frozenset(
    {
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "by",
        "for",
        "from",
        "has",
        "have",
        "in",
        "is",
        "it",
        "of",
        "on",
        "or",
        "that",
        "the",
        "this",
        "to",
        "was",
        "were",
        "will",
        "with",
    }
)

# Keep negation and exception words visible to query matching.
_NEGATION_WORDS = frozenset(
    {"not", "no", "never", "neither", "nor", "cannot", "without", "unless", "except"}
)

_TOKEN_EST_RE = re.compile(
    r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]"
    r"|[A-Za-z0-9]+(?:['._:/-][A-Za-z0-9]+)*"
    r"|[^\sA-Za-z0-9]+"
)

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*|[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7af]+")
_UNICODE_WORD_RE = re.compile(r"[^\W_]+(?:[._-][^\W_]+)*", re.UNICODE)
_QUOTED_PHRASE_RE = re.compile(r'"([^"]{2,120})"|\'([^\']{2,120})\'')
_ENTITY_RE = re.compile(
    r"\b(?:[A-Z][A-Za-z0-9]+(?:-[A-Z0-9]+)*"
    r"|[A-Za-z]{1,6}[-_]?\d+[A-Za-z0-9.-]*"
    r"|v\d+\.\d+(?:\.\d+)*"
    r"|\d{4}-\d{2}-\d{2})\b"
)

_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})\b")
_SLASH_ISO_RE = re.compile(r"\b(\d{4})/(\d{2})/(\d{2})\b")
_MONTH_MAP = {
    "jan": 1,
    "january": 1,
    "feb": 2,
    "february": 2,
    "mar": 3,
    "march": 3,
    "apr": 4,
    "april": 4,
    "may": 5,
    "jun": 6,
    "june": 6,
    "jul": 7,
    "july": 7,
    "aug": 8,
    "august": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "oct": 10,
    "october": 10,
    "nov": 11,
    "november": 11,
    "dec": 12,
    "december": 12,
}
_MONTH_NAMES = "|".join(sorted(_MONTH_MAP.keys(), key=len, reverse=True))
_DMY_RE = re.compile(
    rf"\b(\d{{1,2}})\s+({_MONTH_NAMES})\.?,?\s+(\d{{4}})\b",
    re.IGNORECASE,
)
_MDY_RE = re.compile(
    rf"\b({_MONTH_NAMES})\.?\s+(\d{{1,2}}),?\s+(\d{{4}})\b",
    re.IGNORECASE,
)

_EXPLICIT_DATE_LABEL_RE = re.compile(
    r"(?:^|[\s|;,(])(?:published|updated|modified|posted|effective(?:\s+date)?|date)"
    r"\s*(?:on|:)\s*([^\n;|,)]{4,40})",
    re.IGNORECASE,
)

_SECRET_REDACT_RE = re.compile(
    r"(?i)(cookie|set-cookie|authorization|bearer|password|passwd|api[_-]?key|secret|token)"
    r"\s*[:=]\s*[^\s,;\"']+"
)


def check_deadline(deadline: float, margin: float = 0.05) -> None:
    """Raise EngineError('internal', ...) when the monotonic deadline is exhausted."""
    if time.monotonic() + margin >= deadline:
        raise EngineError("internal", "Evidence processing timed out.")


def normalize_text(text: str) -> str:
    """Normalize to Unicode NFC while preserving exact symbols, digits, and wording."""
    if not text:
        return ""
    return unicodedata.normalize("NFC", text.replace("\r\n", "\n").replace("\r", "\n"))


def is_safe_public_text(text: str) -> bool:
    """Reject binary/control garbage that cannot safely be represented as text evidence."""
    if not text:
        return True
    nul_count = text.count("\x00")
    if nul_count > 0:
        return False
    if len(text) >= 32:
        bad = sum(
            1
            for ch in text
            if (ord(ch) < 32 and ch not in ("\n", "\t")) or (0xD800 <= ord(ch) <= 0xDFFF)
        )
        if bad / len(text) > 0.15:
            return False
    else:
        for ch in text:
            if 0xD800 <= ord(ch) <= 0xDFFF:
                return False
    return True


def collapse_inline_ws(text: str) -> str:
    """Collapse repeated horizontal spaces inside prose while keeping meaningful newlines."""
    normalized = normalize_text(text)
    normalized = normalized.replace("\u00a0", " ")
    lines: list[str] = []
    for raw_line in normalized.split("\n"):
        line = re.sub(r"[ \t\f\v]+", " ", raw_line).strip()
        if line:
            lines.append(line)
    return "\n".join(lines)


def clean_single_line(text: str) -> str:
    """Collapse all whitespace to single spaces for headings, labels, and titles."""
    return re.sub(r"\s+", " ", normalize_text(text).replace("\u00a0", " ")).strip()


def has_invisible_chars(text: str) -> bool:
    """Detect zero-width or bidi control characters commonly used for obfuscation."""
    for ch in text:
        code = ord(ch)
        if code in (
            0x200B,
            0x200C,
            0x200D,
            0x200E,
            0x200F,
            0x202A,
            0x202B,
            0x202C,
            0x202D,
            0x202E,
            0x2060,
            0x2066,
            0x2067,
            0x2068,
            0x2069,
            0xFEFF,
        ):
            return True
    return False


def strip_invisible_chars(text: str) -> str:
    """Remove zero-width/bidi characters for inspection matching only."""
    return re.sub(r"[\u200b-\u200f\u202a-\u202e\u2060\u2066-\u2069\ufeff]", "", text)


def estimate_tokens(text: str) -> int:
    """Return a fast, deterministic, nonnegative token estimate (not UTF-8 bytes)."""
    cleaned = text.strip()
    if not cleaned:
        return 0
    total = 0
    for match in _TOKEN_EST_RE.finditer(cleaned):
        tok = match.group(0)
        first = ord(tok[0])
        if (
            0x3040 <= first <= 0x30FF
            or 0x3400 <= first <= 0x4DBF
            or 0x4E00 <= first <= 0x9FFF
            or 0xAC00 <= first <= 0xD7AF
        ):
            total += 1
        elif tok[0].isalnum():
            total += max(1, math.ceil(len(tok) / 4))
        else:
            total += max(1, math.ceil(len(tok) / 2))
    return max(0, total)


def serialized_bytes(payload: Any, *, ensure_ascii: bool = False) -> int:
    """Count exact compact JSON serialized UTF-8 bytes including structural overhead."""
    return len(
        json.dumps(
            payload,
            ensure_ascii=ensure_ascii,
            separators=(",", ":"),
        ).encode("utf-8")
    )


def safe_serialized_bytes(payload: Any) -> int:
    """Return compact UTF-8 JSON size (upper-bounded for ASCII-escaping serializers)."""
    return max(
        serialized_bytes(payload, ensure_ascii=False),
        serialized_bytes(payload, ensure_ascii=True),
    )


def truncate_at_boundary(text: str, max_chars: int) -> str:
    """Truncate text cleanly at a whitespace boundary without exceeding max_chars."""
    clean = clean_single_line(text)
    if len(clean) <= max_chars:
        return clean
    if max_chars <= 3:
        return clean[:max_chars]
    cutoff = max_chars - 3
    trimmed = clean[:cutoff].rstrip()
    space = trimmed.rfind(" ")
    if space >= max(12, cutoff // 2):
        trimmed = trimmed[:space].rstrip(" ,;:-")
    return f"{trimmed}..."


def truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    """Truncate text cleanly at a UTF-8 codepoint boundary to fit max_bytes."""
    if max_bytes <= 0:
        return ""
    encoded = text.encode("utf-8")
    if len(encoded) <= max_bytes:
        return text
    suffix = "\n...[truncated]"
    suffix_bytes = len(suffix.encode("utf-8"))
    if max_bytes <= suffix_bytes:
        raw = encoded[:max_bytes]
        while True:
            try:
                return raw.decode("utf-8")
            except UnicodeDecodeError:
                raw = raw[:-1]
    budget = max_bytes - suffix_bytes
    raw = encoded[:budget]
    while True:
        try:
            head = raw.decode("utf-8")
            break
        except UnicodeDecodeError:
            raw = raw[:-1]
    nl = head.rfind("\n")
    if nl >= int(len(head) * 0.7):
        head = head[:nl].rstrip()
    else:
        sp = head.rfind(" ")
        if sp >= int(len(head) * 0.8):
            head = head[:sp].rstrip()
    return f"{head}{suffix}"


def _canonical_url_for_id(url: str) -> str:
    if not url:
        return ""
    parts = urlsplit(url.strip())
    return urlunsplit((parts.scheme.lower(), parts.netloc.lower(), parts.path, parts.query, ""))


def make_slice_id(
    *,
    url: str,
    locator: str,
    kind: str,
    heading_path: str,
    content: str,
) -> str:
    """Build a deterministic, query-independent, cross-process stable slice ID.

    Combines a source-order locator with a SHA-256 fingerprint of URL, kind,
    heading path, and normalized content. Never uses random UUIDs, Python's
    salted hash(), query terms, rank, or presentation order.
    """
    prefix = _KIND_PREFIX.get(kind, "sec")
    loc_slug = re.sub(r"[^a-z0-9_]+", "_", locator.lower()).strip("_")[:48] or "0000"
    payload = "\x1f".join(
        [
            "cf-id-v1",
            _canonical_url_for_id(url),
            kind,
            loc_slug,
            clean_single_line(heading_path),
            normalize_text(content).strip(),
        ]
    ).encode("utf-8")
    digest = hashlib.sha256(payload).hexdigest()[:16]
    slice_id = f"{prefix}-{loc_slug}-{digest}"
    return slice_id[:MAX_SLICE_ID_LEN]


def _valid_iso(year: int, month: int, day: int) -> str | None:
    if not (1900 <= year <= 2100):
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def extract_iso_date(text: str | None) -> str | None:
    """Extract an unambiguous YYYY-MM-DD date from text, or return None."""
    if not text:
        return None
    raw = normalize_text(text).strip()
    m = _ISO_DATE_RE.search(raw)
    if m:
        iso = _valid_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if iso:
            return iso
    m = _SLASH_ISO_RE.search(raw)
    if m:
        iso = _valid_iso(int(m.group(1)), int(m.group(2)), int(m.group(3)))
        if iso:
            return iso
    m = _DMY_RE.search(raw)
    if m:
        iso = _valid_iso(int(m.group(3)), _MONTH_MAP[m.group(2).lower()], int(m.group(1)))
        if iso:
            return iso
    m = _MDY_RE.search(raw)
    if m:
        iso = _valid_iso(int(m.group(3)), _MONTH_MAP[m.group(1).lower()], int(m.group(2)))
        if iso:
            return iso
    return None


def normalize_date_str(raw: str | None) -> str | None:
    """Normalize a metadata date string to strict YYYY-MM-DD or None."""
    return extract_iso_date(raw)


def pick_evidence_date(
    *,
    explicit_date: str | None,
    content: str,
    page_date: str | None,
) -> str | None:
    """Prefer explicit element date metadata, then labeled date, then page date."""
    if explicit_date:
        norm = normalize_date_str(explicit_date)
        if norm:
            return norm
    # Only promote dates explicitly labeled as publication/update/effective headers.
    for match in _EXPLICIT_DATE_LABEL_RE.finditer(content[:600]):
        iso = extract_iso_date(match.group(1))
        if iso:
            return iso
    return normalize_date_str(page_date)


def _redact_warning_detail(detail: str) -> str:
    clean = clean_single_line(detail)
    clean = _SECRET_REDACT_RE.sub(lambda m: f"{m.group(1)}=[redacted]", clean)
    return truncate_at_boundary(clean, MAX_WARNING_DETAIL_LEN)


def sanitize_warning(item: Any) -> WarningItem | None:
    """Normalize a warning dict to allowed code and concise safe detail."""
    if not isinstance(item, dict):
        return None
    raw_code = str(item.get("code") or "other").strip().lower()
    code = raw_code if raw_code in ALLOWED_WARNING_CODES else "other"
    raw_detail = str(item.get("detail") or "").strip()
    if not raw_detail:
        raw_detail = f"Notice: {code.replace('_', ' ')}."
    detail = _redact_warning_detail(raw_detail)
    return {"code": code, "detail": detail}  # type: ignore[typeddict-item]


def merge_warnings(*warning_lists: list[WarningItem]) -> list[WarningItem]:
    """Combine, sanitize, and deduplicate warning lists while preserving order."""
    seen: set[tuple[str, str]] = set()
    merged: list[WarningItem] = []
    for items in warning_lists:
        if not items:
            continue
        for item in items:
            clean = sanitize_warning(item)
            if clean is None:
                continue
            key = (clean["code"], clean["detail"].lower())
            if key in seen:
                continue
            seen.add(key)
            merged.append(clean)
    return merged


def tokenize_for_search(text: str) -> list[str]:
    """Lowercased NFC lexical tokens preserving numbers, hyphenated IDs, and Unicode."""
    if not text:
        return []
    lowered = normalize_text(text).lower()
    return _UNICODE_WORD_RE.findall(lowered)


def query_terms(query: str) -> list[str]:
    """Extract informative deduplicated search terms from a query string."""
    tokens = tokenize_for_search(query)
    if not tokens:
        return []
    filtered = [t for t in tokens if t not in _STOPWORDS or t in _NEGATION_WORDS]
    chosen = filtered if filtered else tokens
    seen: set[str] = set()
    out: list[str] = []
    for tok in chosen:
        if tok not in seen:
            seen.add(tok)
            out.append(tok)
    return out


def extract_query_phrases(query: str) -> list[str]:
    """Extract quoted phrases and consecutive multi-word bigrams for exact-phrase boosts."""
    norm = clean_single_line(query).lower()
    if not norm:
        return []
    phrases: list[str] = []
    seen: set[str] = set()
    for m in _QUOTED_PHRASE_RE.finditer(norm):
        phrase = (m.group(1) or m.group(2) or "").strip()
        if phrase and phrase not in seen:
            seen.add(phrase)
            phrases.append(phrase)
    tokens = [t for t in tokenize_for_search(norm) if len(t) > 1]
    if len(tokens) >= 2:
        for i in range(len(tokens) - 1):
            bg = f"{tokens[i]} {tokens[i + 1]}"
            if bg not in seen:
                seen.add(bg)
                phrases.append(bg)
    return phrases[:16]


def extract_entities(query: str) -> list[str]:
    """Extract identifiers, codes, versions, ISO dates, and capitalized entities."""
    norm = normalize_text(query).strip()
    if not norm:
        return []
    entities: list[str] = []
    seen: set[str] = set()
    for m in _ENTITY_RE.finditer(norm):
        ent = m.group(0).strip()
        key = ent.lower()
        if key not in seen and len(ent) >= 2:
            seen.add(key)
            entities.append(key)
    return entities[:16]
