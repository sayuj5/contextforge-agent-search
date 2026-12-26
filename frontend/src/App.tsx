import { useCallback, useEffect, useRef, useState } from "react";
import { checkHealth } from "./api/client";
import { AppShell } from "./components/AppShell";
import type { HealthStatus } from "./components/HealthIndicator";
import { SearchWorkspace } from "./components/SearchWorkspace";

export function App() {
  const [healthStatus, setHealthStatus] = useState<HealthStatus>("connecting");
  const [healthContract, setHealthContract] = useState<string | undefined>(undefined);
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

  return (
    <AppShell
      healthStatus={healthStatus}
      healthContract={healthContract}
      onRetryHealth={runHealthCheck}
    >
      <SearchWorkspace />
    </AppShell>
  );
}

export default App;
