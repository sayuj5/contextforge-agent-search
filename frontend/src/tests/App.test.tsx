import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { CONTRACT_VERSION } from "../types/api";

function jsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

describe("ContextForge Frontend", () => {
  it("renders initial shell and displays online status on /health success", async () => {
    vi.spyOn(globalThis, "fetch").mockResolvedValueOnce(
      jsonResponse({ status: "ok", contract: CONTRACT_VERSION }),
    );

    render(<App />);
    expect(screen.getByRole("heading", { name: "ContextForge" })).toBeInTheDocument();
    expect(await screen.findByText(/Backend online/i)).toBeInTheDocument();
  });

  it("displays offline status when /health fails", async () => {
    vi.spyOn(globalThis, "fetch").mockRejectedValueOnce(new TypeError("Failed to fetch"));

    render(<App />);
    expect(await screen.findByText(/Backend offline/i)).toBeInTheDocument();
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

  it("executes /find with optional parameters, shows loading state, and handles inspect + open", async () => {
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

    await user.type(screen.getByLabelText(/Search query/i), "Cedar ferry weekend");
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

    // Select result -> /inspect
    await user.click(screen.getByRole("button", { name: /Inspect source/i }));
    expect(await screen.findByText("Weekends")).toBeInTheDocument();
    expect(screen.getByText(/Short explanation/i)).toBeInTheDocument();

    // Select slice -> /open
    await user.click(screen.getByRole("button", { name: /Weekends/i }));
    expect(await screen.findByText(/Sat 09:15, Sun 11:30\./i)).toBeInTheDocument();
    expect(fetchMock).toHaveBeenCalledTimes(4);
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

    await user.type(screen.getByLabelText(/Search query/i), "nothing");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));
    expect(await screen.findByText(/No matching sources were found/i)).toBeInTheDocument();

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

    const input = screen.getByLabelText(/Search query/i);
    await user.type(input, "first query");
    await user.click(screen.getByRole("button", { name: /Find Context/i }));

    await user.clear(input);
    await user.type(input, "second query");
    // Click example chip to trigger a second search while the first is in flight
    await user.click(screen.getByRole("button", { name: /FastAPI docs/i }));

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

    // Even if first resolves late, it must not overwrite the newer result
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
});
