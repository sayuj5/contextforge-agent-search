import { AlertTriangle, FileText } from "lucide-react";
import { ErrorMessage } from "../ErrorMessage";
import { LoadingState } from "../LoadingState";
import type { SliceViewerProps } from "./types";

export function SliceViewer({ slice, isLoading, error }: SliceViewerProps) {
  if (isLoading) {
    return <LoadingState label="Opening exact evidence slice..." />;
  }

  if (error) {
    return <ErrorMessage message={error} />;
  }

  if (!slice) {
    return (
      <div className="empty-state" style={{ padding: "1.25rem 0.5rem" }}>
        Choose a section, table, or chart from the outline to load its exact evidence.
      </div>
    );
  }

  return (
    <section aria-label="Extracted evidence slice">
      <div className="result-meta" style={{ marginBottom: "0.55rem" }}>
        <span className="badge badge-accent">
          <FileText size={12} aria-hidden="true" />
          {slice.kind}
        </span>
        <span className="badge">ID: {slice.slice_id}</span>
        {slice.date ? <span className="badge">{slice.date}</span> : null}
      </div>

      {slice.warnings.map((w, idx) => (
        <div key={`${w.code}-${idx}`} className="alert alert-warning" role="status">
          <AlertTriangle size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>{w.code}:</strong> {w.detail}
          </div>
        </div>
      ))}

      <pre className="slice-content">{slice.content}</pre>
    </section>
  );
}
