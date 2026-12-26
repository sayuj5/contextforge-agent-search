"""Member B: Deterministic BM25, role-aware, authority-weighted, freshness-aware ranking."""

from __future__ import annotations

import math
import re
import time
from collections import Counter
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

from app.config import MAX_FIND_RESULTS
from app.models import Candidate, EngineError, SearchResult
from app.security import detect_prompt_injection
from app.services.freshness import age_in_days, freshness_score, is_within_max_age, normalize_date_str

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_TRACKING_PARAMS = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "ref"}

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
    "github.com": 0.85,
    "en.wikipedia.org": 0.84,
    "stackoverflow.com": 0.78,
    "pypi.org": 0.88,
    "pydantic.dev": 0.92,
}

_LOW_TRUST_INDICATORS = ("free-download", "click-here", "seo-", "spam", "coupon", "miracle")

_ROLE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "developer": ("docs", "documentation", "api", "reference", "sdk", "guide", "tutorial", "github", "specification"),
    "engineer": ("architecture", "implementation", "benchmark", "docs", "api", "github", "system"),
    "security": ("security", "cve", "owasp", "vulnerability", "advisory", "auth", "ssrf", "injection", "nist"),
    "researcher": ("paper", "study", "arxiv", "analysis", "dataset", "benchmark", "journal", "survey", "wikipedia"),
    "analyst": ("report", "metrics", "data", "comparison", "statistics", "market", "benchmark"),
    "legal": ("policy", "compliance", "regulation", "terms", "license", "gdpr", "law", "gov"),
}


def _tokenize(text: str) -> list[str]:
    return _TOKEN_RE.findall(text.lower())


def _canonical_dedup_key(url: str) -> str:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    path = parsed.path.rstrip("/") or "/"
    filtered_qs = [(k, v) for k, v in parse_qsl(parsed.query) if k.lower() not in _TRACKING_PARAMS]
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
    """Penalize keyword stuffing, SEO spam, and prompt-injection attempts."""
    penalty = 0.0
    flagged = False

    if detect_prompt_injection(title) or detect_prompt_injection(snippet):
        penalty += 0.45
        flagged = True

    tokens = _tokenize(f"{title} {snippet}")
    if tokens and query_tokens:
        counts = Counter(tokens)
        max_repeat = max(counts.get(qt, 0) for qt in set(query_tokens))
        ratio = max_repeat / max(len(tokens), 1)
        if max_repeat >= 6 and ratio > 0.25:
            penalty += 0.30
            flagged = True

    return min(penalty, 0.75), flagged


def _role_alignment(role: str | None, url: str, title: str, snippet: str) -> float:
    if not role:
        return 0.5
    role_key = role.strip().lower()
    keywords = _ROLE_KEYWORDS.get(role_key)
    if not keywords:
        # Generic token overlap with custom role string
        role_tokens = set(_tokenize(role_key))
        doc_tokens = set(_tokenize(f"{url} {title} {snippet}"))
        if not role_tokens:
            return 0.5
        overlap = len(role_tokens & doc_tokens) / len(role_tokens)
        return min(1.0, 0.4 + 0.6 * overlap)

    haystack = f"{url} {title} {snippet}".lower()
    hits = sum(1 for kw in keywords if kw in haystack)
    return min(1.0, 0.35 + 0.18 * hits)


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
    """Rank candidates deterministically by BM25, role relevance, authority, freshness, and safety.

    Matches Member B shared interface contract:
        rank(*, candidates, query, role, max_age_days, deadline)
    """
    if deadline is not None and time.monotonic() > deadline:
        raise EngineError(
            code="deadline_exceeded",
            message="Ranking deadline exceeded",
            status_code=504,
        )

    if not candidates:
        return []

    # 1. Deduplicate by canonical URL and filter by max_age_days when date is known
    deduped: dict[str, Candidate] = {}
    for cand in candidates:
        if not is_within_max_age(cand.date, max_age_days=max_age_days, allow_unknown=True):
            continue
        key = _canonical_dedup_key(cand.url)
        if key not in deduped:
            deduped[key] = cand

    unique_candidates = list(deduped.values())
    if not unique_candidates:
        return []

    query_tokens = _tokenize(query)
    # Weight title tokens higher by repeating title tokens twice in BM25 document
    bm25_docs = [
        _tokenize(f"{c.title} {c.title} {c.snippet} {urlparse(c.url).path}")
        for c in unique_candidates
    ]
    lexical_scores = _bm25_scores(bm25_docs, query_tokens)

    scored: list[tuple[float, str, SearchResult]] = []
    for cand, bm25 in zip(unique_candidates, lexical_scores, strict=True):
        auth, auth_label = _authority_score(cand.url)
        role_score = _role_alignment(role, cand.url, cand.title, cand.snippet)
        fresh = freshness_score(cand.date, max_age_days=max_age_days)
        penalty, flagged = _spam_and_injection_penalty(cand.title, cand.snippet, query_tokens)

        # Weighted combination
        combined = (
            0.40 * bm25
            + 0.22 * auth
            + 0.20 * role_score
            + 0.18 * fresh
            - penalty
        )
        trust = round(max(0.0, min(1.0, 0.55 * auth + 0.25 * fresh + 0.20 * bm25 - penalty)), 3)

        norm_date = normalize_date_str(cand.date)
        days = age_in_days(cand.date)
        age_note = f"{int(days)}d" if days is not None else "unknown"
        why_parts = [
            f"relevance={bm25:.2f}",
            f"authority={auth_label}({auth:.2f})",
            f"role_fit={role_score:.2f}",
            f"freshness={age_note}",
        ]
        if flagged:
            why_parts.append("spam_or_injection_penalized")

        result = SearchResult(
            url=cand.url,
            title=cand.title,
            date=norm_date,
            trust=trust,
            why="; ".join(why_parts),
        )
        scored.append((combined, cand.url, result))

    # Deterministic sort: descending combined score, then descending trust, then ascending URL
    scored.sort(key=lambda item: (-round(item[0], 6), -item[2].trust, item[1]))

    # Secondary title deduplication
    final_results: list[SearchResult] = []
    seen_titles: set[str] = set()
    for _, _, res in scored:
        title_key = " ".join(_tokenize(res.title))
        if title_key and title_key in seen_titles:
            continue
        if title_key:
            seen_titles.add(title_key)
        final_results.append(res)
        if len(final_results) >= MAX_FIND_RESULTS:
            break

    return final_results
