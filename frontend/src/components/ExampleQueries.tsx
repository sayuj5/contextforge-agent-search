interface ExampleQuery {
  label: string;
  query: string;
  role: string;
}

const EXAMPLES: ExampleQuery[] = [
  { label: "FastAPI docs (developer)", query: "FastAPI documentation", role: "developer" },
  { label: "OWASP SSRF (security)", query: "OWASP SSRF prevention", role: "security" },
  { label: "Python 3.12 release (engineer)", query: "Python 3.12 release notes", role: "engineer" },
];

interface ExampleQueriesProps {
  onSelect: (example: ExampleQuery) => void;
}

export function ExampleQueries({ onSelect }: ExampleQueriesProps) {
  return (
    <div className="example-chips" aria-label="Example queries">
      <span style={{ fontSize: "0.8rem", color: "var(--text-muted)", fontWeight: 600 }}>
        Examples:
      </span>
      {EXAMPLES.map((ex) => (
        <button
          key={ex.label}
          type="button"
          className="chip"
          onClick={() => onSelect(ex)}
        >
          {ex.label}
        </button>
      ))}
    </div>
  );
}
