import { RefreshCw } from "lucide-react";

export type HealthStatus = "connecting" | "online" | "offline" | "error";

interface HealthIndicatorProps {
  status: HealthStatus;
  contract?: string;
  onRetry?: () => void;
}

export function HealthIndicator({ status, contract, onRetry }: HealthIndicatorProps) {
  const label =
    status === "online"
      ? `Backend online${contract ? ` (${contract})` : ""}`
      : status === "offline"
        ? "Backend offline"
        : status === "error"
          ? "Backend error"
          : "Connecting...";

  const cls = `health-pill health-${status}`;

  return (
    <div className="health-group">
      <span className={cls} role="status" aria-live="polite">
        <span className="health-dot" aria-hidden="true" />
        <span>{label}</span>
      </span>
      {(status === "offline" || status === "error") && onRetry ? (
        <button
          type="button"
          className="btn btn-sm btn-ghost"
          onClick={onRetry}
          aria-label="Retry backend health check"
        >
          <RefreshCw size={13} aria-hidden="true" />
          Retry
        </button>
      ) : null}
    </div>
  );
}
