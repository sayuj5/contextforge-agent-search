import type {
  ErrorCode,
  ErrorResponse,
  FindRequest,
  FindResponse,
  HealthResponse,
  InspectRequest,
  InspectResponse,
  OpenRequest,
  OpenResponse,
} from "../types/api";

const DEFAULT_TIMEOUT_MS = 20_000;

export function getApiBaseUrl(): string {
  const configured = import.meta.env.VITE_API_BASE_URL as string | undefined;
  return (configured && configured.trim() ? configured.trim() : "/api").replace(/\/+$/, "");
}

export class ApiClientError extends Error {
  readonly code: ErrorCode | "network" | "timeout" | "http";
  readonly status?: number;

  constructor(
    message: string,
    code: ErrorCode | "network" | "timeout" | "http",
    status?: number,
  ) {
    super(message);
    this.name = "ApiClientError";
    this.code = code;
    this.status = status;
  }
}

async function requestJson<T>(
  path: string,
  init: RequestInit & { timeoutMs?: number; signal?: AbortSignal },
): Promise<T> {
  const baseUrl = getApiBaseUrl();
  const timeoutMs = init.timeoutMs ?? DEFAULT_TIMEOUT_MS;
  const controller = new AbortController();

  const onExternalAbort = () => controller.abort();
  if (init.signal) {
    if (init.signal.aborted) {
      controller.abort();
    } else {
      init.signal.addEventListener("abort", onExternalAbort, { once: true });
    }
  }

  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);

  try {
    const response = await fetch(`${baseUrl}${path}`, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        ...(init.headers ?? {}),
      },
      signal: controller.signal,
    });

    if (!response.ok) {
      let parsedError: ErrorResponse | null = null;
      try {
        parsedError = (await response.json()) as ErrorResponse;
      } catch {
        parsedError = null;
      }

      if (parsedError && parsedError.error && typeof parsedError.error.message === "string") {
        throw new ApiClientError(
          parsedError.error.message,
          parsedError.error.code ?? "http",
          response.status,
        );
      }
      throw new ApiClientError(
        `Request failed with status ${response.status}.`,
        "http",
        response.status,
      );
    }

    return (await response.json()) as T;
  } catch (err) {
    if (err instanceof ApiClientError) {
      throw err;
    }
    if (err instanceof DOMException && err.name === "AbortError") {
      if (timedOut) {
        throw new ApiClientError("The request timed out. Please try again.", "timeout");
      }
      throw err;
    }
    throw new ApiClientError(
      "Unable to reach the ContextForge backend. Check that the server is running.",
      "network",
    );
  } finally {
    window.clearTimeout(timer);
    if (init.signal) {
      init.signal.removeEventListener("abort", onExternalAbort);
    }
  }
}

export async function checkHealth(signal?: AbortSignal): Promise<HealthResponse> {
  const data = await requestJson<HealthResponse>("/health", {
    method: "GET",
    timeoutMs: 5_000,
    signal,
  });
  if (!data || typeof data.status !== "string" || !data.contract || typeof data.contract !== "string") {
    throw new ApiClientError("Malformed /health response from backend.", "http");
  }
  return data;
}

export async function findSources(payload: FindRequest, signal?: AbortSignal): Promise<FindResponse> {
  const data = await requestJson<FindResponse>("/find", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
  if (
    !data ||
    !Array.isArray(data.results) ||
    data.results.some((r) => !r || typeof r.url !== "string" || !/^https?:\/\//i.test(r.url) ||
      typeof r.title !== "string" || !Number.isFinite(r.trust) ||
      r.trust < 0 || r.trust > 1 || typeof r.why !== "string" ||
      (r.date !== null && typeof r.date !== "string"))
  ) {
    throw new ApiClientError("Malformed /find response from backend.", "http");
  }
  return data;
}

function validWarnings(items: InspectResponse["warnings"]) {
  return Array.isArray(items) && items.every((w) =>
    w && typeof w.code === "string" && typeof w.detail === "string");
}

export async function inspectSource(
  payload: InspectRequest,
  signal?: AbortSignal,
): Promise<InspectResponse> {
  const data = await requestJson<InspectResponse>("/inspect", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
  if (
    !data ||
    !Array.isArray(data.outline) ||
    !validWarnings(data.warnings) ||
    data.outline.some((o) => !o || typeof o.slice_id !== "string" || typeof o.title !== "string" ||
      !["section", "table", "chart"].includes(o.kind) || !Number.isInteger(o.tokens) || o.tokens < 0)
  ) {
    throw new ApiClientError("Malformed /inspect response from backend.", "http");
  }
  return data;
}

export async function openEvidenceSlice(
  payload: OpenRequest,
  signal?: AbortSignal,
): Promise<OpenResponse> {
  const data = await requestJson<OpenResponse>("/open", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
  if (
    !data ||
    typeof data.slice_id !== "string" ||
    typeof data.content !== "string" ||
    !validWarnings(data.warnings) || (data.date !== null && typeof data.date !== "string")
  ) {
    throw new ApiClientError("Malformed /open response from backend.", "http");
  }
  return data;
}
