import type { SliceKind, WarningOut } from "../../types/api";

export interface LabEvidenceItem {
  slice_id: string;
  title: string;
  kind: SliceKind;
  estimatedTokens: number;
  tokensAreApprox: boolean;
  content: string | null;
  sourceUrl: string;
  sourceTitle: string;
  domain: string;
  date: string | null;
  warnings: WarningOut[];
  fromOpenedSlice: boolean;
}

export interface InformationRequirement {
  id: string;
  label: string;
}

export type MatchConfidence = "confirmed" | "uncertain" | "unmatched";

export interface RequirementMatch {
  requirementId: string;
  requirementLabel: string;
  confidence: MatchConfidence;
  matchedTerms: string[];
  reason: string;
}

export interface StructuralSignals {
  hasTableHeaders: boolean;
  hasUnitsOrCurrency: boolean;
  hasDateOrPeriod: boolean;
  hasCaveatsOrExceptions: boolean;
}

export interface EvaluatedEvidenceItem {
  item: LabEvidenceItem;
  matches: RequirementMatch[];
  signals: StructuralSignals;
  relevanceScore: number;
}

export interface ExcludedEvidenceItem {
  item: LabEvidenceItem;
  reason: string;
}

export interface RequirementCoverageSummary {
  requirement: InformationRequirement;
  status: "covered" | "uncertain" | "uncovered";
  supportingSliceIds: string[];
  supportingDomains: string[];
  singleSourceDependency: boolean;
}

export interface OptimizerResult {
  budgetTokens: number;
  estimatedTokensUsed: number;
  remainingBudget: number;
  selected: EvaluatedEvidenceItem[];
  excluded: ExcludedEvidenceItem[];
  coverage: RequirementCoverageSummary[];
  fullAvailableTokens: number;
  preservedSignals: StructuralSignals;
}

export interface MinimumSufficientResult {
  found: boolean;
  minimumBudget: number | null;
  optimizerResult: OptimizerResult;
  message: string;
}

export interface FailureSimulationResult {
  disabledUrls: string[];
  survivingItems: LabEvidenceItem[];
  baselineCoverage: RequirementCoverageSummary[];
  simulatedCoverage: RequirementCoverageSummary[];
  newlyUnsupportedRequirementIds: string[];
  optimizerResult: OptimizerResult;
}

export interface EvidenceSnapshot {
  snapshotId: string;
  sourceUrl: string;
  sourceTitle: string;
  sliceId: string;
  content: string;
  kind: SliceKind;
  capturedAt: string;
  publishedDate: string | null;
  warnings: WarningOut[];
  estimatedTokens: number;
}

export type DiffLineKind = "added" | "removed" | "modified" | "unchanged";

export interface SnapshotDiffLine {
  kind: DiffLineKind;
  before?: string;
  after?: string;
}

export interface SnapshotDiff {
  addedCount: number;
  removedCount: number;
  modifiedCount: number;
  unchangedCount: number;
  lines: SnapshotDiffLine[];
}
