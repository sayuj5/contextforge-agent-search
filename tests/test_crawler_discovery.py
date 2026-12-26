"""Isolated httpx.MockTransport tests for crawler.py and discovery.py (no live network)."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app import crawler
from app.models import Account, EngineError
from app.services import discovery


@pytest.mark.asyncio
async def test_crawler_fetch_page_safe_redirect_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/start":
            return httpx.Response(302, headers={"Location": "https://example.org/final"})
        if request.url.path == "/final":
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text=(
                    "<html><head><title>Final Page</title>"
                    "<meta property='article:published_time' content='2026-12-10T00:00:00Z'/>"
                    "</head><body><h1>Hello</h1><p>World</p></body></html>"
                ),
            )
        if request.url.path == "/ssrf-redir":
            return httpx.Response(302, headers={"Location": "http://127.0.0.1:8787/health"})
        if request.url.path == "/missing":
            return httpx.Response(404, text="Not Found")
        if request.url.path == "/login":
            return httpx.Response(401, text="<form><input type='password'/></form>")
        if request.url.path == "/timeout":
            raise httpx.ReadTimeout("timed out", request=request)
        return httpx.Response(500)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        crawler,
        "_new_async_client",
        lambda: httpx.AsyncClient(transport=transport, follow_redirects=False),
    )

    acct = Account(account_id="test")
    page = await crawler.fetch_page(url="https://example.org/start", account=acct)
    assert page.final_url == "https://example.org/final"
    assert page.title == "Final Page"
    assert page.date == "2026-12-10"

    with pytest.raises(EngineError) as ssrf_exc:
        await crawler.fetch_page(url="https://example.org/ssrf-redir", account=acct)
    assert ssrf_exc.value.code == "ssrf_blocked"

    with pytest.raises(EngineError) as not_found_exc:
        await crawler.fetch_page(url="https://example.org/missing", account=acct)
    assert not_found_exc.value.code == "not_found"

    login_page = await crawler.fetch_page(url="https://example.org/login", account=acct)
    assert login_page.requires_auth is True
    assert any(w.code == "login_required" for w in login_page.warnings)

    with pytest.raises(EngineError) as timeout_exc:
        await crawler.fetch_page(url="https://example.org/timeout", account=acct)
    assert timeout_exc.value.code == "fetch_timeout"

    await crawler.close_crawler()


@pytest.mark.asyncio
async def test_crawler_discover_extracts_safe_links(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        assert "q=fastapi" in str(request.url)
        return httpx.Response(
            200,
            headers={"Content-Type": "text/html"},
            text=(
                "<html><body>"
                "<a href='https://example.org/docs/intro'>FastAPI Intro</a>"
                "<a href='http://127.0.0.1/secret'>Local Secret</a>"
                "<a href='javascript:void(0)'>Bad JS</a>"
                "</body></html>"
            ),
        )

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        crawler,
        "_new_async_client",
        lambda: httpx.AsyncClient(transport=transport, follow_redirects=False),
    )

    cands = await crawler.discover(
        search_url="https://example.org/search",
        query="fastapi",
        account=Account(account_id="test"),
    )
    assert [c.url for c in cands] == ["https://example.org/docs/intro"]
    await crawler.close_crawler()


@pytest.mark.asyncio
async def test_crawler_lifecycle_waits_for_active_request(monkeypatch: pytest.MonkeyPatch) -> None:
    transport = httpx.MockTransport(lambda req: httpx.Response(200, text="ok"))
    monkeypatch.setattr(
        crawler,
        "_new_async_client",
        lambda: httpx.AsyncClient(transport=transport, follow_redirects=False),
    )

    async with crawler._borrow_client() as client:
        assert not client.is_closed
        await crawler.close_crawler()
        # Must remain open while active request is still inside context
        assert not client.is_closed

    # After exiting context, deferred close has completed
    assert client.is_closed


@pytest.mark.asyncio
async def test_public_discover_duckduckgo_and_wikipedia_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    ddg_html = """
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Ffastapi.tiangolo.com%2F">FastAPI</a>
      <span class="result__snippet">Modern Python web framework.</span>
    </div>
    <div class="result">
      <a class="result__a" href="//duckduckgo.com/l/?uddg=http%3A%2F%2F127.0.0.1%2Fadmin">Localhost</a>
      <span class="result__snippet">Should be blocked.</span>
    </div>
    """
    wiki_json = {
        "query": {
            "search": [
                {
                    "title": "FastAPI",
                    "snippet": "<span>FastAPI</span> is a web framework.",
                    "timestamp": "2026-12-01T10:00:00Z",
                }
            ]
        }
    }

    def handler(request: httpx.Request) -> httpx.Response:
        if "duckduckgo.com" in request.url.host:
            return httpx.Response(200, text=ddg_html)
        if "wikipedia.org" in request.url.host:
            return httpx.Response(200, text=json.dumps(wiki_json))
        return httpx.Response(404)

    real_async_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(discovery.httpx, "AsyncClient", patched_client)

    results = await discovery.public_discover(query="FastAPI", role="developer", max_age_days=30)
    urls = [r.url for r in results]
    assert "https://fastapi.tiangolo.com/" in urls
    assert "https://en.wikipedia.org/wiki/FastAPI" in urls
    assert all("127.0.0.1" not in u for u in urls)


@pytest.mark.asyncio
async def test_public_discover_resilient_to_http_and_malformed_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "duckduckgo.com" in request.url.host:
            return httpx.Response(503, text="Service Unavailable")
        if "wikipedia.org" in request.url.host:
            return httpx.Response(200, text="{not-valid-json")
        return httpx.Response(500)

    real_async_client = httpx.AsyncClient

    def patched_client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(discovery.httpx, "AsyncClient", patched_client)

    results = await discovery.public_discover(query="anything", deadline=asyncio.get_running_loop().time() + 5.0)
    assert results == []
