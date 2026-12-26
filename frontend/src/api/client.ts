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

export function checkHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return requestJson<HealthResponse>("/health", {
    method: "GET",
    timeoutMs: 5_000,
    signal,
  });
}

export function findSources(payload: FindRequest, signal?: AbortSignal): Promise<FindResponse> {
  return requestJson<FindResponse>("/find", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export function inspectSource(
  payload: InspectRequest,
  signal?: AbortSignal,
): Promise<InspectResponse> {
  return requestJson<InspectResponse>("/inspect", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}

export function openEvidenceSlice(
  payload: OpenRequest,
  signal?: AbortSignal,
): Promise<OpenResponse> {
  return requestJson<OpenResponse>("/open", {
    method: "POST",
    body: JSON.stringify(payload),
    signal,
  });
}
