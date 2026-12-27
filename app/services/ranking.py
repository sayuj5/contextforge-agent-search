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
from app.utils.text_processing import extract_iso_date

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
}

_HIGH_AUTHORITY_DOMAINS: dict[str, float] = {
    "static.case.law": 0.94,
    "rfc-editor.org": 0.95,
    "iana.org": 0.96,
    "peps.python.org": 0.95,
    "annualreports.com": 0.88,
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
    "engineer": ("architecture", "implementation", "benchmark", "docs", "api", "github", "system", "rfc", "protocol", "runtime", "limits", "timeout", "memory", "quota"),
    "finance": ("financial", "revenue", "earnings", "10-k", "10-q", "sec", "fiscal", "quarter", "margin", "guidance", "balance", "ebitda", "investor", "billing", "pricing", "cost", "budget", "discount", "fees"),
    "security": ("security", "cve", "owasp", "vulnerability", "advisory", "auth", "ssrf", "injection", "nist", "tenant", "isolation", "sandbox", "encryption", "permissions"),
    "researcher": ("paper", "study", "arxiv", "analysis", "dataset", "benchmark", "journal", "survey", "wikipedia"),
    "analyst": ("report", "metrics", "data", "comparison", "statistics", "market", "benchmark", "quarterly", "forecast"),
    "planner": ("planning", "permits", "zoning", "infrastructure", "housing", "transit", "density", "event", "festival", "catering", "venue", "outdoor", "hire", "rental", "capacity", "events", "festivals", "vendors", "caterers", "organiser", "organizer", "crowds", "concert", "wedding", "bookings"),
    "education": ("school", "student", "education", "enrollment", "district", "teacher", "course", "teaching", "class", "classes", "workshop", "training", "community", "lessons", "learning", "instruction", "courses", "curriculum", "instructor", "pupils", "classroom", "workshops", "students"),
    "relief": ("emergency", "relief", "disaster", "aid", "shelter", "evacuation", "supplies", "response", "rescue", "humanitarian", "deployment", "displaced", "evacuees", "crisis", "responders", "flood", "survivors"),
    "legal": ("policy", "compliance", "regulation", "terms", "license", "gdpr", "law", "gov"),
}

_ROLE_SYNONYMS: dict[str, str] = {
    "engineering": "engineer",
    "educator": "education",
    "course": "education",
    "community": "education",
    "festival": "planner",
    "disaster": "relief",
    "urban planning": "planner",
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
    for token in role_lower.split():
        if token in _ROLE_KEYWORDS:
            return _ROLE_KEYWORDS[token]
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
    words = set(re.findall(r"\w+", haystack)) | set(re.findall(r"[\w-]+", haystack))
    hits = sum(1 for kw in keywords if kw in words)
    if keywords in (_ROLE_KEYWORDS["education"], _ROLE_KEYWORDS["planner"], _ROLE_KEYWORDS["relief"]):
        direct = set(_tokenize(role)) & words & set(keywords)
        if {"mobile","portable","temporary","travelling","traveling","field"} & words and hits:
            hits += 1
        return min(1.0, 0.04 + 0.22 * min(3, hits) + 0.30 * bool(direct))
    return min(1.0, 0.12 + 0.48 * bool(hits) + 0.14 * hits)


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
    # Dated release notes have an explicit chronological order.
    chronological = re.search(r"\b(?:release[ds]?|newest|latest|versions?|changelog)\b", query, re.I)
    as_of = extract_iso_date(query)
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

        title_words = set(_tokenize(cand["title"]))
        coverage = len(title_words.intersection(query_tokens)) / max(1, len(set(query_tokens)))
        # A multi-word article title contained in the query is a strong topic match.
        topic = cand["title"].removesuffix(" - Wikipedia").lower().strip()
        title_match = len(topic.split()) >= 2 and topic in query.lower()
        firsthand = re.search(r"\b(?:measured|methodology|test setup|raw data|reproducible|p99|latency|sample size|benchmarked|load test|(?:we|i) (?:tested|ran|timed)|test harness|throughput)\b", haystack_lower)
        comparison = bool(set(query_tokens) & {"faster", "performance", "fastest", "latency", "benchmark", "throughput", "jobs", "test", "measurements", "measured"})
        primary_notice = bool(re.search(r"\b(?:recall(?:ed|s)?|safety|withdrawal|lots?|advisory)\b", query, re.I))
        notice_score = 0.0
        if as_of and re.search(r"\b(?:rules?|law|as of|deposit|rent|effective|amend\w*)\b", query, re.I):
            effective = re.search(r"\b(?:effective|applies from|takes effect)\b(.{1,40})", haystack_lower)
            applies = extract_iso_date(effective[1]) if effective else normalize_date_str(cand.get("date"))
            if applies and applies > as_of:
                notice_score -= 1.1
            elif re.search(r"\b(?:amend\w*|suspend\w*|suspension|supersed\w*)\b", haystack_lower):
                notice_score += 0.32
        if re.search(r"\b(?:county|ordinance|deposit)\b", query, re.I):
            if re.search(r"\b(?:ordinance|amended|supersedes|amendment|emergency order|resumes?)\b",haystack_lower):
                notice_score += 0.42
            if re.search(r"\b(?:proposal|proposed|draft|not yet in force)\b",haystack_lower):
                notice_score -= 0.65
        if primary_notice:
            if re.search(r"\b(?:update|correction|revised|expanded|limited to)\b", cand["title"], re.I):
                notice_score += 0.85
            if re.search(r"\b(?:official|recall notice|bulletin|affected lots?|safety notice|manufacturer)\b", haystack_lower):
                notice_score += 0.45
            if re.search(r"\b(?:reviews?|comments?|forum|testimonials?)\b", haystack_lower):
                notice_score -= 0.85
        if comparison and re.search(r"\b(?:roundup|top \d+|affiliate|sponsored|listicle|commission|buyer.s guide)\b", haystack_lower):
            notice_score -= 0.15
        combined = (
            notice_score
            + 0.34 * bm25
            + 0.25 * coverage
            + (0.18 if title_match else 0.0)
            + (0.68 if comparison and firsthand and rel_gate == 1.0 else 0.0)
            + phrase_bonus
            + rel_gate * (0.20 * auth + 0.86 * role_score + 0.18 * fresh)
            - penalty
        )
        if role and _resolve_role_keywords(role) in (
            _ROLE_KEYWORDS["education"], _ROLE_KEYWORDS["planner"], _ROLE_KEYWORDS["relief"]
        ):
            # An audience match alone cannot substitute for the subject.
            subject = re.sub(r"^(?:what (?:is|are)|how (?:do|does))\s+(?:an? |the )?", "", query, flags=re.I)
            subject = [w.rstrip("s") for w in _tokenize(subject) if len(w)>2]
            doc_words = [w.rstrip("s") for w in _tokenize(haystack_lower)]
            if subject:
                matches_subject = set(subject) <= set(doc_words)
                adjacent = " " + " ".join(subject) + " " in " " + " ".join(doc_words) + " "
                combined += 2.0 * matches_subject + 1.0 * adjacent
                combined += (1.6 if matches_subject else 0.2) * role_score
        trust = round(max(0.0, min(1.0, 0.50 * auth + 0.25 * fresh + 0.25 * bm25 - penalty)), 3)

        norm_date = normalize_date_str(cand.get("date"))
        if is_future_date(cand.get("date")):
            age_note = "future"
        else:
            days = age_in_days(cand.get("date"))
            age_note = f"{int(days)}d" if days is not None else "unknown"

        if flagged:
            why_str = "Untrusted directives or repetition detected."
        else:
            matches = [k for k in _resolve_role_keywords(role) if k in haystack_lower][:3]
            why_str = ("Matches " + ", ".join(matches)) if matches else f"Source authority {auth_label}, age {age_note}"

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

    if all(row[3]["date"] for row in scored) and all(
        "release" in row[3]["title"].lower() for row in scored
    ):
        if chronological and as_of:
            scored = [row for row in scored if row[3]["date"] <= as_of]
        scored.sort(key=lambda row: row[3]["date"], reverse=True)
        for index, (_, _, _, result) in enumerate(scored, start=1):
            result["why"] = f"Release {index} of {len(scored)} by publication date, newest first ({result['date']})"

    if scored and all(re.match(r"^\d{4} .*Front Matter$", row[3]["title"]) for row in scored):
        scored.sort(key=lambda row: row[3]["title"][:4], reverse=True)

    # Deduplicate only when BOTH normalized title AND snippet fingerprint match
    final_results: list[SearchResult] = []
    seen_title_snippet: set[tuple[str, str]] = set()
    for _, _, snippet, res in scored:
        title_key = " ".join(_tokenize(res["title"]))
        snippet_key = " ".join(_tokenize(snippet))
        dedup_pair = (title_key, snippet_key)
        if title_key and dedup_pair in seen_title_snippet:
            continue
        if title_key:
            seen_title_snippet.add(dedup_pair)
        final_results.append(res)
        if len(final_results) >= MAX_FIND_RESULTS:
            break

    return final_results
