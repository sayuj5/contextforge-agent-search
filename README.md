# ContextForge — Agent Context Retrieval Engine

**Hack the Flame 2.0 / Quackathon — Track 1: Produck (Search for Agents)**

ContextForge is a local, deterministic, security-hardened HTTP context retrieval engine built for AI agents using the `agent-search/1` contract.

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

### Backend (Python 3.11+)

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
copy .env.example .env
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8787
```

### Frontend (Node.js 22+)

The Vite + React + TypeScript UI lives in `frontend/` and proxies `/api/*` to `http://127.0.0.1:8787` (stripping the `/api` prefix).

```powershell
cd frontend
npm ci
npm run dev
```

- **Environment variable:** `VITE_API_BASE_URL` (defaults to `/api` when omitted).
- **Production build:** `npm run build` (outputs to `frontend/dist/`).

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

## 11. Demo Instructions (3-Minute Demo)

1. Start the server: `.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8787`
2. Run the demo script against the local server (or in-process):
   ```powershell
   .\.venv\Scripts\python.exe scripts\demo.py
   ```
   This demonstrates `/health`, `/find` (role-aware ranking + freshness), `/inspect` (section/table/chart outline + injection warning), and `/open` (query-independent exact slice retrieval).

## 12. Known Limitations

- Public discovery (`public_discover`) relies on live DuckDuckGo HTML and Wikipedia API responses when `source` is `null`.
- Playwright Chromium browser download failed in this Windows environment due to a transient SSL error from `cdn.playwright.dev`; static HTML crawling and `MockTransport` integration tests pass, while live Chromium JS rendering remains unverified locally.
- `produck` MCP server verification could not be completed in this Windows environment because `produck/mcp.json` invokes `sh`, which is not available on Windows `PATH`.
