import { AlertTriangle, Check, Copy, FileText } from "lucide-react";
import { useState } from "react";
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
  const [copied, setCopied] = useState(false);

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

  async function handleCopy() {
    if (!slice || !navigator.clipboard) {
      return;
    }
    try {
      await navigator.clipboard.writeText(slice.content);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1800);
    } catch {
      setCopied(false);
    }
  }

  return (
    <section className="slice-viewer" aria-label="Extracted evidence slice">
      <div className="slice-toolbar">
        <div>
          {sliceTitle ? (
            <div style={{ fontWeight: 650, fontSize: "0.92rem", marginBottom: "0.25rem" }}>
              {sliceTitle}
            </div>
          ) : null}
          <div className="result-meta" style={{ marginBottom: 0 }}>
            <span className="badge badge-accent">
              <FileText size={12} aria-hidden="true" />
              {slice.kind}
            </span>
            <span className="badge">ID: {slice.slice_id}</span>
            {slice.date ? <span className="badge">{slice.date}</span> : null}
          </div>
          {sourceUrl ? (
            <div className="result-url" style={{ marginTop: "0.25rem", marginBottom: 0 }}>
              {sourceUrl}
            </div>
          ) : null}
        </div>

        <button
          type="button"
          className="btn btn-sm"
          onClick={() => void handleCopy()}
          disabled={!slice.content}
        >
          {copied ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
          {copied ? "Copied" : "Copy evidence"}
        </button>
      </div>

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
        <pre className="slice-content">{slice.content}</pre>
      ) : (
        <div className="empty-guide">
          <h3>Empty evidence slice</h3>
          <p>The backend returned this slice with no textual content.</p>
        </div>
      )}
    </section>
  );
}
