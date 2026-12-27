import { FlaskConical, Plus, ChevronDown, ChevronUp, History, Search, X } from "lucide-react";
import { useEffect, useRef, useState, type FormEvent } from "react";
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

import { EvidenceLab } from "./lab/EvidenceLab";
import { MAX_PASSAGES, type Passage } from "./lab/optimizer";

interface RecentSearch {
  query: string;
  role: string;
  maxAgeDays: string;
  searchUrl: string;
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

  const [submittedQuery, setSubmittedQuery] = useState("");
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

  const [showLab, setShowLab] = useState(false);
  const [passages, setPassages] = useState<Passage[]>([]);
  const pinned = passages.some(p => p.slice_id === openedSlice?.slice_id && p.url === selectedResult?.url);

  function switchView(lab: boolean) {
    setShowLab(lab);
    document.documentElement.scrollTop = 0;
  }

  function pinPassage() {
    if (!openedSlice?.content || !selectedResult || !selectedOutlineItem || pinned) return;
    const passage = {
      ...openedSlice,
      url: selectedResult.url,
      title: selectedOutlineItem.title,
      tokens: selectedOutlineItem.tokens,
    };
    setPassages(current => [...current, passage]);
  }

  const searchAbortRef = useRef<AbortController | null>(null);
  const inspectAbortRef = useRef<AbortController | null>(null);
  const openAbortRef = useRef<AbortController | null>(null);

  const searchReqIdRef = useRef(0);
  const inspectReqIdRef = useRef(0);
  const openReqIdRef = useRef(0);

  useEffect(() => () => {
    searchAbortRef.current?.abort();
    inspectAbortRef.current?.abort();
    openAbortRef.current?.abort();
  }, []);

  function clearSlice() {
    // Ignore responses that settle after cancellation, even on a cached request.
    openAbortRef.current?.abort();
    openReqIdRef.current++;
    setIsOpeningSlice(false);
    setSelectedSliceId(null);
    setSelectedOutlineItem(null);
    setOpenedSlice(null);
    setOpenError(null);
  }

  function replay(item: RecentSearch) {
    setQuery(item.query);
    setRole(item.role);
    setMaxAgeDays(item.maxAgeDays);
    setSearchUrl(item.searchUrl);
    void executeSearch(item);
  }

  async function executeSearch({
    query: nextQuery, role: nextRole, maxAgeDays, searchUrl,
  }: RecentSearch) {
    const trimmed = nextQuery.trim();
    if (!trimmed) {
      setSearchError("Please enter a search query.");
      return;
    }

    let parsedMaxAge: number | null = null;
    if (maxAgeDays.trim()) {
      const n = Number(maxAgeDays.trim());
      if (!Number.isSafeInteger(n) || n <= 0) {
        setSearchError("Max age (days) must be a positive whole number.");
        setAdvancedOpen(true);
        return;
      }
      parsedMaxAge = n;
    }

    if (searchUrl.trim()) {
      try {
        const url = new URL(searchUrl);
        if (!["http:", "https:"].includes(url.protocol) || url.username || url.password) {
          throw new Error();
        }
      } catch {
        setAdvancedOpen(true);
        setSearchError("Enter an HTTP or HTTPS search URL without embedded credentials.");
        return;
      }
    }

    searchAbortRef.current?.abort();
    inspectAbortRef.current?.abort();
    inspectReqIdRef.current++;
    setIsInspecting(false);
    clearSlice();
    setSubmittedQuery(trimmed);
    setResults([]);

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

    const normalizedRole = nextRole.trim();
    setRecentSearches((prev) => {
      const filtered = prev.filter(
        (item) => !(item.query === trimmed && item.role === normalizedRole),
      );
      return [{ query: trimmed, role: normalizedRole, maxAgeDays, searchUrl }, ...filtered].slice(0, 5);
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
    void executeSearch({ query, role, maxAgeDays, searchUrl });
  }

  async function handleSelectResult(result: SearchResultItem) {
    inspectAbortRef.current?.abort();
    clearSlice();

    const controller = new AbortController();
    inspectAbortRef.current = controller;
    const reqId = ++inspectReqIdRef.current;

    setSelectedResult(result);
    setMobileTab("inspect");
    setIsInspecting(true);
    setInspectError(null);
    setOutline([]);
    setInspectWarnings([]);

    try {
      const resp = await inspectSource(
        {
          contract: CONTRACT_VERSION,
          url: result.url,
          query: submittedQuery,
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
      if (resp.slice_id !== item.slice_id || resp.kind !== item.kind) {
        throw new ApiClientError("The source changed. Inspect it again to refresh the outline.", "http");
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
      <nav className="lab-nav" aria-label="Workspace">
        <button type="button" aria-pressed={!showLab} onClick={() => switchView(false)}>
          <Search size={15} /> Search
        </button>
        <button type="button" aria-pressed={showLab} onClick={() => switchView(true)}>
          <FlaskConical size={16} /> Evidence Lab <span>{passages.length}</span>
        </button>
      </nav>
      <div hidden={!showLab}>
        <EvidenceLab items={passages} onRemove={item => setPassages(list => list.filter(p => p !== item))}
          onSearch={() => switchView(false)} />
      </div>
      <div hidden={showLab}>
      <section className="search-panel" aria-label="Search workspace">
        <form onSubmit={handleSubmit} noValidate>
          <div className="search-form-row">
            <div className="search-input-wrap">
              <Search size={16} className="search-leading-icon" aria-hidden="true" />
              <label htmlFor="search-query" className="sr-only">
                Search query
              </label>
              <input
                autoComplete="off"
                id="search-query"
                maxLength={1000}
                type="text"
                className="input-control search-input"
                placeholder="Search documentation, reports, or public sources…"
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
                replay({ ...ex, maxAgeDays: "", searchUrl: "" });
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
                maxLength={2048}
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
                  replay(item);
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
          onRetry={query.trim() ? () => void executeSearch({ query, role, maxAgeDays, searchUrl }) : undefined}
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
              <span className="badge">{results.length} {results.length === 1 ? "result" : "results"}</span>
            ) : null}
          </h2>

          {hasSearched && !isSearching && !searchError && <p className="submitted-query">{submittedQuery}</p>}
          {isSearching ? (
            <LoadingState label="Discovering and ranking sources..." lines={4} />
          ) : !hasSearched ? (
            <div className="empty-guide">
              <h3>Find your first source</h3>
              <p>
                Enter a question or try an example. Open advanced options to set an agent role,
                a date limit, or a specific search site.
              </p>
              <ul>
                <li>Results are scored by BM25 relevance, authority, role fit, and freshness.</li>
                <li>Inspect a source to see its sections, tables, and token counts.</li>
              </ul>
            </div>
          ) : searchError && !results.length ? null : results.length === 0 ? (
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

          {openedSlice?.content && !isOpeningSlice && !openError && (
            <div className="lab-pin">
              <button type="button" className="btn btn-sm btn-primary"
                disabled={!pinned && passages.length >= MAX_PASSAGES}
                onClick={pinned ? () => switchView(true) : pinPassage}>
                {pinned ? <FlaskConical size={14} /> : <Plus size={14} />}
                {pinned ? "View in Lab" : passages.length >= MAX_PASSAGES ? "Lab full" : "Add to Lab"}
              </button>
              <span role="status">{pinned ? "Added · " : ""}{passages.length} of {MAX_PASSAGES} passages</span>
            </div>
          )}
          {outline.length > 0 && <SliceViewer
            key={selectedSliceId}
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
          />}
        </section>
      </div>
      </div>
    </div>
  );
}
