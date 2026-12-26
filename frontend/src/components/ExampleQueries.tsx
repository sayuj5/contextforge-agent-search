export interface ExampleQuery {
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
    <div className="chip-row" aria-label="Example queries">
      <span className="chip-label">Examples:</span>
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
