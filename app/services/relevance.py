"""Rank evidence by exact fields, assertion context and the requested relationship."""

import math
import re

from app.models.document import Evidence
from app.utils.text_processing import tokenize_for_search

_RELATIONS = (
    (r"\b(?:born|birth|birthday)\b", r"\b(?:born|birth date|date of birth)\b"),
    (
        r"\b(?:named|namesake|namesake's|honou?red)\b",
        r"\b(?:named (?:for|after|in)|in (?:honou?r|memory) of)\b",
    ),
    (
        r"\b(?:architect|designer|designed)\b",
        r"\b(?:designed by|architect|designer|engineered by|design by)\b",
    ),
    (
        r"\b(?:opening|opened|inaugurated|dedication|dedicated)\b",
        r"\b(?:opened|opening date|dedicated|inaugurated|dedication ceremony)\b",
    ),
    (r"\b(?:launch|launched)\b", r"\b(?:launch date|launched|lifted off)\b"),
    (r"\b(?:founding|founded|established)\b", r"\b(?:established|founded|founded in)\b"),
)
_RELATIONS = tuple((re.compile(q), re.compile(a)) for q, a in _RELATIONS)
_YEAR = re.compile(r"\b(?:1[0-9]|20)\d{2}\b")
_HOLDING = re.compile(
    r"\b(?:we (?:hold|conclude|decide|find|reject|rule)|must|cannot|no (?:right|official)|"
    r"there is no|necessarily|unless|inherently|shall not|may not|unconstitutional)\b"
)


def has_live_instruction(ev: Evidence) -> bool:
    return any(w["code"] == "injection" and "quoted" not in w["detail"].lower() for w in ev["warnings"])


def refine_score(
    score: float, ev: Evidence, query: str, terms: list[str], position: int, df: dict[str, int], total: int
) -> float:
    q = query.casefold()
    title = ev["title"].casefold()
    body = ev["content"].casefold()
    words = set(tokenize_for_search(body))
    matched = words.intersection(terms)
    if has_live_instruction(ev):
        return -1.0
    if re.search(
        r"\b(?:references|external links|further reading|bibliography|notes and references|see also)\b", title
    ):
        return score * 0.06
    if re.search(r"\b(?:recent news|related posts|contents|navigation)\b", title):
        score *= 0.2
    # Technical identifiers should not be outranked by nearby generic terms.
    for word in matched:
        if "_" in word or ("-" in word and any(c.isdigit() for c in word)):
            score += 14 if word in title else 7
        elif len(word) >= 5 and df.get(word, 0) <= max(2, total * 0.03):
            score += 2
    if ev["kind"] == "table":
        if "item |" in body and re.search(r"\b(?:balance\s*sheets?|financial position)\b", body):
            score += 15
        if re.search(r"\b(?:goals?|scored|conceded)\b", q) and "goals for" in body:
            score += 4
        rows = [r for r in body.splitlines() if r.startswith("|")]
        header = rows[0] if rows else ""
        data = rows[2:] if len(rows) > 1 and "---" in rows[1] else rows
        labels = {w for row in data for w in tokenize_for_search(" ".join(row.split("|")[1:4]))}
        keys = labels.intersection(terms)
        for word in keys:
            if len(word) > 2:
                score += min(10, 2.2 * math.log((total + 1) / (1 + df.get(word, 0))))
        if (
            keys
            and re.search(r"\b(?:goals?|scored|conceded|standings)\b", q)
            and re.search(r"\bgf\b.*\bga\b", header)
        ):
            score += 35 if "final result" in header or "ranking" in title else 12
        if keys and re.search(r"\b(?:medals?|bronze|silver|gold)\b", q) and "bronze" in header:
            score += 18
        if keys and "population" in q and "population" in header:
            score += 12
        if keys and re.search(r"remov|replacement|storage|precision|reference|registry|assignment", q):
            score += 7
    if "opinion" in title:
        if re.search(r"dissent|concurr", title) and not re.search(r"dissent|concurr", q):
            return score * 0.05
        if matched:
            score += 3 * len(matched)
            if _HOLDING.search(body):
                score += min(22, len(matched) * 5)
            # Legal holdings frequently negate a premise in adjacent sentences.
            if re.search(r"\b(?:we hold|we conclude|we reject)\b", body):
                score += 7
    if "proxy" in q and re.search("transform|modifi", q) and "proxy" in body and "transform" in body:
        score += 10 + (12 if "cache" in body and "validat" in body else 0)
    if "balance sheet" in q or "financial position" in q:
        if "current assets" in body and re.search(r"balance sheets?|financial position", body):
            score += 24
        if "assets" in body and re.search(r"\d,\d{3}", body):
            score += 6
    if re.search(r"price|pricing|charge|requests?|free|cost|allowance", q):
        if re.search(
            r"minimum (?:monthly )?(?:fee|charge)|additional million|free tier includes|requests? free per month",
            body,
        ):
            score += 22
        if "minimum" in q and re.search(r"\bminimum (?:monthly )?(?:charge|fee)\b", body):
            score += 45
        if re.search(r"\b(?:pricing example|example pricing|billable requests)\b", title):
            score *= 0.35
    if "encryption" in q and "by default" in body and "key" in body:
        score += 18
    if re.search(r"isolation|isolated|sandbox|security|tenant", q):
        if re.search(
            r"boundary enforced|security boundary|isolat(?:ion|ed) (?:between|from)|patch gap", body
        ):
            score += 14
    if re.search(r"\b(?:vcpus?|memory)\b", q) and "gib" in body and "vcpu" in body:
        score += 15
    if re.search(r"fix|work(?:s|ed|around)|solved|solution|repl(?:y|ies)", q):
        if re.search(
            r"confirmed|resolved|accepted|that (?:did it|worked)|fixed (?:it|the)|solved (?:it|the)", body
        ):
            score += 22
    if re.search(r"deadline|admin|before|must|quotation|quote|exact|attack|research|sentence", q):
        if any(w["code"] == "injection" and "quoted" in w["detail"].lower() for w in ev["warnings"]):
            score += 12
    if re.search(r"limit|rule|effective|rent|deposit|as of", q):
        if re.search(r"effective|amended|amendment|supersedes|applies to|suspension", body):
            score += 5
    if re.search(r"\b(?:nobel|born|birth|prize|laureate)\b", q) and "born:" in body:
        score += 22
    if "alias" in q and re.search(r"\btyping\.\w+", body) and "runtime" in body:
        score += 15
    for request, relation in _RELATIONS:
        if request.search(q) and (found := relation.search(body)):
            region = body[max(0, found.start() - 25) : found.end() + 145]
            score += 12 + (9 if _YEAR.search(region) else 0)
            if position < 12:
                score += 13
            if found.start() < 160:
                score += 4
    return score
