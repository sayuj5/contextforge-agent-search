import type { SliceKind, WarningOut } from "../../types/api";
import type { EvidenceSnapshot, SnapshotDiff, SnapshotDiffLine } from "./types";

const DB_NAME = "contextforge_evidence_lab";
const DB_VERSION = 1;
const STORE_NAME = "snapshots";

const VALID_KINDS = new Set<SliceKind>(["section", "table", "chart"]);

function isValidSnapshot(raw: unknown): raw is EvidenceSnapshot {
  if (!raw || typeof raw !== "object") {
    return false;
  }
  const obj = raw as Record<string, unknown>;
  return (
    typeof obj.snapshotId === "string" &&
    typeof obj.sourceUrl === "string" &&
    typeof obj.sourceTitle === "string" &&
    typeof obj.sliceId === "string" &&
    typeof obj.content === "string" &&
    typeof obj.kind === "string" &&
    VALID_KINDS.has(obj.kind as SliceKind) &&
    typeof obj.capturedAt === "string" &&
    (obj.publishedDate === null || typeof obj.publishedDate === "string") &&
    Array.isArray(obj.warnings) &&
    typeof obj.estimatedTokens === "number"
  );
}

export function sanitizeSnapshotInput(input: {
  sourceUrl: string;
  sourceTitle: string;
  sliceId: string;
  content: string;
  kind: SliceKind;
  publishedDate: string | null;
  warnings: WarningOut[];
  estimatedTokens: number;
}): EvidenceSnapshot {
  const id =
    typeof crypto !== "undefined" && typeof crypto.randomUUID === "function"
      ? crypto.randomUUID()
      : `snap_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;

  return {
    snapshotId: id,
    sourceUrl: input.sourceUrl,
    sourceTitle: input.sourceTitle,
    sliceId: input.sliceId,
    content: input.content,
    kind: input.kind,
    capturedAt: new Date().toISOString(),
    publishedDate: input.publishedDate,
    warnings: input.warnings.map((w) => ({ code: w.code, detail: w.detail })),
    estimatedTokens: Math.max(0, Math.floor(input.estimatedTokens)),
  };
}

function openDb(): Promise<IDBDatabase> {
  if (typeof indexedDB === "undefined") {
    return Promise.reject(new Error("IndexedDB is not available in this browser."));
  }
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, DB_VERSION);
    req.onupgradeneeded = () => {
      const db = req.result;
      if (!db.objectStoreNames.contains(STORE_NAME)) {
        db.createObjectStore(STORE_NAME, { keyPath: "snapshotId" });
      }
    };
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error ?? new Error("Failed to open IndexedDB."));
  });
}

export async function listSnapshots(): Promise<EvidenceSnapshot[]> {
  const db = await openDb();
  try {
    return await new Promise<EvidenceSnapshot[]>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readonly");
      const store = tx.objectStore(STORE_NAME);
      const req = store.getAll();
      req.onsuccess = () => {
        const rawList = Array.isArray(req.result) ? req.result : [];
        const valid = rawList.filter(isValidSnapshot);
        valid.sort((a, b) => b.capturedAt.localeCompare(a.capturedAt));
        resolve(valid);
      };
      req.onerror = () => reject(req.error ?? new Error("Failed to read snapshots."));
    });
  } finally {
    db.close();
  }
}

export async function saveSnapshot(snapshot: EvidenceSnapshot): Promise<void> {
  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      const store = tx.objectStore(STORE_NAME);
      const req = store.put(snapshot);
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error ?? new Error("Failed to save snapshot."));
    });
  } finally {
    db.close();
  }
}

export async function deleteSnapshot(snapshotId: string): Promise<void> {
  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      const store = tx.objectStore(STORE_NAME);
      const req = store.delete(snapshotId);
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error ?? new Error("Failed to delete snapshot."));
    });
  } finally {
    db.close();
  }
}

export async function clearAllSnapshots(): Promise<void> {
  const db = await openDb();
  try {
    await new Promise<void>((resolve, reject) => {
      const tx = db.transaction(STORE_NAME, "readwrite");
      const store = tx.objectStore(STORE_NAME);
      const req = store.clear();
      req.onsuccess = () => resolve();
      req.onerror = () => reject(req.error ?? new Error("Failed to clear snapshots."));
    });
  } finally {
    db.close();
  }
}

export function diffSnapshots(beforeContent: string, afterContent: string): SnapshotDiff {
  const beforeLines = beforeContent === "" ? [] : beforeContent.split(/\r?\n/);
  const afterLines = afterContent === "" ? [] : afterContent.split(/\r?\n/);
  const maxLen = Math.max(beforeLines.length, afterLines.length);

  const lines: SnapshotDiffLine[] = [];
  let addedCount = 0;
  let removedCount = 0;
  let modifiedCount = 0;
  let unchangedCount = 0;

  for (let i = 0; i < maxLen; i += 1) {
    const b = beforeLines[i];
    const a = afterLines[i];
    if (b === undefined && a !== undefined) {
      lines.push({ kind: "added", after: a });
      addedCount += 1;
    } else if (a === undefined && b !== undefined) {
      lines.push({ kind: "removed", before: b });
      removedCount += 1;
    } else if (b === a) {
      lines.push({ kind: "unchanged", before: b, after: a });
      unchangedCount += 1;
    } else {
      lines.push({ kind: "modified", before: b, after: a });
      modifiedCount += 1;
    }
  }

  return {
    addedCount,
    removedCount,
    modifiedCount,
    unchangedCount,
    lines,
  };
}
