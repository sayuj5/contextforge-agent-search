import { useState } from "react";
import { Check, Copy } from "lucide-react";

// ContextForge can return pipe-delimited rows inside a section as well as a table.
// Only format rectangular blocks. Keep mixed prose and unsupported markup as text.
function parseRows(block: string) {
  const lines = block.split("\n");
  if (block.includes("\\|")) return null;
  const rows = lines.map((line) => line.trim().slice(1, -1).split("|").map((cell) => cell.trim()));
  if (rows[0].length < 2 || rows.some((row) => row.length !== rows[0].length)) return null;
  if (rows.length === 1) return { headers: [], values: rows };
  const hasRule = rows[1].every((cell) => /^:?-{3,}:?$/.test(cell));
  const values = rows.slice(hasRule ? 2 : 1);
  if (!values.length) return null;
  return { headers: rows[0], values };
}

export function EvidenceContent({ content }: { content: string }) {
  const [raw, setRaw] = useState(false);
  const [copy, setCopy] = useState<"ready" | "done" | "failed">("ready");

  async function copyText() {
    try {
      await navigator.clipboard.writeText(content);
      setCopy("done");
    } catch {
      setRaw(true);
      setCopy("failed");
    }
  }

  const blocks = content.split(/((?:^[ \t]*\|[^\n]*\|[ \t]*(?:\n|$)){1,})/m);
  return (
    <>
      <div className="evidence-toolbar">
        <strong>Evidence</strong>
        <button className="btn btn-sm" type="button" onClick={() => setRaw(!raw)}>
          {raw ? "Formatted view" : "Raw text"}
        </button>
        <button className="btn btn-sm" type="button" onClick={copyText}>
          {copy === "done" ? <Check size={14} /> : <Copy size={14} />}
          {copy === "done" ? "Copied" : "Copy evidence"}
        </button>
      </div>
      {copy === "failed" && <p role="status">Clipboard unavailable. Select the raw text to copy it.</p>}
      {raw ? <pre className="slice-content">{content}</pre> : (
        <div className="evidence-body">
          {blocks.map((block, index) => {
            if (!block.trim()) return null;
            const table = index % 2 === 1 ? parseRows(block.trim()) : null;
            if (!table) return <div className="evidence-text" key={index}>{block.replace(/^\n+|\n+$/g, "")}</div>;
            return (
              <div className="table-scroll" key={index} tabIndex={0}>
                <table aria-label="Source data">
                  {table.headers.length > 0 && <thead><tr>{table.headers.map((name, i) => <th scope="col" key={i}>{name}</th>)}</tr></thead>}
                  <tbody>{table.values.map((row, i) => (
                    <tr key={i}>{row.map((value, j) => !table.headers.length && j === 0 ? <th key={j} scope="row">{value}</th> : <td key={j}>{value}</td>)}</tr>
                  ))}</tbody>
                </table>
              </div>
            );
          })}
        </div>
      )}
    </>
  );
}
