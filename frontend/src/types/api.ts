export const CONTRACT_VERSION = "agent-search/1" as const;

export type WarningCode =
  | "login_required"
  | "not_found"
  | "outdated"
  | "injection"
  | "partial"
  | "other";

export type SliceKind = "section" | "table" | "chart";

export type ErrorCode = "unsupported" | "blocked" | "not_found" | "internal";

export interface HealthResponse {
  status: string;
  contract: string;
}

export interface FreshnessInput {
  max_age_days: number;
}

export interface SourceInput {
  search_url: string;
}

export interface AccountInput {
  username?: string;
  password?: string;
  login_url?: string;
  cookie?: string;
}

export interface FindRequest {
  contract: typeof CONTRACT_VERSION;
  query: string;
  role: string | null;
  freshness: FreshnessInput | null;
  source?: SourceInput | null;
  account?: AccountInput | null;
}

export interface SearchResultItem {
  url: string;
  title: string;
  date: string | null;
  trust: number;
  why: string;
}

export interface FindResponse {
  results: SearchResultItem[];
}

export interface InspectRequest {
  contract: typeof CONTRACT_VERSION;
  url: string;
  query: string;
  account?: AccountInput | null;
}

export interface OutlineItem {
  slice_id: string;
  kind: SliceKind;
  title: string;
  tokens: number;
}

export interface WarningOut {
  code: WarningCode;
  detail: string;
}

export interface InspectResponse {
  outline: OutlineItem[];
  warnings: WarningOut[];
}

export interface OpenRequest {
  contract: typeof CONTRACT_VERSION;
  url: string;
  slice_id: string;
  account?: AccountInput | null;
}

export interface OpenResponse {
  slice_id: string;
  kind: SliceKind;
  content: string;
  date: string | null;
  warnings: WarningOut[];
}

export interface ErrorResponse {
  error: {
    code: ErrorCode;
    message: string;
  };
}
