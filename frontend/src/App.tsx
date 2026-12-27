import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { checkHealth } from "./api/client";
import { AppShell, type AppView } from "./components/AppShell";
import type { HealthStatus } from "./components/HealthIndicator";
import { SearchWorkspace } from "./components/SearchWorkspace";
import { EvidenceLab, type LabWorkspaceContext } from "./features/evidence-lab";
import type {
  OpenResponse,
  OutlineItem,
  SearchResultItem,
  WarningOut,
} from "./types/api";

export function App() {
  const [healthStatus, setHealthStatus] = useState<HealthStatus>("connecting");
  const [healthContract, setHealthContract] = useState<string | undefined>(undefined);
  const [activeView, setActiveView] = useState<AppView>("search");
  const [labContext, setLabContext] = useState<LabWorkspaceContext>({
    query: "",
    results: [],
    inspectedByUrl: {},
    openedByKey: {},
  });
  const abortRef = useRef<AbortController | null>(null);

  const runHealthCheck = useCallback(() => {
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;
    setHealthStatus("connecting");

    checkHealth(controller.signal)
      .then((res) => {
        if (controller.signal.aborted) {
          return;
        }
        if (res.status === "ok") {
          setHealthStatus("online");
          setHealthContract(res.contract);
        } else {
          setHealthStatus("error");
          setHealthContract(res.contract);
        }
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setHealthStatus("offline");
        setHealthContract(undefined);
      });
  }, []);

  useEffect(() => {
    runHealthCheck();
    return () => abortRef.current?.abort();
  }, [runHealthCheck]);

  const handleSearchCaptured = useCallback(
    (query: string, results: SearchResultItem[]) => {
      setLabContext((prev) => ({
        ...prev,
        query,
        results,
      }));
    },
    [],
  );

  const handleSourceInspected = useCallback(
    (result: SearchResultItem, outline: OutlineItem[], warnings: WarningOut[]) => {
      setLabContext((prev) => ({
        ...prev,
        inspectedByUrl: {
          ...prev.inspectedByUrl,
          [result.url]: { result, outline, warnings },
        },
      }));
    },
    [],
  );

  const handleSliceOpened = useCallback((url: string, slice: OpenResponse) => {
    setLabContext((prev) => ({
      ...prev,
      openedByKey: {
        ...prev.openedByKey,
        [`${url}|${slice.slice_id}`]: slice,
      },
    }));
  }, []);

  const totalLabSlices = useMemo(
    () =>
      Object.values(labContext.inspectedByUrl).reduce(
        (sum, rec) => sum + rec.outline.length,
        0,
      ),
    [labContext.inspectedByUrl],
  );

  return (
    <AppShell
      healthStatus={healthStatus}
      healthContract={healthContract}
      onRetryHealth={runHealthCheck}
      activeView={activeView}
      onViewChange={setActiveView}
      labSliceCount={totalLabSlices}
    >
      <div hidden={activeView !== "search"}>
        <SearchWorkspace
          onSearchCaptured={handleSearchCaptured}
          onSourceInspected={handleSourceInspected}
          onSliceOpened={handleSliceOpened}
        />
      </div>
      {activeView === "lab" ? (
        <EvidenceLab context={labContext} onSliceOpened={handleSliceOpened} />
      ) : null}
    </AppShell>
  );
}

export default App;
