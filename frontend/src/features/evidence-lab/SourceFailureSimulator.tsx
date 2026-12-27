import { AlertTriangle, RotateCcw } from "lucide-react";
import { useMemo, useState } from "react";
import { EvidenceDependencyGraph } from "./EvidenceDependencyGraph";
import { evaluateEvidenceItem } from "./evidenceAnalysis";
import { simulateSourceFailure } from "./evidenceSelection";
import type { InformationRequirement, LabEvidenceItem } from "./types";

interface SourceFailureSimulatorProps {
  question: string;
  items: LabEvidenceItem[];
  requirements: InformationRequirement[];
  budgetTokens: number;
}

export function SourceFailureSimulator({
  question,
  items,
  requirements,
  budgetTokens,
}: SourceFailureSimulatorProps) {
  const [disabledUrls, setDisabledUrls] = useState<string[]>([]);

  const sources = useMemo(() => {
    const map = new Map<
      string,
      { url: string; title: string; domain: string; date: string | null; sliceCount: number; supportedReqCount: number }
    >();
    for (const it of items) {
      const ev = evaluateEvidenceItem(it, requirements);
      const matchedReqIds = new Set(
        ev.matches.filter((m) => m.confidence !== "unmatched").map((m) => m.requirementId),
      );
      const existing = map.get(it.sourceUrl);
      if (existing) {
        existing.sliceCount += 1;
        existing.supportedReqCount = Math.max(existing.supportedReqCount, matchedReqIds.size);
      } else {
        map.set(it.sourceUrl, {
          url: it.sourceUrl,
          title: it.sourceTitle,
          domain: it.domain,
          date: it.date,
          sliceCount: 1,
          supportedReqCount: matchedReqIds.size,
        });
      }
    }
    return Array.from(map.values());
  }, [items, requirements]);

  const sim = useMemo(
    () => simulateSourceFailure(items, requirements, disabledUrls, budgetTokens),
    [items, requirements, disabledUrls, budgetTokens],
  );

  function toggleSource(url: string) {
    setDisabledUrls((prev) =>
      prev.includes(url) ? prev.filter((u) => u !== url) : [...prev, url],
    );
  }

  return (
    <div className="lab-stack">
      <section className="panel-card" aria-label="Source failure simulator">
        <div className="slice-toolbar">
          <div>
            <h3 className="panel-heading" style={{ borderBottom: 0, margin: 0, padding: 0 }}>
              Source Failure Simulator
            </h3>
            <p style={{ margin: "0.2rem 0 0", fontSize: "0.8rem", color: "var(--text-muted)" }}>
              Frontend-only simulation: disable sources to see which requirements lose support.
              Multiple source domains do not guarantee independent corroboration.
            </p>
          </div>
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setDisabledUrls([])}
            disabled={disabledUrls.length === 0}
          >
            <RotateCcw size={13} aria-hidden="true" />
            Reset simulation
          </button>
        </div>

        {sources.length === 0 ? (
          <div className="empty-guide">
            <h3>No sources available to simulate</h3>
            <p>Inspect one or more search results first to populate the source inventory.</p>
          </div>
        ) : (
          <div className="result-list">
            {sources.map((src) => {
              const isDisabled = disabledUrls.includes(src.url);
              return (
                <label
                  key={src.url}
                  className={`result-card${isDisabled ? " sim-disabled-card" : ""}`}
                  style={{ display: "flex", justifyContent: "space-between", gap: "0.75rem", cursor: "pointer" }}
                >
                  <div>
                    <div style={{ fontWeight: 650, fontSize: "0.9rem" }}>{src.title}</div>
                    <div className="result-domain">{src.domain}</div>
                    <div className="result-url" style={{ marginBottom: "0.35rem" }}>
                      {src.url}
                    </div>
                    <div className="result-meta" style={{ marginBottom: 0 }}>
                      <span className="badge">{src.sliceCount} slice(s)</span>
                      {src.date ? <span className="badge">{src.date}</span> : null}
                      <span className="badge">
                        {src.supportedReqCount} req link(s)
                      </span>
                    </div>
                  </div>
                  <div style={{ display: "flex", alignItems: "center", gap: "0.4rem", flexShrink: 0 }}>
                    <input
                      type="checkbox"
                      checked={!isDisabled}
                      onChange={() => toggleSource(src.url)}
                    />
                    <span className="badge">{isDisabled ? "Disabled" : "Active"}</span>
                  </div>
                </label>
              );
            })}
          </div>
        )}

        {sim.newlyUnsupportedRequirementIds.length > 0 ? (
          <div className="alert alert-error" role="status" style={{ marginTop: "0.85rem", marginBottom: 0 }}>
            <div className="alert-body">
              <AlertTriangle size={16} aria-hidden="true" />
              <div>
                <strong>{sim.newlyUnsupportedRequirementIds.length} requirement(s) lost support</strong>{" "}
                after simulated source removal. Check remaining potential supporting sources below.
              </div>
            </div>
          </div>
        ) : null}

        {requirements.length > 0 && sources.length > 0 ? (
          <div className="req-coverage-list" style={{ marginTop: "0.85rem" }}>
            {sim.simulatedCoverage.map((cov) => {
              const lost = sim.newlyUnsupportedRequirementIds.includes(cov.requirement.id);
              return (
                <div key={cov.requirement.id} className="req-coverage-row">
                  <div>
                    <strong style={{ fontSize: "0.85rem" }}>{cov.requirement.label}</strong>
                    <div style={{ fontSize: "0.76rem", color: "var(--text-muted)" }}>
                      {lost
                        ? "Unsupported after simulated removal"
                        : cov.supportingDomains.length > 0
                          ? `Potential supporting source domains: ${cov.supportingDomains.join(", ")}${
                              cov.singleSourceDependency ? " (single-source dependency)" : ""
                            }`
                          : "No supporting sources"}
                    </div>
                  </div>
                  <span
                    className={`badge${
                      cov.status === "covered"
                        ? " badge-ok"
                        : cov.status === "uncertain"
                          ? " badge-warn"
                          : " badge-err"
                    }`}
                  >
                    {lost ? "lost support" : cov.status}
                  </span>
                </div>
              );
            })}
          </div>
        ) : null}
      </section>

      <EvidenceDependencyGraph
        question={question}
        requirements={requirements}
        items={items}
        disabledUrls={disabledUrls}
      />
    </div>
  );
}
