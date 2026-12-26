import { HelpCircle, X } from "lucide-react";
import { useState, type ReactNode } from "react";
import { HealthIndicator, type HealthStatus } from "./HealthIndicator";

interface AppShellProps {
  healthStatus: HealthStatus;
  healthContract?: string;
  children: ReactNode;
}

export function AppShell({ healthStatus, healthContract, children }: AppShellProps) {
  const [howItWorksOpen, setHowItWorksOpen] = useState(false);

  return (
    <div className="app-shell">
      <header className="app-header">
        <div className="app-header-inner">
          <div className="brand">
            <div className="brand-mark" aria-hidden="true">
              CF
            </div>
            <div>
              <h1 className="brand-title">ContextForge</h1>
              <p className="brand-subtitle">Agent Context Retrieval &amp; Evidence Engine</p>
            </div>
          </div>

          <nav className="header-actions" aria-label="Primary navigation">
            <HealthIndicator status={healthStatus} contract={healthContract} />
            <button
              type="button"
              className="btn btn-sm"
              onClick={() => setHowItWorksOpen(true)}
            >
              <HelpCircle size={15} aria-hidden="true" />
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
        >
          <div className="modal-dialog">
            <div
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                marginBottom: "0.75rem",
              }}
            >
              <h2 id="how-it-works-title" style={{ margin: 0, fontSize: "1.1rem" }}>
                How ContextForge Works
              </h2>
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setHowItWorksOpen(false)}
                aria-label="Close modal"
              >
                <X size={15} aria-hidden="true" />
              </button>
            </div>

            <p style={{ marginTop: 0, color: "var(--text-secondary)" }}>
              ContextForge retrieves verifiable, bounded context for AI agents in three stages:
            </p>
            <ol style={{ paddingLeft: "1.2rem", color: "var(--text-secondary)" }}>
              <li>
                <strong>Discover &amp; Rank (<code>POST /find</code>):</strong> Finds sources via
                supplied site search or public discovery, then ranks them by BM25 relevance,
                authority, role fit, and freshness.
              </li>
              <li>
                <strong>Inspect Structure (<code>POST /inspect</code>):</strong> Fetches the
                target page safely, isolates prompt-injection directives, and returns a compact
                outline of sections, tables, and charts with token counts.
              </li>
              <li>
                <strong>Open Exact Evidence (<code>POST /open</code>):</strong> Retrieves the exact
                content for a stable <code>slice_id</code> without re-running search.
              </li>
            </ol>
          </div>
        </div>
      ) : null}
    </div>
  );
}
