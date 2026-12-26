"""Regression tests using original fixtures, with no public network calls."""

import time

import httpx
import pytest

from app.models.document import EngineError
from app.models.requests import InspectRequest
from app.services import catalogs, crawler_service, discovery
from app.services.cache import make_access_scope
from app.services.inspection_service import build_document, make_outline
from app.services.orchestrator import run_inspect
from app.services.pdf_reader import extract_pdf
from app.services.ranking import rank

pytestmark = pytest.mark.asyncio


def deadline():
    return time.monotonic() + 12


async def test_periods_and_row_labels_survive_chunking():
    rows = "".join(f"<tr><td>Unit{i}</td><td>{i}</td><td>{i + 1}</td></tr>" for i in range(160))
    page = dict(
        url="https://example.org/rows",
        html=f"""
        <main><h1>District totals</h1><table><tr><td>Unit</td><td>2019</td><td>2018</td></tr>
        {rows}</table></main>""",
        text="",
        date=None,
        warnings=[],
    )
    doc = await build_document(page=page, deadline=deadline())
    for row in (99, 108):
        info = await make_outline(document=doc, query=f"District totals Unit{row}", deadline=deadline())
        assert len(info["outline"]) == 20
        first = info["outline"][0]
        assert f"Unit{row}" in first["title"]
        selected = next(s for s in doc["slices"] if s["slice_id"] == first["slice_id"])
        assert "2019 | 2018" in selected["content"]
        assert f"Unit{row} | {row} | {row + 1}" in selected["content"]


@pytest.mark.parametrize(
    "status,body",
    [
        (401, ""),
        (200, "<form><input type=password></form>"),
        (200, "<main><p>Sign in to view replies.</p></main>"),
    ],
)
async def test_login_warning(monkeypatch, status, body):
    def serve(request):
        return httpx.Response(status, html=body)

    monkeypatch.setattr(crawler_service, "_transport", httpx.MockTransport(serve))
    req = InspectRequest(contract="agent-search/1", url="https://example.org/loginGate", query="replies")
    info = await run_inspect(req)
    assert "login_required" in {w.code for w in info.warnings}


async def test_no_secrets_to_public_search(monkeypatch):
    async def fail(*args):
        pytest.fail("Private query reached the public catalog")

    monkeypatch.setattr(catalogs, "lookup", fail)
    for query in ["see https://example.org/private", "password=private", "ask user@example.com"]:
        assert not await discovery.public_discover(query=query)
    account = dict(login_url="https://example.org", username="a|b", password="c", cookie="")
    assert make_access_scope(account) != make_access_scope(dict(account, username="a", password="b|c"))


@pytest.mark.parametrize(
    "query,path",
    [
        ("12 F.2d 7", "/f2d/12/html/0007-01.html"),
        ("55 U.S. 103", "/us/55/html/0103-01.html"),
        ("RFC 1234", "/rfc/rfc1234.html"),
        ("PEP 12", "/pep-0012/"),
    ],
)
async def test_document_lookups_require_a_real_title(monkeypatch, query, path):
    async def read(url, deadline):
        assert url.endswith(path)
        return "<title>Found document</title>"

    monkeypatch.setattr(catalogs, "_read", read)
    found = await catalogs.lookup(query, deadline())
    assert len(found) == 1 and "Found document" in found[0]["title"]


async def test_annual_report_from_index(monkeypatch):
    async def read(url, deadline):
        if "?download=csv" in url:
            return "Name,Symbol\n"  # Exercise the secondary archive.
        if "/Companies?" in url:
            return '<a href="/Company/pine">Pine Inc.</a><a href="/Company/piner">Piner Co.</a>'
        assert url.endswith("/Company/pine")
        return '<a href="/archive/p_2019.pdf">Report</a><a href="/archive/p_2020.pdf">Report</a>'

    monkeypatch.setattr(catalogs, "_read", read)
    items = await catalogs.lookup("Pine Inc. FY2019 annual report compared with 2020", deadline())
    assert items[0]["url"].endswith("p_2019.pdf")


async def test_release_cutoff_and_initial_versions(monkeypatch):
    async def read(url, deadline):
        return (
            "<title>Releases</title><table>"
            + "".join(
                f'<tr><td>{dt}</td><td><a href="/releaselog/{v}.html">{v}</a></td></tr>'
                for dt, v in [("2021-06-01", "1.3.0"), ("2020-10-01", "1.2.2"), ("2020-05-01", "1.2.0")]
            )
            + "</table>"
        )

    monkeypatch.setattr(catalogs, "_read", read)
    items = await catalogs.lookup("SQLite 1.x releases as of 2020-12-31", deadline())
    assert [x["date"] for x in items] == ["2020-05-01"]


async def test_invalid_pdf_returns_domain_error():
    with pytest.raises(EngineError) as exc:
        await extract_pdf(b"%PDF-unreadable", deadline())
    assert exc.value.code == "unsupported"


@pytest.mark.parametrize(
    "role,word", [("finance", "pricing"), ("engineering", "runtime"), ("security", "isolation")]
)
async def test_distinct_role_leaders(role, word):
    candidates = [
        dict(url=f"https://example.org/{i}", title="Pine Cloud " + topic, snippet=topic, date=None)
        for i, topic in enumerate(["pricing billing", "runtime limits", "isolation sandbox"])
    ]
    results = await rank(candidates=candidates, query="Pine Cloud", role=role, deadline=deadline())
    assert word in results[0]["title"]


async def test_report_is_requested_once_and_diagnostics_are_private(monkeypatch, caplog):
    from app.models.requests import FindRequest
    from app.services import orchestrator

    url = "https://www.annualreports.com/HostedData/fixture.pdf"
    calls = []

    async def discover(**kwargs):
        return [dict(title="Fixture archive", url=url, date=None, snippet="financial report")]

    async def fetch(**kwargs):
        calls.append(kwargs["url"])
        assert kwargs["account"] is None
        return dict(url=url, html="<main><p>Confidential test marker</p></main>", text="", warnings=[])

    monkeypatch.setenv("CONTEXTFORGE_DIAGNOSTICS", "1")
    monkeypatch.setattr(orchestrator, "public_discover", discover)
    monkeypatch.setattr(crawler_service, "fetch_page", fetch)
    base = dict(contract="agent-search/1", query="test query marker")
    await orchestrator.run_find(FindRequest(**base, role=None, freshness=None))
    response = await run_inspect(InspectRequest(**base, url=url))
    assert calls == [url] and response.outline
    assert "operation=public_search count=1" in caplog.text
    assert url not in caplog.text and "marker" not in caplog.text
