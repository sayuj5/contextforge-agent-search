import { ChevronDown, ChevronUp, History, Search, X } from "lucide-react";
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

interface RecentSearch {
  query: string;
  role: string;
}

interface SearchWorkspaceProps {
  onSearchCaptured?: (query: string, results: SearchResultItem[]) => void;
  onSourceInspected?: (
    result: SearchResultItem,
    outline: OutlineItem[],
    warnings: WarningOut[],
  ) => void;
  onSliceOpened?: (url: string, slice: OpenResponse) => void;
}

export function SearchWorkspace({
  onSearchCaptured,
  onSourceInspected,
  onSliceOpened,
}: SearchWorkspaceProps = {}) {
  const [query, setQuery] = useState("");
  const [role, setRole] = useState("");
  const [maxAgeDays, setMaxAgeDays] = useState("");
  const [searchUrl, setSearchUrl] = useState("");
  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [recentSearches, setRecentSearches] = useState<RecentSearch[]>([]);
  const [mobileTab, setMobileTab] = useState<"results" | "inspect">("results");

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
  const [selectedOutlineItem, setSelectedOutlineItem] = useState<OutlineItem | null>(null);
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
        setAdvancedOpen(true);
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
    setMobileTab("results");
    setSelectedResult(null);
    setOutline([]);
    setInspectWarnings([]);
    setInspectError(null);
    setSelectedSliceId(null);
    setSelectedOutlineItem(null);
    setOpenedSlice(null);
    setOpenError(null);

    const normalizedRole = nextRole.trim();
    setRecentSearches((prev) => {
      const filtered = prev.filter(
        (item) => !(item.query === trimmed && item.role === normalizedRole),
      );
      return [{ query: trimmed, role: normalizedRole }, ...filtered].slice(0, 5);
    });

    try {
      const resp = await findSources(
        {
          contract: CONTRACT_VERSION,
          query: trimmed,
          role: normalizedRole ? normalizedRole : null,
          freshness: parsedMaxAge !== null ? { max_age_days: parsedMaxAge } : null,
          source: searchUrl.trim() ? { search_url: searchUrl.trim() } : null,
        },
        controller.signal,
      );
      if (reqId !== searchReqIdRef.current) {
        return;
      }
      setResults(resp.results);
      onSearchCaptured?.(trimmed, resp.results);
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
    setMobileTab("inspect");
    setIsInspecting(true);
    setInspectError(null);
    setOutline([]);
    setInspectWarnings([]);
    setSelectedSliceId(null);
    setSelectedOutlineItem(null);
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
      onSourceInspected?.(result, resp.outline, resp.warnings);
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
    setSelectedOutlineItem(item);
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
      onSliceOpened?.(selectedResult.url, resp);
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
              <Search size={16} className="search-leading-icon" aria-hidden="true" />
              <label htmlFor="search-query" className="sr-only">
                Search query
              </label>
              <input
                id="search-query"
                type="text"
                className="input-control search-input"
                placeholder="Search web sources for agent context (e.g., FastAPI documentation)..."
                value={query}
                onChange={(e) => setQuery(e.target.value)}
              />
              {query ? (
                <button
                  type="button"
                  className="search-clear-btn"
                  onClick={() => setQuery("")}
                  aria-label="Clear search query"
                >
                  <X size={14} aria-hidden="true" />
                </button>
              ) : null}
            </div>
            <button type="submit" className="btn btn-primary" disabled={isSearching}>
              <Search size={15} aria-hidden="true" />
              {isSearching ? "Searching..." : "Find Context"}
            </button>
          </div>

          <div className="search-toolbar">
            <ExampleQueries
              onSelect={(ex) => {
                setQuery(ex.query);
                setRole(ex.role);
                void executeSearch(ex.query, ex.role);
              }}
            />
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              aria-expanded={advancedOpen}
              aria-controls="advanced-search-options"
              onClick={() => setAdvancedOpen((open) => !open)}
            >
              {advancedOpen ? (
                <ChevronUp size={14} aria-hidden="true" />
              ) : (
                <ChevronDown size={14} aria-hidden="true" />
              )}
              Advanced options
            </button>
          </div>

          <div id="advanced-search-options" className="options-grid" hidden={!advancedOpen}>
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

        {recentSearches.length > 0 ? (
          <div className="chip-row" style={{ marginTop: "0.65rem" }} aria-label="Recent searches">
            <span className="chip-label" style={{ display: "inline-flex", alignItems: "center", gap: "0.25rem" }}>
              <History size={12} aria-hidden="true" />
              Recent:
            </span>
            {recentSearches.map((item) => (
              <button
                key={`${item.query}|${item.role}`}
                type="button"
                className="chip"
                onClick={() => {
                  setQuery(item.query);
                  setRole(item.role);
                  void executeSearch(item.query, item.role);
                }}
              >
                {item.query}
                {item.role ? ` (${item.role})` : ""}
              </button>
            ))}
            <button
              type="button"
              className="btn btn-sm btn-ghost"
              onClick={() => setRecentSearches([])}
              style={{ fontSize: "0.74rem", padding: "0.15rem 0.45rem", minHeight: "24px" }}
            >
              Clear history
            </button>
          </div>
        ) : null}
      </section>

      {searchError ? (
        <ErrorMessage
          message={searchError}
          onRetry={query.trim() ? () => void executeSearch(query, role) : undefined}
        />
      ) : null}

      <div className="mobile-tabs" role="tablist" aria-label="Workspace views">
        <button
          type="button"
          role="tab"
          aria-selected={mobileTab === "results"}
          className={`mobile-tab${mobileTab === "results" ? " active" : ""}`}
          onClick={() => setMobileTab("results")}
        >
          Retrieved Sources ({results.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={mobileTab === "inspect"}
          className={`mobile-tab${mobileTab === "inspect" ? " active" : ""}`}
          onClick={() => setMobileTab("inspect")}
        >
          Inspection &amp; Evidence
        </button>
      </div>

      <div className="workspace-grid">
        <section
          className={`panel-card${mobileTab !== "results" ? " mobile-hidden" : ""}`}
          aria-label="Ranked sources"
        >
          <h2 className="panel-heading">
            <span>Retrieved Sources</span>
            {hasSearched && !isSearching ? (
              <span className="badge">{results.length} results</span>
            ) : null}
          </h2>

          {isSearching ? (
            <LoadingState label="Discovering and ranking sources..." lines={4} />
          ) : !hasSearched ? (
            <div className="empty-guide">
              <h3>Start a context retrieval query</h3>
              <p>
                Enter a technical, security, or research query above—or click an example chip—to
                discover and rank sources via <code>POST /find</code>.
              </p>
              <ul>
                <li>Results are scored by BM25 relevance, authority, role fit, and freshness.</li>
                <li>Select any result to inspect its structure without loading the whole page.</li>
              </ul>
            </div>
          ) : results.length === 0 ? (
            <div className="empty-guide">
              <h3>No matching sources found</h3>
              <p>
                Try broadening your query terms, clearing the max-age filter, or checking the
                supplied search URL.
              </p>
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

        <section
          className={`panel-card${mobileTab !== "inspect" ? " mobile-hidden" : ""}`}
          aria-label="Document inspection and evidence"
        >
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
            onRetry={
              selectedResult ? () => void handleSelectResult(selectedResult) : undefined
            }
          />

          <SliceViewer
            slice={openedSlice}
            sliceTitle={selectedOutlineItem?.title}
            sourceUrl={selectedResult?.url}
            isLoading={isOpeningSlice}
            error={openError}
            onRetry={
              selectedOutlineItem
                ? () => void handleSelectSlice(selectedOutlineItem)
                : undefined
            }
          />
        </section>
      </div>
    </div>
  );
}
