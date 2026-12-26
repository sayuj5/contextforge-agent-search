import { AlertTriangle, Layers } from "lucide-react";
import { ErrorMessage } from "../ErrorMessage";
import { LoadingState } from "../LoadingState";
import type { InspectionPanelProps } from "./types";

export function InspectionPanel({
  selectedResult,
  outline,
  warnings,
  selectedSliceId,
  isLoading,
  error,
  onSelectSlice,
}: InspectionPanelProps) {
  if (!selectedResult) {
    return (
      <div className="empty-state">
        Select a search result to inspect its document outline and safety warnings.
      </div>
    );
  }

  if (isLoading) {
    return <LoadingState label={`Inspecting ${selectedResult.title}...`} />;
  }

  if (error) {
    return <ErrorMessage message={error} />;
  }

  return (
    <div>
      {warnings.map((w, idx) => (
        <div key={`${w.code}-${idx}`} className="alert alert-warning" role="status">
          <AlertTriangle size={16} aria-hidden="true" style={{ flexShrink: 0, marginTop: 2 }} />
          <div>
            <strong>{w.code}:</strong> {w.detail}
          </div>
        </div>
      ))}

      {outline.length === 0 ? (
        <div className="empty-state">No navigable slices were returned for this document.</div>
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
                    <Layers size={14} aria-hidden="true" />
                    <span>{entry.title}</span>
                  </span>
                  <span className="badge">
                    {entry.kind} · {entry.tokens} tok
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
