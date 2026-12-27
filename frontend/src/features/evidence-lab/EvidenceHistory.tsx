import { BookmarkPlus, GitCompare, Trash2 } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { ErrorMessage } from "../../components/ErrorMessage";
import {
  clearAllSnapshots,
  deleteSnapshot,
  diffSnapshots,
  listSnapshots,
  sanitizeSnapshotInput,
  saveSnapshot,
} from "./snapshotStorage";
import type { EvidenceSnapshot, LabEvidenceItem } from "./types";

interface EvidenceHistoryProps {
  openedItems: LabEvidenceItem[];
}

export function EvidenceHistory({ openedItems }: EvidenceHistoryProps) {
  const [snapshots, setSnapshots] = useState<EvidenceSnapshot[]>([]);
  const [isLoading, setIsLoading] = useState(true);
  const [storageError, setStorageError] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);

  const [compareIds, setCompareIds] = useState<[string | null, string | null]>([null, null]);

  useEffect(() => {
    let mounted = true;
    listSnapshots()
      .then((rows) => {
        if (mounted) {
          setSnapshots(rows);
          setStorageError(null);
        }
      })
      .catch((err) => {
        if (mounted) {
          setStorageError(
            err instanceof Error ? err.message : "Could not load local evidence history.",
          );
        }
      })
      .finally(() => {
        if (mounted) {
          setIsLoading(false);
        }
      });

    return () => {
      mounted = false;
    };
  }, []);

  async function handleSaveItem(item: LabEvidenceItem) {
    if (item.content === null) {
      return;
    }
    try {
      const snap = sanitizeSnapshotInput({
        sourceUrl: item.sourceUrl,
        sourceTitle: item.sourceTitle,
        sliceId: item.slice_id,
        content: item.content,
        kind: item.kind,
        publishedDate: item.date,
        warnings: item.warnings,
        estimatedTokens: item.estimatedTokens,
      });
      await saveSnapshot(snap);
      const refreshed = await listSnapshots();
      setSnapshots(refreshed);
      setStorageError(null);
    } catch (err) {
      setStorageError(err instanceof Error ? err.message : "Failed to save snapshot.");
    }
  }

  async function handleDelete(snapshotId: string) {
    try {
      await deleteSnapshot(snapshotId);
      setSnapshots((prev) => prev.filter((s) => s.snapshotId !== snapshotId));
      setCompareIds(([a, b]) => [
        a === snapshotId ? null : a,
        b === snapshotId ? null : b,
      ]);
      setStorageError(null);
    } catch (err) {
      setStorageError(err instanceof Error ? err.message : "Failed to delete snapshot.");
    }
  }

  async function handleClearAll() {
    try {
      await clearAllSnapshots();
      setSnapshots([]);
      setCompareIds([null, null]);
      setConfirmClear(false);
      setStorageError(null);
    } catch (err) {
      setStorageError(err instanceof Error ? err.message : "Failed to clear snapshots.");
    }
  }

  function toggleCompare(snapshotId: string) {
    setCompareIds(([first, second]) => {
      if (first === snapshotId) {
        return [second, null];
      }
      if (second === snapshotId) {
        return [first, null];
      }
      if (!first) {
        return [snapshotId, second];
      }
      if (!second) {
        return [first, snapshotId];
      }
      return [second, snapshotId];
    });
  }

  const snapA = useMemo(
    () => snapshots.find((s) => s.snapshotId === compareIds[0]) ?? null,
    [snapshots, compareIds],
  );
  const snapB = useMemo(
    () => snapshots.find((s) => s.snapshotId === compareIds[1]) ?? null,
    [snapshots, compareIds],
  );

  const diff = useMemo(() => {
    if (!snapA || !snapB) {
      return null;
    }
    return diffSnapshots(snapA.content, snapB.content);
  }, [snapA, snapB]);

  return (
    <div className="lab-stack">
      {storageError ? <ErrorMessage message={storageError} /> : null}

      {/* Capture from Current Session */}
      <section className="panel-card" aria-label="Save evidence snapshot">
        <h3 className="panel-heading">Save Snapshot from Opened Evidence</h3>
        {openedItems.length === 0 ? (
          <div className="empty-guide">
            <p>
              Open an evidence slice via <code>POST /open</code> first to capture a local snapshot.
              (Credentials and cookies are never stored.)
            </p>
          </div>
        ) : (
          <div className="result-list">
            {openedItems.map((it) => (
              <div
                key={`${it.sourceUrl}|${it.slice_id}`}
                className="result-card"
                style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}
              >
                <div>
                  <strong style={{ fontSize: "0.86rem" }}>{it.title}</strong>
                  <div className="result-domain">{it.domain}</div>
                  <div className="result-meta" style={{ marginBottom: 0 }}>
                    <span className="badge">{it.kind}</span>
                    <span className="badge">{it.estimatedTokens} est. tok</span>
                    <span className="badge">
                      Published: {it.date ?? "Not provided"}
                    </span>
                  </div>
                </div>
                <button
                  type="button"
                  className="btn btn-primary btn-sm"
                  onClick={() => void handleSaveItem(it)}
                >
                  <BookmarkPlus size={14} aria-hidden="true" />
                  Save snapshot
                </button>
              </div>
            ))}
          </div>
        )}
      </section>

      {/* Saved Snapshots */}
      <section className="panel-card" aria-label="Saved evidence snapshots">
        <div className="slice-toolbar">
          <h3 className="panel-heading" style={{ borderBottom: 0, margin: 0, padding: 0 }}>
            Local Evidence History ({snapshots.length})
          </h3>
          {snapshots.length > 0 ? (
            confirmClear ? (
              <div style={{ display: "flex", gap: "0.4rem", alignItems: "center" }}>
                <span style={{ fontSize: "0.78rem", color: "var(--status-err)" }}>
                  Clear all local snapshots?
                </span>
                <button
                  type="button"
                  className="btn btn-sm"
                  onClick={() => void handleClearAll()}
                >
                  Confirm clear
                </button>
                <button
                  type="button"
                  className="btn btn-sm btn-ghost"
                  onClick={() => setConfirmClear(false)}
                >
                  Cancel
                </button>
              </div>
            ) : (
              <button
                type="button"
                className="btn btn-sm"
                onClick={() => setConfirmClear(true)}
              >
                Clear all
              </button>
            )
          ) : null}
        </div>

        {isLoading ? (
          <p style={{ fontSize: "0.85rem", color: "var(--text-muted)" }}>
            Loading saved snapshots...
          </p>
        ) : snapshots.length === 0 ? (
          <div className="empty-guide">
            <h3>No saved snapshots yet</h3>
            <p>
              Save an opened slice above to track content changes over time in your browser&apos;s
              local IndexedDB storage.
            </p>
          </div>
        ) : (
          <div className="result-list">
            {snapshots.map((snap) => {
              const isSelected = compareIds.includes(snap.snapshotId);
              return (
                <div
                  key={snap.snapshotId}
                  className={`result-card${isSelected ? " selected" : ""}`}
                >
                  <div className="result-header">
                    <strong style={{ fontSize: "0.86rem" }}>{snap.sourceTitle}</strong>
                    <span className="badge">{snap.kind}</span>
                  </div>
                  <div className="result-url" style={{ marginBottom: "0.35rem" }}>
                    {snap.sourceUrl} · <code>{snap.sliceId}</code>
                  </div>
                  <div className="result-meta">
                    <span className="badge">Captured: {snap.capturedAt}</span>
                    <span className="badge">
                      Published: {snap.publishedDate ?? "Not provided"}
                    </span>
                    <span className="badge">{snap.estimatedTokens} est. tok</span>
                    {snap.warnings.length > 0 ? (
                      <span className="badge badge-warn">
                        {snap.warnings.length} warning(s)
                      </span>
                    ) : null}
                  </div>
                  <div style={{ display: "flex", gap: "0.45rem", flexWrap: "wrap" }}>
                    <button
                      type="button"
                      className={`btn btn-sm${isSelected ? " btn-primary" : ""}`}
                      onClick={() => toggleCompare(snap.snapshotId)}
                      aria-pressed={isSelected}
                    >
                      <GitCompare size={13} aria-hidden="true" />
                      {isSelected ? "Selected for diff" : "Compare"}
                    </button>
                    <button
                      type="button"
                      className="btn btn-sm"
                      onClick={() => void handleDelete(snap.snapshotId)}
                      aria-label={`Delete snapshot ${snap.snapshotId}`}
                    >
                      <Trash2 size={13} aria-hidden="true" />
                      Delete
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      {/* Diff Comparison */}
      {snapA && snapB && diff ? (
        <section className="panel-card" aria-label="Snapshot comparison">
          <h3 className="panel-heading">
            <span>Snapshot Comparison</span>
            <span className="badge">
              +{diff.addedCount} added · -{diff.removedCount} removed · ~{diff.modifiedCount} modified
            </span>
          </h3>
          <div style={{ fontSize: "0.78rem", color: "var(--text-muted)", marginBottom: "0.65rem" }}>
            Comparing <strong>A</strong> (captured {snapA.capturedAt}) vs <strong>B</strong>{" "}
            (captured {snapB.capturedAt})
          </div>
          <div className="diff-box">
            {diff.lines.length === 0 ? (
              <div style={{ padding: "0.6rem", color: "var(--text-muted)" }}>
                Both snapshots have empty content.
              </div>
            ) : (
              diff.lines.map((line, idx) => (
                <div key={idx} className={`diff-line diff-${line.kind}`}>
                  {line.kind === "added" ? `+ ${line.after}` : null}
                  {line.kind === "removed" ? `- ${line.before}` : null}
                  {line.kind === "unchanged" ? `  ${line.before}` : null}
                  {line.kind === "modified" ? (
                    <>
                      <div>- {line.before}</div>
                      <div>+ {line.after}</div>
                    </>
                  ) : null}
                </div>
              ))
            )}
          </div>
        </section>
      ) : null}
    </div>
  );
}
