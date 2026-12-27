import { FlaskConical, HelpCircle, Search, X } from "lucide-react";
import { useEffect, useRef, useState, type ReactNode } from "react";
import { HealthIndicator, type HealthStatus } from "./HealthIndicator";

export type AppView = "search" | "lab";

interface AppShellProps {
  healthStatus: HealthStatus;
  healthContract?: string;
  onRetryHealth?: () => void;
  activeView?: AppView;
  onViewChange?: (view: AppView) => void;
  labSliceCount?: number;
  children: ReactNode;
}

export function AppShell({
  healthStatus,
  healthContract,
  onRetryHealth,
  activeView = "search",
  onViewChange,
  labSliceCount = 0,
  children,
}: AppShellProps) {
  const [howItWorksOpen, setHowItWorksOpen] = useState(false);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const triggerButtonRef = useRef<HTMLButtonElement | null>(null);

  useEffect(() => {
    if (!howItWorksOpen) {
      return;
    }
    closeButtonRef.current?.focus();

    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        setHowItWorksOpen(false);
        triggerButtonRef.current?.focus();
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [howItWorksOpen]);

  function closeModal() {
    setHowItWorksOpen(false);
    triggerButtonRef.current?.focus();
  }

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="app-header-inner">
          <div className="brand">
            <div className="brand-mark" aria-hidden="true">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none">
                <rect x="3" y="3" width="8" height="8" rx="1.5" stroke="currentColor" strokeWidth="2" />
                <rect x="13" y="3" width="8" height="8" rx="1.5" stroke="currentColor" strokeWidth="2" />
                <rect x="3" y="13" width="18" height="8" rx="1.5" stroke="currentColor" strokeWidth="2" />
              </svg>
            </div>
            <div>
              <h1 className="brand-title">ContextForge</h1>
              <p className="brand-subtitle">Agent Context Retrieval &amp; Evidence Engine</p>
            </div>
          </div>

          <nav className="header-actions" aria-label="Primary navigation">
            {onViewChange ? (
              <div className="nav-switcher" role="tablist" aria-label="Application views">
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeView === "search"}
                  className={`btn btn-sm${activeView === "search" ? " btn-primary" : " btn-ghost"}`}
                  onClick={() => onViewChange("search")}
                >
                  <Search size={14} aria-hidden="true" />
                  Search Workspace
                </button>
                <button
                  type="button"
                  role="tab"
                  aria-selected={activeView === "lab"}
                  className={`btn btn-sm${activeView === "lab" ? " btn-primary" : " btn-ghost"}`}
                  onClick={() => onViewChange("lab")}
                >
                  <FlaskConical size={14} aria-hidden="true" />
                  Evidence Lab
                  {labSliceCount > 0 ? <span className="badge">{labSliceCount}</span> : null}
                </button>
              </div>
            ) : null}
            <HealthIndicator
              status={healthStatus}
              contract={healthContract}
              onRetry={onRetryHealth}
            />
            <button
              ref={triggerButtonRef}
              type="button"
              className="btn btn-sm"
              onClick={() => setHowItWorksOpen(true)}
            >
              <HelpCircle size={14} aria-hidden="true" />
              How ContextForge Works
            </button>
          </nav>
        </div>
      </header>

      <main className="app-main">{children}</main>

      {howItWorksOpen ? (
        <div
          className="modal-backdrop"
          role="dialog"
          aria-modal="true"
          aria-labelledby="how-it-works-title"
          onClick={(e) => {
            if (e.target === e.currentTarget) {
              closeModal();
            }
          }}
        >
          <div className="modal-dialog">
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                gap: "0.75rem",
              }}
            >
              <h2 id="how-it-works-title" style={{ margin: 0, fontSize: "1.05rem" }}>
                How ContextForge Works
              </h2>
              <button
                ref={closeButtonRef}
                type="button"
                className="btn btn-sm"
                onClick={closeModal}
                aria-label="Close modal"
              >
                <X size={15} aria-hidden="true" />
              </button>
            </div>

            <p style={{ margin: "0.6rem 0 0", color: "var(--text-secondary)", fontSize: "0.88rem" }}>
              ContextForge retrieves verifiable, bounded context for AI agents using the{" "}
              <code>agent-search/1</code> contract:
            </p>
            <ol className="workflow-steps">
              <li>
                <strong>Discover sources (<code>POST /find</code>):</strong> Queries a supplied
                search URL or public discovery providers.
              </li>
              <li>
                <strong>Rank relevant sources:</strong> Scores candidates deterministically by BM25
                relevance, domain authority, role alignment, and freshness.
              </li>
              <li>
                <strong>Inspect document structure (<code>POST /inspect</code>):</strong> Fetches
                the selected page safely, surfaces safety warnings, and builds a compact outline.
              </li>
              <li>
                <strong>Identify useful evidence:</strong> Distinguishes sections, tables, and
                charts with token counts so agents only open what they need.
              </li>
              <li>
                <strong>Open exact content slices (<code>POST /open</code>):</strong> Retrieves the
                exact text for a stable <code>slice_id</code> independent of the search query.
              </li>
            </ol>
          </div>
        </div>
      ) : null}
    </div>
  );
}
