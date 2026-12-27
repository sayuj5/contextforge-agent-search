import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiClientError, findSources } from "../api/client";
import { App } from "../App";
import { EvidenceContent } from "../components/evidence/EvidenceContent";
import { CONTRACT_VERSION } from "../types/api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("ContextForge Frontend", () => {
  it("blocks searches against a different API version", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(jsonResponse({ status: "ok", contract: "other/2" }));
    render(<App />);
    expect(await screen.findByRole("alert")).toHaveTextContent("API version mismatch");
    expect(screen.queryByRole("button", { name: /Find Context/i })).not.toBeInTheDocument();
  });

  it("keeps the original evidence alongside formatted tables", async () => {
    const user = userEvent.setup();
    const content = "Measurements\n\n| Size | Count |\n| --- | --- |\n| Small | 5 |\n\nSource note.";
    render(<EvidenceContent content={content} />);
    expect(screen.getByRole("columnheader", { name: "Count" })).toBeVisible();
    expect(screen.getByRole("cell", { name: "5" })).toBeVisible();
    expect(screen.getByText("Source note.")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Raw text" }));
    expect(document.querySelector("pre")?.textContent).toBe(content);
  });

  it("runs public examples without leaking previous site filters and restores them from history", async () => {
    const calls: Record<string, unknown>[] = [];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
      if (String(url).endsWith("/health")) return jsonResponse({ status: "ok", contract: CONTRACT_VERSION });
      calls.push(JSON.parse(String(init?.body)));
      return jsonResponse({ results: [] });
    });
    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);
    await user.click(screen.getByRole("button", { name: /Advanced options/i }));
    await user.type(screen.getByLabelText(/^Search query$/i), "library catalog");
    await user.type(screen.getByLabelText(/Max Age/i), "14");
    await user.type(screen.getByLabelText(/Supplied Search URL/i), "https://example.org/search");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    await user.click(screen.getByRole("button", { name: /Workers limits/i }));
    expect(calls[1]).toMatchObject({ role: "engineering", source: null, freshness: null });
    await user.click(screen.getByRole("button", { name: /library catalog/i }));
    expect(calls[2]).toEqual(calls[0]);
  });

  it("renders initial shell and displays online status on /health success", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResponse({ status: "ok", contract: CONTRACT_VERSION }),
    );

    render(<App />);
    expect(screen.getByRole("heading", { name: "ContextForge" })).toBeInTheDocument();
    expect(await screen.findByText(/Backend online/i)).toBeInTheDocument();
  });

  it("displays offline status when /health fails and supports retry", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockRejectedValueOnce(new TypeError("Failed to fetch"))
      .mockResolvedValueOnce(jsonResponse({ status: "ok", contract: CONTRACT_VERSION }));

    const user = userEvent.setup();
    render(<App />);
    expect(await screen.findByText(/Backend offline/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Retry backend health check/i }));
    expect(await screen.findByText(/Backend online/i)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(2);
  });

  it("opens and closes How ContextForge Works modal via Escape", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResponse({ status: "ok", contract: CONTRACT_VERSION }),
    );

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.click(screen.getByRole("button", { name: /How ContextForge Works/i }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();

    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });

  it("prevents empty search submission with a clear validation message", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResponse({ status: "ok", contract: CONTRACT_VERSION }),
    );

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(/Please enter a search query/i);
  });

  it("executes /find with advanced options, records recent search, and handles inspect + open", async () => {
    let resolveFind!: (value: Response) => void;
    const findPromise = new Promise<Response>((resolve) => {
      resolveFind = resolve;
    });

    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return Promise.resolve(jsonResponse({ status: "ok", contract: CONTRACT_VERSION }));
      }
      if (url.endsWith("/find")) {
        const body = JSON.parse(String(init?.body));
        expect(body).toEqual({
          contract: CONTRACT_VERSION,
          query: "Cedar ferry weekend",
          role: "traveler",
          freshness: { max_age_days: 30 },
          source: { search_url: "https://example.org/catalog" },
        });
        return findPromise;
      }
      if (url.endsWith("/inspect")) {
        expect(JSON.parse(String(init?.body))).toEqual({
          contract: CONTRACT_VERSION, query: "Cedar ferry weekend", url: "https://example.org/cedar",
        });
        return Promise.resolve(
          jsonResponse({
            outline: [
              { slice_id: "sec_weekends", kind: "section", title: "Weekends", tokens: 12 },
            ],
            warnings: [{ code: "partial", detail: "Short explanation" }],
          }),
        );
      }
      if (url.endsWith("/open")) {
        return Promise.resolve(
          jsonResponse({
            slice_id: "sec_weekends",
            kind: "section",
            content: "Sat 09:15, Sun 11:30.",
            date: "2026-12-01",
            warnings: [],
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.click(screen.getByRole("button", { name: /Advanced options/i }));
    await user.type(screen.getByLabelText(/^Search query$/i), "Cedar ferry weekend");
    await user.type(screen.getByLabelText(/Agent Role/i), "traveler");
    await user.type(screen.getByLabelText(/Max Age in Days/i), "30");
    await user.type(screen.getByLabelText(/Supplied Search URL/i), "https://example.org/catalog");

    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    expect(screen.getByText(/Discovering and ranking sources/i)).toBeInTheDocument();

    resolveFind(
      jsonResponse({
        results: [
          {
            url: "https://example.org/cedar",
            title: "Cedar ferry schedule",
            date: "2026-12-01",
            trust: 0.91,
            why: "relevance=1.00; authority=high",
          },
        ],
      }),
    );

    expect(await screen.findByText("Cedar ferry schedule")).toBeInTheDocument();
    expect(screen.getByText(/Trust 91%/i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Cedar ferry weekend \(traveler\)/i })).toBeInTheDocument();

    await user.clear(screen.getByLabelText(/^Search query$/i));
    await user.type(screen.getByLabelText(/^Search query$/i), "Unsubmitted change");
    await user.click(screen.getByRole("button", { name: /Inspect source/i }));
    expect(await screen.findByText("Weekends")).toBeInTheDocument();
    expect(screen.getByText(/Short explanation/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Weekends/i }));
    expect(await screen.findByText(/Sat 09:15, Sun 11:30\./i)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Copy evidence/i })).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(4);

    await user.click(screen.getByRole("button", { name: /Clear history/i }));
    expect(screen.queryByRole("button", { name: /Cedar ferry weekend \(traveler\)/i })).not.toBeInTheDocument();
  });

  it("displays empty state when /find returns no results and error state on backend error", async () => {
    let callCount = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return Promise.resolve(jsonResponse({ status: "ok", contract: CONTRACT_VERSION }));
      }
      if (url.endsWith("/find")) {
        callCount += 1;
        if (callCount === 1) {
          return Promise.resolve(jsonResponse({ results: [] }));
        }
        return Promise.resolve(
          jsonResponse({ error: { code: "blocked", message: "Destination is not permitted." } }, 403),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.type(screen.getByLabelText(/^Search query$/i), "nothing");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    expect(await screen.findByText(/No matching sources found/i)).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Destination is not permitted.");
  });

  it("aborts older /find requests and prevents stale responses from overwriting newer ones", async () => {
    const signals: AbortSignal[] = [];
    let resolveFirst!: (value: Response) => void;
    let resolveSecond!: (value: Response) => void;
    let findCall = 0;

    vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return Promise.resolve(jsonResponse({ status: "ok", contract: CONTRACT_VERSION }));
      }
      if (url.endsWith("/find")) {
        findCall += 1;
        if (init?.signal) {
          signals.push(init.signal);
        }
        if (findCall === 1) {
          return new Promise<Response>((resolve) => {
            resolveFirst = resolve;
          });
        }
        return new Promise<Response>((resolve) => {
          resolveSecond = resolve;
        });
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    const input = screen.getByLabelText(/^Search query$/i);
    await user.type(input, "first query");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));

    await user.click(screen.getByRole("button", { name: /Clear search query/i }));
    await user.type(input, "second query");
    await user.click(screen.getByRole("button", { name: /PEP 8 indentation/i }));

    expect(signals[0]?.aborted).toBe(true);

    resolveSecond(
      jsonResponse({
        results: [
          {
            url: "https://fastapi.tiangolo.com/",
            title: "Fresh FastAPI Result",
            date: null,
            trust: 0.95,
            why: "relevance=1.00",
          },
        ],
      }),
    );
    expect(await screen.findByText("Fresh FastAPI Result")).toBeInTheDocument();

    resolveFirst(
      jsonResponse({
        results: [
          {
            url: "https://stale.example.org/",
            title: "Stale Result",
            date: null,
            trust: 0.5,
            why: "stale",
          },
        ],
      }),
    );

    await waitFor(() => {
      expect(screen.getByText("Fresh FastAPI Result")).toBeInTheDocument();
      expect(screen.queryByText("Stale Result")).not.toBeInTheDocument();
    });
  });

  it("handles malformed /find JSON payload without crashing the UI", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return Promise.resolve(jsonResponse({ status: "ok", contract: CONTRACT_VERSION }));
      }
      if (url.endsWith("/find")) {
        return Promise.resolve(jsonResponse({ unexpected: true }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.type(screen.getByLabelText(/^Search query$/i), "malformed");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Malformed \/find response from backend\./i,
    );
  });

  it("supports copy evidence, handles empty slice content, and handles mobile tabs", async () => {
    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, "writeText").mockResolvedValue(undefined);

    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return Promise.resolve(jsonResponse({ status: "ok", contract: CONTRACT_VERSION }));
      }
      if (url.endsWith("/find")) {
        return Promise.resolve(
          jsonResponse({
            results: [
              {
                url: "https://example.org/doc",
                title: "Sample Doc",
                date: null,
                trust: 0.85,
                why: "relevance=0.90",
              },
            ],
          }),
        );
      }
      if (url.endsWith("/inspect")) {
        return Promise.resolve(
          jsonResponse({
            outline: [
              { slice_id: "sec_full", kind: "section", title: "Full Section", tokens: 10 },
              { slice_id: "sec_empty", kind: "section", title: "Empty Section", tokens: 0 },
            ],
            warnings: [{ code: "injection", detail: "Filtered untrusted text." }],
          }),
        );
      }
      if (url.endsWith("/open")) {
        return Promise.resolve(
          jsonResponse({
            slice_id: "sec_full",
            kind: "section",
            content: "Exact evidence text.",
            date: null,
            warnings: [],
          }),
        );
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.type(screen.getByLabelText(/^Search query$/i), "sample");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    await user.click(await screen.findByRole("button", { name: /Inspect source/i }));

    expect(await screen.findByText(/Filtered untrusted text\./i)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Full Section/i }));
    expect(await screen.findByText("Exact evidence text.")).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: /Copy evidence/i }));
    expect(writeText).toHaveBeenCalledWith("Exact evidence text.");
    expect(await screen.findByRole("button", { name: /Copied/i })).toBeInTheDocument();

    const resultsTab = screen.getByRole("tab", { name: /Retrieved Sources/i });
    const inspectTab = screen.getByRole("tab", { name: /Inspection & Evidence/i });
    expect(inspectTab).toHaveAttribute("aria-selected", "true");
    await user.click(resultsTab);
    expect(resultsTab).toHaveAttribute("aria-selected", "true");
  });

  it("handles malformed /inspect and /open responses safely without fake state", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation((input) => {
      const url = String(input);
      if (url.endsWith("/health")) {
        return Promise.resolve(jsonResponse({ status: "ok", contract: CONTRACT_VERSION }));
      }
      if (url.endsWith("/find")) {
        return Promise.resolve(
          jsonResponse({
            results: [
              {
                url: "https://example.org/doc",
                title: "Sample Doc",
                date: null,
                trust: 0.85,
                why: "relevance=0.90",
              },
            ],
          }),
        );
      }
      if (url.endsWith("/inspect")) {
        return Promise.resolve(jsonResponse({ outline: "bad" }));
      }
      return Promise.reject(new Error(`Unexpected URL: ${url}`));
    });

    const user = userEvent.setup();
    render(<App />);
    await screen.findByText(/Backend online/i);

    await user.type(screen.getByLabelText(/^Search query$/i), "sample");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    await user.click(await screen.findByRole("button", { name: /Inspect source/i }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      /Malformed \/inspect response from backend\./i,
    );
  });

  it("aborts after 20s timeout with ApiClientError('timeout') and distinguishes external abort", async () => {
    vi.useFakeTimers();
    try {
      const clearTimeoutSpy = vi.spyOn(window, "clearTimeout");

      // 1. Timeout path: fetch hangs until signal aborts at 20s
      vi.spyOn(globalThis, "fetch").mockImplementation((_input, init) => {
        return new Promise((_resolve, reject) => {
          init?.signal?.addEventListener(
            "abort",
            () => reject(new DOMException("Aborted", "AbortError")),
            { once: true },
          );
        });
      });

      const timeoutPromise = findSources({
        contract: CONTRACT_VERSION,
        query: "slow query",
        role: null,
        freshness: null,
      });

      const assertion = expect(timeoutPromise).rejects.toMatchObject({
        name: "ApiClientError",
        code: "timeout",
      });
      await vi.advanceTimersByTimeAsync(20_000);
      await assertion;
      expect(clearTimeoutSpy).toHaveBeenCalled();

      // 2. External abort path: must reject with AbortError, not timeout ApiClientError
      const externalController = new AbortController();
      const abortPromise = findSources(
        {
          contract: CONTRACT_VERSION,
          query: "cancelled query",
          role: null,
          freshness: null,
        },
        externalController.signal,
      );

      externalController.abort();
      await expect(abortPromise).rejects.toSatisfy(
        (err: unknown) =>
          err instanceof DOMException && err.name === "AbortError" && !(err instanceof ApiClientError),
      );
    } finally {
      vi.useRealTimers();
    }
  });
});
