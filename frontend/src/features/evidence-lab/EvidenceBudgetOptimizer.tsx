import { CheckCircle2, Plus, Sparkles, Trash2 } from "lucide-react";
import { useMemo, useState, type FormEvent } from "react";
import {
  findMinimumSufficientBudget,
  optimizeEvidenceSelection,
} from "./evidenceSelection";
import type { EvaluatedEvidenceItem, InformationRequirement, LabEvidenceItem } from "./types";

interface EvidenceBudgetOptimizerProps {
  items: LabEvidenceItem[];
  requirements: InformationRequirement[];
  budgetTokens: number;
  onBudgetChange: (next: number) => void;
  onRequirementsChange: (next: InformationRequirement[]) => void;
  onInspectSliceIntegrity: (ev: EvaluatedEvidenceItem, reason: string) => void;
  onHydrateSlice?: (item: LabEvidenceItem) => void;
  hydratingSliceId?: string | null;
}

export function EvidenceBudgetOptimizer({
  items,
  requirements,
  budgetTokens,
  onBudgetChange,
  onRequirementsChange,
  onInspectSliceIntegrity,
  onHydrateSlice,
  hydratingSliceId,
}: EvidenceBudgetOptimizerProps) {
  const [newReqLabel, setNewReqLabel] = useState("");
  const [minCheckMessage, setMinCheckMessage] = useState<string | null>(null);

  const maxAvailableTokens = useMemo(
    () => Math.max(200, items.reduce((sum, it) => sum + Math.max(0, it.estimatedTokens), 0)),
    [items],
  );

  const result = useMemo(
    () => optimizeEvidenceSelection(items, requirements, budgetTokens),
    [items, requirements, budgetTokens],
  );

  function handleAddRequirement(e: FormEvent) {
    e.preventDefault();
    const cleaned = newReqLabel.trim();
    if (!cleaned) {
      return;
    }
    const id = `req_${Date.now()}_${Math.random().toString(36).slice(2, 6)}`;
    onRequirementsChange([...requirements, { id, label: cleaned }]);
    setNewReqLabel("");
    setMinCheckMessage(null);
  }

  function handleRemoveRequirement(id: string) {
    onRequirementsChange(requirements.filter((r) => r.id !== id));
    setMinCheckMessage(null);
  }

  function handleFindMinimum() {
    const minRes = findMinimumSufficientBudget(items, requirements);
    setMinCheckMessage(minRes.message);
    if (minRes.found && minRes.minimumBudget !== null) {
      onBudgetChange(minRes.minimumBudget);
    }
  }

  return (
    <div className="lab-stack">
      {/* Budget Controls */}
      <section className="panel-card" aria-label="Context budget controls">
        <div className="slice-toolbar">
          <div>
            <h3 className="panel-heading" style={{ borderBottom: 0, margin: 0, padding: 0 }}>
              Context Budget Optimizer
            </h3>
            <p style={{ margin: "0.2rem 0 0", fontSize: "0.8rem", color: "var(--text-muted)" }}>
              Deterministic selection using backend token estimates (approx. 1.3x word heuristic when
              opening raw text).
            </p>
          </div>
          <button
            type="button"
            className="btn btn-primary btn-sm"
            onClick={handleFindMinimum}
            disabled={items.length === 0 || requirements.length === 0}
          >
            <Sparkles size={14} aria-hidden="true" />
            Find minimum sufficient context
          </button>
        </div>

        <div className="budget-control-row">
          <div style={{ flex: 1, minWidth: 220 }}>
            <label htmlFor="budget-slider" className="field-label">
              Estimated Token Budget: <strong>{budgetTokens}</strong> / {maxAvailableTokens} max
            </label>
            <input
              id="budget-slider"
              type="range"
              min={0}
              max={maxAvailableTokens}
              step={10}
              value={Math.min(budgetTokens, maxAvailableTokens)}
              onChange={(e) => {
                setMinCheckMessage(null);
                onBudgetChange(Number(e.target.value));
              }}
              style={{ width: "100%" }}
            />
          </div>
          <div style={{ width: 130 }}>
            <label htmlFor="budget-number" className="field-label">
              Exact Tokens
            </label>
            <input
              id="budget-number"
              type="number"
              min={0}
              max={100_000}
              className="input-control"
              value={budgetTokens}
              onChange={(e) => {
                setMinCheckMessage(null);
                onBudgetChange(Math.max(0, Number(e.target.value) || 0));
              }}
            />
          </div>
        </div>

        {minCheckMessage ? (
          <div className="alert alert-info" role="status" style={{ marginTop: "0.75rem", marginBottom: 0 }}>
            <span>{minCheckMessage}</span>
          </div>
        ) : null}

        {/* Full vs Constrained Comparison */}
        <div className="comparison-strip">
          <div className="comparison-cell">
            <span className="field-label">Full Available</span>
            <strong>{result.fullAvailableTokens} est. tok</strong>
            <span className="result-url" style={{ margin: 0 }}>
              {items.length} slice(s)
            </span>
          </div>
          <div className="comparison-cell">
            <span className="field-label">Budget Selected</span>
            <strong>{result.estimatedTokensUsed} est. tok</strong>
            <span className="result-url" style={{ margin: 0 }}>
              {result.selected.length} slice(s)
            </span>
          </div>
          <div className="comparison-cell">
            <span className="field-label">Remaining Budget</span>
            <strong>{result.remainingBudget} est. tok</strong>
            <span className="result-url" style={{ margin: 0 }}>
              {result.excluded.length} excluded
            </span>
          </div>
          <div className="comparison-cell">
            <span className="field-label">Context Preserved</span>
            <div className="result-meta" style={{ margin: "0.2rem 0 0" }}>
              {result.preservedSignals.hasTableHeaders ? <span className="badge badge-accent">Table headers</span> : null}
              {result.preservedSignals.hasUnitsOrCurrency ? <span className="badge badge-accent">Units</span> : null}
              {result.preservedSignals.hasDateOrPeriod ? <span className="badge badge-accent">Dates</span> : null}
              {result.preservedSignals.hasCaveatsOrExceptions ? <span className="badge badge-accent">Caveats</span> : null}
              {!result.preservedSignals.hasTableHeaders &&
              !result.preservedSignals.hasUnitsOrCurrency &&
              !result.preservedSignals.hasDateOrPeriod &&
              !result.preservedSignals.hasCaveatsOrExceptions ? (
                <span className="badge">None detected</span>
              ) : null}
            </div>
          </div>
        </div>
      </section>

      {/* Information Requirements */}
      <section className="panel-card" aria-label="Information requirements">
        <h3 className="panel-heading">Information Requirements ({requirements.length})</h3>
        <form onSubmit={handleAddRequirement} className="search-form-row" style={{ marginBottom: "0.75rem" }}>
          <label htmlFor="new-req-input" className="sr-only">
            Add information requirement
          </label>
          <input
            id="new-req-input"
            type="text"
            className="input-control"
            style={{ flex: "1 1 240px" }}
            placeholder="Add requirement (e.g., revenue figure, reporting period, units/currency)..."
            value={newReqLabel}
            onChange={(e) => setNewReqLabel(e.target.value)}
          />
          <button type="submit" className="btn btn-sm">
            <Plus size={14} aria-hidden="true" />
            Add requirement
          </button>
        </form>

        {result.coverage.length === 0 ? (
          <div className="empty-guide">
            <p>Add one or more information requirements to track evidence coverage.</p>
          </div>
        ) : (
          <div className="req-coverage-list">
            {result.coverage.map((cov) => (
              <div key={cov.requirement.id} className="req-coverage-row">
                <div>
                  <div style={{ fontWeight: 600, fontSize: "0.86rem" }}>{cov.requirement.label}</div>
                  <div style={{ fontSize: "0.76rem", color: "var(--text-muted)" }}>
                    {cov.status === "covered"
                      ? `Covered by ${cov.supportingSliceIds.length} slice(s)`
                      : cov.status === "uncertain"
                        ? "Potential match — needs verification"
                        : "Not covered under current budget"}
                  </div>
                </div>
                <div style={{ display: "flex", alignItems: "center", gap: "0.4rem" }}>
                  <span
                    className={`badge${
                      cov.status === "covered"
                        ? " badge-ok"
                        : cov.status === "uncertain"
                          ? " badge-warn"
                          : " badge-err"
                    }`}
                  >
                    {cov.status}
                  </span>
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost"
                    onClick={() => handleRemoveRequirement(cov.requirement.id)}
                    aria-label={`Remove requirement ${cov.requirement.label}`}
                  >
                    <Trash2 size={13} aria-hidden="true" />
                  </button>
                </div>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Selected vs Excluded Evidence */}
      <section className="panel-card" aria-label="Selected and excluded evidence">
        <h3 className="panel-heading">
          <span>Selected Evidence ({result.selected.length})</span>
          <span className="badge">{result.excluded.length} excluded</span>
        </h3>

        {items.length === 0 ? (
          <div className="empty-guide">
            <h3>No evidence slices loaded yet</h3>
            <p>
              Run a search in the Search Workspace and inspect a source (or open slices) to populate
              the Context Budget Optimizer.
            </p>
          </div>
        ) : (
          <div className="lab-two-col">
            <div>
              <div className="field-label">Included in Budget</div>
              {result.selected.length === 0 ? (
                <div className="empty-guide">
                  <p>Increase the token budget to include at least one slice.</p>
                </div>
              ) : (
                <div className="result-list">
                  {result.selected.map((ev) => (
                    <div key={ev.item.slice_id} className="result-card selected">
                      <div className="result-header">
                        <strong style={{ fontSize: "0.86rem" }}>{ev.item.title}</strong>
                        <span className="badge badge-accent">{ev.item.estimatedTokens} tok</span>
                      </div>
                      <div className="result-domain">{ev.item.domain}</div>
                      <div className="result-meta" style={{ marginTop: "0.35rem" }}>
                        <span className="badge">{ev.item.kind}</span>
                        {ev.item.fromOpenedSlice ? (
                          <span className="badge badge-ok">
                            <CheckCircle2 size={11} aria-hidden="true" /> Opened
                          </span>
                        ) : null}
                      </div>
                      <div style={{ display: "flex", gap: "0.4rem", flexWrap: "wrap" }}>
                        <button
                          type="button"
                          className="btn btn-sm"
                          onClick={() =>
                            onInspectSliceIntegrity(
                              ev,
                              `Included within ${budgetTokens}-token budget (score ${ev.relevanceScore.toFixed(1)}).`,
                            )
                          }
                        >
                          Inspect integrity
                        </button>
                        {!ev.item.fromOpenedSlice && onHydrateSlice ? (
                          <button
                            type="button"
                            className="btn btn-sm btn-primary"
                            disabled={hydratingSliceId === ev.item.slice_id}
                            onClick={() => onHydrateSlice(ev.item)}
                          >
                            {hydratingSliceId === ev.item.slice_id ? "Opening..." : "Open slice"}
                          </button>
                        ) : null}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            <div>
              <div className="field-label">Excluded Slices</div>
              {result.excluded.length === 0 ? (
                <div className="empty-guide">
                  <p>All available slices fit within the current token budget.</p>
                </div>
              ) : (
                <div className="result-list">
                  {result.excluded.map((ex) => (
                    <div key={ex.item.slice_id} className="result-card">
                      <div className="result-header">
                        <strong style={{ fontSize: "0.86rem" }}>{ex.item.title}</strong>
                        <span className="badge">{ex.item.estimatedTokens} tok</span>
                      </div>
                      <p className="result-why" style={{ margin: "0.35rem 0 0" }}>
                        <strong>Excluded:</strong> {ex.reason}
                      </p>
                    </div>
                  ))}
                </div>
              )}
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
