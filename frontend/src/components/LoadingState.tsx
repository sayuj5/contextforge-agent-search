import { Loader2 } from "lucide-react";

interface LoadingStateProps {
  label: string;
}

export function LoadingState({ label }: LoadingStateProps) {
  return (
    <div
      role="status"
      aria-live="polite"
      style={{
        display: "flex",
        alignItems: "center",
        gap: "0.6rem",
        padding: "1.25rem 0.5rem",
        color: "var(--text-secondary)",
      }}
    >
      <Loader2 size={18} aria-hidden="true" />
      <span>{label}</span>
    </div>
  );
}
