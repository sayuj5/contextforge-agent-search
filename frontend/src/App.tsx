import { useEffect, useState } from "react";
import { checkHealth } from "./api/client";
import { AppShell } from "./components/AppShell";
import type { HealthStatus } from "./components/HealthIndicator";
import { SearchWorkspace } from "./components/SearchWorkspace";

export function App() {
  const [healthStatus, setHealthStatus] = useState<HealthStatus>("checking");
  const [healthContract, setHealthContract] = useState<string | undefined>(undefined);

  useEffect(() => {
    const controller = new AbortController();
    checkHealth(controller.signal)
      .then((res) => {
        setHealthStatus(res.status === "ok" ? "online" : "offline");
        setHealthContract(res.contract);
      })
      .catch((err) => {
        if (err instanceof DOMException && err.name === "AbortError") {
          return;
        }
        setHealthStatus("offline");
        setHealthContract(undefined);
      });

    return () => controller.abort();
  }, []);

  return (
    <AppShell healthStatus={healthStatus} healthContract={healthContract}>
      <SearchWorkspace />
    </AppShell>
  );
}

export default App;
