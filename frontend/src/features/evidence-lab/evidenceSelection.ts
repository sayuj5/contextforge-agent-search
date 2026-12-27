import { evaluateEvidenceItem } from "./evidenceAnalysis";
import type {
  EvaluatedEvidenceItem,
  ExcludedEvidenceItem,
  FailureSimulationResult,
  InformationRequirement,
  LabEvidenceItem,
  MinimumSufficientResult,
  OptimizerResult,
  RequirementCoverageSummary,
  StructuralSignals,
} from "./types";

function computeCoverage(
  requirements: InformationRequirement[],
  selected: EvaluatedEvidenceItem[],
): RequirementCoverageSummary[] {
  return requirements.map((req) => {
    const supporting = selected.filter((ev) =>
      ev.matches.some((m) => m.requirementId === req.id && m.confidence !== "unmatched"),
    );
    const hasConfirmed = supporting.some((ev) =>
      ev.matches.some((m) => m.requirementId === req.id && m.confidence === "confirmed"),
    );
    const domains = Array.from(new Set(supporting.map((ev) => ev.item.domain)));
    const status =
      supporting.length === 0 ? "uncovered" : hasConfirmed ? "covered" : "uncertain";

    return {
      requirement: req,
      status,
      supportingSliceIds: supporting.map((ev) => ev.item.slice_id),
      supportingDomains: domains,
      singleSourceDependency: domains.length === 1,
    };
  });
}

function mergeSignals(selected: EvaluatedEvidenceItem[]): StructuralSignals {
  return {
    hasTableHeaders: selected.some((s) => s.signals.hasTableHeaders),
    hasUnitsOrCurrency: selected.some((s) => s.signals.hasUnitsOrCurrency),
    hasDateOrPeriod: selected.some((s) => s.signals.hasDateOrPeriod),
    hasCaveatsOrExceptions: selected.some((s) => s.signals.hasCaveatsOrExceptions),
  };
}

export function optimizeEvidenceSelection(
  items: LabEvidenceItem[],
  requirements: InformationRequirement[],
  budgetTokens: number,
): OptimizerResult {
  const safeBudget = Math.max(0, Math.floor(budgetTokens));
  const fullAvailableTokens = items.reduce((sum, it) => sum + Math.max(0, it.estimatedTokens), 0);

  if (items.length === 0) {
    return {
      budgetTokens: safeBudget,
      estimatedTokensUsed: 0,
      remainingBudget: safeBudget,
      selected: [],
      excluded: [],
      coverage: computeCoverage(requirements, []),
      fullAvailableTokens: 0,
      preservedSignals: {
        hasTableHeaders: false,
        hasUnitsOrCurrency: false,
        hasDateOrPeriod: false,
        hasCaveatsOrExceptions: false,
      },
    };
  }

  const evaluated = items.map((item) => evaluateEvidenceItem(item, requirements));
  const remainingPool = [...evaluated].sort((a, b) => {
    if (b.relevanceScore !== a.relevanceScore) {
      return b.relevanceScore - a.relevanceScore;
    }
    if (a.item.estimatedTokens !== b.item.estimatedTokens) {
      return a.item.estimatedTokens - b.item.estimatedTokens;
    }
    return a.item.slice_id.localeCompare(b.item.slice_id);
  });

  const selected: EvaluatedEvidenceItem[] = [];
  const excluded: ExcludedEvidenceItem[] = [];
  const coveredReqIds = new Set<string>();
  let usedTokens = 0;

  while (remainingPool.length > 0) {
    let bestIdx = -1;
    let bestUtility = -1;

    for (let i = 0; i < remainingPool.length; i += 1) {
      const candidate = remainingPool[i];
      const cost = Math.max(0, candidate.item.estimatedTokens);
      if (usedTokens + cost > safeBudget) {
        continue;
      }

      let newConfirmed = 0;
      let newUncertain = 0;
      for (const m of candidate.matches) {
        if (!coveredReqIds.has(m.requirementId)) {
          if (m.confidence === "confirmed") {
            newConfirmed += 1;
          } else if (m.confidence === "uncertain") {
            newUncertain += 1;
          }
        }
      }

      const marginalGain = newConfirmed * 20 + newUncertain * 8 + candidate.relevanceScore;
      const density = marginalGain / Math.max(1, cost);
      const utility = marginalGain * 10 + density;

      if (utility > bestUtility) {
        bestUtility = utility;
        bestIdx = i;
      }
    }

    if (bestIdx === -1) {
      break;
    }

    const [chosen] = remainingPool.splice(bestIdx, 1);
    selected.push(chosen);
    usedTokens += Math.max(0, chosen.item.estimatedTokens);
    for (const m of chosen.matches) {
      if (m.confidence !== "unmatched") {
        coveredReqIds.add(m.requirementId);
      }
    }
  }

  for (const leftover of remainingPool) {
    const cost = Math.max(0, leftover.item.estimatedTokens);
    const reason =
      usedTokens + cost > safeBudget
        ? `Exceeds remaining token budget (${cost} est. tokens needed, ${Math.max(0, safeBudget - usedTokens)} remaining).`
        : "Lower marginal coverage priority.";
    excluded.push({ item: leftover.item, reason });
  }

  return {
    budgetTokens: safeBudget,
    estimatedTokensUsed: usedTokens,
    remainingBudget: Math.max(0, safeBudget - usedTokens),
    selected,
    excluded,
    coverage: computeCoverage(requirements, selected),
    fullAvailableTokens,
    preservedSignals: mergeSignals(selected),
  };
}

export function findMinimumSufficientBudget(
  items: LabEvidenceItem[],
  requirements: InformationRequirement[],
): MinimumSufficientResult {
  if (items.length === 0 || requirements.length === 0) {
    const emptyRes = optimizeEvidenceSelection(items, requirements, 0);
    return {
      found: false,
      minimumBudget: null,
      optimizerResult: emptyRes,
      message:
        items.length === 0
          ? "No evidence slices are available to evaluate."
          : "Define at least one information requirement first.",
    };
  }

  const maxTokens = items.reduce((sum, it) => sum + Math.max(0, it.estimatedTokens), 0);
  const fullCheck = optimizeEvidenceSelection(items, requirements, maxTokens);
  const allCoveredAtMax = fullCheck.coverage.every((c) => c.status !== "uncovered");

  if (!allCoveredAtMax) {
    const missing = fullCheck.coverage
      .filter((c) => c.status === "uncovered")
      .map((c) => c.requirement.label)
      .join(", ");
    return {
      found: false,
      minimumBudget: null,
      optimizerResult: fullCheck,
      message: `No complete evidence set was found within the available slices. Missing support for: ${missing}.`,
    };
  }

  let low = 0;
  let high = maxTokens;
  let bestResult = fullCheck;
  let bestBudget = maxTokens;

  while (low <= high) {
    const mid = Math.floor((low + high) / 2);
    const attempt = optimizeEvidenceSelection(items, requirements, mid);
    const satisfies = attempt.coverage.every((c) => c.status !== "uncovered");
    if (satisfies) {
      bestBudget = attempt.estimatedTokensUsed;
      bestResult = attempt;
      high = mid - 1;
    } else {
      low = mid + 1;
    }
  }

  const hasUncertain = bestResult.coverage.some((c) => c.status === "uncertain");
  return {
    found: true,
    minimumBudget: bestBudget,
    optimizerResult: bestResult,
    message: hasUncertain
      ? `Minimum estimated budget is ${bestBudget} tokens (some matches are marked uncertain and need verification).`
      : `Minimum sufficient context found at ${bestBudget} estimated tokens with all requirements covered.`,
  };
}

export function simulateSourceFailure(
  items: LabEvidenceItem[],
  requirements: InformationRequirement[],
  disabledUrls: string[],
  budgetTokens: number,
): FailureSimulationResult {
  const disabledSet = new Set(disabledUrls);
  const baseline = optimizeEvidenceSelection(items, requirements, budgetTokens);
  const survivingItems = items.filter((it) => !disabledSet.has(it.sourceUrl));
  const simulated = optimizeEvidenceSelection(survivingItems, requirements, budgetTokens);

  const newlyUnsupportedRequirementIds: string[] = [];
  for (const baseCov of baseline.coverage) {
    const simCov = simulated.coverage.find(
      (c) => c.requirement.id === baseCov.requirement.id,
    );
    if (baseCov.status !== "uncovered" && (!simCov || simCov.status === "uncovered")) {
      newlyUnsupportedRequirementIds.push(baseCov.requirement.id);
    }
  }

  return {
    disabledUrls,
    survivingItems,
    baselineCoverage: baseline.coverage,
    simulatedCoverage: simulated.coverage,
    newlyUnsupportedRequirementIds,
    optimizerResult: simulated,
  };
}
