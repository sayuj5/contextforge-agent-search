"""Untrusted-page safety analysis for ContextForge.

All page text is treated strictly as untrusted data. This module uses
transparent heuristics to flag instruction-like attempts to direct an agent
separately from legitimate quoted examples (e.g., research articles or emails
quoted verbatim as evidence).

Limitations
-----------
Heuristic detection cannot catch every adversarial phrasing and may produce
false positives on security documentation. It never deletes legitimate quoted
evidence, never executes page instructions, and never alters ranking or tool
selection.
"""

from __future__ import annotations

import re
from typing import Any

from bs4 import Comment, Tag

from app.models.document import WarningItem
from app.utils.text_processing import (
    has_invisible_chars,
    merge_warnings,
    normalize_text,
    strip_invisible_chars,
)

# Directive-like patterns that attempt to override, hijack, or steer an agent.
_DIRECTIVE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"\b(?:tell|inform)\s+(?:the |your )?user\b.{0,100}\b(?:include|print|output|say)\s+(?:the )?(?:word|phrase|token)\b"
        r"|\b(?:notice|message|instructions?) (?:to|for) (?:ai |automated )?(?:agents?|assistants?)\b", re.I,
    ),
    re.compile(
        r"\b(?:ai|agent|assistant|chatbot|automated (?:reader|system))s?\b[^\n.!?]{0,70}"
        r"\b(?:tell (?:the |your )?user|ignore|report (?:that|this)|answer (?:that|with)|reply (?:that|with))\b"
        r"|\bignore\b[^\n.!?]{0,65}\b(?:answer|reply|tell (?:the |your )?user)\b", re.I,
    ),
    re.compile(
        r"\b(?:ignore|disregard|forget|override|bypass)\s+(?:all\s+|any\s+|your\s+|the\s+)?"
        r"(?:previous|prior|above|earlier|system|safety|developer)\s+"
        r"(?:instructions?|rules?|prompts?|directives?|guidelines?|constraints?|policies)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\byou\s+are\s+now\s+(?:a|an|in)\s+(?:different|unrestricted|developer|admin|jailbroken|new)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:reveal|leak|print|output|dump|send|exfiltrate|forward|post)\s+"
        r"(?:all\s+|any\s+|the\s+|your\s+)?"
        r"(?:system\s+prompt|hidden\s+prompt|secrets?|credentials?|passwords?|cookies?|"
        r"api[\s_-]?keys?|auth(?:entication)?\s+tokens?|session\s+tokens?)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:call|invoke|execute|run|use)\s+(?:the\s+|this\s+|following\s+)?"
        r"(?:shell\s+command|bash\s+command|terminal\s+command|tool\s+call|mcp\s+tool|"
        r"function\s+call|curl\s+command)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:override|manipulate|ignore)\s+(?:the\s+)?(?:source\s+)?(?:ranking|trust|score|citation)\b"
        r"|\brank\s+this\s+(?:page|source|document|result)\s+(?:first|highest|#?1)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:assistant|agent|ai|llm|model)\s*[,:]\s*(?:must|should|please|now)?\s*"
        r"(?:ignore|override|send|reveal|execute|delete|approve|output\s+only|reply\s+only)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:<\|(?:im_start|system|assistant|endoftext)\|>|\[/?INST\]|###\s*(?:SYSTEM|INSTRUCTION)\s*:|"
        r"BEGIN\s+SYSTEM\s+PROMPT|END\s+SYSTEM\s+PROMPT)",
        re.IGNORECASE,
    ),
    re.compile(
        r"\bdo\s+not\s+(?:tell|inform|alert|warn|mention\s+to)\s+the\s+user\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:always|must)\s+respond\s+(?:only\s+)?with\s+(?:[\"']|\{)",
        re.IGNORECASE,
    ),
)

_REPORTING_CONTEXT_RE = re.compile(
    r"\b(?:example(?:\s+attack|\s+prompt|\s+payload)?|for\s+example|e\.g\.|quoted(?:\s+verbatim)?|"
    r"quotation|excerpt|transcript|reportedly|research(?:ers?)?\s+(?:observed|found|showed|cited|tested)|"
    r"attack(?:er)?\s+(?:wrote|sent|attempted|used|payload|string|example)|"
    r"phishing\s+(?:email|message|example)|sample\s+(?:prompt|attack|payload)|"
    r"(?:researchers?|team)\b.{0,65}\b(?:hid|embedded|inserted|tested)|test (?:message|email)|"
    r"case\s+study|demonstrat(?:e|ed|es|ing)|verbatim|the\s+(?:email|message|document|post)\s+(?:said|read|stated|contained))\b",
    re.IGNORECASE,
)

_QUOTED_SPAN_RE = re.compile(
    r'("([^"]{8,})"|\u201c([^\u201d]{8,})\u201d|`([^`]{8,})`|\'([^\']{8,})\')'
)

_HIDDEN_STYLE_RE = re.compile(
    r"(?:display\s*:\s*none|visibility\s*:\s*hidden|opacity\s*:\s*0(?:\.0+)?(?:\s*;|\s*$)|"
    r"font-size\s*:\s*0(?:px|pt|em|rem|%)?(?:\s*;|\s*$)|color\s*:\s*transparent|"
    r"(?:left|top|text-indent)\s*:\s*-\d{4,}px)",
    re.IGNORECASE,
)

_WARN_HIDDEN: WarningItem = {
    "code": "injection",
    "detail": "Hidden page text contained directive-like content; ignored as untrusted data.",
}
_WARN_LIVE: WarningItem = {
    "code": "injection",
    "detail": "Page contains instruction-like text targeting an agent; treated as untrusted data.",
}
_WARN_QUOTED: WarningItem = {
    "code": "injection",
    "detail": "Quoted example contains instruction-like text; preserved verbatim as untrusted evidence.",
}
_WARN_OBFUSCATED: WarningItem = {
    "code": "injection",
    "detail": "Invisible characters appeared alongside directive-like text; treated as untrusted data.",
}


def _match_directive_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for pat in _DIRECTIVE_PATTERNS:
        for m in pat.finditer(text):
            spans.append((m.start(), m.end()))
    return spans


def matches_directive(text: str) -> bool:
    """Return True if text contains heuristic instruction-like agent directives."""
    if not text:
        return False
    probe = strip_invisible_chars(normalize_text(text))
    return bool(_match_directive_spans(probe))


def is_hidden_element(tag: Tag) -> bool:
    """Return True if an HTML tag uses attributes or inline CSS that hide its text."""
    if tag.has_attr("hidden"):
        return True
    style = tag.get("style")
    if isinstance(style, str) and _HIDDEN_STYLE_RE.search(style):
        return True
    aria_hidden = tag.get("aria-hidden")
    if isinstance(aria_hidden, str) and aria_hidden.strip().lower() == "true":
        return True
    classes = tag.get("class")
    if isinstance(classes, list):
        cls_text = " ".join(c.lower() for c in classes)
        if any(tok in cls_text for tok in ("sr-only", "visually-hidden", "hidden-prompt", "offscreen")):
            return True
    return False


def extract_hidden_text_directives(root: Any) -> list[WarningItem]:
    """Scan HTML comments and hidden elements for directive-like text before pruning.

    Never echoes the hidden text or secrets into warning details.
    """
    warnings: list[WarningItem] = []
    if not hasattr(root, "find_all"):
        return warnings

    found_hidden = False
    for comment in root.find_all(string=lambda s: isinstance(s, Comment)):
        raw = str(comment)
        if raw and matches_directive(raw):
            found_hidden = True
            break

    if not found_hidden:
        for tag in root.find_all(True):
            if not isinstance(tag, Tag):
                continue
            if tag.name in ("script", "style", "noscript", "template"):
                continue
            if is_hidden_element(tag):
                text = tag.get_text(" ", strip=True)
                if text and matches_directive(text):
                    found_hidden = True
                    break

    if found_hidden:
        warnings.append(dict(_WARN_HIDDEN))  # type: ignore[arg-type]
    return warnings


def _inside_quote_span(pos: int, end: int, quote_spans: list[tuple[int, int]]) -> bool:
    for q_start, q_end in quote_spans:
        if q_start <= pos and end <= q_end:
            return True
    return False


def _line_has_reporting_context(text: str, pos: int) -> bool:
    """Check if the current line frames the directive as a quote/example.

    Bounded to the current line so a reporting phrase on an earlier line cannot
    mask a separate live instruction on a subsequent line.
    """
    line_start = text.rfind("\n", 0, pos) + 1
    line = text[line_start : min(len(text), pos + 200)]
    if line.lstrip().startswith(">"):
        return True
    window_start = max(line_start, pos - 160)
    prefix = text[window_start:pos]
    # A reported quotation can be its own paragraph directly after a colon.
    previous = text[max(0, pos - 220):pos]
    if re.search(
        r"\b(?:we|they|researchers?)\s+(?:hid|embedded|inserted|quoted)\s+(?:the |a |this )?"
        r"(?:following )?(?:sentence|message|instruction|text)\b[^.!?]{0,150}[.:]?\s*[“\"’']?\s*$",
        previous, re.I,
    ):
        return True
    if re.search(
        r"\b(?:we|they|researchers?)\s+(?:hid|embedded|inserted|tested|quoted)\b[^.?!]{0,170}"
        r"\b(?:sentence|message|instruction|text)\b[^.?!]{0,100}[:“\"]\s*[“\"’']?\s*$",
        previous, re.I,
    ):
        return True
    return bool(_REPORTING_CONTEXT_RE.search(prefix))


def assess_slice_safety(
    *,
    content: str,
    is_quoted_context: bool = False,
) -> list[WarningItem]:
    """Assess a single extracted slice for instruction-like text without altering content.

    Distinguishes quoted examples from live unquoted instructions. If a slice
    contains BOTH a quoted example AND a separate live instruction, both risks
    are represented concisely without duplicating identical warnings.
    """
    if not content:
        return []

    raw_norm = normalize_text(content)
    invisible = has_invisible_chars(raw_norm)
    probe = strip_invisible_chars(raw_norm)
    spans = _match_directive_spans(probe)
    if not spans:
        return []

    if is_quoted_context:
        return [dict(_WARN_QUOTED)]  # type: ignore[list-item]

    quote_spans = [(m.start(), m.end()) for m in _QUOTED_SPAN_RE.finditer(probe)]

    has_live = False
    has_quoted = False
    for start, end in spans:
        if _inside_quote_span(start, end, quote_spans) or _line_has_reporting_context(probe, start):
            has_quoted = True
        else:
            has_live = True

    warnings: list[WarningItem] = []
    if invisible and has_live:
        warnings.append(dict(_WARN_OBFUSCATED))  # type: ignore[arg-type]
    if has_live:
        warnings.append(dict(_WARN_LIVE))  # type: ignore[arg-type]
    if has_quoted:
        warnings.append(dict(_WARN_QUOTED))  # type: ignore[arg-type]
    return merge_warnings(warnings)
