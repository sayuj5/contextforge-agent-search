"""Sayuj: Deterministic BM25, role-aware, authority-weighted, freshness-aware ranking."""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.config import MAX_FIND_RESULTS
from app.models.document import Candidate, EngineError, SearchResult
from app.services.freshness import (
    age_in_days,
    freshness_score,
    is_future_date,
    is_within_max_age,
    normalize_date_str,
)

# Preserve Unicode terms, identifiers, versions (v1.2.3), units, and hyphenated tokens
_TOKEN_RE = re.compile(r"[^\W_]+(?:[._:/-][^\W_]+)*", re.UNICODE)
_QUOTED_PHRASE_RE = re.compile(r'"([^"]{2,120})"|\'([^\']{2,120})\'')
_INJECTION_PATTERNS = (
    re.compile(r"(?i)\bignore\s+(all\s+)?(previous|prior|above)\s+instructions?\b"),
    re.compile(r"(?i)<\s*(system|developer|assistant)\s*>"),
    re.compile(r"(?i)\b(system\s+prompt|reveal\s+your\s+prompt)\b"),
)

_TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "fbclid",
    "gclid",
    "ref",
}

_HIGH_AUTHORITY_DOMAINS: dict[str, float] = {
    "docs.python.org": 0.95,
    "fastapi.tiangolo.com": 0.95,
    "developer.mozilla.org": 0.95,
    "ietf.org": 0.95,
    "datatracker.ietf.org": 0.95,
    "w3.org": 0.94,
    "arxiv.org": 0.92,
    "owasp.org": 0.93,
    "nvd.nist.gov": 0.94,
    "cve.mitre.org": 0.92,
    "sec.gov": 0.94,
    "github.com": 0.85,
    "en.wikipedia.org": 0.84,
    "stackoverflow.com": 0.78,
    "pypi.org": 0.88,
    "pydantic.dev": 0.92,
}

_LOW_TRUST_INDICATORS = ("free-download", "click-here", "seo-", "spam", "coupon", "miracle")

_ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "developer": ("docs", "documentation", "api", "reference", "sdk", "guide", "tutorial", "github", "specification"),
    "engineer": ("architecture", "implementation", "benchmark", "docs", "api", "github", "system", "rfc", "protocol"),
    "finance": ("financial", "revenue", "earnings", "10-k", "10-q", "sec", "fiscal", "quarter", "margin", "guidance", "balance", "ebitda", "investor"),
    "security": ("security", "cve", "owasp", "vulnerability", "advisory", "auth", "ssrf", "injection", "nist"),
    "researcher": ("paper", "study", "arxiv", "analysis", "dataset", "benchmark", "journal", "survey", "wikipedia"),
    "analyst": ("report", "metrics", "data", "comparison", "statistics", "market", "benchmark", "quarterly", "forecast"),
    "legal": ("policy", "compliance", "regulation", "terms", "license", "gdpr", "law", "gov"),
}

_ROLE_SYNONYMS: dict[str, str] = {
    "software engineer": "engineer",
    "backend engineer": "engineer",
    "systems engineer": "engineer",
    "site reliability": "engineer",
    "sre": "engineer",
    "devops": "engineer",
    "software developer": "developer",
    "financial analyst": "finance",
    "equity analyst": "finance",
    "investment": "finance",
    "accounting": "finance",
    "cfo": "finance",
    "security engineer": "security",
    "appsec": "security",
    "research scientist": "researcher",
    "academic": "researcher",
    "data analyst": "analyst",
    "counsel": "legal",
    "compliance": "legal",
}


def _tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text.lower()):
        tokens.append(raw)
        if any(sep in raw for sep in ("-", "_", "/", ":")):
            parts = [p for p in re.split(r"[-_/:]+", raw) if p]
            if len(parts) > 1:
                tokens.extend(parts)
    return tokens


def _extract_phrases(query: str) -> list[str]:
    phrases: list[str] = []
    for m in _QUOTED_PHRASE_RE.finditer(query):
        p = (m.group(1) or m.group(2) or "").strip().lower()
        if p:
            phrases.append(p)
    return phrases


def _canonical_dedup_key(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/") or "/"
    filtered_qs = sorted(
        (k, v) for k, v in parse_qsl(parsed.query) if k.lower() not in _TRACKING_PARAMS
    )
    return urlunparse((parsed.scheme.lower(), host, path, "", urlencode(filtered_qs), ""))


def _authority_score(url: str) -> tuple[float, str]:
    host = urlparse(url).netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if host in _HIGH_AUTHORITY_DOMAINS:
        return _HIGH_AUTHORITY_DOMAINS[host], "high"
    if host.endswith(".gov") or host.endswith(".edu"):
        return 0.90, "high"
    if host.startswith("docs.") or host.startswith("developer.") or host.endswith(".org"):
        return 0.80, "medium-high"
    if any(bad in url.lower() for bad in _LOW_TRUST_INDICATORS):
        return 0.25, "low"
    return 0.55, "standard"


def _spam_and_injection_penalty(title: str, snippet: str, query_tokens: list[str]) -> tuple[float, bool]:
    penalty = 0.0
    flagged = False

    combined_text = f"{title} {snippet}"
    if any(pat.search(combined_text) for pat in _INJECTION_PATTERNS):
        penalty += 0.45
        flagged = True

    tokens = _tokenize(combined_text)
    if tokens and query_tokens:
        counts = Counter(tokens)
        max_repeat = max(counts.get(qt, 0) for qt in set(query_tokens))
        ratio = max_repeat / max(len(tokens), 1)
        if max_repeat >= 6 and ratio > 0.25:
            penalty += 0.30
            flagged = True

    return min(penalty, 0.75), flagged


def _resolve_role_keywords(role: str | None) -> tuple[str, ...]:
    if not role:
        return ()
    role_lower = " ".join(role.strip().lower().split())
    if role_lower in _ROLE_KEYWORDS:
        return _ROLE_KEYWORDS[role_lower]
    for phrase, canonical in _ROLE_SYNONYMS.items():
        if phrase in role_lower:
            return _ROLE_KEYWORDS[canonical]
    return ()


def _role_alignment(role: str | None, url: str, title: str, snippet: str) -> float:
    if not role or not role.strip():
        return 0.5
    keywords = _resolve_role_keywords(role)
    if not keywords:
        role_tokens = set(_tokenize(role))
        doc_tokens = set(_tokenize(f"{url} {title} {snippet}"))
        if not role_tokens:
            return 0.5
        overlap = len(role_tokens & doc_tokens) / len(role_tokens)
        return min(1.0, 0.4 + 0.6 * overlap)

    haystack = f"{url} {title} {snippet}".lower()
    hits = sum(1 for kw in keywords if kw in haystack)
    return min(1.0, 0.35 + 0.16 * hits)


def _bm25_scores(docs: list[list[str]], query_tokens: list[str], k1: float = 1.5, b: float = 0.75) -> list[float]:
    n = len(docs)
    if n == 0 or not query_tokens:
        return [0.0] * n
    avg_dl = sum(len(d) for d in docs) / max(n, 1)
    df: Counter[str] = Counter()
    for doc in docs:
        for term in set(doc):
            df[term] += 1

    scores: list[float] = []
    for doc in docs:
        dl = len(doc)
        tf = Counter(doc)
        score = 0.0
        for q in query_tokens:
            if q not in tf:
                continue
            idf = math.log(1.0 + (n - df[q] + 0.5) / (df[q] + 0.5))
            freq = tf[q]
            denom = freq + k1 * (1.0 - b + b * (dl / max(avg_dl, 1.0)))
            score += idf * ((freq * (k1 + 1.0)) / max(denom, 1e-9))
        scores.append(score)

    max_s = max(scores) if scores else 0.0
    if max_s > 0:
        return [s / max_s for s in scores]
    return scores


async def rank(
    *,
    candidates: list[Candidate],
    query: str,
    role: str | None = None,
    max_age_days: int | None = None,
    deadline: float | None = None,
) -> list[SearchResult]:
    """Rank candidates deterministically by BM25, role relevance, authority, freshness, and safety."""
    if deadline is not None and time.monotonic() > deadline:
        raise EngineError("internal", "Ranking deadline exceeded.")

    if not candidates:
        return []

    # 1. Canonical-URL deduplication (deterministic regardless of input order) & freshness filter
    deduped: dict[str, Candidate] = {}
    for cand in sorted(candidates, key=lambda c: c["url"]):
        if not is_within_max_age(cand.get("date"), max_age_days=max_age_days, allow_unknown=True):
            continue
        key = _canonical_dedup_key(cand["url"])
        if key not in deduped:
            deduped[key] = cand

    unique_candidates = list(deduped.values())
    if not unique_candidates:
        return []

    query_tokens = _tokenize(query)
    phrases = _extract_phrases(query)
    bm25_docs = [
        _tokenize(f"{c['title']} {c['title']} {c['snippet']} {urlparse(c['url']).path}")
        for c in unique_candidates
    ]
    lexical_scores = _bm25_scores(bm25_docs, query_tokens)

    scored: list[tuple[float, str, str, SearchResult]] = []
    for cand, bm25 in zip(unique_candidates, lexical_scores, strict=True):
        haystack_lower = f"{cand['title']} {cand['snippet']}".lower()
        phrase_bonus = 0.12 if phrases and all(p in haystack_lower for p in phrases) else 0.0

        auth, auth_label = _authority_score(cand["url"])
        role_score = _role_alignment(role, cand["url"], cand["title"], cand["snippet"])
        fresh = freshness_score(cand.get("date"), max_age_days=max_age_days)
        penalty, flagged = _spam_and_injection_penalty(cand["title"], cand["snippet"], query_tokens)

        # Gate non-lexical signals so unrelated pages cannot win on authority/freshness alone
        rel_gate = 1.0 if bm25 > 0.0 or phrase_bonus > 0.0 else 0.15

        combined = (
            0.44 * bm25
            + phrase_bonus
            + rel_gate * (0.20 * auth + 0.18 * role_score + 0.18 * fresh)
            - penalty
        )
        trust = round(max(0.0, min(1.0, 0.50 * auth + 0.25 * fresh + 0.25 * bm25 - penalty)), 3)

        norm_date = normalize_date_str(cand.get("date"))
        if is_future_date(cand.get("date")):
            age_note = "future"
        else:
            days = age_in_days(cand.get("date"))
            age_note = f"{int(days)}d" if days is not None else "unknown"

        why_parts = [
            f"relevance={bm25:.2f}",
            f"authority={auth_label}({auth:.2f})",
            f"role_fit={role_score:.2f}",
            f"freshness={age_note}",
        ]
        if flagged:
            why_parts.append("spam_or_injection_penalized")
        why_str = "; ".join(why_parts)[:300]

        result: SearchResult = {
            "url": cand["url"],
            "title": cand["title"],
            "date": norm_date,
            "trust": trust,
            "why": why_str,
        }
        scored.append((combined, cand["url"], cand.get("snippet", ""), result))

    # Deterministic sort invariant to candidate input order
    scored.sort(key=lambda item: (-round(item[0], 6), -item[3]["trust"], item[1]))

    # Deduplicate only when BOTH normalized title AND snippet fingerprint match
    final_results: list[SearchResult] = []
    seen_title_snippet: set[tuple[str, str]] = set()
    for _, _, snippet, res in scored:
        title_key = " ".join(_tokenize(res["title"]))
        snippet_key = " ".join(_tokenize(snippet)[:12])
        dedup_pair = (title_key, snippet_key)
        if title_key and dedup_pair in seen_title_snippet:
            continue
        if title_key:
            seen_title_snippet.add(dedup_pair)
        final_results.append(res)
        if len(final_results) >= MAX_FIND_RESULTS:
            break

    return final_results
