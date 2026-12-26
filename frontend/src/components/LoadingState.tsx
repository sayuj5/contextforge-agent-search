import { Loader2 } from "lucide-react";

interface LoadingStateProps {
  label: string;
  lines?: number;
}

export function LoadingState({ label, lines = 3 }: LoadingStateProps) {
  return (
    <div role="status" aria-live="polite" style={{ padding: "0.75rem 0.25rem" }}>
      <div
        style={{
          display: "flex",
          alignItems: "center",
          gap: "0.55rem",
          color: "var(--text-secondary)",
          marginBottom: "0.75rem",
          fontSize: "0.86rem",
          fontWeight: 500,
        }}
      >
        <Loader2 size={16} className="spin" aria-hidden="true" />
        <span>{label}</span>
      </div>
      <div className="skeleton-stack" aria-hidden="true">
        {Array.from({ length: lines }).map((_, idx) => (
          <div
            key={idx}
            className="skeleton-line"
            style={{ width: idx === lines - 1 ? "68%" : "100%" }}
          />
        ))}
      </div>
    </div>
  );
}
