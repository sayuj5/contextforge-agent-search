"""Bounded, source-directed retrieval for ContextForge."""

import asyncio
import json
import logging
import re
import zlib
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date
from html import escape
from time import monotonic
from urllib.parse import unquote_plus, urlencode
from weakref import WeakValueDictionary

import httpcore
import httpx
from bs4 import BeautifulSoup, Tag

from app.models.document import Account, Candidate, EngineError, Page
from app.services import filings
from app.services.pdf_reader import MAX_PDF_BYTES, extract_pdf
from app.utils.url_utils import PublicNetwork, checked_url, origin

MAX_BYTES = 4 * 1024 * 1024
MAX_RESULTS = 40
USER_AGENT = (
    "ContextForgeBot/1.0 (+https://github.com/sayuj5/contextforge-agent-search) "
    f"httpx/{httpx.__version__}"
)
HTML = {"text/html", "application/xhtml+xml"}
_GATE = WeakValueDictionary()
_IN_CRAWLER = ContextVar("contextforge_retrieval", default=False)


def _safe_trace(record: logging.LogRecord) -> bool:
    # HTTP/1.1 debug traces include raw response headers such as Set-Cookie.
    return not _IN_CRAWLER.get()


for _logger in ("httpcore.connection", "httpcore.http11"):
    logging.getLogger(_logger).addFilter(_safe_trace)

_TRANSIENT = (
    httpcore.NetworkError,
    httpcore.TimeoutException,
    httpcore.RemoteProtocolError,
    httpx.TransportError,
    OSError,
    TimeoutError,
)


def _unsupported() -> EngineError:
    return EngineError("unsupported", "Unsupported or incomplete source content.")


class LoginRequired(EngineError):
    """Source explicitly requested authentication."""

    def __init__(self) -> None:
        super().__init__("blocked", "Sign in to access this content.")


def _blocked() -> EngineError:
    return EngineError("blocked", "Source access is unavailable.")


@asynccontextmanager
async def _budget(deadline: float):
    remaining = deadline - monotonic() - 0.25
    token = _IN_CRAWLER.set(True)
    try:
        if remaining <= 0:
            raise TimeoutError
        async with asyncio.timeout(remaining):
            yield
        if monotonic() >= deadline:
            raise TimeoutError
    except TimeoutError:
        raise EngineError("internal", "Retrieval timed out.") from None
    except (EngineError, asyncio.CancelledError):
        raise
    except Exception:
        # Never include upstream exceptions, request URLs or response bodies.
        raise EngineError("internal", "Source retrieval failed.") from None
    finally:
        _IN_CRAWLER.reset(token)


class _Stream(httpx.AsyncByteStream):
    def __init__(self, response: httpcore.Response):
        self.response = response

    async def __aiter__(self):
        async for chunk in self.response.aiter_stream():
            yield chunk

    async def aclose(self):
        await self.response.aclose()


class _Transport(httpx.AsyncBaseTransport):
    """Use the public pool API for DNS pinning and avoid client URL logging."""

    def __init__(self):
        self.pool = httpcore.AsyncConnectionPool(
            # Keep the same default CA roots and hostname verification for
            # each TLS connection without re-reading the trust store per host.
            network_backend=PublicNetwork(), max_connections=16,
            ssl_context=httpcore.default_ssl_context(),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        raw = await self.pool.handle_async_request(
            httpcore.Request(
                request.method,
                str(request.url),
                headers=request.headers.raw,
                content=request.stream,
                extensions=request.extensions,
            )
        )
        return httpx.Response(raw.status, headers=raw.headers, stream=_Stream(raw))

    async def aclose(self):
        await self.pool.aclose()


_transport: httpx.AsyncBaseTransport | None = None


async def close_crawler() -> None:
    global _transport
    transport, _transport = _transport, None
    if transport:
        await asyncio.shield(transport.aclose())


async def _read(response: httpx.Response) -> bytes:
    mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
    limit = MAX_PDF_BYTES if mime == "application/pdf" else MAX_BYTES
    encoding = response.headers.get("content-encoding", "identity").lower()
    if encoding not in {"identity", "gzip", "deflate"}:
        raise _unsupported()
    decoder = None
    if encoding != "identity":
        decoder = zlib.decompressobj(31 if encoding == "gzip" else 15)
    body = bytearray()
    total = 0
    # MockTransport also accepts already buffered responses.
    if response.is_stream_consumed:
        if len(response.content) > limit:
            raise _unsupported()
        return response.content
    async for chunk in response.aiter_raw():
        total += len(chunk)
        if total > limit:
            raise _unsupported()
        if decoder:
            try:
                chunk = decoder.decompress(chunk, limit + 1 - len(body))
            except zlib.error:
                raise _unsupported() from None
        body.extend(chunk)
        if len(body) > limit:
            raise _unsupported()
    if decoder and (not decoder.eof or decoder.unused_data):
        raise _unsupported()
    return bytes(body)


@dataclass
class _Resource:
    url: str
    mime: str
    body: bytes
    charset: str | None

    def decode(self) -> str:
        encoding = self.charset
        if not encoding:
            meta = re.search(rb"""<meta\b[^>]*charset=["']?([\w-]+)""", self.body[:4096], re.I)
            encoding = meta[1].decode("ascii") if meta else "utf-8-sig"
        try:
            return self.body.decode(encoding, "replace")
        except (LookupError, UnicodeError):
            return self.body.decode("utf-8", "replace")


class _Session:
    """One call owns its cookies. Only connection pools are shared."""

    def __init__(self, url: str, deadline: float):
        global _transport
        if _transport is None:
            _transport = _Transport()
        self.transport = _transport
        self.deadline = deadline
        self.site = origin(url)
        self.cookies = httpx.Cookies()
        self.supplied = ""

    def _build(self, url: str, data: str | None, timeout: float) -> httpx.Request:
        headers = {"Accept-Encoding": "gzip, deflate", "User-Agent": USER_AGENT}
        if data is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        req = httpx.Request(
            "GET" if data is None else "POST",
            url,
            content=data,
            headers=headers,
            extensions={"timeout": httpx.Timeout(timeout).as_dict()},
        )
        if origin(url) == self.site:
            self.cookies.set_cookie_header(req)
            if self.supplied:
                req.headers["cookie"] = self.supplied
        return req

    async def _exchange(self, url: str, data: str | None) -> _Resource | tuple[str, int]:
        for attempt in range(2):
            remaining = self.deadline - monotonic() - 0.3
            if remaining <= 0:
                raise TimeoutError
            # Restarting a slow streamed report at six seconds discards all received bytes.
            timeout = remaining if httpx.URL(url).path.lower().endswith(".pdf") else min(remaining, 6.0)
            req = self._build(url, data, timeout)
            retry = data is None and not attempt and remaining > 1
            try:
                async with asyncio.timeout(timeout):
                    response = await self.transport.handle_async_request(req)
                    response.request = req
                    try:
                        status = response.status_code
                        if retry and status in {502, 503, 504}:
                            continue
                        if origin(url) == self.site:
                            self.cookies.extract_cookies(response)
                        if status in {301, 302, 303, 307, 308}:
                            return checked_url(response.headers.get("location", ""), url), status
                        if status == 401:
                            raise LoginRequired()
                        if status in {403, 407, 429, 451}:
                            raise _blocked()
                        if status in {404, 410}:
                            raise EngineError("not_found", "Source not found.")
                        if not 200 <= status < 300:
                            raise EngineError("internal", "Source returned an error.")
                        mime = response.headers.get("content-type", "").split(";")[0]
                        return _Resource(
                            url,
                            mime.strip().lower(),
                            await _read(response),
                            response.charset_encoding,
                        )
                    finally:
                        await response.aclose()
            except _TRANSIENT:
                if not retry:
                    raise
        raise EngineError("internal", "Retry limit reached.")

    async def request(self, url: str, data: str | None = None, *, local=False) -> _Resource:
        for _ in range(6):
            url = checked_url(url)
            if (local or data is not None) and origin(url) != self.site:
                raise _blocked()
            gate = _GATE.setdefault(httpx.URL(url).host, asyncio.Semaphore(4))
            async with gate:
                result = await self._exchange(url, data)
            if isinstance(result, _Resource):
                return result
            url, status = result
            if status in {301, 302, 303}:
                data = None
        raise EngineError("blocked", "Too many redirects.")


def _hidden(tag: Tag) -> bool:
    return (
        tag.has_attr("hidden")
        or tag.get("aria-hidden") == "true"
        or bool(re.search(r"display:\s*none|visibility:\s*hidden", tag.get("style", ""), re.I))
    )


def _dom(html: str) -> BeautifulSoup:
    soup = BeautifulSoup(html, "lxml")
    for tag in soup.find_all(True):
        if tag.attrs is not None and (
            _hidden(tag) or tag.name in {"template", "style", "noscript"}
        ):
            tag.decompose()
    return soup


def _text(tag: Tag) -> str:
    return " ".join(tag.get_text(" ", strip=True).split())


def _date(value) -> str | None:
    if isinstance(value, str) and re.match(r"^\d{4}-\d\d-\d\d(?:[T\s]|$)", value.strip()):
        try:
            return date.fromisoformat(value.strip()[:10]).isoformat()
        except ValueError:
            pass
    return None


def _published(tag: Tag) -> str | None:
    item = tag.select_one(
        '[property="article:published_time"], [itemprop="datePublished"], '
        'meta[name="date"], time.published, time[pubdate]'
    )
    if item is None:
        times = tag.select("time[datetime]")
        if len(times) != 1 or (tag.name == "[document]" and not times[0].find_parent("article")):
            return None
        item = times[0]
    return _date(item.get("content") or item.get("datetime") or _text(item))


def _fields(form: Tag) -> list[tuple[str, str]]:
    result = []
    for control in form.select("[name]:not([disabled])"):
        name = control["name"]
        kind = control.get("type", "text").lower()
        if kind in {"checkbox", "radio"} and not control.has_attr("checked"):
            continue
        if control.name == "select":
            option = control.select_one("option[selected]") or control.find("option")
            if option:
                result.append((name, option.get("value", _text(option))))
        elif control.name == "input" and kind in {"hidden", "radio", "checkbox", "text", "search"}:
            result.append(
                (name, control.get("value", "on" if kind in {"checkbox", "radio"} else ""))
            )
    submit = form.select("button:not([type]), button[type=submit], input[type=submit]")
    if len(submit) == 1 and not submit[0].has_attr("disabled"):
        button = submit[0]
        if button.has_attr("formmethod") or button.has_attr("formaction"):
            raise _unsupported()
        if button.get("name"):
            result.append((button["name"], button.get("value", "")))
    return result


async def _submit(session: _Session, url: str, form: Tag, values: dict[str, str]) -> _Resource:
    target = checked_url(form.get("action") or url, url)
    method = form.get("method", "get").lower()
    original, destination = httpx.URL(url), httpx.URL(target)
    if (method == "get" and original.path == destination.path and not destination.query
            and origin(url) == origin(target)):
        target = str(destination.copy_with(query=original.query))
    fields = [(k, v) for k, v in _fields(form) if k not in values]
    fields.extend(values.items())
    filled = {name for name, value in fields if value}
    if any(
        control["name"] not in filled for control in form.select("[required][name]:not([disabled])")
    ):
        raise _unsupported()
    if method == "post":
        return await session.request(target, urlencode(fields), local=True)
    if method != "get":
        raise _unsupported()
    # Preserve the original encoding and ordering of unrelated URL parameters.
    parts = httpx.URL(target)
    query = [
        p
        for p in parts.query.decode().split("&")
        if p and unquote_plus(p.partition("=")[0]) not in values
    ]
    query.append(urlencode(fields))
    return await session.request(str(parts.copy_with(query="&".join(query).encode())), local=True)


async def _archive_pdf(session: _Session, url: str) -> _Resource | None:
    """Fetch large public reports in bounded ranges pinned to one representation."""
    gate = _GATE.setdefault(httpx.URL(url).host, asyncio.Semaphore(4))

    async def part(start: int, end: int, etag: str = "", total: int = 0):
        async with gate:
            left = session.deadline - monotonic() - 0.5
            if left <= 0:
                raise TimeoutError
            req = session._build(url, None, left)
            req.headers.update({"Range": f"bytes={start}-{end}", "Accept-Encoding": "identity"})
            if etag:
                req.headers["If-Match"] = etag
            response = await session.transport.handle_async_request(req)
            response.request = req
            try:
                if response.status_code in {401, 403, 407, 429, 451}:
                    raise _blocked()
                if response.status_code in {404, 410}:
                    raise EngineError("not_found", "Source not found.")
                mime = response.headers.get("content-type", "").partition(";")[0].strip().lower()
                if mime != "application/pdf" or response.status_code != 206:
                    if etag:
                        raise _unsupported()
                    if response.status_code == 200 and mime == "application/pdf":
                        return await _read(response), "", 0
                    return None
                tag = response.headers.get("etag", "")
                span = re.fullmatch(r"bytes (\d+)-(\d+)/(\d+)", response.headers.get("content-range", ""))
                if not etag and not re.fullmatch(r'"[^"]+"', tag):
                    return None
                if not span or (etag and tag != etag):
                    raise _unsupported()
                lo, hi, size = map(int, span.groups())
                if (not 0 < size <= MAX_PDF_BYTES or (total and size != total)
                        or lo != start or hi != min(end, size - 1)
                        or response.headers.get("content-encoding", "identity") != "identity"):
                    raise _unsupported()
                data = await _read(response)
                if len(data) != hi - lo + 1:
                    raise _unsupported()
                return data, tag, size
            finally:
                await response.aclose()

    first = await part(0, 65535)
    if first is None:
        return None
    head, etag, total = first
    if not head.startswith(b"%PDF-"):
        raise _unsupported()
    step = max(262144, (total - len(head) + 3) // 4)
    tasks = [asyncio.create_task(part(i, min(i + step, total) - 1, etag, total))
             for i in range(len(head), total, step)]
    try:
        pieces = await asyncio.gather(*tasks)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
    return _Resource(url, "application/pdf", b"".join([head, *(p[0] for p in pieces)]), None)


async def _start(
    url: str, account: Account | None, deadline: float, *, search=False
) -> tuple[_Session, _Resource]:
    url = checked_url(url)
    session = _Session(url, deadline)
    if account:
        login = checked_url(account["login_url"])
        scheme, host, port = session.site
        if (
            scheme != "https"
            or port
            or origin(login) != session.site
            or not host.endswith(".sites.hack.produck.dev")
        ):
            raise _blocked()
        if account["cookie"]:
            if not re.fullmatch(r"[\x20-\x7e]+", account["cookie"]):
                raise _blocked()
            session.supplied = account["cookie"]
        elif account["username"] and account["password"]:
            entry = await session.request(login, local=True)
            soup = _dom(entry.decode())
            password = soup.select_one('form input[type="password"][name]')
            form = password.find_parent("form") if password else None
            if not form or form.get("method", "").lower() != "post":
                raise _blocked()
            user = form.select_one(
                'input[name]:is([autocomplete="username"],[type="text"],'
                '[type="email"],:not([type]))'
            )
            if not user:
                raise _blocked()
            await _submit(
                session,
                entry.url,
                form,
                {user["name"]: account["username"], password["name"]: account["password"]},
            )
            if not session.cookies:
                raise _blocked()
        else:
            raise _blocked()
    if (
        not account and not search and url.startswith("https://www.annualreports.com/HostedData/")
        and httpx.URL(url).path.lower().endswith(".pdf")
    ):
        report = await _archive_pdf(session, url)
        if report:
            return session, report
    resource = await session.request(url, local=bool(account) or search)
    if not account:
        session.site = origin(resource.url)
    return session, resource


_CARD = "article, .result, .search-result, .result-card, main .card, main li:has(> a[href]), [data-result], .results li, #results li, .search-results li"
_LINKS = ".results a[href], #results a[href], .search-results a[href], [role=listitem] a[href], main li a[href], main h2 a[href], main h3 a[href]"
_EMPTY = re.compile(
    r"\b(?:no (?:matching )?(?:results|matches|documents)|nothing found|0 results)\b", re.I
)


def _candidate(base, href, title, snippet, published) -> Candidate | None:
    if not isinstance(href, str) or not href.strip() or href.strip().startswith("#"):
        return None
    if not isinstance(title, str) or not title.strip():
        return None
    try:
        url = checked_url(href.strip(), base)
    except EngineError:
        return None
    if url == base:
        return None
    return Candidate(
        url=url,
        title=title.strip()[:512],
        snippet=snippet[:1500] if isinstance(snippet, str) else "",
        date=published,
    )


def _results(resource: _Resource, soup: BeautifulSoup | None) -> list[Candidate]:
    found = {}
    if soup is None:
        try:
            payload = json.loads(resource.decode())
        except (ValueError, RecursionError):
            raise _unsupported() from None
        rows = payload.get("results") if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise _unsupported()
        for row in rows:
            if isinstance(row, dict):
                item = _candidate(
                    resource.url,
                    row.get("url"),
                    row.get("title"),
                    row.get("snippet"),
                    _date(row.get("date")),
                )
                if item:
                    found.setdefault(item["url"], item)
            if len(found) >= MAX_RESULTS:
                break
        if rows and not found:
            raise _unsupported()
        return list(found.values())

    for noise in soup.select(
        "nav, footer, [role=navigation], .share, .pagination, script, .share-link, [aria-label^=share i]"
    ):
        noise.decompose()
    cards = soup.select(_CARD) or soup.select(_LINKS) or soup.select("main > a[href]")
    for card in cards:
        link = (
            card
            if card.name == "a"
            else (
                card.select_one("h1 a[href], h2 a[href], h3 a[href], .title a[href], a.title[href]")
                or card.select_one("a[href]")
            )
        )
        if not link or set(link.get("rel", [])) & {"next", "prev", "home", "help"}:
            continue
        descriptions = card.select(".snippet, [data-snippet], .description, .summary, .excerpt") or card.select("p")
        snippet = " ".join(dict.fromkeys(_text(el) for el in descriptions[:4]))
        heading = link.select_one("h1, h2, h3") or link
        item = _candidate(
            resource.url,
            link["href"],
            _text(heading) or link.get("title"),
            snippet,
            _published(card),
        )
        if item:
            found.setdefault(item["url"], item)
        if len(found) >= MAX_RESULTS:
            break
    return list(found.values())


def _search_form(soup: BeautifulSoup):
    for form in soup.select("form"):
        if form.select_one("input[type=password]"):
            continue
        for control in form.select("input[name]:not([disabled]), textarea[name]:not([disabled])"):
            kind = control.get("type", "text").lower()
            if kind not in {"text", "search"}:
                continue
            hint = " ".join(control.get(key, "") for key in ("name", "placeholder", "aria-label"))
            label = (
                form.find("label", attrs={"for": control.get("id")})
                if control.get("id")
                else control.find_parent("label")
            )
            if label:
                hint += " " + _text(label)
            if (
                kind == "search"
                or form.get("role") == "search"
                or re.search(r"\b(q|query|search|keywords?|terms?|find)\b", hint, re.I)
            ):
                return form, control["name"]
    return None


def _html(resource: _Resource) -> tuple[str, BeautifulSoup]:
    html = resource.decode()
    if resource.mime == "text/plain":
        html = f"<main><pre>{escape(html)}</pre></main>"
    elif resource.mime not in HTML and (resource.mime or not html.lstrip().startswith("<")):
        raise _unsupported()
    soup = _dom(html)
    if soup.select_one("form input[type=password]") and not soup.select_one("article, .result"):
        raise LoginRequired()
    return html, soup


_ROOT = "#app, #root, #__next, [data-reactroot]"
_REPLIES = "#replies, .replies, [data-replies], #comments, .comments"
_MORE = re.compile(r"^(?:show|load|view|expand)(?: all| more)?(?: \d+)? (?:replies|comments)(?:\s*\(\d+\))?$", re.I)
_BROWSERS = asyncio.Semaphore(2)


def _needs_render(soup: BeautifulSoup, search=False) -> str | None:
    if not soup.find("script"):
        return None
    if search:
        if not _EMPTY.search(_text(soup)) and not soup.select_one(_CARD + ", " + _LINKS):
            return "search"
        return None
    if any(_MORE.fullmatch(_text(t)) for t in soup.select("button:not([disabled])")):
        return "replies"
    count = re.search(r"\b([1-9]\d*)\s+(?:repl(?:y|ies)|comments?)\b", _text(soup), re.I)
    if count:
        visible = soup.select(".reply, .comment, [data-reply], [data-comment-id]")
        if visible:
            return "replies" if len(visible) < int(count[1][:7]) else None
        if not soup.select_one("#replies p, .replies p, #comments p, .comments p, article + article"):
            return "replies"
    for area in soup.select(_REPLIES):
        if not _text(area) or re.match(r"loading\b", _text(area), re.I):
            return "replies"
    if soup.select_one('.skeleton, [aria-busy="true"], [data-loading]'):
        return "content"
    main = soup.select_one("main") or soup.select_one(_ROOT) or soup.body or soup
    if not _text(main) or re.fullmatch(
        r"(loading|please wait|enable javascript)(?:[\s.…!]+(?:content|results|replies)?)?[\s.…!]*",
        _text(main),
        re.I,
    ):
        return "content"
    return None


_READY = r"""
({kind, original, replies, links}) => {
    const visible = el => !!el && el.getClientRects().length && el.innerText?.trim();
    const all = selector => [...document.querySelectorAll(selector)].filter(visible);
    if (kind === 'search')
        return all(links).length > 0 || document.querySelector('form input[type=search][name]') ||
            /no (matching )?(results|matches)|nothing found|0 results/i.test(document.body.innerText);
    if (kind === 'replies')
        return all(replies).some(el => !/^loading\b/i.test(el.innerText.trim())
            && !original.includes(el.innerText.trim()));
    const main = document.querySelector('main, article, #app, #root, #__next') || document.body;
    const text = main.innerText.trim().replace(/\s+/g, ' ');
    return text && text !== original && !/^(loading|please wait|enable javascript)/i.test(text)
        && !main.querySelector('.skeleton, [aria-busy=true]');
}
"""


async def _launch(driver):
    from playwright.async_api import Error

    # Fail closed for any traffic not handled by the HTTP route below.
    options = dict(
        headless=True,
        proxy={"server": "http://blocked.invalid:9"},
        args=[
            "--proxy-bypass-list=<-loopback>",
            "--disable-background-networking",
            "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
        ],
    )
    try:
        return await driver.chromium.launch(**options)
    except Error as exc:
        if "Executable doesn't exist" not in str(exc):
            raise
        return await driver.chromium.launch(channel="chrome", **options)


async def _render(session: _Session, resource: _Resource, soup: BeautifulSoup, kind: str) -> str:
    from playwright.async_api import async_playwright

    left = session.deadline - monotonic() - 0.8
    if left <= 0:
        raise _unsupported()
    async with _BROWSERS, asyncio.timeout(min(9, left)), async_playwright() as driver:
        browser = await _launch(driver)
        try:
            context = await browser.new_context(service_workers="block", accept_downloads=False)
            count = 0
            size = 0
            served = False

            async def intercept(route):
                nonlocal count, size, served
                request = route.request
                try:
                    target = checked_url(request.url)
                    if (
                        request.resource_type == "document"
                        and not served
                        and target in {resource.url, resource.url + "/"}
                    ):
                        served = True
                        await route.fulfill(
                            content_type="text/html; charset=utf-8", body=resource.decode()
                        )
                        return
                    if (
                        request.method != "GET"
                        or request.resource_type not in {"script", "xhr", "fetch", "stylesheet"}
                        or origin(target) != session.site
                        or count >= 24
                        or size >= 2 * MAX_BYTES
                    ):
                        await route.abort()
                        return
                    count += 1
                    sub = await session.request(target, local=True)
                    size += len(sub.body)
                    if size > 2 * MAX_BYTES:
                        await route.abort()
                        return
                    await route.fulfill(
                        content_type=sub.mime or "application/octet-stream", body=sub.body
                    )
                except Exception:
                    await route.abort()

            await context.route("**/*", intercept)
            await context.route_web_socket("**/*", lambda ws: ws.close())
            page = await context.new_page()
            await page.goto(resource.url, wait_until="domcontentloaded")
            if kind == "replies":
                button = page.get_by_role("button", name=_MORE).first
                if await button.is_visible() and await button.evaluate(
                    "el => el.tagName === 'BUTTON' && !el.form"
                ):
                    await button.click(timeout=700)
            main = soup.select_one("main, article, #app, #root, #__next") or soup.body or soup
            await page.wait_for_function(
                _READY,
                arg={
                    "kind": kind,
                    "original": _text(main),
                    "replies": _REPLIES + ", .reply, .comment, [data-reply], article, [data-comment-id]",
                    "links": _LINKS + ", article a, .result a, .search-result a, [data-result] a",
                },
                timeout=4000,
            )
            if kind == "replies":
                # Give batched reply loads a short window after the first update.
                for _ in range(3):
                    await page.wait_for_timeout(120)
                    if not await button.is_visible() or not await button.is_enabled():
                        continue
                    if await button.evaluate("el => el.tagName === 'BUTTON' && !el.form"):
                        await button.click(timeout=600)
                        await page.wait_for_timeout(120)
            dom = await page.content()
            if len(dom.encode()) > MAX_BYTES:
                raise _unsupported()
            return dom
        finally:
            await asyncio.shield(browser.close())


async def _rendered(session, resource, soup, kind):
    try:
        dom = await _render(session, resource, soup, kind)
        return dom, _dom(dom)
    except Exception:
        raise _unsupported() from None


async def discover(
    *, search_url: str, query: str, account: Account | None, deadline: float
) -> list[Candidate]:
    async with _budget(deadline):
        session, resource = await _start(search_url, account, deadline, search=True)
        for submitted in (False, True):
            if resource.mime == "application/json" or resource.mime.endswith("+json"):
                return _results(resource, None)
            _, soup = _html(resource)
            form = _search_form(soup)
            if (submitted or not form) and _needs_render(soup, search=True):
                _, soup = await _rendered(session, resource, soup, "search")
                form = _search_form(soup)
            if (
                form
                and not submitted
                and not soup.select_one(
                    ".results a, #results a, .search-results a, .result a, .search-result a, [data-result] a, article h2 a"
                )
            ):
                resource = await _submit(session, resource.url, form[0], {form[1]: query})
                continue
            results = _results(resource, soup)
            if (
                results
                or _EMPTY.search(_text(soup))
                or soup.select_one(".no-results, [data-empty]")
            ):
                return results
            raise _unsupported()


async def fetch_page(*, url: str, account: Account | None, deadline: float) -> Page:
    async with _budget(deadline):
        if account is None and (table := filings.prepared(url)):
            return Page(url=url, final_url=url, html=f"<main>{table}</main>", text="", date=None,
                        rendered=False, warnings=[{"code": "partial", "detail": "Selected financial statement tables."}])
        session, resource = await _start(url, account, deadline)
        if resource.mime == "application/pdf" or resource.body.startswith(b"%PDF-"):
            html = await extract_pdf(resource.body, deadline)
            return Page(url=url, final_url=resource.url, html=html, text=_text(_dom(html)),
                        date=None, rendered=False, warnings=[])
        html, soup = _html(resource)
        rendered = False
        warnings = []
        if url.startswith(f"{filings.BASE}/") and "/sec-reports-10k/" in url:
            if table := filings.statement_html(soup):
                return Page(url=url, final_url=resource.url, html=f"<main>{table}</main>", text="", date=None,
                            rendered=False, warnings=[{"code": "partial", "detail": "Selected financial statement tables."}])
        kind = _needs_render(soup)
        if kind:
            try:
                html, soup = await _rendered(session, resource, soup, kind)
                rendered = True
            except EngineError:
                evidence = soup.select_one("article p, main p, pre, table, .post")
                if (
                    not evidence
                    or not _text(evidence)
                    or _text(evidence).lower().startswith("loading")
                ):
                    raise
                warnings.append(
                    {"code": "partial", "detail": "Dynamic content could not be loaded."}
                )
        text = _text(soup.find("main") or soup.body or soup)
        if not text:
            raise _unsupported()
        if re.search(r"\b(?:sign in|log in|login) (?:is required )?to (?:view|see|read|access|continue)\b", text, re.I):
            # A successful HTTP response can contain only a title, reply
            # count and sign-in prompt. It has no evidence to open. Preserve
            # public articles, tables and real posts next to a gated section.
            content = soup.find("main") or soup
            posts = content.select("article, .reply, .comment, .post, table, pre, [data-comment-id]")
            visible = [
                _text(block) for block in content.select("p, blockquote, li")
                if not re.search(r"\b(?:sign in|log in|login)\b", _text(block), re.I)
            ]
            if (len(text) <= 340 and not any(len(t) >= 65 for t in visible)
                    and not any(len(_text(post)) >= 140 or post.name in {"table","pre"} for post in posts)):
                raise LoginRequired()
            warnings.append({"code": "login_required", "detail": "The source restricts some content to signed-in users."})
        return Page(
            url=url,
            final_url=resource.url,
            html=html,
            text=text,
            date=_published(soup),
            rendered=rendered,
            warnings=warnings,
        )
