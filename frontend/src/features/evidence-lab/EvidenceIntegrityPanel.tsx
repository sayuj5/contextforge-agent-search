import { AlertTriangle, CheckCircle2, Info, ShieldAlert } from "lucide-react";
import type { EvaluatedEvidenceItem } from "./types";

interface EvidenceIntegrityPanelProps {
  evaluated: EvaluatedEvidenceItem | null;
  selectionReason?: string;
}

export function EvidenceIntegrityPanel({
  evaluated,
  selectionReason,
}: EvidenceIntegrityPanelProps) {
  if (!evaluated) {
    return (
      <aside className="panel-card" aria-label="Evidence integrity panel">
        <h3 className="panel-heading">Evidence Integrity</h3>
        <div className="empty-guide">
          <h3>Select an evidence slice</h3>
          <p>
            Click any slice in the optimizer or simulator to inspect its provenance, estimated
            tokens, warnings, and requirement match status.
          </p>
        </div>
      </aside>
    );
  }

  const { item, matches, signals } = evaluated;

  return (
    <aside className="panel-card" aria-label="Evidence integrity panel">
      <h3 className="panel-heading">
        <span>Evidence Integrity</span>
        <span className="badge">{item.kind}</span>
      </h3>

      <dl className="integrity-meta-grid">
        <div>
          <dt>Source</dt>
          <dd>{item.sourceTitle}</dd>
        </div>
        <div>
          <dt>URL</dt>
          <dd className="result-url" style={{ margin: 0 }}>
            {item.sourceUrl}
          </dd>
        </div>
        <div>
          <dt>Slice ID</dt>
          <dd>
            <code>{item.slice_id}</code>
          </dd>
        </div>
        <div>
          <dt>Available Date</dt>
          <dd>{item.date ?? "Not provided by source"}</dd>
        </div>
        <div>
          <dt>Estimated Tokens</dt>
          <dd>
            {item.estimatedTokens} {item.tokensAreApprox ? "(approx.)" : "(backend estimate)"}
          </dd>
        </div>
        <div>
          <dt>Content Status</dt>
          <dd>
            {item.fromOpenedSlice && item.content !== null
              ? "Opened slice content available"
              : "Outline metadata only (not yet opened via /open)"}
          </dd>
        </div>
      </dl>

      {selectionReason ? (
        <div className="result-why" style={{ marginTop: "0.65rem" }}>
          <strong>Selection status:</strong> {selectionReason}
        </div>
      ) : null}

      <div style={{ marginTop: "0.75rem" }}>
        <div className="field-label">Structural Signals Preserved</div>
        <div className="result-meta">
          <span className={`badge${signals.hasTableHeaders ? " badge-accent" : ""}`}>
            Table headers: {signals.hasTableHeaders ? "Yes" : "No"}
          </span>
          <span className={`badge${signals.hasUnitsOrCurrency ? " badge-accent" : ""}`}>
            Units/currency: {signals.hasUnitsOrCurrency ? "Yes" : "No"}
          </span>
          <span className={`badge${signals.hasDateOrPeriod ? " badge-accent" : ""}`}>
            Date/period: {signals.hasDateOrPeriod ? "Yes" : "No"}
          </span>
          <span className={`badge${signals.hasCaveatsOrExceptions ? " badge-accent" : ""}`}>
            Caveats: {signals.hasCaveatsOrExceptions ? "Yes" : "No"}
          </span>
        </div>
      </div>

      <div style={{ marginTop: "0.75rem" }}>
        <div className="field-label">Requirement Match Assessment</div>
        {matches.length === 0 ? (
          <p style={{ fontSize: "0.8rem", color: "var(--text-muted)", margin: 0 }}>
            No requirements defined.
          </p>
        ) : (
          <ul className="integrity-match-list">
            {matches.map((m) => (
              <li key={m.requirementId} className="integrity-match-item">
                <span className="badge">
                  {m.confidence === "confirmed"
                    ? "Confirmed term match"
                    : m.confidence === "uncertain"
                      ? "Potential match — needs verification"
                      : "Unmatched"}
                </span>
                <span>
                  <strong>{m.requirementLabel}:</strong> {m.reason}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>

      <div style={{ marginTop: "0.75rem" }}>
        <div className="field-label">Backend Safety Warnings</div>
        {item.warnings.length === 0 ? (
          <div
            style={{
              display: "flex",
              alignItems: "center",
              gap: "0.35rem",
              fontSize: "0.79rem",
              color: "var(--text-muted)",
            }}
          >
            <CheckCircle2 size={14} aria-hidden="true" />
            <span>No warnings reported. (Opening a URL does not certify factual truth.)</span>
          </div>
        ) : (
          item.warnings.map((w, idx) => (
            <div
              key={`${w.code}-${idx}`}
              className={`alert alert-${
                w.code === "injection" || w.code === "login_required"
                  ? "error"
                  : w.code === "other"
                    ? "info"
                    : "warning"
              }`}
              role="status"
            >
              <div className="alert-body">
                {w.code === "injection" || w.code === "login_required" ? (
                  <ShieldAlert size={15} aria-hidden="true" />
                ) : w.code === "other" ? (
                  <Info size={15} aria-hidden="true" />
                ) : (
                  <AlertTriangle size={15} aria-hidden="true" />
                )}
                <span>
                  <strong>{w.code}:</strong> {w.detail}
                </span>
              </div>
            </div>
          ))
        )}
      </div>
    </aside>
  );
}
