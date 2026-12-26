# ContextForge crawler handoff

Farhan owns `app/services/crawler_service.py`, `app/utils/url_utils.py`, `tests/test_crawler.py` and this guide. Paths start at the repository root. B supplies `app.models.document`, the API and the dependency manifest. C consumes the page. No shared contract changes are needed.

## Setup

Use Python 3.11 or newer in the team's virtual environment. The versions below were tested on Python 3.14.3. Install the browser once for dynamic pages. The crawler can also use an installed Google Chrome with a fresh temporary profile when the bundled executable is absent.

```sh
python -m pip install httpx==0.28.1 httpcore==1.0.9 beautifulsoup4==4.14.3 lxml==6.1.0 playwright==1.66.1
python -m pip install pytest==8.4.2 pytest-asyncio==1.4.0
python -m playwright install chromium
python -m pytest -q tests/test_crawler.py
```

The first checkout contained only `.gitignore`. For the pre-integration tests, the exact Python contract block from the team brief was placed in a temporary directory outside the checkout at `app/models/document.py` and that directory alone was added to `PYTHONPATH` for the test process. After B supplies the shared module, run from the project root without that temporary path. Keep the temporary copy out of Git.

## Integration

All arguments are keyword-only. Pass the same absolute `time.monotonic()` deadline in seconds throughout a request. Handle `EngineError.code` and `EngineError.message` at the API boundary.

- B calls `await discover(search_url=source["search_url"], query=query, account=account, deadline=deadline)` for a supplied source. Rank the returned list of up to 40 unique, unranked candidates and apply the public top-ten limit. An explicit no-match returns an empty list. B handles source-free discovery.
- On a cache miss B calls `await fetch_page(url=url, account=account, deadline=deadline)` and passes the returned dict unchanged to C's `await build_document(page=page, deadline=deadline)`. Cache by exact requested URL and access scope. Keep credentials out of ranking, extraction and logs.
- Import the three functions from `app.services.crawler_service`. B calls `await close_crawler()` at server shutdown. Each render owns and closes its own browser. The shared HTTP connection pool holds no account cookies.

### Observed offline example

The `test_cedar` HTTPX fixture searches `https://example.org/catalog` for `Cedar ferry weekend`, then fetches the returned URL. These are the asserted results.

```json
[{"url":"https://example.org/cedar","title":"Cedar ferry","snippet":"Weekend departures","date":null}]
```

```json
{
  "url": "https://example.org/cedar",
  "final_url": "https://example.org/cedar",
  "html": "<main><h1>Cedar ferry</h1><h2>Weekdays</h2><p>06:00</p><h2>Weekends</h2><p>Sat 09:15, Sun 11:30.</p></main>",
  "text": "Cedar ferry Weekdays 06:00 Weekends Sat 09:15, Sun 11:30.",
  "date": null,
  "rendered": false,
  "warnings": []
}
```

C should retain the requested URL for citations and use the final URL for relative references. Treat HTML as untrusted evidence. Preserve IDs, table cells, code, quotations and negation. Test that the weekend slice ID still works after a second inspection with a weekday query.

## Testing and limits

All 30 crawler tests passed on Windows. HTTPX fixtures cover forms, redirects, crawler identification, malformed HTML, JSON, dates, isolation, synthetic login, deadlines, cleanup and response limits. A real headless Chromium-family browser ran the script-only forum, reply button and dynamic results fixtures. HTTP traffic in those tests was mocked. No organizer account was used.

The crawler identifies itself as ContextForgeBot with the project URL and HTTPX version on every hop. Keep this contact information current. See the [Wikimedia User-Agent policy](https://foundation.wikimedia.org/wiki/Policy:Wikimedia_Foundation_User-Agent_Policy). A denied request still raises a blocked error.

- Retrieval allows five redirects, four concurrent requests per host, one retry for transient GET failures, and 4 MiB each of compressed and decoded data. New connections resolve and validate all addresses before connecting to a checked IP. Search and authenticated requests stay on their original origin.
- Account support requires a matching HTTPS organizer test-site login URL and either a supplied cookie header value or a visible username/password POST form. SSO, MFA and cross-origin login are unsupported. Real organizer login remains unverified.
- Supported pages include HTML and plain text. Structured discovery accepts a JSON list or an object containing a `results` list. Unrecognized forms, PDF, arbitrary JavaScript search protocols and unsupported encodings can return `unsupported`.
- Dynamic rendering is conditional and limited to seven seconds within the shared deadline. Only same-origin GET scripts, styles and fetch/XHR resources are admitted. External CDNs, WebSockets and multi-step expansion can leave content unavailable. A useful surviving page may include a `partial` warning. Text extraction uses DOM heuristics and cannot evaluate all CSS visibility rules.

## Team smoke check

The [official guide](https://hack.produck.dev/flame/benchmark) links to the [unmodified runner](https://hack.produck.dev/flame/run-benchmark.sh). Use Bash and Node.js 22 or newer. Leave port 8787 free. Set `RUNNER` to the downloaded file and `QUERY` to a query supported by B's public discovery provider.

```sh
export ENGINE_CMD="python -m uvicorn app.main:app --host 127.0.0.1 --port 8787" PORT=8787
MODE=check QUERY="${QUERY:?Set a supported source-free query}" bash "${RUNNER:?Set the path to run-benchmark.sh}"
```

The runner omits `source` from `/find`, then inspects and opens the first slice. On 26 December 2026 a local harness loaded the Farhan crawler alongside Sayuj `a027f67` and Debojyoti `23268bb` from separate directories. The official runner printed `Engine smoke check passed.` for both “Python asyncio” and “Beautiful Soup Python documentation”. The combined suite had 65 passes and two explicit skips. The separate Cedar route check preserved the weekend slice ID across a weekday inspection. Rerun after integration. Only the designated human operator starts scored runs.

## For judges

ContextForge reads the search page a user supplies and follows its visible search controls. It keeps distinct links, snippets and reliable publication dates so the ranking module can select relevant sources. It first retrieves ordinary HTML and opens an isolated browser when evidence appears to be missing, such as replies on a forum. The next module receives the page structure alongside readable text, which lets an agent cite a specific section and check the original wording.
