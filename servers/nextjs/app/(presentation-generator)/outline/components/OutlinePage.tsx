"use client";
import { useTranslations as useA2bTranslations } from "next-intl";

import React, { useState, useEffect, useMemo, useRef, useCallback } from "react";
import { useRouter } from "next/navigation";
import { RootState } from "@/store/store";
import { useDispatch, useSelector } from "react-redux";
import { setPresentationId, setOutlines } from "@/store/slices/presentationGeneration";
import { setPptGenUploadState } from "@/store/slices/presentationGenUpload";
import { Button } from "@/components/ui/button";
import { GenerationPreparation } from "../../generation-workspace/GenerationPreparation";
import { useGenerationWorkspace } from "../../generation-workspace/GenerationWorkspaceProvider";
import OutlineContent from "./OutlineContent";
import EmptyStateView from "./EmptyStateView";

import { useOutlineStreaming } from "../hooks/useOutlineStreaming";
import { useGenerationCopy } from "../../generation-workspace/generationCopy";
import { usePresentationGeneration } from "../hooks/usePresentationGeneration";
import {
  clearDurableGenerationTask,
  type DurableGenerationTask,
  findDurableGenerationTask,
  findResumableGenerationTask,
} from "../hooks/durableGenerationTask";
import MasterSelectionSummary from "./MasterSelectionSummary";
import ResumeGenerationBanner from "./ResumeGenerationBanner";
import { recordOrNull as record } from "@/lib/guards";
import MasterDesignerDialog from "../../authored-vnext/master-setup/MasterDesignerDialog";
import { isAuthoredVnextMasterEnabled } from "@/lib/authored-vnext/master/contracts";
import type { MasterRevisionEnvelope } from "@/lib/authored-vnext/master/contracts";
import {
  masterSelectionFromPublished,
} from "@/lib/authored-vnext/master/selection-storage";
import { AuthoredVnextMasterClient } from "@/lib/authored-vnext/master/client";
import { DashboardApi } from "../../services/api/dashboard";

const masterClient = new AuthoredVnextMasterClient();

const OutlinePage: React.FC<{
  auto?: boolean;
  initialPresentationId?: string;
  initialMasterSettingsOpen?: boolean;
}> = ({ auto = false, initialPresentationId, initialMasterSettingsOpen = false }) => {
  const tA2b = useA2bTranslations("outlineExtras");
  const { presentation_id, outlines } = useSelector(
    (state: RootState) => state.presentationGeneration
  );
  const resolvedPresentationId = presentation_id || initialPresentationId || null;
  const workspace = useGenerationWorkspace();
  const copy = useGenerationCopy();
  const [editingId, setEditingId] = useState<string | null>(null);
  const [storedTask, setStoredTask] = useState<DurableGenerationTask | null>(null);
  const preserveSource = useSelector((state: RootState) =>
    Boolean(state.pptGenUpload.sourceContentMode && state.pptGenUpload.sourceContentAdmission));
  useEffect(() => {
    if (resolvedPresentationId && workspace?.session?.presentationId === resolvedPresentationId) workspace.bindPresentation(resolvedPresentationId);
  }, [resolvedPresentationId, workspace?.bindPresentation, workspace?.session?.presentationId]);
  const companyStandard = useSelector(
    (state: RootState) => state.pptGenUpload.companyStandard
  );
  const masterEnabled = isAuthoredVnextMasterEnabled();

  const [masterDesignerOpen, setMasterDesignerOpen] = useState(
    masterEnabled && initialMasterSettingsOpen
  );
  const [masterDefaultResolved, setMasterDefaultResolved] = useState(
    !masterEnabled
  );
  const [autoIntentState, setAutoIntentState] = useState<
    "checking" | "pending" | "none"
  >(auto ? "checking" : "none");
  const [autoIntentPresentationId, setAutoIntentPresentationId] = useState<string | null>(null);
  const autoIntentChecking = auto && (autoIntentState === "checking" ||
    autoIntentPresentationId !== resolvedPresentationId);
  const [sourceSvgAutoPresentationId, setSourceSvgAutoPresentationId] = useState<string | null>(null);
  const sourceSvgAutoReady = auto && !autoIntentChecking && autoIntentState === "pending" &&
    sourceSvgAutoPresentationId === resolvedPresentationId;
  const masterSelectionEpochRef = useRef(0);
  const openMasterDesigner = useCallback(() => setMasterDesignerOpen(true), []);

  // Custom hooks
  const dispatch = useDispatch();
  const router = useRouter();
  const handleMasterRequired = useCallback(() => {
    if (auto && resolvedPresentationId) {
      router.replace(`/outline?id=${encodeURIComponent(resolvedPresentationId)}`);
      return;
    }
    openMasterDesigner();
  }, [auto, openMasterDesigner, resolvedPresentationId, router]);
  // Resolve the immutable source intent before opening an outline stream.
  // Source SVG reads its content from the manifest, including after a reload.
  const streamState = useOutlineStreaming(
    autoIntentChecking || sourceSvgAutoReady
      ? null : resolvedPresentationId,
  );
  const { loadingState, handleSubmit, startRecovery } =
    usePresentationGeneration(
      resolvedPresentationId,
      outlines,
      handleMasterRequired,
    );

  useEffect(() => {
    if (!loadingState.isLoading) setStoredTask(findDurableGenerationTask(resolvedPresentationId));
  }, [resolvedPresentationId, loadingState.isLoading, loadingState.message]);

  useEffect(() => {
    if (!auto || !resolvedPresentationId) {
      setAutoIntentState("none");
      setAutoIntentPresentationId(null);
      setSourceSvgAutoPresentationId(null);
      return;
    }
    const staged = findDurableGenerationTask(resolvedPresentationId);
    autoSubmittedRef.current = false;
    autoRecoveryStartedRef.current = false;
    outlineStreamStartedRef.current = false;
    setAutoIntentPresentationId(resolvedPresentationId);
    const request = staged?.authoredRequest;
    const pin = request?.sourceContentManifestPin;
    setSourceSvgAutoPresentationId(
      staged?.mode === "svg" && staged.status === "starting" && !staged.taskId &&
      request?.strategy === "svg" && request.sourceMode === "source_content_restyle" &&
      typeof pin?.manifestId === "string" && pin.manifestId.trim().length > 0 &&
      /^sha256:[0-9a-f]{64}$/i.test(pin.digest) &&
      request.contentPolicy?.text === "verbatim" &&
      request.contentPolicy.allowSummarization === false
        ? resolvedPresentationId : null,
    );
    setAutoIntentState(
      staged?.status === "starting" && !staged.taskId ? "pending" : "none"
    );
    if (staged?.mode !== "authored") return;
  }, [auto, dispatch, resolvedPresentationId]);

  useEffect(() => {
    // Upload resolves the current published revision immediately before an
    // auto-generation click. Preserve only that exact document-scoped pin
    // through outline streaming; never recover a browser-wide prior choice.
    if (!masterEnabled || !resolvedPresentationId) {
      setMasterDefaultResolved(true);
      return;
    }
    const staged = auto
      ? findDurableGenerationTask(resolvedPresentationId)
      : null;
    const stagedPin =
      staged?.mode === "svg" ? staged.authoredRequest?.masterPin : undefined;
    if (stagedPin) {
      if (
        companyStandard?.masterId === stagedPin.masterId &&
        companyStandard.revision === stagedPin.revision &&
        companyStandard.digest === stagedPin.digest
      ) {
        setMasterDefaultResolved(true);
        return;
      }
      const epoch = ++masterSelectionEpochRef.current;
      void masterClient
        .getRevision(stagedPin.masterId, stagedPin.revision)
        .then((revision) => {
          if (masterSelectionEpochRef.current !== epoch) return;
          if (revision.digest !== stagedPin.digest) {
            dispatch(setPptGenUploadState({ companyStandard: null }));
            return;
          }
          dispatch(
            setPptGenUploadState({
              companyStandard: masterSelectionFromPublished(revision),
            })
          );
        })
        .catch(() => {
          if (masterSelectionEpochRef.current === epoch) {
            dispatch(setPptGenUploadState({ companyStandard: null }));
          }
        })
        .finally(() => {
          if (masterSelectionEpochRef.current === epoch) {
            setMasterDefaultResolved(true);
          }
        });
      return;
    }
    setMasterDefaultResolved(true);
  }, [auto, companyStandard, dispatch, masterEnabled, resolvedPresentationId]);

  const applyPublishedMaster = useCallback(
    async (published: MasterRevisionEnvelope) => {
      if (!resolvedPresentationId) return;
      const selection = masterSelectionFromPublished(published);
      ++masterSelectionEpochRef.current;
      const staged = findDurableGenerationTask(resolvedPresentationId);
      const stagedPin = staged?.authoredRequest?.masterPin;
      if (
        staged?.mode === "svg" &&
        !staged.taskId &&
        (stagedPin?.masterId !== selection.masterId ||
          stagedPin?.revision !== selection.revision ||
          stagedPin?.digest !== selection.digest)
      ) {
        clearDurableGenerationTask(staged.idempotencyKey);
      }
      dispatch(setPptGenUploadState({ companyStandard: selection }));
    },
    [dispatch, resolvedPresentationId]
  );
  const slideProgress = useMemo(() => {
    const progress = loadingState.progress;
    if (
      !progress ||
      !Number.isFinite(progress.completed_slides) ||
      !Number.isFinite(progress.total_slides) ||
      progress.total_slides <= 0
    ) {
      return null;
    }
    const completed = Math.min(
      progress.total_slides,
      Math.max(0, progress.completed_slides)
    );
    const label = copy.completed(completed, progress.total_slides);
    return progress.finalizing ? `${label} · ${copy.finalizing}` : label;
  }, [loadingState.progress, copy]);

  // Auto-bridge: once the outline stream completes, submit exactly once.
  const autoSubmittedRef = useRef(false);
  const autoRecoveryStartedRef = useRef(false);
  const outlineStreamStartedRef = useRef(false);
  // Only auto-submit for a stream that actually ran THIS mount. If the outlines
  // were already in the store when this page mounted (back-navigation into a
  // completed auto flow), don't re-fire generation — show the outline instead.
  const outlinesPreexistingRef = useRef(outlines.length > 0);
  useEffect(() => {
    if (
      !auto ||
      autoIntentChecking ||
      autoIntentState !== "none" ||
      !resolvedPresentationId ||
      autoRecoveryStartedRef.current
    ) return;

    let cancelled = false;
    let recoveryTimer: ReturnType<typeof setTimeout> | null = null;
    const manualOutlineUrl = `/outline?id=${encodeURIComponent(resolvedPresentationId)}`;
    const recoverAutoEntry = () => {
      if (cancelled || autoRecoveryStartedRef.current) return;
      // The durable start marker is cleared as soon as the workspace is opened.
      // A reload/back-navigation can therefore revisit auto=1 with neither a
      // client task nor a selected template even though the server already
      // published the deck. Resolve that state from the canonical presentation
      // before the auto bridge can create another job.
      autoRecoveryStartedRef.current = true;
      autoSubmittedRef.current = true;
      void DashboardApi.getPresentation(resolvedPresentationId)
        .then((presentation) => {
          if (cancelled) return;
          const data = record(presentation);
          const publishedSlides = Array.isArray(data?.slides) ? data.slides : [];
          if (
            data?.lifecycle_status === "published" &&
            publishedSlides.length > 0
          ) {
            router.replace(
              `/presentation?id=${encodeURIComponent(resolvedPresentationId)}`
            );
            return;
          }
          router.replace(manualOutlineUrl);
        })
        .catch(() => {
          if (!cancelled) router.replace(manualOutlineUrl);
        });
    };

    if (streamState.isStreaming) {
      // A silent SSE connection used to keep auto=1 on an unconditional loader
      // forever. A missing one-shot intent is ambiguous, so fail closed after a
      // bounded wait and recover from the canonical presentation instead.
      recoveryTimer = setTimeout(recoverAutoEntry, 8_000);
    } else {
      recoverAutoEntry();
    }

    return () => {
      cancelled = true;
      if (recoveryTimer) clearTimeout(recoveryTimer);
    };
  }, [
    auto,
    autoIntentChecking,
    autoIntentState,
    resolvedPresentationId,
    router,
    streamState.isStreaming,
  ]);

  useEffect(() => {
    if (!auto || autoSubmittedRef.current) return;
    if (autoIntentChecking) return;
    if (!resolvedPresentationId) return;
    const staged = findDurableGenerationTask(resolvedPresentationId);
    const approvedRasterAuto = autoIntentState === "pending" &&
      staged?.status === "starting" && !staged.taskId &&
      staged.authoredRequest?.sourceMode === "raster_reconstruction" &&
      Boolean(staged.authoredRequest.rasterApprovalPin) &&
      staged.authoredRequest.referenceSnapshotIds?.length === 1;
    if (!approvedRasterAuto && !sourceSvgAutoReady) {
      if (outlinesPreexistingRef.current && autoIntentState !== "pending") return;
      if (streamState.isStreaming) return;
      if (!streamState.hasCompleted && autoIntentState !== "pending") return;
      if (!outlines || outlines.length === 0) return;
      if (masterEnabled && !masterDefaultResolved) return;
    }
    autoSubmittedRef.current = true;
    handleSubmit();
  }, [
    auto,
    autoIntentChecking,
    autoIntentState,
    sourceSvgAutoReady,
    resolvedPresentationId,
    streamState.isStreaming,
    streamState.hasCompleted,
    outlines,
    handleSubmit,
    masterEnabled,
    masterDefaultResolved,
  ]);

  useEffect(() => {
    if (
      !auto ||
      autoIntentChecking ||
      autoIntentState === "pending" ||
      !outlinesPreexistingRef.current ||
      !resolvedPresentationId ||
      autoRecoveryStartedRef.current
    ) return;
    router.replace(`/outline?id=${encodeURIComponent(resolvedPresentationId)}`);
  }, [auto, autoIntentChecking, autoIntentState, resolvedPresentationId, router]);

  useEffect(() => {
    if (streamState.isStreaming) {
      if (!autoIntentChecking) outlineStreamStartedRef.current = true;
      return;
    }
    if (
      !auto ||
      !resolvedPresentationId ||
      autoIntentChecking ||
      sourceSvgAutoReady ||
      !outlineStreamStartedRef.current ||
      streamState.hasCompleted ||
      autoRecoveryStartedRef.current
    ) return;
    // A terminal SSE close/error cannot remain on the progress-only route: it
    // has no controls by design. Preserve any partial outline and expose the
    // normal retry/review UI for this same presentation instead of hanging.
    router.replace(`/outline?id=${encodeURIComponent(resolvedPresentationId)}`);
  }, [
    auto,
    autoIntentChecking,
    autoIntentState,
    sourceSvgAutoReady,
    resolvedPresentationId,
    router,
    streamState.hasCompleted,
    streamState.isStreaming,
  ]);

  // Redux can be rebuilt during a reload or development hot update between
  // create admission and this route. Keep the durable presentation identity in
  // the URL and restore the client store without falling back to the empty view.
  useEffect(() => {
    if (presentation_id || !initialPresentationId) return;
    dispatch(setPresentationId(initialPresentationId));
  }, [presentation_id, initialPresentationId, dispatch]);

  // A reload rebuilds Redux from scratch (nothing is persisted and /outline
  // carries no id), which would strand an interrupted-but-resumable generation
  // behind the EmptyStateView. Rehydrate the outline shell from the stored
  // durable task; storage is client-only, so read it in an effect to keep the
  // server and hydration renders identical.
  useEffect(() => {
    if (resolvedPresentationId) return;
    const storedTask = findResumableGenerationTask();
    if (!storedTask?.sourcePresentationId) return;
    // The auto-bridge submit is only for an outline stream run by a fresh
    // compose flow; a rehydrated interrupted task must be resumed explicitly
    // through the banner, never auto-fired.
    autoSubmittedRef.current = true;
    dispatch(setPresentationId(storedTask.sourcePresentationId));
  }, [resolvedPresentationId, dispatch]);

  if (!resolvedPresentationId) {
    return <EmptyStateView />;
  }

  const task = storedTask?.sourcePresentationId === resolvedPresentationId ? storedTask : null;
  const sourceMode = task?.authoredRequest?.sourceMode;
  const immutable = preserveSource || sourceMode === "source_content_restyle" || sourceMode === "raster_reconstruction";
  const resume = task?.taskId && task.status === "retryable-error";
  const streaming = streamState.isStreaming || streamState.isLoading;
  const preparing = streaming || loadingState.isLoading;
  const awaitingAuto = auto && !loadingState.message;
  const streamFailed = !preparing && !awaitingAuto && !outlines.length;
  const canReview = !auto && !preparing && !startRecovery && !task?.taskId && outlines.length > 0;
  const editing = canReview && !immutable && editingId === resolvedPresentationId;
  const hasEmptyPage = !immutable && outlines.some((item) => !item.content?.trim());
  const stage = editing ? copy.editingLabel
    : startRecovery || resume ? copy.recovery
    : streaming && !sourceSvgAutoReady ? tA2b("outlineInProgress")
    : loadingState.isLoading || awaitingAuto || task?.taskId ? copy.admission
    : tA2b("viewOutline");
  const status = editing ? copy.editing : loadingState.message || (streaming && !sourceSvgAutoReady ? copy.building
    : awaitingAuto ? copy.preparing
    : streamFailed ? copy.failed
    : immutable ? copy.original
    : task?.taskId ? copy.reopen : copy.reviewing);

  return (
    <>
      <GenerationPreparation
        presentationId={resolvedPresentationId}
        stage={stage}
        status={status}
        busy={preparing || awaitingAuto}
        progressLabel={slideProgress ?? (streaming && outlines.length ? copy.count(outlines.length) : undefined)}
        actions={!preparing && !editing && <>
          {startRecovery ? (
            <Button onClick={() => void handleSubmit()}>
              {startRecovery === "receipt" ? tA2b("checkAdmissionForTheSameRequest") : tA2b("retryTheSameRequest")}
            </Button>
          ) : auto && loadingState.message ? (
            <Button variant="outline" onClick={() => router.replace(`/outline?id=${encodeURIComponent(resolvedPresentationId)}`)}>{tA2b("reviewRequest")}</Button>
          ) : streamFailed ? (
            <Button variant="outline" onClick={streamState.retry}>{tA2b("reloadOutline")}</Button>
          ) : !auto && !resume && <>
            {canReview && !immutable && <Button variant="outline" onClick={() => setEditingId(resolvedPresentationId)}>{tA2b("editOutline")}</Button>}
            <Button disabled={canReview && hasEmptyPage} onClick={() => void handleSubmit()}>
              {task?.taskId ? copy.reopen : tA2b("createAsShown")}
            </Button>
          </>}
        </>}
      >
        <ResumeGenerationBanner
          presentationId={resolvedPresentationId}
          suppressed={preparing || editing || Boolean(startRecovery)}
          onResume={() => void handleSubmit()}
        />
        {!auto && masterEnabled && !preparing && !startRecovery && !editing && !task?.taskId && <MasterSelectionSummary
          templateName={tA2b("aiAuthoredStyle")}
          selection={companyStandard}
          onOpen={openMasterDesigner}
        />}
        {editing ? <OutlineContent
          key={resolvedPresentationId}
          outlines={outlines}
          onCancel={() => setEditingId(null)}
          onApply={(next) => { dispatch(setOutlines(next)); setEditingId(null); }}
        /> : outlines.length > 0 && (
          <details open={!auto} className="devax-panel px-4 py-3">
            <summary className="cursor-pointer text-sm font-semibold">{copy.count(outlines.length)}</summary>
            <ol className="mt-2 max-h-[40dvh] divide-y divide-slate-100 overflow-y-auto">
              {outlines.map((item, index) => (
                <li key={index} className="flex items-start gap-3 py-3 text-sm leading-6">
                  <span className="min-w-7 rounded bg-[var(--devax-selected)] text-center font-medium tabular-nums text-[var(--devax-primary-strong)]">{index + 1}</span>
                  <p className="min-w-0 whitespace-pre-wrap break-words text-slate-700">{item.content}</p>
                </li>
              ))}
            </ol>
            {canReview && hasEmptyPage && <p role="status" className="mt-2 text-xs text-red-700">{copy.empty}</p>}
          </details>
        )}
      </GenerationPreparation>
      {!auto && masterEnabled && <MasterDesignerDialog
        open={masterDesignerOpen}
        onOpenChange={setMasterDesignerOpen}
        onApplied={applyPublishedMaster}
        selectedMasterId={companyStandard?.masterId ?? null}
      />}
    </>
  );
};

export default OutlinePage;
