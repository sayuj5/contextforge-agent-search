import { evaluateEvidenceItem } from "./evidenceAnalysis";
import type { InformationRequirement, LabEvidenceItem } from "./types";

interface EvidenceDependencyGraphProps {
  question: string;
  requirements: InformationRequirement[];
  items: LabEvidenceItem[];
  disabledUrls: string[];
}

export function EvidenceDependencyGraph({
  question,
  requirements,
  items,
  disabledUrls,
}: EvidenceDependencyGraphProps) {
  const disabledSet = new Set(disabledUrls);
  const sources = Array.from(
    new Map(items.map((it) => [it.sourceUrl, { url: it.sourceUrl, title: it.sourceTitle, domain: it.domain }])).values(),
  );

  const evaluated = items.map((it) => evaluateEvidenceItem(it, requirements));

  // Build only deterministic inferred edges where a requirement matches an item
  const edges: Array<{
    reqId: string;
    sliceId: string;
    sourceUrl: string;
    confidence: "confirmed" | "uncertain";
    disabled: boolean;
  }> = [];

  for (const ev of evaluated) {
    for (const m of ev.matches) {
      if (m.confidence !== "unmatched") {
        edges.push({
          reqId: m.requirementId,
          sliceId: ev.item.slice_id,
          sourceUrl: ev.item.sourceUrl,
          confidence: m.confidence,
          disabled: disabledSet.has(ev.item.sourceUrl),
        });
      }
    }
  }

  if (items.length === 0) {
    return (
      <div className="empty-guide">
        <h3>No dependency graph available</h3>
        <p>Inspect at least one source to visualize requirement-to-evidence relationships.</p>
      </div>
    );
  }

  return (
    <div className="dep-graph-card" aria-label="Evidence dependency graph">
      <div className="slice-toolbar">
        <div>
          <strong style={{ fontSize: "0.88rem" }}>Evidence Dependency Map</strong>
          <div style={{ fontSize: "0.76rem", color: "var(--text-muted)" }}>
            Edges are deterministically inferred from term/unit matching and labeled accordingly.
          </div>
        </div>
        <span className="badge">{edges.length} inferred links</span>
      </div>

      <div className="dep-columns">
        <div className="dep-col">
          <div className="field-label">1. Research Question</div>
          <div className="dep-node dep-node-question">
            {question.trim() || "Active retrieval session"}
          </div>
        </div>

        <div className="dep-col">
          <div className="field-label">2. Requirements ({requirements.length})</div>
          {requirements.length === 0 ? (
            <div className="dep-empty">No requirements defined</div>
          ) : (
            requirements.map((req) => {
              const activeLinks = edges.filter((e) => e.reqId === req.id && !e.disabled);
              return (
                <div
                  key={req.id}
                  className={`dep-node${activeLinks.length === 0 ? " dep-node-unsupported" : ""}`}
                >
                  <div style={{ fontWeight: 600, fontSize: "0.81rem" }}>{req.label}</div>
                  <div style={{ fontSize: "0.72rem", color: "var(--text-muted)" }}>
                    {activeLinks.length === 0
                      ? "Unsupported after simulated removal"
                      : `${activeLinks.length} inferred slice link(s)`}
                  </div>
                </div>
              );
            })
          )}
        </div>

        <div className="dep-col">
          <div className="field-label">3. Evidence Slices ({items.length})</div>
          {items.slice(0, 8).map((it) => {
            const isDisabled = disabledSet.has(it.sourceUrl);
            const matchedReqs = edges.filter((e) => e.sliceId === it.slice_id);
            return (
              <div
                key={it.slice_id}
                className={`dep-node${isDisabled ? " dep-node-disabled" : ""}`}
              >
                <div style={{ fontWeight: 600, fontSize: "0.8rem" }}>{it.title}</div>
                <div style={{ fontSize: "0.72rem", color: "var(--text-muted)" }}>
                  {it.kind} · {it.estimatedTokens} est. tok ·{" "}
                  {matchedReqs.length > 0
                    ? `Inferred → ${matchedReqs.map((m) => m.confidence).join(", ")}`
                    : "No requirement link"}
                </div>
              </div>
            );
          })}
        </div>

        <div className="dep-col">
          <div className="field-label">4. Sources ({sources.length})</div>
          {sources.map((src) => {
            const isDisabled = disabledSet.has(src.url);
            return (
              <div
                key={src.url}
                className={`dep-node${isDisabled ? " dep-node-disabled" : ""}`}
              >
                <div style={{ fontWeight: 600, fontSize: "0.8rem" }}>{src.domain}</div>
                <div style={{ fontSize: "0.72rem", color: "var(--text-muted)" }}>
                  {isDisabled ? "Simulated offline" : "Active"}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}
