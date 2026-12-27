import { EvidenceContent } from "./EvidenceContent";
import { AlertTriangle, FileText } from "lucide-react";
import { ErrorMessage } from "../ErrorMessage";
import { LoadingState } from "../LoadingState";
import type { SliceViewerProps } from "./types";

export function SliceViewer({
  slice,
  sliceTitle,
  sourceUrl,
  isLoading,
  error,
  onRetry,
}: SliceViewerProps) {
  if (isLoading) {
    return (
      <div className="slice-viewer">
        <LoadingState label="Opening exact evidence slice..." lines={4} />
      </div>
    );
  }

  if (error) {
    return (
      <div className="slice-viewer">
        <ErrorMessage message={error} onRetry={onRetry} />
      </div>
    );
  }

  if (!slice) {
    return (
      <div className="slice-viewer">
        <div className="empty-guide">
          <h3>Open an outline slice</h3>
          <p>
            Select any section, table, or chart from the document outline above to load its exact
            text via <code>POST /open</code>.
          </p>
        </div>
      </div>
    );
  }

  return (
    <section className="slice-viewer" aria-label="Extracted evidence slice">
      <details className="evidence-details">
        <summary><FileText size={14} /> Source details</summary>
        <div>{sliceTitle} · {slice.kind}{slice.date ? " · " + slice.date : ""}</div>
        <code>{slice.slice_id}</code>
        <div className="result-url">{sourceUrl}</div>
      </details>

      {slice.warnings.map((w, idx) => (
        <div key={`${w.code}-${idx}`} className="alert alert-warning" role="status">
          <div className="alert-body">
            <AlertTriangle size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />
            <div>
              <strong>{w.code}:</strong> {w.detail}
            </div>
          </div>
        </div>
      ))}

      {slice.content ? (
        <EvidenceContent content={slice.content} />
      ) : (
        <div className="empty-guide">
          <h3>Empty evidence slice</h3>
          <p>The backend returned this slice with no textual content.</p>
        </div>
      )}
    </section>
  );
}
