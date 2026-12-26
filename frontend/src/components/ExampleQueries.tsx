export interface ExampleQuery {
  label: string;
  query: string;
  role: string;
}

const EXAMPLES: ExampleQuery[] = [
  { label: "Workers limits", query: "Cloudflare Workers limits", role: "engineering" },
  { label: "PEP 8 indentation", query: "PEP 8 indentation", role: "developer" },
  { label: "Lambda pricing", query: "AWS Lambda pricing", role: "finance" },
  { label: "OWASP SSRF (security)", query: "OWASP SSRF prevention", role: "security" },
  { label: "Sydney Opera House", query: "Sydney Opera House architect", role: "researcher" },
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
          title={ex.query + " · " + ex.role}
          onClick={() => onSelect(ex)}
        >
          {ex.label}
        </button>
      ))}
    </div>
  );
}
