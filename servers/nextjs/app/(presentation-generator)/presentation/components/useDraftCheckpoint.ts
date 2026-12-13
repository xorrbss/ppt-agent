import { useEffect, useState } from "react";
import { getPublicHeader } from "../../services/api/header";

type DraftPage = {
  index: number; author: string; render: string; persist: string;
  quality: string; imageAvailability: "unconfirmed"; pageVersion: string;
};
export type DraftPreview = {
  kind: "checkpoint_draft"; published: false; jobId: string;
  operationState: string; jobState: string; stage: string | null;
  totalPages: number; stopCode: string | null; pages: DraftPage[];
  operationId?: string; stopClass?: string | null;
  lastProgressAt?: string | null;
};
const STOPPED = new Set(["failed", "dead_letter", "cancelled", "deadline_exceeded", "rejected", "expired"]);

export function draftStopped(draft: DraftPreview) {
  return STOPPED.has(draft.operationState) || STOPPED.has(draft.jobState);
}
export function draftFinished(draft: DraftPreview) {
  return draftStopped(draft) || draft.operationState === "succeeded" || draft.jobState === "succeeded";
}

export type DraftCheckpointProps = {
  presentationId: string;
  operationId?: string | null;
  operationStatus?: string | null;
};

function parseCheckpoint(value: DraftPreview): DraftPreview {
  if (value?.kind !== "checkpoint_draft" || value.published !== false || !value.jobId ||
      !Number.isSafeInteger(value.totalPages) || value.totalPages < 0 || !Array.isArray(value.pages) ||
      value.pages.some((page) => !Number.isSafeInteger(page?.index) || page.index < 0 ||
        typeof page.pageVersion !== "string") ||
      new Set(value.pages.map((page) => page.index)).size !== value.pages.length) {
    throw new Error("draft_preview_invalid");
  }
  return value;
}

/** Poll only the read-only checkpoint. A newly admitted operation can precede its first job. */
export function useDraftCheckpoint({ presentationId, operationId, operationStatus }: DraftCheckpointProps) {
  const [draft, setDraft] = useState<DraftPreview | null>(null);
  const [clockOffsetMs, setClockOffsetMs] = useState(0);
  const [loadFailed, setLoadFailed] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const terminal = Boolean(operationStatus && (STOPPED.has(operationStatus) || operationStatus === "succeeded"));
  const waitingForJob = Boolean(operationId) && !terminal;

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    let timer: number | undefined;
    let misses = 0;
    async function read() {
      let poll = false;
      try {
        const response = await fetch(`/api/v1/ppt/presentation/${encodeURIComponent(presentationId)}/draft-preview`, {
          headers: getPublicHeader(), credentials: "same-origin", cache: "no-store", signal,
        });
        if (signal.aborted) return;
        if (!response.ok && response.status !== 404) throw new Error("draft_preview_unavailable");
        const result = response.ok ? parseCheckpoint(await response.json()) : null;
        if (signal.aborted) return;
        const date = Date.parse(response.headers.get("Date") ?? "");
        if (Number.isFinite(date)) setClockOffsetMs(date - Date.now());
        setLoadFailed(false);
        // A presentation can have multiple attempts. Never offer another attempt's recovery.
        if (!result || (operationId && result.operationId !== operationId)) {
          setDraft(null);
          poll = waitingForJob;
          misses += 1;
        } else {
          setDraft(result);
          poll = !terminal && !draftFinished(result);
          misses = 0;
        }
      } catch {
        if (signal.aborted) return;
        setLoadFailed(true);
        misses += 1;
        poll = !terminal && (waitingForJob || misses < 3);
      }
      if (poll && !signal.aborted) {
        timer = window.setTimeout(read, document.hidden ? 15_000 : misses > 2 ? 10_000 : 4_000);
      }
    }
    void read();
    return () => {
      controller.abort();
      window.clearTimeout(timer);
    };
  }, [presentationId, operationId, terminal, waitingForJob, refresh]);

  return { draft, clockOffsetMs, loadFailed, waitingForJob, terminal, refresh, reload: () => setRefresh((n) => n + 1) };
}
