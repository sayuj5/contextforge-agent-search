"""Offline contract tests. All HTTP traffic is intercepted before DNS."""

import asyncio
import logging
from time import monotonic
from urllib.parse import parse_qs

import httpx
import pytest
import pytest_asyncio

from app.models.document import EngineError
from app.services import crawler_service as crawler

pytestmark = pytest.mark.asyncio
ROOT = "https://example.org"
CEDAR = (
    "<main><h1>Cedar ferry</h1><h2>Weekdays</h2><p>06:00</p>"
    "<h2>Weekends</h2><p>Sat 09:15, Sun 11:30.</p></main>"
)


@pytest_asyncio.fixture(autouse=True)
async def isolate(monkeypatch):
    def install(handler):
        monkeypatch.setattr(crawler, "_transport", httpx.MockTransport(handler))

    install(lambda req: pytest.fail("Unexpected network request"))
    yield install
    await crawler.close_crawler()


def html(body):
    return httpx.Response(200, text=body, headers={"content-type": "text/html; charset=utf-8"})


async def fetch(url=ROOT, account=None, seconds=10):
    return await crawler.fetch_page(url=url, account=account, deadline=monotonic() + seconds)


async def search(query="Cedar ferry weekend", url=ROOT + "/catalog"):
    return await crawler.discover(
        search_url=url, query=query, account=None, deadline=monotonic() + 10
    )


async def test_crawler_identifies_itself_on_every_hop(isolate):
    seen = []

    def serve(req):
        seen.append(req.headers["user-agent"])
        if req.url.path == "/start":
            return httpx.Response(302, headers={"Location": "/article"})
        return html("<main>Public article</main>")

    isolate(serve)
    await fetch(ROOT + "/start")
    assert len(seen) == 2 and seen[0] == seen[1]
    assert seen[0].startswith("ContextForgeBot/")
    assert "https://github.com/sayuj5/contextforge-agent-search" in seen[0]
    assert f"httpx/{httpx.__version__}" in seen[0]


async def test_cedar(isolate):
    def serve(req):
        if req.url.path == "/catalog":
            if not req.url.query:
                return html('<form><input type="search" name="phrase"></form>')
            assert req.url.params["phrase"] == "Cedar ferry weekend"
            return html(
                '<article><h2><a href="/cedar">Cedar ferry</a></h2>'
                "<p>Weekend departures</p></article>"
            )
        assert req.url.path == "/cedar"
        return html(CEDAR)

    isolate(serve)
    results = await search()
    url = ROOT + "/cedar"
    assert results == [dict(url=url, title="Cedar ferry", snippet="Weekend departures", date=None)]
    assert await fetch(url) == dict(
        url=url,
        final_url=url,
        html=CEDAR,
        rendered=False,
        warnings=[],
        text="Cedar ferry Weekdays 06:00 Weekends Sat 09:15, Sun 11:30.",
        date=None,
    )


@pytest.mark.parametrize("method", ["GET", "POST"])
async def test_form_and_dedup(isolate, method):
    query = 'lot "A&B" + 夏'

    def serve(req):
        if req.url.path == "/catalog":
            return html(
                f'<form action="docs/list?v=5" method="{method}">'
                '<input name="scope" type="hidden" value="all">'
                '<input type="search" name="phrase"></form>'
            )
        assert req.method == method
        assert req.url.params["v"] == "5"
        params = parse_qs((req.content or req.url.query).decode())
        assert params["phrase"] == [query] and params["scope"] == ["all"]
        return html(
            '<nav><article><a href="/home">Skip</a></article></nav>'
            '<article><a href="File?lot=A#top">A</a><time datetime="2026-10-10"></time></article>'
            '<article><a href="File?lot=A">dup</a></article>'
            '<article><a href="File?lot=B">B</a></article>'
            '<article><a href="#other">ignore</a></article>'
        )

    isolate(serve)
    rows = await search(query)
    assert [x["url"] for x in rows] == [ROOT + "/docs/File?lot=" + key for key in "AB"]
    assert rows[0]["date"] == "2026-10-10" and rows[1]["date"] is None


async def test_empty_and_unknown(isolate):
    isolate(lambda r: html("<main>No matches found</main>"))
    assert await search() == []
    isolate(lambda r: httpx.Response(200, json={"results": []}))
    assert await search() == []
    isolate(lambda r: html("<form><input type=email></form>"))
    with pytest.raises(EngineError) as err:
        await search()
    assert err.value.code == "unsupported"


async def test_limits_and_structured_results(isolate):
    rows = [{"url": f"/doc?v={i}", "title": str(i), "date": "2023-02-29"} for i in range(90)]
    isolate(lambda req: httpx.Response(200, json={"results": rows}))
    results = await search()
    assert len(results) == crawler.MAX_RESULTS and results[0]["date"] is None


async def test_malformed_and_plain(isolate):
    isolate(
        lambda r: html(
            '<meta property="article:published_time" content="2026-02-20T12:05Z">'
            '<main><script>fake()</script><p hidden>hidden</p><h2 id="a">Guide</h2><p>yes'
        )
    )
    page = await fetch()
    assert page["text"] == "Guide yes" and 'id="a"' in page["html"]
    assert page["date"] == "2026-02-20"
    isolate(lambda r: httpx.Response(200, text="<b>not HTML</b>"))
    plain = await fetch()
    assert plain["text"] == "<b>not HTML</b>" and "&lt;b&gt;" in plain["html"]
    isolate(lambda r: httpx.Response(200, headers={"content-type": "application/pdf"}))
    with pytest.raises(EngineError) as err:
        await fetch()
    assert err.value.code == "unsupported"


@pytest.mark.parametrize(
    "target",
    [
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://169.254.169.254/",
        "http://10.1.2.3/",
        "file:///tmp",
        "https://foo@example.org/",
    ],
)
async def test_redirect_validation(isolate, target):
    def serve(req):
        assert req.url.host == "example.org"
        return httpx.Response(302, headers={"location": target})

    isolate(serve)
    with pytest.raises(EngineError) as err:
        await fetch()
    assert err.value.code == "blocked"


@pytest.mark.parametrize(
    ("status", "code"), [(404, "not_found"), (403, "blocked"), (503, "internal")]
)
async def test_status(isolate, status, code):
    calls = []

    def serve(req):
        calls.append(req.method)
        return httpx.Response(status)

    isolate(serve)
    with pytest.raises(EngineError) as err:
        await fetch()
    assert err.value.code == code and len(calls) == (2 if status == 503 else 1)


async def test_deadline_and_cancellation(isolate):
    entered = asyncio.Event()
    finished = asyncio.Event()

    async def wait(req):
        entered.set()
        try:
            await asyncio.Event().wait()
        finally:
            finished.set()

    isolate(wait)
    with pytest.raises(EngineError) as err:
        await fetch(seconds=0.4)
    assert err.value.code == "internal" and finished.is_set()
    entered.clear()
    finished.clear()
    task = asyncio.create_task(fetch())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert finished.is_set()


async def test_account_isolation(isolate, caplog):
    site = "https://synthetic.sites.hack.produck.dev"
    seen = []

    async def serve(req):
        await asyncio.sleep(0)
        seen.append(req.headers.get("cookie"))
        return html("<main>private body</main>")

    isolate(serve)

    def account(key):
        return dict(login_url=site + "/login", cookie="sid=" + key, username="", password="")

    with caplog.at_level(logging.DEBUG):
        await asyncio.gather(
            fetch(site + "/?token=sensitive", account("alpha")),
            fetch(site, account("beta")),
            fetch(site),
        )
    assert set(seen) == {"sid=alpha", "sid=beta", None}
    assert all(word not in caplog.text for word in ("sid=", "sensitive", "private body"))
    with pytest.raises(EngineError):
        await fetch(ROOT, account("alpha"))


async def test_required_fields_and_existing_params(isolate):
    def serve(req):
        if req.url.params.get("term") == "old":
            return html(
                '<form role="search"><input name="term" required>'
                '<select name="lang" required><option value="fr" selected>Français</option></select>'
                '<button name="mode" value="docs">Search</button></form>'
            )
        assert req.url.query == b"v=%2B&lang=fr&mode=docs&term=new"
        return html('<main><a href="note">Note</a></main>')

    isolate(serve)
    assert (await search("new", ROOT + "/?v=%2B&term=old"))[0]["title"] == "Note"


async def test_browser_cancellation_cleanup(isolate, monkeypatch):
    started, closed = asyncio.Event(), asyncio.Event()

    class Browser:
        async def new_context(self, **kwargs):
            started.set()
            await asyncio.Event().wait()

        async def close(self):
            closed.set()

    async def launch(driver):
        return Browser()

    monkeypatch.setattr(crawler, "_launch", launch)
    isolate(lambda req: html('<main id="app"></main><script>load()</script>'))
    task = asyncio.create_task(fetch())
    try:
        await asyncio.wait_for(started.wait(), timeout=5)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert closed.is_set()


async def test_anonymous_session_cookie_isolation(isolate):
    async def serve(req):
        marker = req.url.params["tenant"]
        if req.url.path == "/start":
            return httpx.Response(
                302,
                headers={
                    "Location": "/end?tenant=" + marker,
                    "Set-Cookie": f"tenant={marker}; Path=/",
                },
            )
        await asyncio.sleep(0)
        assert req.headers["Cookie"] == "tenant=" + marker
        return html("<main>done</main>")

    isolate(serve)
    await asyncio.gather(*(fetch(ROOT + "/start?tenant=" + key) for key in ("A", "B")))


async def test_public_dns_policy(monkeypatch):
    import socket

    import httpcore

    from app.utils.url_utils import PublicNetwork

    answers = ["93.184.216.34", "127.0.0.1"]

    async def resolve(host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (ip, port)) for ip in answers]

    async def connect(self, ip, *args):
        return ip

    monkeypatch.setattr(asyncio.get_running_loop(), "getaddrinfo", resolve)
    monkeypatch.setattr(httpcore.AnyIOBackend, "connect_tcp", connect)
    with pytest.raises(EngineError) as err:
        await PublicNetwork().connect_tcp("example.org", 443)
    assert err.value.code == "blocked"
    answers.pop()
    assert await PublicNetwork().connect_tcp("example.org", 443) == answers[0]


async def test_redirect_and_charset(isolate):
    def serve(req):
        if req.url.host == "example.org":
            return httpx.Response(
                302,
                headers={
                    "location": "https://example.com/guide",
                    "set-cookie": "sid=synthetic; Path=/",
                },
            )
        assert "cookie" not in req.headers
        return httpx.Response(
            200,
            headers={"content-type": "text/html; charset=iso-8859-1"},
            content=b"<main>Caf\xe9</main>",
        )

    isolate(serve)
    page = await fetch(ROOT + "/start#heading")
    assert (
        page["url"] == ROOT + "/start#heading" and page["final_url"] == "https://example.com/guide"
    )
    assert page["text"] == "Café"


async def test_cross_site_form_and_auth_redirect(isolate):
    calls = []

    def serve(req):
        calls.append(req.url.host)
        if req.url.host == "example.org":
            return html('<form action="https://example.com/"><input type=search name=q></form>')
        return httpx.Response(307, headers={"location": ROOT})

    isolate(serve)
    with pytest.raises(EngineError):
        await search()
    site = "https://synthetic.sites.hack.produck.dev"
    with pytest.raises(EngineError):
        await fetch(site, dict(login_url=site, username="", password="", cookie="sid=test"))
    assert calls == ["example.org", "synthetic.sites.hack.produck.dev"]


async def test_login_with_hidden_field(isolate):
    site = "https://synthetic.sites.hack.produck.dev"

    def serve(req):
        if req.url.path == "/login":
            return html(
                '<form method="post" action="/session"><input type="hidden" name="csrf" value="a">'
                '<input name="member"><input type="password" name="secret"></form>'
            )
        if req.url.path == "/session":
            assert req.method == "POST"
            assert parse_qs(req.content.decode()) == {
                "csrf": ["a"],
                "member": ["test"],
                "secret": ["dummy"],
            }
            return httpx.Response(200, headers={"set-cookie": "sid=example; Path=/; Secure"})
        assert req.headers["cookie"] == "sid=example"
        return html("<article>Allowed</article>")

    isolate(serve)
    result = await fetch(
        site, dict(login_url=site + "/login", username="test", password="dummy", cookie="")
    )
    assert result["text"] == "Allowed"


async def test_decompression_and_cleanup(isolate, monkeypatch):
    import gzip

    class Payload(httpx.AsyncByteStream):
        closed = False

        async def __aiter__(self):
            yield gzip.compress(b"x" * 3000)

        async def aclose(self):
            self.closed = True

    monkeypatch.setattr(crawler, "MAX_BYTES", 200)
    stream = Payload()
    isolate(lambda req: httpx.Response(200, headers={"content-encoding": "gzip"}, stream=stream))
    with pytest.raises(EngineError) as err:
        await fetch()
    assert err.value.code == "unsupported" and stream.closed


async def test_hard_redirect_limit_and_no_post_retry(isolate):
    calls = []

    def serve(req):
        calls.append(req.method)
        if req.url.path == "/catalog":
            return (
                html('<form method="POST"><input name="q"></form>')
                if req.method == "GET"
                else httpx.Response(503)
            )
        return httpx.Response(302, headers={"location": "/again"})

    isolate(serve)
    with pytest.raises(EngineError):
        await fetch()
    assert len(calls) == 6
    calls.clear()
    with pytest.raises(EngineError):
        await search()
    assert calls == ["GET", "POST"]


async def test_prepopulated_results(isolate):
    isolate(
        lambda req: html(
            '<form><input type=search name=q></form><ul class="results">'
            '<li><a href="Docs?A=%2B">Original</a><p>Summary</p></li></ul>'
        )
    )
    assert await search() == [
        dict(url=ROOT + "/Docs?A=%2B", title="Original", snippet="Summary", date=None)
    ]


async def test_static_and_degraded(isolate, monkeypatch):
    calls = []

    async def unavailable(*args):
        calls.append(1)
        raise RuntimeError("browser unavailable")

    monkeypatch.setattr(crawler, "_render", unavailable)
    isolate(lambda req: html(CEDAR + "<script>analytics()</script>"))
    assert not (await fetch())["rendered"] and not calls
    isolate(lambda req: html('<div id="root"></div><script src="app.js"></script>'))
    with pytest.raises(EngineError) as err:
        await fetch()
    assert err.value.code == "unsupported"
    isolate(
        lambda req: html(
            "<main><article><p>Original post</p></article>"
            '<div id="replies"></div></main><script>load()</script>'
        )
    )
    page = await fetch()
    assert page["warnings"][0]["code"] == "partial" and page["text"] == "Original post"
    assert len(calls) == 2


async def test_chromium(isolate):
    from pathlib import Path

    from playwright.async_api import async_playwright

    async with async_playwright() as driver:
        if not (
            Path(driver.chromium.executable_path).exists()
            or Path("C:/Program Files/Google/Chrome/Application/chrome.exe").exists()
        ):
            pytest.skip("Chromium is not installed")

    def serve(req):
        assert req.url.host == "example.org"
        if req.url.path == "/forum":
            return html("""<div id="root"></div><script>
              fetch('http://127.0.0.1/private').catch(() => {});
              fetch('/visible').then(r=>r.json()).then(data=>{
                document.getElementById('root').innerHTML='<article><p>'+data.text+'</p></article>'
              });
            </script>""")
        if req.url.path == "/visible":
            return httpx.Response(200, json={"text": "Confirmed fix"})
        if req.url.path == "/thread":
            return html("""<main><article><p>Question</p></article><section id="replies"></section>
              <button onclick="document.querySelector('#replies').innerHTML='<p>Turn it off</p>'">
              Show replies</button></main><script>void 0</script>""")
        return html("""<main id="app"></main><script>
            document.getElementById('app').innerHTML='<article><a href="/thread">Advice</a></article>';
            </script>""")

    isolate(serve)
    forum = await fetch(ROOT + "/forum", seconds=18)
    assert forum["rendered"] and forum["text"] == "Confirmed fix"
    thread = await fetch(ROOT + "/thread")
    assert thread["rendered"] and "Turn it off" in thread["text"]
    assert "<p>Turn it off</p>" in thread["html"]
    assert (await search())[0]["url"] == ROOT + "/thread"
