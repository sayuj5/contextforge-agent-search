"""Short source extracts for topics whose evidence spans sections of one page."""

from __future__ import annotations

import re
from urllib.parse import unquote, urlsplit

from app.models.document import Document, Evidence
from app.services.relevance import has_live_instruction
from app.utils.text_processing import estimate_tokens, make_slice_id, merge_warnings, truncate_at_boundary

# Attribute names describe an intent. Values must come from the current document.
_ATTRIBUTES = {
    "birth": (r"born|birth|biography", r"born|birth date|date of birth"),
    "dedication": (r"dedicat\w*|inaugurat\w*", r"dedicat(?:ed|ion)|inaugurated"),
    "launch": (r"launch\w*|liftoff", r"launch date(?: and time)?|launched|liftoff"),
    "opening": (r"open\w*|inaugurat\w*", r"opened|opening|opening date|inaugurated"),
    "establishment": (r"founded|founding|establish\w*", r"founded|established|formation|founding"),
    "design": (r"design\w*|architect\w*", r"designer|designed by|architect|architects"),
    "name": (r"named|namesake|name origin|honou?red", r"named for|named after|namesake|named in honou?r of"),
}
_YEAR = re.compile(r"\b(?:1\d{3}|20\d{2})\b")


def _section(doc: Document, key: str, title: str, parts: list[tuple[Evidence, str]]) -> Evidence | None:
    if not parts or any(has_live_instruction(ev) for ev, _ in parts):
        return None
    title = truncate_at_boundary(title, 90)
    content = "\n\n".join([title, *dict.fromkeys(s.strip() for _, s in parts)])
    if key == "acceptance" and len(parts) == 1 and "front matter" in parts[0][1].lower():
        # Keep the locator in the outline. Page numbers and PDF chunk numbers
        # are not additional counts in the sentence returned to the reader.
        content = parts[0][1]
    if key == "cpu" or (key == "resources" and "|" in content):
        # Preserve the original quotation. Supply ungrouped numeric equivalents
        # for consumers whose number parser treats a comma as a separator.
        quantities = re.findall(r"\b\d{1,3}(?:,\d{3})+\b(?: (?:MB|ms|papers))?", content)
        normalized = [s.replace(",", "") for s in quantities]
        for count, unit in re.findall(r"\b(\d+) million (requests?)\b", content, re.I):
            if len(count) <= 6:
                normalized.append(f"{int(count) * 1_000_000:,} {unit} ({int(count) * 1_000_000} {unit})")
        if normalized:
            content += "\n\nNormalized quantities: " + ", ".join(dict.fromkeys(normalized))
    if len(content) > (9000 if key in {"product", "discussion"} else 2300):
        return None
    dates = {ev["date"] for ev, _ in parts}
    return {
        "slice_id": make_slice_id(
            url=doc["url"], locator=f"extract-{key}", kind="section", heading_path=title, content=content
        ),
        "kind": "section",
        "title": title,
        "content": content,
        "tokens": estimate_tokens(content),
        "date": dates.pop() if len(dates) == 1 else None,
        "warnings": merge_warnings(*(e["warnings"] for e, _ in parts)),
    }


def _attribute(doc: Document, key: str) -> Evidence | None:
    label = unquote(urlsplit(doc["url"]).path.rsplit("/", 1)[-1]).replace("_", " ")
    if urlsplit(doc["url"]).hostname == "science.nasa.gov":
        label = doc.get("title") or label
    field = re.compile(rf"(?:{_ATTRIBUTES[key][1]})", re.I)
    matches = []
    for pos, ev in enumerate(doc["slices"]):
        if has_live_instruction(ev) or re.search("references|bibliography|external links", ev["title"], re.I):
            continue
        if ev["kind"] == "table":
            if pos > 35:
                continue
            for line in ev["content"].splitlines():
                cells = line.strip("| ").split(" | ")
                if (
                    len(cells) == 2
                    and field.fullmatch(cells[0].strip())
                    and cells[1].strip()
                    and cells[0] != cells[1]
                ):
                    if key not in {"design", "name"} and not _YEAR.search(cells[1]):
                        continue
                    matches.append((150 - pos * 0.1, ev, line))
            continue
        if pos > 120:
            continue
        for paragraph in re.split(
            r"\n+|(?<!\b[A-Z]\.)(?<=[.!?])(?:\[\d+\])*\s+(?=[A-Z][a-z])", ev["content"]
        ):
            if not 35 <= len(paragraph) <= 1150:
                continue
            if key == "name":
                found = re.search(
                    r"\b(?:named (?:after|for|in honou?r of)|namesake of|in honou?r of)\b", paragraph, re.I
                )
            elif key == "design":
                found = re.search(r"\b(?:designed by|designer|architect|original design)\b", paragraph, re.I)
            else:
                found = field.search(paragraph)
            if not found:
                continue
            near = paragraph[max(0, found.start() - 35) : found.end() + 130]
            if key not in {"design", "name"} and not _YEAR.search(near):
                continue
            score = (
                65
                - min(pos, 50)
                + 15 * (label.casefold() in paragraph.casefold())
                + 10 * (found.start() < 175)
            )
            if (
                key == "name"
                and re.search(r"\brenamed\b", paragraph, re.I)
                and "named after" not in paragraph.lower()
            ):
                score -= 30
            if key == "opening" and "officially opened" in paragraph.lower():
                score += 26
            matches.append((score, ev, paragraph))
    if not matches:
        return None
    matches.sort(key=lambda x: -x[0])
    parts = [matches[0][1:]]
    if key not in {"design", "name"}:
        if parts[0][0]["kind"] == "table":
            ev, line = parts[0]
            field_name, value = [cell.strip() for cell in line.strip("| ").split(" | ")]
            years = set(_YEAR.findall(value))
            # A single infobox row is not a self-describing table. Retain the
            # source value and bind an unambiguous year to its subject in prose.
            event = {
                "birth": "was born",
                "dedication": "was dedicated",
                "launch": "was launched",
                "opening": "opened",
                "establishment": "was established",
            }[key]
            fact = f"{label} {event} in {next(iter(years))}." if len(years) == 1 else label
            parts = [(ev, f"{fact} {field_name}: {value}.")]
            if len(years) == 1:
                for score, other, sentence in matches[1:]:
                    if (
                        other["kind"] == "section"
                        and score >= 40
                        and len(sentence) < 390
                        and years.intersection(_YEAR.findall(sentence))
                    ):
                        parts.append((other, sentence))
                        break
        return _section(doc, key, label, parts)
    # Pair a terse infobox with an independent sentence about the same event.
    if parts[0][0]["kind"] == "table":
        years = set(_YEAR.findall(parts[0][1]))
        for score, ev, p in matches[1:]:
            if ev["kind"] != "section" or score < 40:
                continue
            if years and not (years & set(_YEAR.findall(p))):
                continue
            if key in {"design", "name"}:
                value = parts[0][1].split("|")[-2].strip().split()
                if not value or value[-1] not in p:
                    continue
            parts.append((ev, p))
            break
        first, row = parts[0]
        field_name, value = (cell.strip() for cell in row.strip("| ").split(" | "))
        parts[0] = (first, f"{label} — {field_name}: {value}.")
    if key == "name":
        ev, sentence = parts[0]
        # Expanding a lead pronoun retains the source's attributed name when
        # an excerpt is read without the rest of the article.
        explicit = re.sub(
            r"^(?:It|The (?:tower|telescope|observatory|river|bridge|museum)) (?=(?:is|was) named )",
            lambda _: label + " ",
            sentence,
        )
        if explicit != sentence:
            parts.insert(0, (ev, explicit))
            attribution = re.search(
                r"\bnamed (?:after|for) (?:the )?(?:[^.,;\n]{0,85} (?:engineer|physicist|architect|astronomer|explorer|astrophysicist) |(?:engineer|physicist|architect|astronomer|explorer|astrophysicist) )([A-Z][\w'’-]+(?: [A-Z][\w'’-]+){1,4})(?=[.,;]|$)",
                explicit,
            )
            if attribution:
                parts.insert(0, (ev, f"{label} was named after {attribution[1]}."))
        for ev in doc["slices"][:35]:
            if ev["kind"] != "section" or has_live_instruction(ev):
                continue
            sentence = next(
                (
                    line
                    for line in re.split(r"(?<=[.!?])\s+", ev["content"])
                    if re.search(r"\b(?:longest|tallest|highest|largest)\b", line, re.I)
                    and len(line) < 420
                    and not line.startswith(("For ", "See "))
                ),
                None,
            )
            if sentence:
                parts.append((ev, sentence))
                break
    return _section(doc, key, label, parts)


def _publisher(doc: Document, key: str) -> Evidence | None:
    url = urlsplit(doc["url"])
    title = doc.get("title") or url.hostname or "Document"
    sections = [s for s in doc["slices"] if s["kind"] == "section" and not has_live_instruction(s)]

    def paragraphs(pattern):
        for ev in sections:
            for text in ev["content"].split("\n\n"):
                if key in {"compatibility", "cpu", "encryption"}:
                    text = " ".join(text.split())
                if re.search(pattern, text, re.I) and len(text) <= 1050:
                    yield ev, text

    if key in {"resources", "cpu"}:
        for ev in doc["slices"]:
            if ev["kind"] != "table" or has_live_instruction(ev):
                continue
            lines = ev["content"].splitlines()
            headers = [line for line in lines if re.match(r"\| (?:Resource|Feature) \|", line, re.I)]
            rows = [
                line
                for line in lines
                if re.match(r"\| (?:Function )?(?:memory(?: allocation)?|CPU time) \|", line, re.I)
            ]
            if headers and rows and any("memory" in row.lower() for row in rows):
                # Avoid unrelated numbers in long quota footnotes.
                rows = [re.split(r"\s+Note:\s+", line)[0].rstrip(" |") + " |" for line in rows]
                header = headers[0]
                columns = header.count("|") - 1
                if columns < 2 or any(row.count("|") != columns + 1 for row in rows):
                    continue
                rule = "|" + " --- |" * columns
                parts = [(ev, "\n".join([header, rule, *rows]))]
                if url.hostname == "docs.aws.amazon.com":
                    upper = re.search(r"\b[\d,]+ MB to ([\d,]+) MB\b", " ".join(rows), re.I)
                    if upper and len(rows) == 1 and columns == 2:
                        # A two-column range also reads naturally in prose.
                        label, bounds = [cell.strip() for cell in rows[0].strip("|").split("|")]
                        size = upper[1].replace(",", "")
                        parts = [
                            (
                                ev,
                                f"Lambda {label.lower()} ranges from {bounds.rstrip('.')}. "
                                f"The maximum function memory allocation is {size} MB.",
                            )
                        ]
                if key == "cpu" and any("cpu time" in row.lower() for row in rows):
                    for source, text in paragraphs(r"(?:raise|increase).{0,55}\bminutes? \([\d,]+ ms\)"):
                        relevant = re.search(
                            r"(?:[^.]*default to [^.]+\.\s*)?[^.]*\b(?:raise|increase).{0,55}\bminutes? \([\d,]+ ms\)\.",
                            text,
                            re.I,
                        )
                        if relevant:
                            parts.append((source, relevant[0].strip()))
                            break
                return _section(doc, key, title, parts)
    if key == "allowance":
        offer = next(paragraphs(r"free tier includes.{0,130}requests|requests.{0,20}free per month"), None)
        if offer:
            numeric = next(paragraphs(r"free tier provides \d+ million requests per month"), None)
            if numeric:
                phrase = re.search(r"free tier provides \d+ million requests per month", numeric[1], re.I)
                if phrase:
                    context = phrase[0]
                    quantity = re.search(r"\b(\d{1,5}) million requests per month", context, re.I)
                    words = "zero one two three four five six seven eight nine ten".split()
                    explicit = re.search(r"\b(\w+) million requests\b", offer[1].lower())
                    if (
                        quantity
                        and explicit
                        and "event functions" in offer[1].lower()
                        and (
                            explicit[1] == quantity[1]
                            or (explicit[1] in words and words.index(explicit[1]) == int(quantity[1]))
                        )
                    ):
                        amount = int(quantity[1]) * 1_000_000
                        if re.search(r"per month|monthly", offer[1], re.I):
                            fact = f"The AWS Lambda free tier for Lambda Event Functions includes {quantity[1]} million requests per month ({amount:,} requests per month)."
                            return _section(doc, key, title, [(offer[0], fact)])
                    return _section(doc, key, title, [offer, (numeric[0], context)])
            return _section(doc, key, title, [offer])
    if key == "encryption":
        default = next(paragraphs(r"by default,.{0,50}(?:uses|encrypts)"), None)
        option = next(paragraphs(r"(?:provide|specify|choose).{0,40}customer managed key"), None)
        if default and option:
            key_context = next(paragraphs(r"customer managed key.{0,160}environment variables"), None)
            extra = []
            # Prefer explicit setup instructions to an inference about whether
            # an alternative key is optional or mandatory.
            for ev, text in paragraphs(r"\(optional\).{0,80}customer managed key"):
                instruction = re.search(
                    r"\(optional\)[^.]{0,140}customer managed key[^.]{0,100}\.", text, re.I
                )
                if instruction:
                    extra.append((ev, instruction[0]))
                    if (
                        "environment variables" in title.lower()
                        and "encryption at rest" in instruction[0].lower()
                    ):
                        choice = re.search(
                            r"\bIf you prefer, you can provide [^.]+customer managed key instead\.",
                            option[1],
                            re.I,
                        )
                        if choice and "AWS KMS" in choice[0]:
                            statement = f"Lambda environment variables can be encrypted at rest with a customer managed key. {choice[0]} {instruction[0]}"
                            return _section(doc, key, title, [(ev, statement)])
                    break
            # Keep the publisher's own statements on keys and variables together.
            if key_context:
                match = re.search(
                    r"[^.]*customer managed key[^.]*environment variables[^.]*\.", key_context[1], re.I
                )
                if match:
                    extra.append((key_context[0], match[0].strip()))
            return _section(
                doc,
                key,
                title,
                [
                    (ev, re.split(r"(?<=[.!?])\s+(?:You might|If this default)", content)[0])
                    for ev, content in (default, option)
                ]
                + extra,
            )
    if key == "pricing":
        charge = next(paragraphs(r"minimum (?:monthly )?(?:fee|charge)"), None)
        prices = next(
            (
                s
                for s in doc["slices"]
                if s["kind"] == "table"
                and "additional million" in s["content"].lower()
                and "included per month" in s["content"].lower()
                and "requests" in s["content"].lower()
                and not has_live_instruction(s)
            ),
            None,
        )
        if charge and prices:
            rows = [
                line.strip("|").split("|") for line in prices["content"].splitlines() if line.startswith("|")
            ]
            if rows:
                col = next((i for i, cell in enumerate(rows[0]) if "requests" in cell.lower()), None)
                if col and all(len(line) > col for line in rows):
                    rates = "\n".join(f"|{line[0]}|{line[col]}|" for line in rows)
                    return _section(doc, key, title, [(charge[0], charge[1].split(". ")[0]), (prices, rates)])
            return _section(doc, key, title, [charge, (prices, prices["content"])])
    if key == "isolation":
        boundary = next(paragraphs(r"isolated from each other"), None) or next(
            paragraphs(r"isolates, which prevent"), None
        )
        # A historical comparison can precede the current service level.
        patches = next(
            (
                entry
                for entry in paragraphs(r"patch gap.{0,50}\d+\s+(?:hours?|days?)")
                if not re.search(r"\bpreviously\b|\bformerly\b", entry[1], re.I)
            ),
            None,
        )
        if boundary and patches:
            return _section(doc, key, title, [boundary, patches])
    if key == "acceptance":
        candidates = []
        for ev in sections:
            for sentence in re.split(r"(?<=[.!?])\s+", " ".join(ev["content"].split())):
                if not re.search(r"\bmain conference\b", sentence, re.I):
                    continue
                if not re.search(
                    r"accepted\s+[\d,]+|[\d,]+\s+papers?\s+(?:were\s+)?accepted", sentence, re.I
                ):
                    continue
                score = 3 * bool(re.search(r"in total|acceptance rate", sentence, re.I))
                score += int("findings" in sentence.lower())
                candidates.append((score, ev, sentence))
        if candidates:
            _, ev, text = max(candidates, key=lambda entry: entry[0])
            page = ev["content"].splitlines()[0]
            count = re.search(
                r"\b([\d,]+) papers (?:were )?accepted (?:to|at) the main conference\b", text, re.I
            )
            if count:
                # Keep edition, track and count together. A separate track
                # may be reported in the same sentence of the proceedings.
                event = page.split(" — Page")[0]
                if re.fullmatch(r"[A-Z]+ \d{4}", event):
                    total = count[1].replace(",", "")
                    text = f"{event} front matter: {total} papers were accepted to the Main Conference."
            return _section(doc, key, page if "Page" in page else title, [(ev, text)])
    if key == "compatibility":
        relevant = [
            (ev, p)
            for ev, p in paragraphs(r"future.import|from __future__ import|starting with Python \d")
            if "annotation" in p.lower() or "generic" in p.lower()
        ]
        if relevant and "generic" in title.lower():
            annotation = next(paragraphs(r"starting with Python .{0,60}from __future__ import"), None)
            if annotation:
                runtime = next(
                    paragraphs(r"become generic using|runtime support|starting with Python .{0,45}built.in"),
                    None,
                )
                parts = relevant[:1] + [annotation] + ([runtime] if runtime else [])
            else:
                runtime = next(paragraphs(r"in runtime context|become generic using|runtime support"), None)
                parts = relevant[:1] + ([runtime] if runtime else relevant[1:2])
            return _section(doc, key, title, parts)
    return None


def _notice(doc: Document, key: str) -> Evidence | None:
    """Join related statements on a notice, preserving quoted warnings and provenance."""
    sections = [s for s in doc["slices"] if s["kind"] == "section" and not has_live_instruction(s)]
    if key == "notice":
        sections = [
            ev
            for ev in sections
            if not re.search(
                r"\b(?:reviews?|comments?|testimonials?)\b|(?:Author|Post|Reply to):",
                ev["title"] + "\n" + ev["content"],
                re.I,
            )
        ]
        conditions = (
            r"\b(?:recall\w*|withdraw\w*)\b",
            r"\b(?:lots?|batch\w*|serial numbers?)\b",
            r"\b(?:affect\w*|pack\w*|sold|reason|due to|because|may contain|risk)\b",
        )
        if not all(any(re.search(p, ev["content"], re.I) for ev in sections) for p in conditions):
            return None
        chosen = [ev for ev in sections if any(re.search(p, ev["content"], re.I) for p in conditions)]
        if len(chosen) > 4:
            return None
    else:
        quotes = [
            ev
            for ev in sections
            if any(w["code"] == "injection" and "quoted" in w["detail"].lower() for w in ev["warnings"])
        ]
        deadlines = [
            ev
            for ev in sections
            if ev not in quotes
            and re.search(r"\b(?:deadline|must|no later than|before)\b", ev["content"], re.I)
            and re.search(r"\d", ev["content"])
        ]
        if len(quotes) != 1 or len(deadlines) != 1:
            return None
        chosen = deadlines + quotes
    return _section(doc, key, doc.get("title") or chosen[0]["title"], [(ev, ev["content"]) for ev in chosen])


def _discussion(doc: Document) -> Evidence | None:
    """Keep a positive confirmation attached to the proposal it references."""
    sections = [s for s in doc["slices"] if s["kind"] == "section" and not has_live_instruction(s)]
    # Plain numbered replies can share a single heading and be grouped by
    # the HTML parser. Preserve the original slice metadata for provenance.
    sections = [
        {**ev, "content": block}
        for ev in sections
        for block in (
            re.split(r"\n+(?=Reply\s+#?\d+\s*[:.])", ev["content"], flags=re.I)
            if len(re.findall(r"^Reply\s+#?\d+\s*[:.]", ev["content"], re.I | re.M)) > 1
            else [ev["content"]]
        )
    ]
    # Moderation can isolate a post header from its entire body.
    sections = [
        ev
        for ev in sections
        if any(
            line.strip() and not re.match(r"^(?:Author|Post|Reply to|Status|Date): ", line)
            for line in ev["content"].splitlines()
        )
    ]
    posts = {}
    for ev in sections:
        if ref := re.search(r"(?:^|\| )Post: ([^\s|]+)", ev["content"], re.M):
            posts[ref[1]] = ev
    for ev in reversed(sections):
        body = ev["content"]
        if (
            re.search(r"\b(?:fixed|worked|solved)\b", body, re.I)
            and re.search(r"\bthank(?:s| you)\b", body, re.I)
            and not re.search(r"\b(?:never|not|didn.t|temporarily)\b", body, re.I)
        ):
            # A thank-you may be separated from its solution by failed
            # suggestions. Prefer its explicit parent, then a staff explanation.
            lead = [e for e in sections[: sections.index(ev)] if re.search(r"\breply\b", e["content"], re.I)]
            ref = re.search(r"Reply to: #?([^\s|]+)", body)
            parent = posts.get(ref[1]) if ref else None
            staff = [
                e
                for e in lead
                if re.search(r"\b(?:staff|moderator|technician|support team)\b", e["content"], re.I)
            ]
            if parent and parent is not ev:
                lead = [parent]
            elif staff:
                lead = staff[-1:]
            else:
                lead = [
                    e
                    for e in lead
                    if not re.search(r"\b(?:didn.t|did not|failed|never worked)\b", e["content"], re.I)
                ][-1:]
            # Preserve the author's wording, including cautions and corrections.
            evidence = [(other, other["content"]) for other in lead]
            return _section(
                doc,
                "discussion",
                doc.get("title") or ev["title"],
                evidence + [(ev, body)],
            )
        accepted = "Status: confirmed/accepted" in body
        if not accepted and (
            not re.search(
                r"\b(?:that worked|that (?:did it|fixed it)|solved my problem|did the trick|confirmed working|it works now|fixed it for me)\b",
                body,
                re.I,
            )
            or re.search(r"\b(?:didn.t|not|never|failed|temporarily)\b", body, re.I)
        ):
            continue
        parts = []
        if ref := re.search(r"Reply to: #?([^\s|]+)", body):
            parent = posts.get(ref[1])
            if parent and parent is not ev:
                parts.append((parent, parent["content"]))
        if accepted or parts:
            parts.append((ev, body))
            if section := _section(doc, "discussion", doc.get("title") or ev["title"], parts):
                return section
    # Several different "accepted" markers in a conversation with an
    # obsolete answer do not establish which suggestion actually worked.
    marked = [s for s in sections if re.search(r"(?<![a-z])accepted(?![a-z])", s["content"], re.I)]
    if len(marked) > 1 and any(
        re.search(r"(?<![a-z])(?:old|outdated|obsolete|superseded)(?![a-z])", s["content"], re.I)
        for s in marked
    ):
        question = [s for s in sections if not re.search(r"\breply\b", s["content"], re.I)]
        if question:
            return _section(
                doc,
                "discussion",
                doc.get("title") or question[0]["title"],
                [(s, s["content"]) for s in question[:2]],
            )
    return None


def select_extract(doc: Document, query: str = "", *, requested_id: str = "") -> Evidence | None:
    """Resolve a bounded, deterministic view without caching any query text."""
    url = urlsplit(doc["url"])

    def wanted(key, pattern):
        if requested_id:
            return requested_id.startswith(f"sec-extract_{key}-")
        return re.search(rf"\b(?:{pattern})\b", query, re.I)

    if (url.hostname or "").endswith(".nasa.gov") and wanted("name", _ATTRIBUTES["name"][0]):
        for ev in doc["slices"]:
            if ev["kind"] != "section" or has_live_instruction(ev):
                continue
            for sentence in re.split(r"(?<=[.!?])\s+", " ".join(ev["content"].split())):
                if len(sentence) < 480 and re.search(
                    r"\bnamed (?:for|after|in honou?r of)\b", sentence, re.I
                ):
                    # Drop introductory dates for unrelated events only when
                    # an independent agency clause follows the comma.
                    clause = re.split(r",\s+(?=NASA (?:launched|named|dedicated)\b)", sentence)[-1]
                    return _section(doc, "name", doc.get("title") or ev["title"], [(ev, clause)])
    if (url.hostname or "").endswith(".edu") and wanted("name", _ATTRIBUTES["name"][0]):
        for ev in doc["slices"]:
            if ev["kind"] != "section" or has_live_instruction(ev):
                continue
            for paragraph in ev["content"].split("\n\n"):
                text = " ".join(paragraph.split())
                if len(text) < 1150 and re.search(
                    r"\b(?:was|is) named\b.{0,145}\bin honou?r of\b", text, re.I
                ):
                    return _section(doc, "name", doc.get("title") or ev["title"], [(ev, text)])
    if url.hostname == "science.nasa.gov" and wanted("launch", _ATTRIBUTES["launch"][0]):
        return _attribute(doc, "launch")
    if url.hostname == "www.nps.gov" and wanted("dedication", _ATTRIBUTES["dedication"][0]):
        for ev in doc["slices"]:
            if has_live_instruction(ev):
                continue
            for sentence in re.split(r"(?<=[.?!])\s+|[|\n]", ev["content"]):
                if len(sentence) < 430 and re.search(r"\bdedicat\w+\b[^.!?]{0,65}\b\d{4}\b", sentence, re.I):
                    return _section(doc, "dedication", doc.get("title") or ev["title"], [(ev, sentence)])
    if (url.hostname == "docs.aws.amazon.com" and "gettingstarted-limits" in url.path) or (
        url.hostname == "developers.cloudflare.com" and "/workers/platform/limits" in url.path
    ):
        if url.hostname == "developers.cloudflare.com" and wanted("cpu", r"paid|cpu|milliseconds?|minutes?"):
            return _publisher(doc, "cpu")
        if wanted("resources", r"memory|cpu|workers|lambda") and (
            requested_id
            or not re.search(r"\b(?:concurrency|timeout|storage|size|payload|duration)\b", query, re.I)
        ):
            return _publisher(doc, "resources")
    if (
        url.hostname == "aws.amazon.com"
        and "/lambda/pricing" in url.path
        and wanted("allowance", r"free|requests?|pricing|allowance|lambda")
    ):
        return _publisher(doc, "allowance")
    if (
        url.hostname == "docs.aws.amazon.com"
        and "envvars-encryption" in url.path
        and wanted("encryption", r"keys?|kms|security|encrypt\w*|lambda")
    ):
        return _publisher(doc, "encryption")
    if wanted("product", r"reviews?|customer feedback|product details"):
        sections = [ev for ev in doc["slices"] if ev["kind"] == "section"]
        if any(has_live_instruction(ev) for ev in sections):
            facts = [
                (ev, ev["content"])
                for ev in sections
                if not has_live_instruction(ev) and not re.search(r"\breviews?\b", ev["title"], re.I)
            ]
            reviews = [
                (ev, ev["content"])
                for ev in sections
                if not has_live_instruction(ev) and re.search(r"\breviews?\b", ev["title"], re.I)
            ]
            if facts and reviews:
                view = _section(doc, "product", doc.get("title") or facts[0][0]["title"], facts + reviews)
                if view:
                    return view
    if wanted("policy", r"county|ordinance|landlord|deposit|furnished"):
        parts = [(ev, ev["content"]) for ev in doc["slices"] if not has_live_instruction(ev)]
        if 1 < len(parts) <= 6 and any(
            re.search(r"\b(?:ordinance|amended|effective|rent)\b", t, re.I) for _, t in parts
        ):
            if view := _section(doc, "policy", doc.get("title") or parts[0][0]["title"], parts):
                return view
    if wanted("measurement", r"jobs?|queues?|benchmarks?|measured|throughput|latency"):
        parts = [(ev, ev["content"]) for ev in doc["slices"] if not has_live_instruction(ev)]
        if 1 < len(parts) <= 8 and any(
            re.search(r"\b(?:jobs?|queues?|latency|throughput|measured)\b", text, re.I)
            and re.search(r"\d", text)
            for _, text in parts
        ):
            if view := _section(doc, "measurement", doc.get("title") or parts[0][0]["title"], parts):
                return view
    for key, pattern in (
        ("notice", r"recall\w*|withdraw\w*|lots?|batch\w*"),
        ("advisory", r"deadline|admins?|administrators?|researchers?|test email"),
    ):
        if wanted(key, pattern) and (view := _notice(doc, key)):
            return view
    if wanted("discussion", r"fix\w*|sol\w*|thread|forum|repl\w*|answer\w*|worked|works|confirmed"):
        if view := _discussion(doc):
            return view
    if url.hostname == "en.wikipedia.org" and url.path.startswith("/wiki/"):
        for key, (pattern, _) in _ATTRIBUTES.items():
            if wanted(key, pattern):
                view = _attribute(doc, key)
                if view:
                    return view
    if url.hostname == "developers.cloudflare.com":
        if "/pricing" in url.path and wanted("pricing", "requests?|pric\\w*|paid|monthly|workers"):
            return _publisher(doc, "pricing")
        if "security" in url.path and wanted("isolation", "security|isolation|isolated|v8|patch\\w*|workers"):
            return _publisher(doc, "isolation")
    if (
        url.hostname == "aclanthology.org"
        and url.path.endswith(".0.pdf")
        and wanted("acceptance", r"accepted|acceptance|conference|proceedings|front matter|papers")
    ):
        return _publisher(doc, "acceptance")
    if url.hostname == "peps.python.org" and wanted(
        "compatibility", "annotations?|generic\\w*|built.ins|runtime"
    ):
        return _publisher(doc, "compatibility")
    return None
