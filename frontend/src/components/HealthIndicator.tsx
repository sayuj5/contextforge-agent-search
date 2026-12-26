import { Activity } from "lucide-react";

export type HealthStatus = "checking" | "online" | "offline";

interface HealthIndicatorProps {
  status: HealthStatus;
  contract?: string;
}

export function HealthIndicator({ status, contract }: HealthIndicatorProps) {
  const label =
    status === "online"
      ? `Backend online${contract ? ` (${contract})` : ""}`
      : status === "offline"
        ? "Backend offline"
        : "Checking backend...";

  const cls =
    status === "online"
      ? "health-pill health-online"
      : status === "offline"
        ? "health-pill health-offline"
        : "health-pill health-checking";

  return (
    <span className={cls} role="status" aria-live="polite">
      <Activity size={14} aria-hidden="true" />
      <span>{label}</span>
    </span>
  );
}
