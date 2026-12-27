import type {
  EvaluatedEvidenceItem,
  InformationRequirement,
  LabEvidenceItem,
  MatchConfidence,
  RequirementMatch,
  StructuralSignals,
} from "./types";

const STOPWORDS = new Set([
  "the",
  "and",
  "for",
  "with",
  "from",
  "that",
  "this",
  "were",
  "was",
  "are",
  "what",
  "when",
  "which",
  "into",
  "have",
  "has",
  "had",
  "not",
  "all",
  "its",
  "our",
  "their",
  "latest",
  "figure",
  "figures",
]);

const UNIT_OR_CURRENCY_RE =
  /(\$|€|£|¥|\b(?:usd|eur|gbp|inr|million|billion|thousand|percent|%|ms|sec|seconds|minutes|hours|bytes|kib|mib|gb|km|kg)\b)/i;
const NUMBER_RE = /\b\d+(?:[.,]\d+)?\b/;
const DATE_OR_PERIOD_RE =
  /(\b\d{4}-\d{2}-\d{2}\b|\b(?:19|20)\d{2}\b|\b(?:q[1-4]|fy\d{2,4}|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\b)/i;
const CAVEAT_RE =
  /\b(except|unless|however|caveat|note|disclaimer|excluding|subject to|limitation|warning|only if)\b/i;
const TABLE_HEADER_RE = /(?:^|\n)\s*(?:Table:|(?:\|[^|\n]+)+\|\s*\n\s*\|(?:\s*:?-{3,}:?\s*\|)+)/m;

export function extractDomain(rawUrl: string): string {
  try {
    return new URL(rawUrl).hostname;
  } catch {
    return rawUrl;
  }
}

export function estimateTokensApprox(text: string): number {
  const trimmed = text.trim();
  if (!trimmed) {
    return 0;
  }
  const words = trimmed.split(/\s+/).length;
  return Math.max(1, Math.ceil(words * 1.3));
}

export function tokenizeTerms(text: string): string[] {
  const matches = text.toLowerCase().match(/[a-z0-9]+(?:[._-][a-z0-9]+)*/g) ?? [];
  return matches.filter((t) => t.length >= 2 && !STOPWORDS.has(t));
}

export function analyzeStructuralSignals(item: LabEvidenceItem): StructuralSignals {
  const body = item.content ?? "";
  const combined = `${item.title}\n${body}`;
  return {
    hasTableHeaders: item.kind === "table" && (TABLE_HEADER_RE.test(body) || /\|/.test(body)),
    hasUnitsOrCurrency: UNIT_OR_CURRENCY_RE.test(combined),
    hasDateOrPeriod: Boolean(item.date) || DATE_OR_PERIOD_RE.test(combined),
    hasCaveatsOrExceptions: CAVEAT_RE.test(body),
  };
}

export function evaluateRequirementMatch(
  requirement: InformationRequirement,
  item: LabEvidenceItem,
  signals: StructuralSignals,
): RequirementMatch {
  const reqTerms = Array.from(new Set(tokenizeTerms(requirement.label)));
  if (reqTerms.length === 0) {
    return {
      requirementId: requirement.id,
      requirementLabel: requirement.label,
      confidence: "unmatched",
      matchedTerms: [],
      reason: "Requirement has no searchable terms.",
    };
  }

  const text = `${item.title}\n${item.content ?? ""}`.toLowerCase();
  const matchedTerms = reqTerms.filter((term) => text.includes(term));

  if (matchedTerms.length === 0) {
    return {
      requirementId: requirement.id,
      requirementLabel: requirement.label,
      confidence: "unmatched",
      matchedTerms: [],
      reason: "No requirement terms found in title or available content.",
    };
  }

  const ratio = matchedTerms.length / reqTerms.length;
  const hasNumericClaim = NUMBER_RE.test(item.content ?? "");
  const numericWithoutContext =
    hasNumericClaim && !signals.hasUnitsOrCurrency && !signals.hasDateOrPeriod;

  let confidence: MatchConfidence;
  let reason: string;

  if (!item.fromOpenedSlice || item.content === null) {
    confidence = "uncertain";
    reason = "Potential match — title only (slice not opened yet; needs verification).";
  } else if (numericWithoutContext) {
    confidence = "uncertain";
    reason =
      "Potential match — contains numeric values without explicit units or reporting period.";
  } else if (ratio >= 0.6) {
    confidence = "confirmed";
    reason = `Matched ${matchedTerms.length}/${reqTerms.length} terms in opened content.`;
  } else {
    confidence = "uncertain";
    reason = `Potential match — partial term overlap (${matchedTerms.length}/${reqTerms.length}); needs verification.`;
  }

  return {
    requirementId: requirement.id,
    requirementLabel: requirement.label,
    confidence,
    matchedTerms,
    reason,
  };
}

export function evaluateEvidenceItem(
  item: LabEvidenceItem,
  requirements: InformationRequirement[],
): EvaluatedEvidenceItem {
  const signals = analyzeStructuralSignals(item);
  const matches = requirements.map((req) => evaluateRequirementMatch(req, item, signals));

  let relevanceScore = 0;
  for (const m of matches) {
    if (m.confidence === "confirmed") {
      relevanceScore += 10;
    } else if (m.confidence === "uncertain") {
      relevanceScore += 4;
    }
  }
  if (item.fromOpenedSlice && item.content) {
    relevanceScore += 3;
  }
  if (signals.hasTableHeaders) {
    relevanceScore += 2;
  }
  if (signals.hasUnitsOrCurrency) {
    relevanceScore += 1.5;
  }
  if (signals.hasDateOrPeriod) {
    relevanceScore += 1.5;
  }
  if (signals.hasCaveatsOrExceptions) {
    relevanceScore += 1;
  }

  return {
    item,
    matches,
    signals,
    relevanceScore,
  };
}
