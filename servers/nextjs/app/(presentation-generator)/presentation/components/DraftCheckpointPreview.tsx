"use client";

import { useId, useMemo, useState } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { isGenerationStalled, minutesSince } from "../../services/api/generation-activity-model";
import { useGenerationCopy } from "../../generation-workspace/generationCopy";
import { normalizeGenerationStage } from "../workspace/generationProgressSteps";
import { draftFinished, draftStopped, useDraftCheckpoint, type DraftCheckpointProps } from "./useDraftCheckpoint";
import { GENERATION_RESUMABLE_STATUSES, isGenerationFailureStatus } from "../workspace/generationFailure";
import GenerationFailurePanel from "./GenerationFailurePanel";
import DraftSlideGrid from "./DraftSlideGrid";
import { deriveDraftTiles, draftImageUrl } from "./draftGridModel";

type Translate = ReturnType<typeof useTranslations<"generationActivity">>;
function stageLabel(t: Translate, stage: string): string {
  switch (stage) {
    case "author": return t("draft.stageAuthor");
    case "render": return t("draft.stageRender");
    case "quality": return t("draft.stageQuality");
    case "vqa": return t("draft.stageVqa");
    default: return t("draft.stageOther");
  }
}
function qualityLabel(t: Translate, quality: string): string {
  switch (quality) {
    case "verified": return t("draft.qualityVerified");
    case "review_pending": return t("draft.qualityReviewPending");
    case "failed": return t("draft.qualityFailed");
    case "passed": return t("draft.qualityPassed");
    case "blocked": return t("draft.qualityBlocked");
    case "draft": return t("draft.qualityDraft");
    default: return t("draft.qualityUnconfirmed");
  }
}

export default function DraftCheckpointPreview(props: DraftCheckpointProps) {
  // Remount before painting when an observed attempt replaces an older one.
  return <AttemptPreview key={JSON.stringify([props.presentationId, props.operationId])} {...props} />;
}

function AttemptPreview(props: DraftCheckpointProps) {
  const { presentationId } = props;
  const t = useTranslations("generationActivity");
  const steps = useTranslations("presentationGenerationProgress");
  const recovery = useTranslations("generationFailure");
  const copy = useGenerationCopy();
  const recoveryId = useId();
  const { draft, clockOffsetMs, loadFailed, waitingForJob, terminal, reload, refresh } = useDraftCheckpoint(props);
  const [selection, setSelection] = useState<{ jobId: string; index: number } | null>(null);
  const [failedPageKey, setFailedPageKey] = useState<string | null>(null);
  const tiles = useMemo(() => draft ? deriveDraftTiles(draft.pages, draft.totalPages) : [], [draft]);
  const failedPages = useMemo(() => new Set(draft?.pages
    .filter((page) => [page.author, page.render, page.persist, page.quality].includes("failed"))
    .map((page) => page.index)), [draft]);
  const refreshButton = <Button type="button" variant="outline" size="sm" onClick={() => {
    setFailedPageKey(null);
    reload();
  }}>{t("draft.refreshStatus")}</Button>;
  if (!draft) {
    if (!loadFailed && !waitingForJob) return null;
    return <div className="flex min-h-0 min-w-0 flex-1 flex-wrap items-center justify-center gap-3 overflow-auto bg-slate-50 p-4 text-sm text-slate-700">
      {loadFailed ? <>
        <p role="alert">{t("draft.loadFailed")}</p>
        <Button variant="outline" size="sm" onClick={reload}>{t("draft.reload")}</Button>
      </> : <p role="status">{copy.firstDraft}</p>}
    </div>;
  }
  const selected = selection?.jobId === draft.jobId ? selection.index : null;
  const page = selected === null ? null : tiles[selected];
  const stopped = draftStopped(draft);
  const finished = draftFinished(draft);
  const imageUrl = page?.state === "rendered" ? draftImageUrl(presentationId, draft.jobId, page.index, page.pageVersion) : null;
  const count = (stage: "author" | "render" | "persist") => draft.pages.filter((item) => item[stage] === "completed").length;
  const nowMs = Date.now() + clockOffsetMs;
  const running = !finished && !terminal;
  const progressMinutes = running ? minutesSince(draft.lastProgressAt ?? null, nowMs) : null;
  const stalled = running && isGenerationStalled(
    { state: "running", lastProgressAt: draft.lastProgressAt ?? null, startedAt: null }, nowMs);
  const quota = draft.stopCode?.includes("quota") || draft.stopCode?.includes("budget")
    || draft.stopCode === "retry_amplification_ceiling_exceeded";
  // The class message replaces the generic stop text; an unclassified failure keeps the old text but still offers resume.
  const cancelled = draft.operationState === "cancelled";
  const failurePanel = stopped && draft.operationId && (cancelled || isGenerationFailureStatus(draft.operationState))
    ? <GenerationFailurePanel id={recoveryId} operationId={draft.operationId} failureClass={cancelled ? null : draft.stopClass}
      fallbackText={quota ? t("draft.stopQuota") : t("draft.stopGeneric")}
      resumable={(GENERATION_RESUMABLE_STATUSES as readonly string[]).includes(draft.operationState)} />
    : null;
  const stageId = normalizeGenerationStage(draft.stage);
  const stage = stageId === "persist" || stageId === "checkpoint" ? steps("step_persist")
    : stageId === "publication" ? steps("step_publish") : stageId ? stageLabel(t, stageId) : null;
  const state = stopped ? t("draft.stateStopped") : finished ? t("draft.stateDone")
    : !running ? null : draft.operationState === "cancelling" ? t("cancelling")
    : draft.operationState === "queued" ? t("queuedNoPosition") : t("draft.stateRunning");
  const openPage = (index: number) => {
    setSelection({ jobId: draft.jobId, index });
    setFailedPageKey(null);
  };
  return <section aria-label={t("draft.aria")} className="min-h-0 min-w-0 flex-1 overflow-y-auto overscroll-contain border-b border-slate-200 bg-slate-50 p-3 md:border-b-0 md:border-r md:p-4">
    <div className="devax-panel mb-3 space-y-2 p-3 text-sm text-slate-800">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="font-semibold">{t("draft.heading")}</h2>
        {refreshButton}
      </div>
      <div role="status" className="flex flex-wrap items-center gap-2">
        {state && <span className={`devax-status ${stopped ? "devax-status--warning" : "devax-status--info"}`}>{state}</span>}
        {stage && <span className="font-medium">{stage}</span>}
        {progressMinutes !== null && <span className="text-xs text-slate-600" data-testid="draft-last-progress">{progressMinutes < 1 ? t("lastProgressJustNow") : t("lastProgress", { minutes: progressMinutes })}</span>}
      </div>
      {tiles.length > 0 && <dl className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-600">
        {(["author", "render", "persist"] as const).map((id) => (
          <div key={id} className="flex gap-1">
            <dt>{steps(`step_${id}`)}</dt><dd className="tabular-nums">{count(id)}/{tiles.length}</dd>
          </div>
        ))}
      </dl>}
      {tiles.some((tile) => tile.state === "rendered") &&
        <p className="text-xs leading-5 text-slate-600">{t("draft.noteSaved")}</p>}
      {stalled && progressMinutes !== null && <p className="mt-1 font-medium text-amber-900" role="status" data-testid="draft-stalled">{t("stalled", { minutes: progressMinutes })}</p>}
      {stopped && (failurePanel ?? <p className="mt-1">{quota ? t("draft.stopQuota") : t("draft.stopGeneric")}</p>)}
      {loadFailed && <p role="alert" className="mt-1">{t("draft.staleResult")}</p>}
    </div>
    {!tiles.length ? running && <p role="status" className="p-3 text-sm">{copy.firstDraft}</p>
      : !page ? <DraftSlideGrid key={draft.jobId} presentationId={presentationId} jobId={draft.jobId}
        tiles={tiles} stopped={!running} failedPages={failedPages} refresh={refresh}
        qualityLabel={(quality) => qualityLabel(t, quality)} onOpen={openPage} />
      : <>
      <div className="mb-3 flex flex-wrap items-center gap-2">
        <Button variant="outline" size="sm" onClick={() => setSelection(null)}>{t("draft.backToGrid")}</Button>
        <label className="text-sm" htmlFor="draft-preview-page">{t("draft.pageLabel")}</label>
        <select id="draft-preview-page" value={page.index} className="devax-input max-w-full text-sm"
          onChange={(event) => openPage(Number(event.target.value))}>
          {tiles.map((item) => <option key={item.index} value={item.index}>
            {t("draft.pageOption", { page: item.index + 1, total: tiles.length })}
          </option>)}
        </select>
        <span className="text-xs text-slate-600">{t("draft.pageQuality", { quality: qualityLabel(t, page.quality) })}</span>
      </div>
      {failedPages.has(page.index) && <div className="mb-3 flex flex-wrap items-center gap-2 text-sm">
        <p role="status" className="text-red-700">{copy.pageFailed(page.index + 1)}</p>
        {failurePanel && <a href={`#${recoveryId}`} className="font-medium underline">{recovery("panel.aria")}</a>}
      </div>}
      {!imageUrl ? <div role="status" className="p-4 text-sm text-slate-700">
        {!running ? t("draft.imageStopped", { page: page.index + 1 }) : t("draft.imagePending", { page: page.index + 1 })}
      </div>
        : failedPageKey === imageUrl ? <div role="alert" className="p-4 text-sm text-red-700">
          <p>{t("draft.imageFailed")}</p>
          <Button variant="outline" size="sm" onClick={() => { setFailedPageKey(null); reload(); }}>{t("draft.imageReload")}</Button>
        </div>
          : <img key={imageUrl} src={imageUrl} alt={t("draft.imageAlt", { page: page.index + 1 })} loading="eager" onError={() => setFailedPageKey(imageUrl)} className="h-auto w-full bg-white shadow-sm" />}
    </>}
  </section>;
}
