import { Activity, Cpu, History, ShieldCheck } from "lucide-react";
import { useMemo, useState } from "react";
import { openEvidenceSlice } from "../../api/client";
import {
  CONTRACT_VERSION,
  type OpenResponse,
  type OutlineItem,
  type SearchResultItem,
  type WarningOut,
} from "../../types/api";
import { EvidenceBudgetOptimizer } from "./EvidenceBudgetOptimizer";
import { EvidenceHistory } from "./EvidenceHistory";
import { EvidenceIntegrityPanel } from "./EvidenceIntegrityPanel";
import { SourceFailureSimulator } from "./SourceFailureSimulator";
import { estimateTokensApprox, extractDomain } from "./evidenceAnalysis";
import type {
  EvaluatedEvidenceItem,
  InformationRequirement,
  LabEvidenceItem,
} from "./types";

export interface InspectedSourceRecord {
  result: SearchResultItem;
  outline: OutlineItem[];
  warnings: WarningOut[];
}

export interface LabWorkspaceContext {
  query: string;
  results: SearchResultItem[];
  inspectedByUrl: Record<string, InspectedSourceRecord>;
  openedByKey: Record<string, OpenResponse>;
}

interface EvidenceLabProps {
  context: LabWorkspaceContext;
  onSliceOpened: (url: string, slice: OpenResponse) => void;
}

type LabTab = "optimizer" | "simulator" | "history";

export function EvidenceLab({ context, onSliceOpened }: EvidenceLabProps) {
  const [activeTab, setActiveTab] = useState<LabTab>("optimizer");
  const [budgetTokens, setBudgetTokens] = useState(600);
  const [requirements, setRequirements] = useState<InformationRequirement[]>(() => {
    const terms = context.query
      .trim()
      .split(/\s+/)
      .filter((w) => w.length >= 3)
      .slice(0, 3);
    if (terms.length > 0) {
      return terms.map((t, idx) => ({ id: `req_init_${idx}`, label: t }));
    }
    return [
      { id: "req_1", label: "key claim" },
      { id: "req_2", label: "reporting period" },
    ];
  });
  const [selectedIntegrity, setSelectedIntegrity] = useState<{
    evaluated: EvaluatedEvidenceItem;
    reason?: string;
  } | null>(null);
  const [hydratingSliceId, setHydratingSliceId] = useState<string | null>(null);
  const [hydrateError, setHydrateError] = useState<string | null>(null);

  const labItems = useMemo<LabEvidenceItem[]>(() => {
    const items: LabEvidenceItem[] = [];
    for (const [url, rec] of Object.entries(context.inspectedByUrl)) {
      const domain = extractDomain(url);
      for (const entry of rec.outline) {
        const opened = context.openedByKey[`${url}|${entry.slice_id}`];
        const content = opened ? opened.content : null;
        const tokens =
          entry.tokens > 0
            ? entry.tokens
            : content
              ? estimateTokensApprox(content)
              : estimateTokensApprox(entry.title);

        items.push({
          slice_id: entry.slice_id,
          title: entry.title,
          kind: entry.kind,
          estimatedTokens: tokens,
          tokensAreApprox: entry.tokens <= 0,
          content,
          sourceUrl: url,
          sourceTitle: rec.result.title,
          domain,
          date: opened?.date ?? rec.result.date ?? null,
          warnings: opened ? opened.warnings : rec.warnings,
          fromOpenedSlice: Boolean(opened),
        });
      }
    }
    return items;
  }, [context.inspectedByUrl, context.openedByKey]);

  const openedItems = useMemo(
    () => labItems.filter((it) => it.fromOpenedSlice && it.content !== null),
    [labItems],
  );

  async function handleHydrateSlice(item: LabEvidenceItem) {
    setHydratingSliceId(item.slice_id);
    setHydrateError(null);
    try {
      const opened = await openEvidenceSlice({
        contract: CONTRACT_VERSION,
        url: item.sourceUrl,
        slice_id: item.slice_id,
      });
      onSliceOpened(item.sourceUrl, opened);
    } catch (err) {
      setHydrateError(
        err instanceof Error ? err.message : "Could not open slice via /open.",
      );
    } finally {
      setHydratingSliceId(null);
    }
  }

  return (
    <div aria-label="ContextForge Evidence Intelligence Lab">
      <section className="search-panel">
        <div className="slice-toolbar" style={{ marginBottom: "0.75rem" }}>
          <div>
            <h2 style={{ margin: 0, fontSize: "1.05rem", fontWeight: 700 }}>
              Evidence Intelligence Lab
            </h2>
            <p style={{ margin: "0.2rem 0 0", fontSize: "0.82rem", color: "var(--text-secondary)" }}>
              Find the smallest reliable evidence collection, inspect what it preserves, and
              simulate what happens when sources disappear.
            </p>
          </div>
          <div className="result-meta" style={{ marginBottom: 0 }}>
            <span className="badge badge-accent">
              {Object.keys(context.inspectedByUrl).length} inspected source(s)
            </span>
            <span className="badge">{labItems.length} slice(s)</span>
            <span className="badge">{openedItems.length} opened</span>
          </div>
        </div>

        <div className="lab-tablist" role="tablist" aria-label="Evidence Lab workspaces">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "optimizer"}
            className={`btn btn-sm${activeTab === "optimizer" ? " btn-primary" : ""}`}
            onClick={() => setActiveTab("optimizer")}
          >
            <Cpu size={14} aria-hidden="true" />
            Context Budget Optimizer
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "simulator"}
            className={`btn btn-sm${activeTab === "simulator" ? " btn-primary" : ""}`}
            onClick={() => setActiveTab("simulator")}
          >
            <Activity size={14} aria-hidden="true" />
            Source Failure Simulator
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "history"}
            className={`btn btn-sm${activeTab === "history" ? " btn-primary" : ""}`}
            onClick={() => setActiveTab("history")}
          >
            <History size={14} aria-hidden="true" />
            Evidence History
          </button>
          <span
            className="badge"
            style={{ marginLeft: "auto" }}
            title="Frontend-only analysis over real /find, /inspect, and /open data"
          >
            <ShieldCheck size={12} aria-hidden="true" />
            Local deterministic analysis
          </span>
        </div>
      </section>

      {hydrateError ? (
        <div className="alert alert-error" role="alert">
          <span>{hydrateError}</span>
        </div>
      ) : null}

      <div className="lab-grid">
        <div>
          {activeTab === "optimizer" ? (
            <EvidenceBudgetOptimizer
              items={labItems}
              requirements={requirements}
              budgetTokens={budgetTokens}
              onBudgetChange={setBudgetTokens}
              onRequirementsChange={setRequirements}
              onInspectSliceIntegrity={(evaluated, reason) =>
                setSelectedIntegrity({ evaluated, reason })
              }
              onHydrateSlice={(item) => void handleHydrateSlice(item)}
              hydratingSliceId={hydratingSliceId}
            />
          ) : null}

          {activeTab === "simulator" ? (
            <SourceFailureSimulator
              question={context.query}
              items={labItems}
              requirements={requirements}
              budgetTokens={budgetTokens}
            />
          ) : null}

          {activeTab === "history" ? <EvidenceHistory openedItems={openedItems} /> : null}
        </div>

        <EvidenceIntegrityPanel
          evaluated={selectedIntegrity?.evaluated ?? null}
          selectionReason={selectedIntegrity?.reason}
        />
      </div>
    </div>
  );
}
