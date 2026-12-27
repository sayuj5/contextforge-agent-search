import { useState } from "react";
import { ArrowLeft, Check, FlaskConical, History, X } from "lucide-react";
import { EvidenceContent } from "../evidence/EvidenceContent";
import { MAX_REQUIREMENTS, optimize, requirements, type Passage } from "./optimizer";
import "./lab.css";

interface Props {
  items: Passage[];
  onRemove: (item: Passage) => void;
  onSearch: () => void;
}

type Snapshot = { time: string; items: Passage[]; cost: number; matches: string[] };

function PassageText({ item }: { item: Passage }) {
  return <>
    <div className="lab-meta">{item.url} · {item.kind}{item.date && " · " + item.date}</div>
    {item.warnings.map((w, i) => <p key={i} className="alert alert-warning">{w.code} · {w.detail}</p>)}
    <EvidenceContent content={item.content} />
  </>;
}

export function EvidenceLab({ items, onRemove, onSearch }: Props) {
  const [expanded, setExpanded] = useState<Passage[]>([]);
  const [input, setInput] = useState("");
  const [disabled, setDisabled] = useState<string[]>([]);
  const [budget, setBudget] = useState<number | null>(null);
  const [saved, setSaved] = useState<Snapshot | null>(null);
  const terms = requirements(input);
  const overflow = terms.length > MAX_REQUIREMENTS;
  const total = items.reduce((n, item) => n + item.tokens, 0);
  const limit = Math.min(budget ?? total, total);
  const urls = [...new Set(items.map(item => item.url))];
  const result = optimize(items, overflow ? [] : terms, disabled, limit);
  const selected = result.indices.map(i => items[i]);
  const matches = result.status.filter(row => row.via.length).map(row => row.term);
  const lost = saved?.matches.filter(term => !matches.includes(term)) ?? [];
  const gained = matches.filter(term => !saved?.matches.includes(term));
  const ready = !!terms.length && !overflow;

  function toggle(url: string) {
    setDisabled(prev => prev.includes(url) ? prev.filter(u => u !== url) : [...prev, url]);
  }

  return <section className="lab" aria-label="Evidence Intelligence Lab">
    <div className="lab-flex">
      <h2>Evidence Intelligence Lab</h2>
      <button className="btn btn-sm" onClick={onSearch}><ArrowLeft size={14} /> Back to search</button>
    </div>
    {!items.length ? (
      <div className="panel-card lab-empty">
        <FlaskConical size={30} />
        <h3>Start with an open passage</h3>
        <p>Search, inspect a source and open a passage. Choose <strong>Add to Lab</strong> to compare it with evidence from other searches.</p>
        <button className="btn btn-primary" onClick={onSearch}>Find evidence</button>
      </div>
    ) : (
      <div className="lab-grid">
        <div className="panel-card">
          <h3>Context budget</h3>
          <div className="lab-flex">
            <label htmlFor="lab-limit">Estimated tokens</label>
            <strong>{limit} / {total}</strong>
          </div>
          <input id="lab-limit" type="range" min="0" max={total} value={limit}
            onChange={e => setBudget(+e.target.value === total ? null : +e.target.value)} />
          <div className="lab-flex">
            <button className="btn btn-sm" onClick={() => setBudget(null)}>Full budget</button>
            <button className="btn btn-sm" disabled={!ready || result.minimum === undefined}
              onClick={() => setBudget(result.minimum ?? null)}>Use minimum{ready && result.minimum !== undefined ? " · " + result.minimum : ""}</button>
          </div>
          <h3><label htmlFor="lab-terms">Required phrases</label></h3>
          <textarea id="lab-terms" className="input-control" rows={4} maxLength={1000}
            placeholder={"One phrase per line\nFor example, memory allocation"}
            value={input} onChange={e => setInput(e.target.value)} />
          <p className="lab-meta">Up to {MAX_REQUIREMENTS} exact phrases, ignoring case and spacing. Review the passage to verify meaning.</p>
          {overflow && <p role="alert">Remove extra phrases to resume optimization.</p>}
          <h3>Source failure simulator</h3>
          <p className="lab-meta">Switch off a URL to exclude all its passages.</p>
          {urls.map(url => <label className="lab-source" key={url}>
            <input type="checkbox" role="switch" checked={!disabled.includes(url)} onChange={() => toggle(url)} />
            <span>{url}</span>
          </label>)}
        </div>
        <div className="lab-output">
          <section className="panel-card">
            <div className="lab-stats" aria-live="polite">
              <div><strong>{ready ? result.matched + " / " + terms.length : "—"}</strong> Phrases matched</div>
              <div><strong>{selected.length} / {items.length}</strong> Passages selected</div>
              <div><strong>{result.cost}</strong> Est. tokens used</div>
            </div>
            {!ready ? <p>Enter phrases from the passages below to find the smallest matching set by token estimate.</p> :
              <>
                <p>{result.minimum === undefined ? "Full coverage needs more evidence or a disabled source." :
                  "All phrases fit in " + result.minimum + " estimated tokens."} Whole passages stay intact.</p>
                {result.status.map(row => <div key={row.term} className="lab-flex lab-row">
                  <span>{row.term}</span>
                  <span className={row.via.length ? "lab-ok" : "lab-gap"}>
                    {row.via.length ? "Matched · " + row.via.map(i => "#" + (i + 1)).join(", ") : row.state}
                  </span>
                </div>)}
              </>}
          </section>
          <section className="panel-card">
            <h3>Collected passages</h3>
            {items.map((item, i) => {
              const off = disabled.includes(item.url);
              const used = selected.includes(item);
              return <div className="lab-item" key={item.url + item.slice_id}>
                <details onToggle={event => {
                  const isOpen = event.currentTarget.open;
                  setExpanded(list => isOpen ? [...list, item] : list.filter(p => p !== item));
                }}>
                  <summary>
                    <b>#{i + 1}</b> {item.title}
                    <span className="lab-meta"> · {item.tokens} tokens</span>
                    {off ? <span className="lab-gap">Source off</span> :
                      used && <span className="lab-ok"><Check size={13} /> Selected</span>}
                    {!!item.warnings.length && <span className="lab-gap">Review warnings</span>}
                  </summary>
                  {expanded.includes(item) && <PassageText item={item} />}
                </details>
                <button className="btn btn-ghost btn-sm" aria-label={"Remove passage " + (i+1)}
                  onClick={() => {
                    if (off && !items.some(p => p !== item && p.url === item.url)) toggle(item.url);
                    setExpanded(list => list.filter(p => p !== item));
                    onRemove(item);
                  }}><X size={15} /></button>
              </div>;
            })}
          </section>
        </div>
      </div>
    )}
    {(items.length > 0 || saved) && <section className="panel-card lab-history">
      <div className="lab-flex">
        <h3><History size={16} /> Evidence history</h3>
        <div>
          {saved && <button className="btn btn-ghost btn-sm" onClick={() => setSaved(null)}>Clear snapshot</button>}
          <button className="btn btn-sm" disabled={!selected.length} onClick={() => setSaved({
            time: new Date().toLocaleTimeString(), cost: result.cost, items: selected, matches,
          })}>{saved ? "Replace snapshot" : "Save snapshot"}</button>
        </div>
      </div>
      <p className="lab-meta">One local comparison for this tab. Refreshing clears the snapshot and collection.</p>
      {saved && <>
        <p>Saved at {saved.time} · {saved.cost} → {result.cost} estimated tokens · {saved.matches.length} → {matches.length} matched phrases</p>
        {lost.length > 0 && <p className="lab-gap">No longer matched · {lost.join(", ")}</p>}
        {gained.length > 0 && <p className="lab-ok">New matches · {gained.join(", ")}</p>}
        {saved.items.map(item => <details key={item.url + item.slice_id}>
          <summary>{item.title} · {selected.some(p => p.url === item.url && p.slice_id === item.slice_id && p.content === item.content)
            ? "Still selected" : "Previous selection"}</summary>
          <PassageText item={item} />
        </details>)}
      </>}
    </section>}
  </section>;
}
