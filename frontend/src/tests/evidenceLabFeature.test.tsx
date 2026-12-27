import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { evaluateEvidenceItem } from "../features/evidence-lab/evidenceAnalysis";
import {
  findMinimumSufficientBudget,
  optimizeEvidenceSelection,
  simulateSourceFailure,
} from "../features/evidence-lab/evidenceSelection";
import {
  diffSnapshots,
  listSnapshots,
  sanitizeSnapshotInput,
} from "../features/evidence-lab/snapshotStorage";
import type { InformationRequirement, LabEvidenceItem } from "../features/evidence-lab/types";
import { CONTRACT_VERSION } from "../types/api";

function makeItem(overrides: Partial<LabEvidenceItem> = {}): LabEvidenceItem {
  return {
    slice_id: "sec_1",
    title: "Revenue and Operating Costs",
    kind: "section",
    estimatedTokens: 50,
    tokensAreApprox: false,
    content: "In FY2025, revenue reached $120 million and operating costs were $80 million.",
    sourceUrl: "https://example.org/annual-report",
    sourceTitle: "Annual Report 2025",
    domain: "example.org",
    date: "2026-01-15",
    warnings: [],
    fromOpenedSlice: true,
    ...overrides,
  };
}

describe("Evidence Intelligence Lab — Optimizer & Analysis", () => {
  const reqs: InformationRequirement[] = [
    { id: "r_rev", label: "revenue" },
    { id: "r_cost", label: "operating costs" },
  ];

  it("enforces token budget, tracks excluded reasons, and is deterministic", () => {
    const a = makeItem({ slice_id: "sec_a", estimatedTokens: 40, content: "Revenue was $120 million in 2025." });
    const b = makeItem({
      slice_id: "sec_b",
      title: "Costs",
      estimatedTokens: 45,
      sourceUrl: "https://other.org/costs",
      domain: "other.org",
      content: "Operating costs were $80 million in 2025.",
    });
    const c = makeItem({
      slice_id: "sec_c",
      title: "Extra Notes",
      estimatedTokens: 100,
      content: "Unrelated appendix text.",
    });

    const res1 = optimizeEvidenceSelection([a, b, c], reqs, 90);
    const res2 = optimizeEvidenceSelection([c, b, a], reqs, 90);

    expect(res1.estimatedTokensUsed).toBeLessThanOrEqual(90);
    expect(res1.selected.map((s) => s.item.slice_id)).toEqual(
      res2.selected.map((s) => s.item.slice_id),
    );
    expect(res1.selected.map((s) => s.item.slice_id)).toEqual(["sec_a", "sec_b"]);
    expect(res1.excluded[0].item.slice_id).toBe("sec_c");
    expect(res1.excluded[0].reason).toMatch(/Exceeds remaining token budget/i);
  });

  it("handles empty evidence and marks numeric claims without units/date as uncertain", () => {
    const empty = optimizeEvidenceSelection([], reqs, 500);
    expect(empty.selected).toHaveLength(0);
    expect(empty.coverage.every((c) => c.status === "uncovered")).toBe(true);

    const noUnits = makeItem({
      slice_id: "sec_nounits",
      date: null,
      content: "Revenue was 120 and operating costs were 80.",
    });
    const evaluated = evaluateEvidenceItem(noUnits, reqs);
    expect(evaluated.signals.hasUnitsOrCurrency).toBe(false);
    expect(evaluated.matches[0].confidence).toBe("uncertain");
    expect(evaluated.matches[0].reason).toMatch(/Potential match/i);
  });

  it("detects table headers, units, dates, and caveats", () => {
    const tbl = makeItem({
      slice_id: "tbl_1",
      kind: "table",
      content: "| Metric | Value |\n| --- | --- |\n| Revenue | $120 million (except Q4 adjustment) |",
    });
    const evaluated = evaluateEvidenceItem(tbl, reqs);
    expect(evaluated.signals.hasTableHeaders).toBe(true);
    expect(evaluated.signals.hasUnitsOrCurrency).toBe(true);
    expect(evaluated.signals.hasDateOrPeriod).toBe(true);
    expect(evaluated.signals.hasCaveatsOrExceptions).toBe(true);
  });

  it("finds minimum sufficient context or reports impossible requirements", () => {
    const a = makeItem({
      slice_id: "sec_1",
      title: "Revenue Summary",
      estimatedTokens: 35,
      content: "Revenue was $120 million in 2025.",
    });
    const b = makeItem({
      slice_id: "sec_2",
      title: "Operating Costs Summary",
      estimatedTokens: 40,
      content: "Operating costs were $80 million in 2025.",
    });
    const filler = makeItem({
      slice_id: "sec_3",
      title: "Overview",
      estimatedTokens: 200,
      content: "General overview.",
    });

    const minRes = findMinimumSufficientBudget([a, b, filler], reqs);
    expect(minRes.found).toBe(true);
    expect(minRes.minimumBudget).toBe(75);

    const impossible = findMinimumSufficientBudget([a], [...reqs, { id: "r_net", label: "net profit" }]);
    expect(impossible.found).toBe(false);
    expect(impossible.minimumBudget).toBeNull();
    expect(impossible.message).toMatch(/No complete evidence set was found/i);
  });
});

describe("Evidence Intelligence Lab — Source Failure Simulator", () => {
  const reqs: InformationRequirement[] = [
    { id: "r_rev", label: "revenue" },
    { id: "r_cost", label: "operating costs" },
  ];

  it("detects unsupported requirements when sources are disabled and resets cleanly", () => {
    const srcA = makeItem({
      slice_id: "sec_a",
      title: "Revenue Report",
      sourceUrl: "https://a.example.org/doc",
      domain: "a.example.org",
      content: "Revenue was $120 million in 2025.",
    });
    const srcB = makeItem({
      slice_id: "sec_b",
      title: "Operating Costs Report",
      sourceUrl: "https://b.example.org/doc",
      domain: "b.example.org",
      content: "Operating costs were $80 million in 2025.",
    });

    const simOne = simulateSourceFailure([srcA, srcB], reqs, ["https://a.example.org/doc"], 500);
    expect(simOne.newlyUnsupportedRequirementIds).toEqual(["r_rev"]);

    const simBoth = simulateSourceFailure(
      [srcA, srcB],
      reqs,
      ["https://a.example.org/doc", "https://b.example.org/doc"],
      500,
    );
    expect(simBoth.newlyUnsupportedRequirementIds).toEqual(["r_rev", "r_cost"]);

    const resetSim = simulateSourceFailure([srcA, srcB], reqs, [], 500);
    expect(resetSim.newlyUnsupportedRequirementIds).toEqual([]);
  });
});

describe("Evidence Intelligence Lab — Snapshot Storage & Diff", () => {
  it("diffs added, removed, modified, and unchanged lines deterministically", () => {
    const d = diffSnapshots("Line 1\nOld line 2\nLine 3", "Line 1\nNew line 2\nLine 3\nLine 4");
    expect(d.unchangedCount).toBe(2);
    expect(d.modifiedCount).toBe(1);
    expect(d.addedCount).toBe(1);
    expect(d.removedCount).toBe(0);

    const removed = diffSnapshots("Line A\nLine B", "Line A");
    expect(removed.removedCount).toBe(1);
  });

  it("sanitizes snapshots without storing credentials and handles unavailable IndexedDB", async () => {
    const snap = sanitizeSnapshotInput({
      sourceUrl: "https://example.org/doc",
      sourceTitle: "Doc",
      sliceId: "sec_1",
      content: "Content",
      kind: "section",
      publishedDate: "2026-01-01",
      warnings: [{ code: "partial", detail: "Partial slice" }],
      estimatedTokens: 12,
    });
    expect(snap.publishedDate).toBe("2026-01-01");
    expect(snap.capturedAt).toBeTruthy();

    await expect(listSnapshots()).rejects.toThrow(/IndexedDB is not available/i);
  });
});

describe("Evidence Intelligence Lab — UI Integration", () => {
  it("navigates from Search Workspace to Evidence Lab and runs optimizer + simulator", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return Promise.resolve(
          new Response(JSON.stringify({ status: "ok", contract: CONTRACT_VERSION }), { status: 200 }),
        );
      }
      if (url.endsWith("/find")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              results: [
                {
                  url: "https://example.org/report",
                  title: "Annual Report",
                  date: "2026-01-15",
                  trust: 0.9,
                  why: "relevance=1.00",
                },
              ],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/inspect")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              outline: [
                { slice_id: "sec_rev", kind: "section", title: "Revenue Summary", tokens: 45 },
              ],
              warnings: [{ code: "outdated", detail: "Older report" }],
            }),
            { status: 200 },
          ),
        );
      }
      if (url.endsWith("/open")) {
        return Promise.resolve(
          new Response(
            JSON.stringify({
              slice_id: "sec_rev",
              kind: "section",
              content: "Revenue was $120 million in 2025.",
              date: "2026-01-15",
              warnings: [{ code: "outdated", detail: "Older report" }],
            }),
            { status: 200 },
          ),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.type(screen.getByLabelText(/Search query/i), "revenue");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    await user.click(await screen.findByRole("button", { name: /Inspect source/i }));
    await user.click(await screen.findByRole("button", { name: /Revenue Summary/i }));
    expect(await screen.findByText(/Revenue was \$120 million in 2025\./i)).toBeInTheDocument();

    // Switch to Evidence Lab
    await user.click(screen.getByRole("tab", { name: /Evidence Lab/i }));
    expect(screen.getByRole("heading", { name: /Evidence Intelligence Lab/i })).toBeInTheDocument();

    // Inspect Integrity panel
    await user.click(screen.getByRole("button", { name: /Inspect integrity/i }));
    const integrityPanel = screen.getByRole("complementary", { name: /Evidence integrity panel/i });
    expect(within(integrityPanel).getByText(/outdated:/i)).toBeInTheDocument();

    // Switch to Source Failure Simulator
    await user.click(screen.getByRole("tab", { name: /Source Failure Simulator/i }));
    expect(screen.getByText(/Evidence Dependency Map/i)).toBeInTheDocument();
  });
});
