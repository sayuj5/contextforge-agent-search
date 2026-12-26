"""Local regression cases for source selection and compact, reproducible evidence."""

import json
import time

import httpx
import pytest

from app.models.requests import FindRequest, InspectRequest, OpenRequest
from app.services import catalogs, discovery, orchestrator
from app.services.inspection_service import build_document, make_outline
from app.services.pdf_reader import _statement
from app.services.ranking import rank
from app.services.table_views import focused_rows, resolve_rows

BASE = dict(contract="agent-search/1", url="https://example.org/table")


def deadline():
    return time.monotonic() + 10


async def document(html):
    return await build_document(
        page=dict(url=BASE["url"], html=f"<main>{html}</main>", text="", date=None, warnings=[]),
        deadline=deadline(),
    )


def fixture_table():
    rows = "".join(f"<tr><td>Port{i}</td><td>{i + 17}</td></tr>" for i in range(125))
    return f"<table><caption>Freight in tonnes</caption><tr><th>Location</th><th>2023</th></tr>{rows}</table>"


@pytest.mark.asyncio
async def test_reopen_queried_rows_after_other_query_and_rebuild(monkeypatch):
    async def get(**kwargs):
        return await document(fixture_table())

    monkeypatch.setattr(orchestrator, "get_or_fetch_document", get)
    info = await orchestrator.run_inspect(InspectRequest(**BASE, query="Port11 and Port107 freight"))
    assert len(info.outline) == 1
    entry = info.outline[0]
    assert entry.slice_id.startswith("rows/")
    await orchestrator.run_inspect(InspectRequest(**BASE, query="Port59"))
    answer = await orchestrator.run_open(OpenRequest(**BASE, slice_id=entry.slice_id))
    assert "Freight in tonnes" in answer.content and "2023" in answer.content
    assert "Port11 | 28" in answer.content and "Port107 | 124" in answer.content
    assert "Port59" not in answer.content and "Port110" not in answer.content


@pytest.mark.asyncio
async def test_changed_table_and_invalid_row_ids():
    doc = await document(fixture_table())
    view = focused_rows(doc, doc["slices"][0]["slice_id"], "Port11")
    assert view and resolve_rows(doc, view["slice_id"]) == view
    changed = await document(fixture_table().replace(">28<", ">32<"))
    assert resolve_rows(changed, view["slice_id"]) is None
    for invalid in ("-1", "2,1", "1,1", "123456", "x"):
        assert resolve_rows(doc, f"rows/1/{invalid}/0123456789abcdef") is None


@pytest.mark.asyncio
async def test_row_selection_never_restores_filtered_instructions():
    doc = await document(fixture_table())
    start = doc["slices"][0]["slice_id"]
    old = focused_rows(doc, start, "Port107")
    assert old
    for ev in doc["slices"]:
        if "Port107 |" in ev["content"]:
            ev["warnings"] = [dict(code="injection", detail="Instruction detected")]
    assert resolve_rows(doc, old["slice_id"]) is None
    assert focused_rows(doc, start, "Port107") is None
    clean = focused_rows(doc, start, "Port11 Port107")
    assert clean and "Port107" not in clean["content"]


@pytest.mark.asyncio
async def test_release_bonus_never_overrides_live_instructions():
    doc = await document("<h2>Tool 3.8 released 2022-01-03</h2><p>Tool 2022-01-03 new stable release.</p>")
    ev = doc["slices"][0]
    ev["warnings"] = [dict(code="injection", detail="Live instruction")]
    query = "Tool stable release"
    info = await make_outline(document=doc, query=query, deadline=deadline())
    assert ev["slice_id"] not in [s["slice_id"] for s in info["outline"]]
    ev["warnings"][0]["detail"] = "Quoted example"
    info = await make_outline(document=doc, query=query, deadline=deadline())
    assert info["outline"][0]["slice_id"] == ev["slice_id"]


@pytest.mark.asyncio
async def test_definition_boundaries():
    doc = await document(
        "<dl><dt>MESSAGE_LENGTH</dt><dd>Maximum length of an envelope.</dd>"
        "<dt>MESSAGE_WINDOW</dt><dd></dd><dd>Default is 18 frames per second.</dd></dl>"
    )
    info = await make_outline(document=doc, query="MESSAGE_WINDOW default", deadline=deadline())
    ev = next(s for s in doc["slices"] if s["slice_id"] == info["outline"][0]["slice_id"])
    assert "18 frames" in ev["content"] and "MESSAGE_LENGTH" not in ev["content"]


@pytest.mark.asyncio
async def test_majority_before_dissent():
    doc = await document(
        '<article class="opinion" data-type="dissent"><p>The school board must charge fees.</p></article>'
        '<article class="opinion" data-type="majority"><p>We hold that the school board cannot charge fees.</p></article>'
    )
    info = await make_outline(document=doc, query="school board charge fees", deadline=deadline())
    assert "majority" in info["outline"][0]["title"].lower()


def test_financial_years_and_units():
    rows = [
        "Assets",
        "Cash 500 390",
        "Plant & equipment 710 520",
        "Buildings 90 10",
        "Loans 40 50",
        "Other (50) 32",
    ]
    report = _statement(["Balance Sheets", "Amounts in thousands", "2024 2023", *rows])
    assert report and "thousands" in report and "<th>2024</th><th>2023</th>" in report
    assert "Plant &amp; equipment</td><td>710</td><td>520" in report and "(50)" in report
    assert _statement(["Balance Sheets", "2024 2024", *rows]) is None
    assert _statement(["Balance Sheets", "2024 2023", *rows[:3]]) is None


@pytest.mark.asyncio
async def test_release_dates_and_previews(monkeypatch):
    async def catalog(url, deadline):
        return "<title>Blog</title>" + "".join(
            f'<p><a href="/blog/go{version}">Go {version} released</a> {day}</p>'
            for version, day in [
                ("7.3", "2023-09-11"),
                ("7.9rc1", "2023-09-13"),
                ("7.4", "2023-09-12"),
                ("7.5", "2023-09-14"),
            ]
        )

    monkeypatch.setattr(catalogs, "_catalog", catalog)
    items = await catalogs._release_history("go", "Go releases as of 2023-09-13", deadline())
    assert [item["date"] for item in items] == ["2023-09-12", "2023-09-11"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "two latest stable releases",
        "two newest stable Project releases",
        "latest series and the one before it",
    ],
)
async def test_explicit_two_releases(monkeypatch, query):
    async def discover(**kwargs):
        return [
            dict(
                url=f"https://example.org/{i}", title=f"Project release {i}", date=f"2022-01-0{i}", snippet=""
            )
            for i in (2, 1, 3)
        ]

    monkeypatch.setattr(orchestrator, "public_discover", discover)
    res = await orchestrator.run_find(
        FindRequest(contract=BASE["contract"], query=query, role=None, freshness=None)
    )
    assert [r.date for r in res.results] == ["2022-01-03", "2022-01-02"]


@pytest.mark.asyncio
async def test_encyclopedia_only_resolved_articles():
    def serve(request):
        assert "Sable Point" in request.url.params["titles"]
        return httpx.Response(
            200,
            json={
                "query": {
                    "pages": [
                        {"title": "Sable", "missing": True},
                        {"ns": 0, "title": "Sable Point", "pageprops": {"disambiguation": ""}},
                        {"ns": 0, "title": "Pointe Sable"},
                    ]
                }
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(serve)) as client:
        found = await discovery._titles(client, "Sable Point", 3)
    assert [item["url"] for item in found] == ["https://en.wikipedia.org/wiki/Pointe_Sable"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "role,section", [("engineering", "limits"), ("security", "security"), ("finance", "pricing")]
)
async def test_docs_from_publisher_index(monkeypatch, role, section):
    async def catalog(url, deadline):
        return "[Pricing](https://unrelated.example.org/)" + "\n".join(
            f"[{s}](https://developers.cloudflare.com/workers/{s}/index.md)"
            for s in ("security", "limits", "pricing")
        )

    monkeypatch.setattr(catalogs, "_catalog", catalog)
    results = await catalogs._provider_docs("Cloudflare Workers", role, deadline())
    assert results[0]["url"] == f"https://developers.cloudflare.com/workers/{section}/"
    assert not await catalogs._provider_docs("Python lambda cost", role, deadline())


@pytest.mark.asyncio
async def test_primary_notice_before_reviews():
    candidates = [
        dict(url=f"https://example.org/{idx}", title=title, snippet="", date=None)
        for idx, title in enumerate(
            ["Solace recall customer reviews", "Solace official recall notice affected lots"]
        )
    ]
    results = await rank(candidates=candidates, query="Solace recall")
    assert results[0]["url"].endswith("/1")


@pytest.mark.asyncio
async def test_pep_topic_stemming_skips_rejected(monkeypatch):
    async def catalog(url, deadline):
        return json.dumps(
            {
                str(i): dict(number=i, title=title, status=status, url=f"https://peps.python.org/pep-{i}/")
                for i, (title, status) in enumerate(
                    [("Type Parameter Syntax", "Final"), ("Generic Alias Statement", "Rejected")]
                )
            }
        )

    monkeypatch.setattr(catalogs, "_catalog", catalog)
    result = await catalogs._peps("generic alias statement syntax", deadline())
    assert len(result) == 1 and "Parameter" in result[0]["title"]


@pytest.mark.asyncio
async def test_footer_statement_preserves_note_references_and_dates():
    html = _statement(
        [
            "Amounts in millions",
            "At year end: Notes 2023 2022",
            "Assets",
            "Cash 500 390",
            "Plant & equipment 710 520",
            "Buildings 90 10",
            "Inventory J 174 163",
            "Loans 40 50",
            "Other (50) 32",
            "Total current assets 726 613",
            "42 Consolidated Balance Sheet",
            "Acme Corp.",
        ]
    )
    assert html
    doc = await document(html)
    row = focused_rows(doc, doc["slices"][0]["slice_id"], "Acme Corp inventory and total current assets")
    assert row
    assert "Inventory J | 174 | 163" in row["content"]
    assert "Total current assets | 726 | 613" in row["content"]
    assert "millions" in row["content"] and "2023 | 2022" in row["content"]
    assert "Acme Corp." not in row["content"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "header,line",
    [
        ("Library 8.1 release notes", "July 17, 2022"),
        ("Library 8.1 released", "Posted by Pat on 17 Jul 2022"),
        ("Library Release 8.1 On 2022-07-17", "A new version is ready."),
        ("Library 8.1 is released!", "Pat, on behalf of the team 17 July 2022"),
    ],
)
async def test_release_dateline_first_with_lts_wording(header, line):
    doc = await document(
        f"<h1>{header}</h1><p>{line}</p><p>New version.</p>"
        "<h2>Compatibility</h2><p>Library 8.1 newest LTS series and supported versions.</p>"
    )
    info = await make_outline(
        document=doc, query="two newest Library LTS series as of March 1, 2023", deadline=deadline()
    )
    top = next(e for e in doc["slices"] if e["slice_id"] == info["outline"][0]["slice_id"])
    assert top["date"] == "2022-07-17" and line in top["content"]


@pytest.mark.asyncio
async def test_release_body_example_does_not_set_publication_date():
    doc = await document("<h1>Library 8.1 release notes</h1><p>The migration example uses May 1, 2021.</p>")
    assert doc["slices"][0]["date"] is None
