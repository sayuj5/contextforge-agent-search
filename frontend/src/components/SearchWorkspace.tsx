import { Search } from "lucide-react";
import { useRef, useState, type FormEvent } from "react";
import {
  ApiClientError,
  findSources,
  inspectSource,
  openEvidenceSlice,
} from "../api/client";
import {
  CONTRACT_VERSION,
  type OpenResponse,
  type OutlineItem,
  type SearchResultItem,
  type WarningOut,
} from "../types/api";
import { ErrorMessage } from "./ErrorMessage";
import { ExampleQueries } from "./ExampleQueries";
import { LoadingState } from "./LoadingState";
import { InspectionPanel } from "./evidence/InspectionPanel";
import { ResultList } from "./evidence/ResultList";
import { SliceViewer } from "./evidence/SliceViewer";

export function SearchWorkspace() {
  const [query, setQuery] = useState("");
  const [role, setRole] = useState("");
  const [maxAgeDays, setMaxAgeDays] = useState("");
  const [searchUrl, setSearchUrl] = useState("");

  const [isSearching, setIsSearching] = useState(false);
  const [searchError, setSearchError] = useState<string | null>(null);
  const [hasSearched, setHasSearched] = useState(false);
  const [results, setResults] = useState<SearchResultItem[]>([]);

  const [selectedResult, setSelectedResult] = useState<SearchResultItem | null>(null);
  const [isInspecting, setIsInspecting] = useState(false);
  const [inspectError, setInspectError] = useState<string | null>(null);
  const [outline, setOutline] = useState<OutlineItem[]>([]);
  const [inspectWarnings, setInspectWarnings] = useState<WarningOut[]>([]);

  const [selectedSliceId, setSelectedSliceId] = useState<string | null>(null);
  const [isOpeningSlice, setIsOpeningSlice] = useState(false);
  const [openError, setOpenError] = useState<string | null>(null);
  const [openedSlice, setOpenedSlice] = useState<OpenResponse | null>(null);

  const searchAbortRef = useRef<AbortController | null>(null);
  const inspectAbortRef = useRef<AbortController | null>(null);
  const openAbortRef = useRef<AbortController | null>(null);

  const searchReqIdRef = useRef(0);
  const inspectReqIdRef = useRef(0);
  const openReqIdRef = useRef(0);

  async function executeSearch(nextQuery: string, nextRole: string) {
    const trimmed = nextQuery.trim();
    if (!trimmed) {
      setSearchError("Please enter a search query.");
      return;
    }

    let parsedMaxAge: number | null = null;
    if (maxAgeDays.trim()) {
      const n = Number(maxAgeDays.trim());
      if (!Number.isInteger(n) || n <= 0) {
        setSearchError("Max age (days) must be a positive whole number.");
        return;
      }
      parsedMaxAge = n;
    }

    searchAbortRef.current?.abort();
    inspectAbortRef.current?.abort();
    openAbortRef.current?.abort();

    const controller = new AbortController();
    searchAbortRef.current = controller;
    const reqId = ++searchReqIdRef.current;

    setIsSearching(true);
    setSearchError(null);
    setHasSearched(true);
    setSelectedResult(null);
    setOutline([]);
    setInspectWarnings([]);
    setInspectError(null);
    setSelectedSliceId(null);
    setOpenedSlice(null);
    setOpenError(null);

    try {
      const resp = await findSources(
        {
          contract: CONTRACT_VERSION,
          query: trimmed,
          role: nextRole.trim() ? nextRole.trim() : null,
          freshness: parsedMaxAge !== null ? { max_age_days: parsedMaxAge } : null,
          source: searchUrl.trim() ? { search_url: searchUrl.trim() } : null,
        },
        controller.signal,
      );
      if (reqId !== searchReqIdRef.current) {
        return;
      }
      setResults(resp.results);
    } catch (err) {
      if (reqId !== searchReqIdRef.current) {
        return;
      }
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      setResults([]);
      setSearchError(
        err instanceof ApiClientError
          ? err.message
          : "Search failed unexpectedly. Please try again.",
      );
    } finally {
      if (reqId === searchReqIdRef.current) {
        setIsSearching(false);
      }
    }
  }

  function handleSubmit(e: FormEvent) {
    e.preventDefault();
    void executeSearch(query, role);
  }

  async function handleSelectResult(result: SearchResultItem) {
    inspectAbortRef.current?.abort();
    openAbortRef.current?.abort();

    const controller = new AbortController();
    inspectAbortRef.current = controller;
    const reqId = ++inspectReqIdRef.current;

    setSelectedResult(result);
    setIsInspecting(true);
    setInspectError(null);
    setOutline([]);
    setInspectWarnings([]);
    setSelectedSliceId(null);
    setOpenedSlice(null);
    setOpenError(null);

    try {
      const resp = await inspectSource(
        {
          contract: CONTRACT_VERSION,
          url: result.url,
          query: query.trim(),
        },
        controller.signal,
      );
      if (reqId !== inspectReqIdRef.current) {
        return;
      }
      setOutline(resp.outline);
      setInspectWarnings(resp.warnings);
    } catch (err) {
      if (reqId !== inspectReqIdRef.current) {
        return;
      }
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      setInspectError(
        err instanceof ApiClientError
          ? err.message
          : "Could not inspect this source.",
      );
    } finally {
      if (reqId === inspectReqIdRef.current) {
        setIsInspecting(false);
      }
    }
  }

  async function handleSelectSlice(item: OutlineItem) {
    if (!selectedResult) {
      return;
    }

    openAbortRef.current?.abort();
    const controller = new AbortController();
    openAbortRef.current = controller;
    const reqId = ++openReqIdRef.current;

    setSelectedSliceId(item.slice_id);
    setIsOpeningSlice(true);
    setOpenError(null);

    try {
      const resp = await openEvidenceSlice(
        {
          contract: CONTRACT_VERSION,
          url: selectedResult.url,
          slice_id: item.slice_id,
        },
        controller.signal,
      );
      if (reqId !== openReqIdRef.current) {
        return;
      }
      setOpenedSlice(resp);
    } catch (err) {
      if (reqId !== openReqIdRef.current) {
        return;
      }
      if (err instanceof DOMException && err.name === "AbortError") {
        return;
      }
      setOpenedSlice(null);
      setOpenError(
        err instanceof ApiClientError
          ? err.message
          : "Could not open the selected evidence slice.",
      );
    } finally {
      if (reqId === openReqIdRef.current) {
        setIsOpeningSlice(false);
      }
    }
  }

  return (
    <div>
      <section className="search-panel" aria-label="Search workspace">
        <form onSubmit={handleSubmit} noValidate>
          <div className="search-form-row">
            <div className="search-input-wrap">
              <label htmlFor="search-query" className="sr-only">
                Search query
              </label>
              <input
                id="search-query"
                type="text"
                className="input-control"
                placeholder="Search web sources for agent context (e.g., FastAPI documentation)..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
            </div>
            <button type="submit" className="btn btn-primary" disabled={isSearching}>
              <Search size={16} aria-hidden="true" />
              {isSearching ? "Searching..." : "Find Context"}
            </button>
          </div>

          <div className="options-grid">
            <div>
              <label htmlFor="role-input" className="field-label">
                Agent Role (optional)
              </label>
              <input
                id="role-input"
                type="text"
                className="input-control"
                placeholder="e.g., developer, security, finance"
                value={role}
                onChange={(e) => setRole(e.target.value)}
              />
            </div>

            <div>
              <label htmlFor="freshness-input" className="field-label">
                Max Age in Days (optional)
              </label>
              <input
                id="freshness-input"
                type="number"
                min={1}
                className="input-control"
                placeholder="e.g., 180"
                value={maxAgeDays}
                onChange={(e) => setMaxAgeDays(e.target.value)}
              />
            </div>

            <div>
              <label htmlFor="source-url-input" className="field-label">
                Supplied Search URL (optional)
              </label>
              <input
                id="source-url-input"
                type="url"
                className="input-control"
                placeholder="https://example.org/search"
                value={searchUrl}
                onChange={(e) => setSearchUrl(e.target.value)}
              />
            </div>
          </div>
        </form>

        <ExampleQueries
          onSelect={(ex) => {
            setQuery(ex.query);
            setRole(ex.role);
            void executeSearch(ex.query, ex.role);
          }}
        />
      </section>

      {searchError ? <ErrorMessage message={searchError} /> : null}

      <div className="workspace-grid">
        <section className="panel-card" aria-label="Ranked sources">
          <h2 className="panel-heading">
            <span>Retrieved Sources</span>
            {hasSearched && !isSearching ? (
              <span className="badge">{results.length} results</span>
            ) : null}
          </h2>

          {isSearching ? (
            <LoadingState label="Discovering and ranking sources..." />
          ) : !hasSearched ? (
            <div className="empty-state">
              Enter a query or choose an example above to discover and rank sources.
            </div>
          ) : results.length === 0 ? (
            <div className="empty-state">
              No matching sources were found for this query and freshness constraint.
            </div>
          ) : (
            <ResultList
              results={results}
              selectedUrl={selectedResult?.url ?? null}
              onSelectResult={(r) => void handleSelectResult(r)}
              isInspecting={isInspecting}
            />
          )}
        </section>

        <section className="panel-card" aria-label="Document inspection and evidence">
          <h2 className="panel-heading">
            <span>Source Inspection &amp; Evidence</span>
          </h2>

          <InspectionPanel
            selectedResult={selectedResult}
            outline={outline}
            warnings={inspectWarnings}
            selectedSliceId={selectedSliceId}
            isLoading={isInspecting}
            error={inspectError}
            onSelectSlice={(item) => void handleSelectSlice(item)}
          />

          <hr
            style={{
              border: 0,
              borderTop: "1px solid var(--border-subtle)",
              margin: "1rem 0",
            }}
          />

          <SliceViewer
            slice={openedSlice}
            isLoading={isOpeningSlice}
            error={openError}
          />
        </section>
      </div>
    </div>
  );
}
