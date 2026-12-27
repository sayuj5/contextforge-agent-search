import { ExternalLink, FileSearch } from "lucide-react";
import type { ResultListProps } from "./types";

function extractHostname(rawUrl: string): string {
  try {
    return new URL(rawUrl).hostname;
  } catch {
    return rawUrl;
  }
}

export function ResultList({
  results,
  selectedUrl,
  onSelectResult,
  isInspecting = false,
}: ResultListProps) {
  return (
    <div className="result-list" role="list" aria-label="Search results">
      {results.map((item, idx) => {
        const isSelected = selectedUrl === item.url;
        const domain = extractHostname(item.url);
        return (
          <article
            key={item.url}
            role="listitem"
            className={`result-card${isSelected ? " selected" : ""}`}
          >
            <div className="result-header">
              <span className="result-rank">#{idx + 1}</span>
              <h3 className="result-title">{item.title}</h3>
            </div>
            <div className="result-domain">{domain}</div>
            <div className="result-url">{item.url}</div>
            <div className="result-meta">
              {typeof item.trust === "number" && Number.isFinite(item.trust) ? (
                <span className="badge badge-accent">
                  Trust {Math.round(item.trust * 100)}%
                </span>
              ) : null}
              {item.date ? <span className="badge">{item.date}</span> : null}
            </div>
            {item.why ? <p className="result-why">{item.why}</p> : null}
            <div style={{ display: "flex", gap: "0.45rem", flexWrap: "wrap" }}>
              <button
                type="button"
                className="btn btn-primary btn-sm"
                onClick={() => onSelectResult(item)}
                disabled={isInspecting && isSelected}
                aria-pressed={isSelected}
              >
                <FileSearch size={14} aria-hidden="true" />
                {isSelected ? (isInspecting ? "Inspecting…" : "Inspect again") : "Inspect source"}
              </button>
              <a
                href={item.url}
                target="_blank"
                rel="noopener noreferrer"
                className="btn btn-sm"
              >
                <ExternalLink size={14} aria-hidden="true" />
                Open URL
              </a>
            </div>
          </article>
        );
      })}
    </div>
  );
}
