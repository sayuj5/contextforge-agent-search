import {
  AlertTriangle,
  BarChart3,
  CheckCircle2,
  ExternalLink,
  FileText,
  Info,
  ShieldAlert,
  Table2,
} from "lucide-react";
import type { SliceKind, WarningCode } from "../../types/api";
import { ErrorMessage } from "../ErrorMessage";
import { LoadingState } from "../LoadingState";
import type { InspectionPanelProps } from "./types";

function extractHostname(rawUrl: string): string {
  try {
    return new URL(rawUrl).hostname;
  } catch {
    return rawUrl;
  }
}

function warningVariant(code: WarningCode): "error" | "warning" | "info" {
  if (code === "injection" || code === "login_required" || code === "not_found") {
    return "error";
  }
  if (code === "outdated" || code === "partial") {
    return "warning";
  }
  return "info";
}

function KindIcon({ kind }: { kind: SliceKind }) {
  if (kind === "table") {
    return <Table2 size={14} aria-hidden="true" />;
  }
  if (kind === "chart") {
    return <BarChart3 size={14} aria-hidden="true" />;
  }
  return <FileText size={14} aria-hidden="true" />;
}

export function InspectionPanel({
  selectedResult,
  outline,
  warnings,
  selectedSliceId,
  isLoading,
  error,
  onSelectSlice,
  onRetry,
}: InspectionPanelProps) {
  if (!selectedResult) {
    return (
      <div className="empty-guide">
        <h3>Inspect a source to view its structure</h3>
        <p>
          Choose <strong>Inspect source</strong> on any retrieved result to run{" "}
          <code>POST /inspect</code>, check safety warnings, and browse its navigable outline.
        </p>
      </div>
    );
  }

  const domain = extractHostname(selectedResult.url);

  if (isLoading) {
    return (
      <div>
        <div className="source-overview">
          <div className="result-domain">{domain}</div>
          <div style={{ fontWeight: 650, fontSize: "0.92rem" }}>{selectedResult.title}</div>
        </div>
        <LoadingState label={`Inspecting ${selectedResult.title}...`} lines={4} />
      </div>
    );
  }

  if (error) {
    return <ErrorMessage message={error} onRetry={onRetry} />;
  }

  return (
    <div>
      <div className="source-overview">
        <div className="source-overview-top">
          <div style={{ minWidth: 0, flex: 1 }}>
            <div className="result-domain">{domain}</div>
            <div style={{ fontWeight: 650, fontSize: "0.93rem" }}>{selectedResult.title}</div>
            <div className="result-url" style={{ marginBottom: 0 }}>
              {selectedResult.url}
            </div>
          </div>
          <a
            href={selectedResult.url}
            target="_blank"
            rel="noopener noreferrer"
            className="btn btn-sm"
          >
            <ExternalLink size={13} aria-hidden="true" />
            Source
          </a>
        </div>
      </div>

      {warnings.length === 0 ? (
        <div
          style={{
            display: "flex",
            alignItems: "center",
            gap: "0.4rem",
            fontSize: "0.79rem",
            color: "var(--text-muted)",
            marginBottom: "0.7rem",
          }}
        >
          <CheckCircle2 size={14} aria-hidden="true" />
          <span>No safety warnings reported for this document.</span>
        </div>
      ) : (
        warnings.map((w, idx) => {
          const variant = warningVariant(w.code);
          return (
            <div
              key={`${w.code}-${idx}`}
              className={`alert alert-${variant}`}
              role="status"
            >
              <div className="alert-body">
                {variant === "error" ? (
                  <ShieldAlert size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />
                ) : variant === "info" ? (
                  <Info size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />
                ) : (
                  <AlertTriangle size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />
                )}
                <div>
                  <strong>{w.code}:</strong> {w.detail}
                </div>
              </div>
            </div>
          );
        })
      )}

      {outline.length === 0 ? (
        <div className="empty-guide">
          <h3>No navigable slices returned</h3>
          <p>The document was inspected, but no section, table, or chart slices were exposed.</p>
        </div>
      ) : (
        <div className="outline-list" role="list" aria-label="Document outline">
          {outline.map((entry) => {
            const isSelected = selectedSliceId === entry.slice_id;
            return (
              <div key={entry.slice_id} role="listitem">
                <button
                  type="button"
                  className={`outline-item${isSelected ? " selected" : ""}`}
                  onClick={() => onSelectSlice(entry)}
                  aria-pressed={isSelected}
                >
                  <span style={{ display: "inline-flex", alignItems: "center", gap: "0.45rem" }}>
                    <KindIcon kind={entry.kind} />
                    <span>{entry.title}</span>
                  </span>
                  <span className="badge">
                    {entry.kind} · {entry.tokens} tokens
                  </span>
                </button>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
}
