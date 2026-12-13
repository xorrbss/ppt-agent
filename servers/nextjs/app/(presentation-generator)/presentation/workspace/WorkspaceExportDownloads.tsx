"use client";

import {
  createContext, useCallback, useContext, useEffect, useMemo, useRef, useState,
  type ReactNode,
} from "react";
import { downloadWorkspaceArtifact } from "../../services/api/workspace-assets";
import { WorkspaceApiError } from "../../services/api/workspace-core";
import { TERMINAL } from "./WorkspaceOperationLabels";
import { exportUnavailableReason, useExportUnavailable } from "./exportAvailability";
import { triggerBrowserDownload } from "./WorkspaceOperationResult";
import {
  isWorkspaceExportKind, latestExportResults, workspaceExportArtifact,
  type WorkspaceExportArtifact, type WorkspaceExportKind,
} from "./workspaceExportArtifact";
import type { WorkspaceActionReceipt, WorkspaceOperationAnchor, WorkspaceTimelineAnchor } from "./types";

const downloadsInFlight = new Set<string>();

function expiredDownload(error: unknown): boolean {
  return error instanceof WorkspaceApiError &&
    (error.status === 410 || error.code === "workspace_export_missing");
}

async function downloadExport(artifact: WorkspaceExportArtifact, signal: AbortSignal) {
  if (downloadsInFlight.has(artifact.artifactId)) return;
  downloadsInFlight.add(artifact.artifactId);
  try {
    if (Date.now() >= artifact.expiresAt) throw new WorkspaceApiError("", 410);
    const download = await downloadWorkspaceArtifact(artifact.artifactId, signal, artifact.sha256);
    signal.throwIfAborted();
    if (!download.blob.size || (artifact.sizeBytes !== undefined && download.blob.size !== artifact.sizeBytes)) {
      throw new WorkspaceApiError("Export size mismatch", 502);
    }
    if (Date.now() >= artifact.expiresAt) throw new WorkspaceApiError("", 410);
    triggerBrowserDownload(download.blob, download.fileName ?? artifact.fileName);
  } finally {
    downloadsInFlight.delete(artifact.artifactId);
  }
}

export function useExportArtifactDownload(artifact: WorkspaceExportArtifact | undefined) {
  const identity = artifact && JSON.stringify([
    artifact.operationId, artifact.artifactId, artifact.sha256, artifact.sourceRevision, artifact.expiresAt, artifact.sizeBytes,
  ]);
  const expiresAt = artifact?.expiresAt;
  const request = useRef<AbortController | null>(null);
  const [state, setState] = useState<{ identity?: string; status: "downloading" | "expired" | "failed" }>();
  useEffect(() => {
    if (expiresAt === undefined) return;
    let timer: number | undefined;
    const observeExpiry = () => {
      const remaining = expiresAt - Date.now();
      if (remaining <= 0) {
        request.current?.abort();
        setState({ identity, status: "expired" });
      } else {
        timer = window.setTimeout(observeExpiry, Math.min(remaining, 2_147_483_647));
      }
    };
    observeExpiry();
    return () => {
      window.clearTimeout(timer);
      request.current?.abort();
      request.current = null;
    };
  }, [identity, expiresAt]);

  const status = state?.identity === identity ? state?.status : undefined;
  return {
    downloading: status === "downloading",
    expired: status === "expired" || (expiresAt !== undefined && Date.now() >= expiresAt),
    failed: status === "failed",
    async download() {
      if (!artifact || request.current || downloadsInFlight.has(artifact.artifactId) || status === "expired") return;
      const controller = new AbortController();
      request.current = controller;
      setState({ identity, status: "downloading" });
      try {
        await downloadExport(artifact, controller.signal);
        if (!controller.signal.aborted) setState(undefined);
      } catch (error) {
        if (!controller.signal.aborted) {
          setState({ identity, status: expiredDownload(error) ? "expired" : "failed" });
        }
      } finally {
        if (request.current === controller) request.current = null;
      }
    },
  };
}

interface ExportObservation {
  items: readonly WorkspaceTimelineAnchor[];
  confirmed: boolean;
}

interface ExportIntent {
  kind: WorkspaceExportKind;
  sourceRevision: number;
}

interface ExportDownloadView {
  active?: WorkspaceOperationAnchor;
  results: ReturnType<typeof latestExportResults>;
  currentRevision?: number;
  confirmed: boolean;
  pdfUnavailable: boolean;
  unavailable: ReturnType<typeof useExportUnavailable>;
  autoDownloadFailed: boolean;
}

const ExportFeed = createContext<{
  presentationId: string;
  observe: (observation: ExportObservation | undefined) => void;
  accept: (receipt: WorkspaceActionReceipt, commandType: unknown, revision?: number) => void;
} | null>(null);
const ExportView = createContext<ExportDownloadView | null>(null);

export function useWorkspaceExportDownloadView() {
  return useContext(ExportView);
}

/** Attach to the existing owner-scoped timeline and report accepted export receipts. */
export function useWorkspaceExportObservation(
  presentationId: string,
  items: readonly WorkspaceTimelineAnchor[],
  confirmed: boolean,
) {
  const feed = useContext(ExportFeed);
  const observe = feed?.presentationId === presentationId ? feed.observe : undefined;
  useEffect(() => observe?.({ items, confirmed }), [observe, items, confirmed]);
  useEffect(() => () => observe?.(undefined), [observe]);
  return feed?.presentationId === presentationId ? feed.accept : undefined;
}

export function WorkspaceExportDownloadsProvider({
  presentationId,
  currentRevision,
  presentation,
  children,
}: {
  presentationId: string;
  currentRevision?: number;
  presentation?: unknown;
  children: ReactNode;
}) {
  return <ExportDownloadsScope key={presentationId} {...{ presentationId, currentRevision, presentation }}>
    {children}
  </ExportDownloadsScope>;
}

function ExportDownloadsScope({
  presentationId,
  currentRevision,
  presentation,
  children,
}: {
  presentationId: string;
  currentRevision?: number;
  presentation?: unknown;
  children: ReactNode;
}) {
  const [observation, observe] = useState<ExportObservation>();
  const [intentVersion, setIntentVersion] = useState(0);
  const [autoDownloadFailed, setAutoDownloadFailed] = useState(false);
  const intents = useRef(new Map<string, ExportIntent>());
  const accepted = useRef(new Set<string>());
  const automaticDownloads = useRef(new Set<AbortController>());
  const accept = useCallback((receipt: WorkspaceActionReceipt, kind: unknown, revision?: number) => {
    if (
      !isWorkspaceExportKind(kind) || revision === undefined || !Number.isSafeInteger(revision) ||
      receipt.contract !== "v1" || !receipt.timeline.writesSafe || receipt.duplicate !== false ||
      !receipt.operationId || accepted.current.has(receipt.operationId)
    ) return;
    accepted.current.add(receipt.operationId);
    intents.current.set(receipt.operationId, { kind, sourceRevision: revision });
    setIntentVersion((previous) => previous + 1);
    setAutoDownloadFailed(false);
  }, []);
  const feed = useMemo(() => ({ presentationId, observe, accept }), [presentationId, accept]);
  const exports = useMemo(() =>
    (observation?.items ?? []).filter((item): item is WorkspaceOperationAnchor =>
      item.anchorType === "operation" && isWorkspaceExportKind(item.operationType),
    ), [observation?.items]);
  const active = exports.find((operation) => !TERMINAL.has(operation.status));
  const pdfUnavailable = exportUnavailableReason(presentation, "pdf") === "svg_source_export_format_unsupported" || (
    observation?.confirmed === true && currentRevision !== undefined && exports.some(operation =>
      operation.operationType === "export.pdf" && operation.expectedRevision === currentRevision &&
      operation.status === "failed" && operation.error === "svg_source_export_format_unsupported")
  );
  const results = useMemo(() => latestExportResults(exports, currentRevision)
    .filter(item => !pdfUnavailable || item.kind !== "export.pdf"), [exports, currentRevision, pdfUnavailable]);

  useEffect(() => () => {
    automaticDownloads.current.forEach((controller) => controller.abort());
    automaticDownloads.current.clear();
  }, [currentRevision, pdfUnavailable]);

  useEffect(() => {
    if (!observation?.confirmed || currentRevision === undefined) return;
    for (const operation of exports) {
      const intent = intents.current.get(operation.operationId);
      if (!intent || !TERMINAL.has(operation.status)) continue;
      intents.current.delete(operation.operationId);
      if (operation.status !== "succeeded" || operation.operationType !== intent.kind ||
          currentRevision !== intent.sourceRevision || (pdfUnavailable && intent.kind === "export.pdf")) continue;
      const artifact = workspaceExportArtifact(operation);
      if (!artifact || artifact.sourceRevision !== intent.sourceRevision) {
        setAutoDownloadFailed(true);
        continue;
      }
      const controller = new AbortController();
      automaticDownloads.current.add(controller);
      void downloadExport(artifact, controller.signal)
        .catch(() => {
          if (!controller.signal.aborted) setAutoDownloadFailed(true);
        })
        .finally(() => automaticDownloads.current.delete(controller));
    }
  }, [exports, intentVersion, currentRevision, observation?.confirmed, pdfUnavailable]);

  const { pdf, pptx } = useExportUnavailable(presentation, pdfUnavailable);
  const view = useMemo(() => ({
    active, results, currentRevision, confirmed: observation?.confirmed === true, pdfUnavailable, autoDownloadFailed,
    unavailable: { pdf, pptx },
  }), [active, results, currentRevision, observation?.confirmed, pdfUnavailable, autoDownloadFailed, pdf, pptx]);

  return <ExportFeed.Provider value={feed}>
    <ExportView.Provider value={view}>{children}</ExportView.Provider>
  </ExportFeed.Provider>;
}
