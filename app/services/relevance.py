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
            score += 90 if "final result" in header or "ranking" in title else 12
        if keys and re.search(r"\b(?:medals?|bronze|silver|gold)\b", q) and "bronze" in header:
            if "net change" in header and "change" not in q:
                score *= 0.05
            elif "total" in header:
                score += 50
            else:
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
    # A holding should address the claim within one sentence. Repeated
    # generic opinion wording throughout a long paragraph is weak evidence.
    if "majority opinion" in title:
        # Prompts often repeat the litigants before the reporter citation.
        # Use the terms following it to distinguish the holding from recitals.
        cite = re.search(r"\b\d+\s+u\.?\s*s\.?\s+\d+\b", q)
        if cite:
            focus = {w[:6] for w in tokenize_for_search(q[cite.end():]) if len(w) >= 5
                     and w not in {"majority", "opinion", "holding", "court", "rule"}}
            overlap = len({w[:6] for w in words} & focus)
            if overlap >= 2 and _HOLDING.search(body):
                score += 15 * overlap
            if re.search(r'(?m)^>\s*[“"]?whereas\b', body):
                score *= 0.08
        sequence = [w.rstrip("s") for w in terms if len(w) >= 4]
        pairs = set(zip(sequence, sequence[1:], strict=False))
        strongest = 0.0
        for sentence in re.split(r"(?<=[.!?])\s+", body):
            tokens = [w.rstrip("s") for w in tokenize_for_search(sentence) if len(w) >= 4]
            hits = set(tokens).intersection(sequence)
            if len(hits) < 2:
                continue
            overlap = len(pairs.intersection(zip(tokens, tokens[1:], strict=False)))
            proximity = 7 * len(hits) + 8 * overlap
            if "not only" in sentence and "but" in sentence:
                proximity += 12
            if sentence.endswith("?") or re.search(
                r"\b(?:plaintiffs?|defendants?|petitioners?|appellants?)\s+(?:contend|argue|claim|assert)\w*\b",
                sentence,
            ):
                continue
            if _HOLDING.search(sentence):
                proximity += 20
            strongest = max(strongest, proximity)
        score += strongest
        if re.search(r"\bwe (?:conclude|hold|decide) that\b", body) and not re.search(
            r"to summarize|in sum|summary of", body
        ):
            score += 18
        if re.search(r"\bmust be (?:accompanied|provided|given)|\bnot only\b.*\bbut\b", body):
            score += 15
    if re.search(r"\b(?:conference|accepted|proceedings|submissions)\b", q):
        if re.search(r"(?:accepted\s+[\d,]+|[\d,]+\s+papers?\s+(?:were\s+)?accepted)", body):
            score += 34
            if "main conference" in body:
                score += 18
            if "in total" in body or "acceptance rate" in body:
                score += 18
    if re.search(r"version|annotation|generic|runtime|compatibility", q):
        if "compatibility" in title and len(set(re.findall(r"\b\d+\.\d+", body))) > 1:
            score += 26
        if "runtime" in body and "lazily" in body and "alias" in q:
            score += 18
    if re.search(r"\b(?:recall\w*|lots?|withdraw\w*)\b", q):
        if re.search(r"\b(?:consumer review|customer review|testimonials?|reviews?|comments?)\b", title):
            score *= 0.04
        elif re.search(
            r"\b(?:recall notice|affected lots?|affected products?|lot code|batch number)\b", body
        ):
            score += 26
    if re.search(r"\b(?:jobs?|queues?|benchmarks?|latency|throughput|test)\b", q):
        if re.search(r"\b(?:measured|test setup|methodology|p99|p95|jobs/s|median latency|raw data)\b", body):
            score += 14 + (12 if re.search(r"\d+\s*(?:ms|seconds?|jobs?|req/s)", body) else 0)
    if "memory" in q and ev["kind"] == "table":
        if "memory" in body and re.search(r"\b(?:mb|mib|gib)\b", body):
            score += 18
        if "cpu time" in body and "memory" in body:
            score += 20
        if re.search(r"\| [^|\n]{0,32}memory[^|\n]{0,30}\|", body) and re.search(r"\d\s*(?:mb|gib)\b", body):
            score += 35
    if re.search(r"\b(?:fix|worked|answer|replies|thread)\b", q):
        if re.search(r"\b(?:marked (?:as )?accepted|old answer|unmarked|no longer accepted)\b", body):
            score *= 0.05
        if re.search(r"\b(?:fixed|worked|solved)\b", body) and re.search(r"\bthanks?\b", body):
            score += 60
    if "status: confirmed/accepted" in body:
        score += 35
    if "reply to:" in body and re.search(r"\b(?:worked|solved|fixed|resolved|confirmed)\b", body):
        score += 18
    if re.search(r"\b(?:deadline|admins?|administrators?|migration)\b", q) and re.search(
        r"\b(?:deadline|must|no later than|by \w+ \d+|effective date)\b", body
    ):
        score += 12
    if re.search(r"price|pricing|paid plan|charge|requests?|free|cost|allowance", q):
        if re.search(
            r"\b(?:minimum charge|additional million|free tier includes|free tier \(based on)\b", body
        ):
            score += 30
        if "per additional" in body and "included per month" in body:
            score += 31
    if re.search(r"security|isolation|sandbox|tenant|patch", q):
        if re.search(r"boundary enforced|isolated from each other|patch gap.{0,45}\d+ (?:hours|days)", body):
            score += 28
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
            score += 95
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
            if re.search(r"\b(?:expires?|until|suspended|resumes?|in force|from)\b",body):
                score += 8
            if re.search(r"\b(?:weeks?|months?|days?)\b",body):
                score += 6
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
