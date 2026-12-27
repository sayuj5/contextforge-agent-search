"""Exercise access boundaries and edition-specific evidence without live sites."""

import httpx
import pytest

from app.models.requests import InspectRequest, OpenRequest
from app.services import crawler_service, orchestrator
from app.services.source_extracts import select_extract
from tests.test_linked_evidence import document


@pytest.mark.asyncio
async def test_login_placeholder_has_no_openable_slice(monkeypatch):
    request = dict(contract="agent-search/1", url="https://example.org/discussion")

    async def start(url, account, deadline):
        html = "<main><h1>Is the hall available?</h1><p>Three replies</p><p>Sign in to view the answers.</p></main>"
        if account:
            html = "<main><article>Reservations are available through the end of July.</article></main>"
        return None, crawler_service._Resource(url, "text/html", html.encode(), "utf-8")

    monkeypatch.setattr(crawler_service, "_start", start)
    account = dict(username="", password="", cookie="", login_url="https://example.org/login")

    def inspect(scope=None):
        return orchestrator.run_inspect(InspectRequest(**request, query="hall", account=scope))

    public = await inspect()
    assert public.outline == [] and [w.code for w in public.warnings] == ["login_required"]
    private = await inspect(account)
    sid = private.outline[0].slice_id
    answer = await orchestrator.run_open(OpenRequest(**request, slice_id=sid, account=account))
    assert "July" in answer.content
    assert not (await inspect()).outline
    with pytest.raises(crawler_service.LoginRequired):
        await orchestrator.run_open(OpenRequest(**request, slice_id=sid))


@pytest.mark.asyncio
async def test_public_article_with_gated_comments_remains_available(monkeypatch):
    def serve(req):
        return httpx.Response(
            200,
            html="<main><article><p>The town council has approved the east park plans and construction will begin next spring.</p></article><p>Sign in to see comments.</p></main>",
        )

    monkeypatch.setattr(crawler_service, "_transport", httpx.MockTransport(serve))
    request = dict(contract="agent-search/1", url="https://example.org/story")
    result = await orchestrator.run_inspect(InspectRequest(**request, query="town council"))
    assert any(w.code == "login_required" for w in result.warnings)
    answer = await orchestrator.run_open(OpenRequest(**request, slice_id=result.outline[0].slice_id))
    assert "town council" in answer.content


@pytest.mark.asyncio
@pytest.mark.parametrize("year,total", [("2018", "1,495"), ("2019", "705")])
async def test_each_proceedings_passage_stands_alone(year, total):
    doc = await document(
        f"<h2>Page 4</h2><p>In total there are {total} papers accepted to the Main Conference and 335 papers accepted to Findings.</p>",
        f"https://aclanthology.org/{year}.abc-long.0.pdf",
    )
    result = select_extract(doc, "papers accepted")
    assert result["content"] == (
        f"ABC {year} front matter: {int(total.replace(',', ''))} papers were accepted to the Main Conference."
    )
    assert "Page 4" in result["title"]
    assert "335" not in result["content"]
    assert result == select_extract(doc, requested_id=result["slice_id"])
