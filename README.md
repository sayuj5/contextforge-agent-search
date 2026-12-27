# ContextForge — Agent Context Retrieval Engine

**Hack the Flame 2.0 / Quackathon — Track 1: Produck (Search for Agents)**

ContextForge is a local, deterministic, security-hardened HTTP context retrieval engine built for AI agents using the `agent-search/1` contract.

[**Watch the 2:36 prototype demo**](docs/demo/ContextForge-Demo.mp4?raw=true) · [Captions](docs/demo/ContextForge.srt) · [Transcript](docs/demo/Narration.txt)

[![ContextForge demo cover](docs/demo/ContextForge-Cover.png)](docs/demo/ContextForge-Demo.mp4?raw=true)

The recording shows the same query returning different sources for engineering, finance and security. It also shows how to open one 58-token passage from five Python style guide entries totaling an estimated 1,223 tokens. Those estimates cover the retrieved text only.

---

## 1. What ContextForge Is

ContextForge provides AI agents with a three-stage retrieval interface over live web sources:
- **`POST /find`**: Discover and rank relevant sources with role-aware scoring, authority priors, freshness filtering, and transparent `why` explanations.
- **`POST /inspect`**: Fetch a page, isolate untrusted prompt-injection instructions, and expose a navigable outline of `section`, `table`, and `chart` slices with token estimates.
- **`POST /open`**: Retrieve the exact content of a previously identified `slice_id` independently of any search query.

## 2. The Problem It Solves

Conventional search engines return unstructured link lists optimized for human clicks and SEO farms, while naive web scrapers dump raw HTML into an agent's context window—wasting tokens, breaking on login walls, leaking credentials, and exposing agents to indirect prompt injection. ContextForge solves this with predictable JSON contracts, bounded response sizes, stable slice addressing, SSRF/redirect protection, and multi-signal agent-centric ranking.

## 3. Architecture

```mermaid
flowchart LR
    Agent["AI Agent / Client"] -->|"HTTP JSON (agent-search/1)"| API["FastAPI Router (127.0.0.1:8787)"]
    API --> Orch["Orchestrator"]
    Orch -->|"source.search_url"| Crawler["Farhan: crawler_service (discover, fetch_page)"]
    Orch -->|"source = null"| PubDisc["Sayuj: public_discover"]
    PubDisc --> Ranker["Sayuj: rank & freshness"]
    Crawler --> Ranker
    Orch --> Cache["Sayuj: AccountIsolatedCache"]
    Crawler --> Inspector["Debojyoti: inspection_service (build_document, make_outline)"]
    Inspector --> Cache
    Orch --> Extractor["Debojyoti: extraction_service (open_slice)"]
```

## 4. Retrieval Lifecycle

### `/find` Retrieval Workflow

```mermaid
flowchart TD
    Req["POST /find"] --> Val["Validate contract, query, freshness"]
    Val --> Branch{"source.search_url present?"}
    Branch -->|"Yes"| SiteDisc["Member A: discover(search_url, query, account)"]
    Branch -->|"No"| PubDisc["Member B: public_discover(query, role, max_age_days)"]
    SiteDisc -->|"Error (no fallback)"| Err["Structured EngineError JSON"]
    SiteDisc --> Rank["Member B: rank(candidates, query, role, max_age_days)"]
    PubDisc --> Rank
    Rank --> Cap["Cap <= 10 results & <= 65,536 bytes"]
    Cap --> Resp["Return {results, warnings}"]
```

### `/inspect` and `/open` Lifecycle

```mermaid
sequenceDiagram
    participant A as AI Agent
    participant O as Orchestrator
    participant C as AccountIsolatedCache
    participant M as Member A (fetch_page)
    participant I as Member C (Inspector)

    A->>O: POST /inspect (url, query)
    O->>C: get_document(account_id, url)
    alt Cache Miss
        O->>M: fetch_page(url, account, deadline)
        M-->>O: Page (SSRF/redirect/auth/partial checked)
        O->>I: build_document(page, deadline)
        I-->>O: Document (stable slice_ids, injection filtered)
        O->>C: set_document(account_id, url, doc)
    end
    O->>I: make_outline(document, query)
    O-->>A: {outline (<=200), warnings} (<=65,536 B)

    A->>O: POST /open (url, slice_id)
    O->>C: get_document(account_id, url)
    O->>I: open_slice(document, slice_id)
    O-->>A: {slice_id, kind, content, date, warnings} (<=262,144 B)
```

## 5. Component Responsibilities

```mermaid
flowchart TB
    subgraph MemberA["Member A — Farhan (app/crawler.py)"]
        A1["discover()"]
        A2["fetch_page()"]
        A3["close_crawler()"]
    end
    subgraph MemberB["Member B — Sayuj (app/main.py, routes, services)"]
        B1["FastAPI & agent-search/1 Validation"]
        B2["public_discover() & rank()"]
        B3["Freshness, Cache & Orchestration"]
    end
    subgraph MemberC["Member C — Debojyoti (app/inspector.py)"]
        C1["build_document()"]
        C2["make_outline()"]
        C3["open_slice()"]
    end
    MemberB --> MemberA
    MemberB --> MemberC
```

## 6. API Contract (`agent-search/1`)

Server address: `http://127.0.0.1:8787`

| Endpoint | Request Fields | Response Fields | Limits |
| :--- | :--- | :--- | :--- |
| `POST /find` | `contract`, `query`, `role`, `freshness`, `source`, `account` | `results` (`url`, `title`, `date`, `trust`, `why`) | Max 10 results, 65,536 bytes |
| `POST /inspect` | `contract`, `url`, `query`, `account` | `outline` (`slice_id`, `kind`, `title`, `tokens`), `warnings` | Max 200 entries, 65,536 bytes |
| `POST /open` | `contract`, `url`, `slice_id`, `account` | `slice_id`, `kind`, `content`, `date`, `warnings` | Max 262,144 bytes |
| `GET /health` | — | `status`, `contract` | — |

## 7. Ranking Methodology

`app/services/ranking.py` computes a deterministic score combining:
1. **BM25 Lexical Relevance** (`0.40`): Title weighted 2x over snippet and URL path.
2. **Source Authority** (`0.22`): Domain priors for official docs, `.gov`/`.edu`, standards bodies, and advisories.
3. **Role Alignment** (`0.20`): Boosts sources matching the agent's `role` (e.g., `developer`, `security`, `researcher`, `analyst`, `legal`).
4. **Freshness** (`0.18`): Exponential decay relative to `freshness.max_age_days`; filters out dated items exceeding `max_age_days`.
5. **Anti-SEO & Injection Penalty**: Penalizes keyword stuffing and prompt-injection strings in titles/snippets.
6. **Deduplication**: Canonicalizes URLs (stripping `www.`, trailing slashes, and `utm_*` tracking params) and deduplicates near-identical titles.

## 8. Security and Safety Design

```mermaid
flowchart LR
    Input["URL / Headers / HTML"] --> SSRF["URL & SSRF Validator (blocks private/loopback/metadata IPs)"]
    SSRF --> Redir["Redirect Guard (re-validates every hop, max 5)"]
    Redir --> Auth["Account Isolation (cache keyed by account_id + URL)"]
    Auth --> Inject["Prompt-Injection Filter (neutralizes untrusted directives)"]
    Inject --> Logs["Credential-Safe Logging (redacts Bearer/API keys/cookies)"]
```

- **SSRF & Redirect Protection**: Blocks `localhost`, `127.0.0.1`, `169.254.169.254`, private RFC1918/IPv6 ranges, `file://` schemes, and embedded URL credentials.
- **Prompt-Injection Resistance**: Strips `<script>`, `<style>`, hidden elements, and neutralizes instruction-override patterns with `[UNTRUSTED_INSTRUCTION_FILTERED]` while emitting a `prompt_injection_detected` warning.
- **Account Isolation**: `AccountIsolatedCache` partitions cached documents by `(account_id, canonical_url)`. Secrets are excluded from `Account.__repr__` and redacted from logs/errors.

## 9. Local Setup

### Local demo with the integrated backend

Run these commands from the repository root with Python 3.11 and Node.js 22 or newer.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m scripts.demo_ui --browser
```

Open [the local demo](http://127.0.0.1:8788/). On Windows, double-click `Start-ContextForge.cmd` to reopen it after setup. The launcher uses the existing build when available. Rebuild after pulling UI changes. Stop the server with Ctrl+C in its terminal. On macOS or Linux, use `.venv/bin/python` and `npm` in place of the Windows commands.

The demo serves the built React UI at the root and mounts the existing FastAPI application under `/api`. Both use the same loopback address. The standalone engine and benchmark launcher still use `app.main:app` on port 8787 and require no Node.js frontend setup.

### Development with hot reload

Start the API from the repository root.

```powershell
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

In another terminal, run `npm.cmd --prefix frontend run dev`. Vite proxies `/api/*` to port 8787. Keep the default `VITE_API_BASE_URL=/api` for the integrated demo.

### ContextForge Evidence Intelligence Lab

The **Evidence Lab** tab extends the frontend workspace using only the existing `GET /health`, `POST /find`, `POST /inspect`, and `POST /open` APIs (zero backend changes):

1. **Context Budget Optimizer:** Configures an estimated token budget via slider or numeric input, evaluates requirement coverage, preserves structural signals (table headers, units/currency, dates/periods, caveats), and computes **Find minimum sufficient context** deterministically.
2. **Source Failure Simulator:** Disables one or more retrieved sources in a frontend-only simulation, recalculates requirement coverage, highlights newly unsupported requirements, and renders a deterministic **Evidence Dependency Map** (`Research Question → Requirements → Evidence Slices → Sources`).
3. **Evidence History:** Saves opened evidence slices locally in browser **IndexedDB** (`contextforge_evidence_lab`) without storing credentials, and provides deterministic line-by-line snapshot comparison.

**Known Lab Limitations:**
- Token estimates may be approximate (uses backend `outline[].tokens` or a deterministic `1.3×` word heuristic when unavailable).
- Requirement matching uses deterministic term/unit/period heuristics and labels uncertain matches as `"Potential match — needs verification"`.
- Source failure is a frontend-only simulation; multiple source domains do not establish independent corroboration.
- Snapshot comparison compares captured content; snapshot `capturedAt` is distinct from source publication `date`.

## 10. Testing

### Backend

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\ruff.exe check app tests scripts
```

### Frontend

```powershell
cd frontend
npm run lint
npx tsc --noEmit
npm run test
npm run build
```

## 11. Recording a short demo

1. Open the local UI and check that the header shows the online agent-search/1 backend.
2. Choose **Workers limits**. Show the ranked source, its URL, the trust score and the ranking explanation. Open **Advanced options** to show the role the example submitted.
3. Select **Inspect source**. Point out the source link, warning area, section title and estimated token count.
4. Click the outline entry to retrieve evidence. Compare **Raw text** with the formatted table and use **Copy evidence**. Expand **Source details** to show the exact slice ID.
5. Try **Sydney Opera House** for a different source type, or enter your own query. Recent searches last only for the current page session. Clear history before recording a new take.

### Why the evidence has this shape

An agent often sees only one passage. A value such as `128 MB` is ambiguous without its resource name and plan. ContextForge keeps the publisher's column headings and a Markdown separator on selected table rows. A single biographical field instead becomes a sentence naming the subject and event, followed by the original field value. For a row with multiple possible years, the engine avoids choosing a year on the reader's behalf. Number conversions appear separately under **Normalized quantities** so a reader can check them against the original.

The outline token count helps an agent choose how much to read. It estimates size and has no bearing on which facts a source supports. The demo captures a particular source revision and formatter. Adding the Markdown separator to the Workers table changes its estimate from 41 to 51 tokens while retaining the same quota rows.

### Why discovery and ranking are separate

- **Time-sensitive questions.** The engine filters the publisher's release history by date and series before choosing the latest or preceding edition. Two searches can therefore address different versions while sharing a cutoff.
- **Questions spanning pages.** For an attributed design or namesake, a link in the original article can resolve an ambiguous person. The biographical evidence has its own URL and slice ID. Each opened excerpt belongs to one source.
- **Audience and trust.** A role can change which publisher document is most relevant. For ambiguous site results, the engine can request a second search with general audience terms and read bounded anonymous previews. Login credentials stay within their original scope. Reported examples of instructions carry a warning, while live instructions are excluded from the recommended evidence.
- **Reliability.** Concurrent requests share short-lived publisher indexes. The search budget reserves time for a second financial archive. If a publisher lists a valid filing but the preview times out, inspection can retry the source with a fresh budget. None of these steps supplies a value when a document is unavailable.

### How we checked the prototype

We ran the official Produck launcher against the local HTTP service, using the smoke check before scored practice. We compared per-task grades with the previous build, then replayed failing retrieval patterns and added offline tests using invented documents. For example, two separate searches for the latest and preceding edition exposed a sorting bug that a single two-result search had missed. The UI smoke test exercises the same three endpoints through the demo server.

The practice board measures the public tasks. Source availability, changing pages and independent queries still affect results. A practice score does not establish performance on the private evaluation.

## 12. Known limitations

- Public sources require internet access and can change or rate-limit requests. The UI displays the engine's retrieved text and source metadata. It does not generate a separate answer.
- The UI supports public queries and supplied search URLs. Keep private credentials out of search fields. The API supports account parameters separately.
- The formatted view recognizes rectangular pipe-delimited data. Raw text and copying preserve the original evidence, including whitespace.
