"use client";
import CommonHeaderDesignInput from "./CommonHeaderDesignInput";
import { hasCommonHeader } from "@/lib/common-header-design";

import { useTranslations as useA2bTranslations } from "next-intl";
/**
 * Upload entry experience: a centered creation composer followed by a
 * container-responsive template catalog. Generation behavior remains owned by
 * useUploadPageState; this component only reorganizes the interaction surface.
 */

import React, { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { ArrowDown, ArrowUp, ChevronDown, LayoutTemplate } from "lucide-react";
import { useTranslations } from "next-intl";
import { useSearchParams } from "next/navigation";
import { useDispatch, useSelector } from "react-redux";

import Wrapper from "@/components/Wrapper";
import { Button } from "@/components/ui/button";
import { useUploadLimits } from "@/lib/use-upload-limits";
import { cn } from "@/lib/utils";
import {
  setPptGenUploadState,
  setSourceContentMode,
} from "@/store/slices/presentationGenUpload";
import type { RootState } from "@/store/store";
import { isAuthoredVnextMasterEnabled } from "@/lib/authored-vnext/master/contracts";
import { AuthoredVnextMasterClient } from "@/lib/authored-vnext/master/client";
import { clearLastUsedMasterId } from "@/lib/authored-vnext/master/selection-storage";

import TemplateSelection from "../../outline/components/TemplateSelection";
import MasterCatalogDialog from "../../authored-vnext/master-setup/MasterCatalogDialog";
import { ConfigurationSelects } from "./ConfigurationSelects";
import { PromptInput } from "./PromptInput";
import { LocalPromptSamples } from "./LocalPromptSamples";
import SupportingDoc from "./SupportingDoc";
import SvgDesignReferenceInput from "./SvgDesignReferenceInput";
import SvgTemplatePicker from "./SvgTemplatePicker";
import { abortDocumentProcessing } from "./upload-page/abortDocumentProcessing";
import { useSupportingFiles } from "./upload-page/useSupportingFiles";
import SourceContentLossDialog from "./upload-page/SourceContentLossDialog";
import GenerationGuardDialog from "./upload-page/GenerationGuardDialog";
import RasterSourceReview from "./upload-page/RasterSourceReview";
import { useUploadPageState } from "./upload-page/useUploadPageState";
import { useMasterCatalogController } from "./upload-page/useMasterCatalogController";
import { validateSourceContentFiles } from "../../services/api/source-content/contract";
import { AUTH_SESSION_EXPIRED_EVENT } from "../../services/api/api-error-handler";
import { SourceAnalysisStatus, SourceAttachmentOptions } from "./upload-page/SourceAttachmentOptions";
import { useUploadComposerCopy } from "./upload-page/useUploadComposerCopy";
import SelectedStyleSummary from "./SelectedStyleSummary";
import UploadDesignGallery from "./UploadDesignGallery";
import { GenerationPreparation } from "../../generation-workspace/GenerationPreparation";
import { useGenerationWorkspace } from "../../generation-workspace/GenerationWorkspaceProvider";
import { PreviousAttemptNotice } from "./upload-page/PreviousAttemptNotice";

const masterClient = new AuthoredVnextMasterClient();
const UPLOAD_PROMPT_DRAFT_KEY = "upload-composer";
// File objects stay in memory for the lifetime of the account's workspace.
const attachmentDrafts = new WeakMap<object, {
  files: File[];
  preserve: boolean;
  rewrite: boolean;
}>();

export interface UploadPageProps {
  /** Component harness seam; production keeps the environment feature gate. */
  masterFeatureEnabled?: boolean;
  recentWork?: { id: string; label: string };
}

const UploadComposer = ({
  masterFeatureEnabled = isAuthoredVnextMasterEnabled(),
  recentWork,
  previousId,
}: UploadPageProps & { previousId: string | null }) => {
  const tA2b = useA2bTranslations("uploadExtras");
  const t = useTranslations("upload");
  const copy = useUploadComposerCopy();
  const attachmentDescriptionId = useId();
  const workspace = useGenerationWorkspace();
  const draftScope = previousId ? undefined : workspace?.views.current;
  const [restoredAttachments] = useState(() =>
    draftScope && !workspace?.pendingAdmission ? attachmentDrafts.get(draftScope) : undefined,
  );
  const promptEditedOrRestored = useRef(false);
  const uploadLimits = useUploadLimits();
  const dispatch = useDispatch();
  const selectedThemeId = useSelector(
    (state: RootState) => state.pptGenUpload.selectedTheme
  );
  const authoredStyle = useSelector(
    (state: RootState) => state.pptGenUpload.authoredStyle,
  );
  const companyStandard = useSelector(
    (state: RootState) => state.pptGenUpload.companyStandard
  );
  const sourceContentMode = useSelector(
    (state: RootState) => state.pptGenUpload.sourceContentMode,
  );
  const [reviewBeforeGeneration, setReviewBeforeGeneration] = useState(false);
  const [designOpen, setDesignOpen] = useState(false);
  const showDesignOptions = (open: boolean) => {
    setDesignOpen(open);
    window.requestAnimationFrame(() => {
      const target = document.getElementById(open ? "authored-style-catalog" : "upload-design-toggle");
      target?.focus({ preventScroll: true });
      target?.scrollIntoView({ block: open ? "start" : "center" });
    });
  };
  const [rewriteRequested, setRewriteRequested] = useState(restoredAttachments?.rewrite ?? false);

  const updateAttachmentDraft = (files: File[], preserve: boolean, rewrite: boolean) => {
    if (draftScope && !workspace?.pendingAdmission) {
      if (files.length) attachmentDrafts.set(draftScope, { files, preserve, rewrite });
      else attachmentDrafts.delete(draftScope);
    }
    setRewriteRequested(rewrite);
    dispatch(setSourceContentMode(preserve));
  };

  useEffect(() => {
    if (restoredAttachments) dispatch(setSourceContentMode(restoredAttachments.preserve));
  }, [dispatch, restoredAttachments]);

  const {
    files,
    filesRef,
    replaceFiles,
    addFiles,
    attachmentIssues,
    isDragOver,
    handleCardDragOver,
    handleCardDragLeave,
    handleCardDrop,
  } = useSupportingFiles({
    initialFiles: restoredAttachments?.files,
    onFilesChange: (nextFiles) => {
      updateAttachmentDraft(nextFiles, validateSourceContentFiles(nextFiles) === null, false);
    },
  });
  const canPreserve = validateSourceContentFiles(files) === null;
  const roleRequired = files.length > 0 && !sourceContentMode && !rewriteRequested;
  const activeMaster = sourceContentMode ? null : companyStandard;
  const analysisSourceFile = useMemo(
    () => files.find((file) => /\.(?:ppt|pptx)$/i.test(file.name)) ?? null,
    [files],
  );

  const {
    masterCatalogOpen,
    setMasterCatalogOpen,
    masterCatalogEntryMode,
    resumeAnalysisId,
    openMasterCatalog,
    openAiMasterImport,
    selectAiMasterSource,
    rememberAnalysis,
    applyMaster,
    clearMaster,
    masterSelectionEpochRef,
  } = useMasterCatalogController({
    dispatch,
    files,
    replaceFiles,
    analysisSourceFile,
    uploadLimits,
  });

  useEffect(() => {
    if (!masterFeatureEnabled) return;
    // Company-standard selection is document-scoped. A fresh upload must never
    // inherit browser state created by another user, automation, or document.
    ++masterSelectionEpochRef.current;
    dispatch(setPptGenUploadState({ companyStandard: null }));
    clearLastUsedMasterId();
  }, [dispatch, masterFeatureEnabled, masterSelectionEpochRef]);

  const {
    config,
    previousGenerationAttempt,
    generationAttemptActive,
    recoverCreate,
    rasterRetryAvailable,
    rasterAdvancedReview,
    setRasterAdvancedReview,
    retryRasterAnalysis,
    editGenerationRequest,
    handleConfigChange,
    loadingState,
    canCancelDocumentProcessing,
    decomposeAbortControllerRef,
    handleGeneratePresentation,
    handleReviewOutline,
    isMasterResolving,
    masterAdmissionError,
    sourceContentSummary,
    sourceContentCanvas,
    isSourceContentAnalyzing,
    imageOnlyDecision,
    sourceContentLossPrompt,
    resolveSourceContentLossPrompt,
    generationGuard,
    rasterReview,
    rasterAnalysisMode,
    canAutoPreserveExistingRaster,
    autoPreserveExistingRaster,
    rasterPage,
    isRasterPageLoading,
    loadRasterPage,
    saveRasterReview,
    setRasterPageMode,
    selectRecommendedRasterPages,
    preserveRasterDeck,
    confirmRasterInventory,
    approveRasterReview,
  } = useUploadPageState({
    files,
    filesRef,
    rewriteRequested,
    selectedThemeId,
    masterFeatureEnabled,
    onMasterRequired: () => openMasterCatalog(),
  });
  const isNewRequest = !previousGenerationAttempt.requestedId && !workspace?.pendingAdmission;
  const savedPrompt = workspace?.drafts[UPLOAD_PROMPT_DRAFT_KEY]?.draft;
  useEffect(() => {
    if (!isNewRequest || generationAttemptActive || promptEditedOrRestored.current || savedPrompt === undefined) return;
    promptEditedOrRestored.current = true;
    if (!config.prompt) handleConfigChange("prompt", savedPrompt);
  }, [config.prompt, generationAttemptActive, handleConfigChange, isNewRequest, savedPrompt]);

  const changePrompt = (prompt: string) => {
    promptEditedOrRestored.current = true;
    handleConfigChange("prompt", prompt);
    if (isNewRequest) workspace?.setDraft(UPLOAD_PROMPT_DRAFT_KEY, prompt);
  };

  useEffect(() => {
    const invalidateDraft = () => {
      promptEditedOrRestored.current = true;
      replaceFiles([]);
      if (draftScope) attachmentDrafts.delete(draftScope);
      handleConfigChange("prompt", "");
    };
    window.addEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidateDraft);
    window.addEventListener("presenton:auth-logout", invalidateDraft);
    return () => {
      window.removeEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidateDraft);
      window.removeEventListener("presenton:auth-logout", invalidateDraft);
    };
  }, [draftScope, handleConfigChange, replaceFiles]);

  useEffect(() => {
    if (!generationAttemptActive && files.length === 0 && sourceContentMode) {
      dispatch(setSourceContentMode(false));
    }
  }, [dispatch, files.length, sourceContentMode, generationAttemptActive]);

  // A master is optional.  Only a previously selected master that failed
  // published-head resolution blocks retrying the authored request.
  const masterBlocksGeneration = !sourceContentMode && Boolean(masterAdmissionError);
  const generationBusy = loadingState.isLoading || isMasterResolving;

  const designIssue = config.svgTemplatePin && config.svgTemplateCapabilityState !== "available"
    ? config.svgTemplateCapabilityState === "checking" ? copy.checkingTemplate : copy.checkTemplate
    : config.svgDesignReferencePending ? copy.pendingReference : null;
  const generationDisabled = (!config.prompt.trim() && files.length === 0)
    || roleRequired || generationBusy || previousGenerationAttempt.blocked || Boolean(designIssue);
  const sourceDecision = imageOnlyDecision ?? (sourceContentLossPrompt ? resolveSourceContentLossPrompt : null);

  const handlePrimaryGenerate = useCallback(() => {
    if (generationDisabled) return;
    if (masterBlocksGeneration) {
      openMasterCatalog();
      return;
    }
    if (reviewBeforeGeneration) void handleReviewOutline();
    else void handleGeneratePresentation();
  }, [
    generationDisabled,
    handleGeneratePresentation,
    handleReviewOutline,
    masterBlocksGeneration,
    openMasterCatalog,
    reviewBeforeGeneration,
  ]);


  if (generationAttemptActive && rasterReview) return (
    <Wrapper className="max-w-none pb-20">
      <main className="mx-auto max-w-7xl px-4 pt-8 sm:px-6">
        <details className="group mb-4 rounded-lg border border-slate-200 bg-white p-3 text-sm text-slate-700">
          <summary className="devax-focus flex cursor-pointer list-none items-center gap-2 font-medium">
            {tA2b("commonHeaderModeLabel")}
            <ChevronDown aria-hidden="true" className="h-4 w-4 group-open:rotate-180" />
          </summary>
          <div className="mt-3 flex flex-wrap items-center gap-3">
            <label htmlFor="raster-common-header-mode">{tA2b("commonHeaderModeLabel")}</label>
            <select id="raster-common-header-mode" value={config.commonHeaderMode ?? "uniform"} onChange={(event) => handleConfigChange("commonHeaderMode", event.target.value)} className="rounded border border-slate-200 bg-white px-2 py-1.5">
              <option value="uniform">{tA2b("commonHeaderModeUniform")}</option>
              <option value="reduced">{tA2b("commonHeaderModeReduced")}</option>
              <option value="free">{tA2b("commonHeaderModeFree")}</option>
            </select>
            {hasCommonHeader(config.commonHeaderMode) ? <label className="flex items-center gap-1.5"><input type="checkbox" checked={config.commonHeaderCoverException ?? false} onChange={(event) => handleConfigChange("commonHeaderCoverException", event.target.checked)} />{tA2b("commonHeaderCoverException")}</label> : null}
            <span className="text-slate-500">{tA2b("commonHeaderRasterPreservationNote")}</span>
            {(config.commonHeaderMode ?? "uniform") === "uniform" ? <CommonHeaderDesignInput config={config} onConfigChange={handleConfigChange} /> : null}
            {hasCommonHeader(config.commonHeaderMode) && rasterReview.pages.some((page) => page.renderMode === "full_page_preserve") ? <p className="basis-full text-amber-700" role="alert">{tA2b("commonHeaderRasterUniformUnavailable")}</p> : null}
          </div>
        </details>
        <RasterSourceReview
          analysis={rasterReview}
          variant={rasterAnalysisMode === "auto_redesign" ? "redesign" : "manual"}
          page={rasterPage}
          isLoadingPage={isRasterPageLoading}
          onLoadPage={loadRasterPage}
          onSaveReview={saveRasterReview}
          onSetPageMode={setRasterPageMode}
          onSelectRecommendedPages={selectRecommendedRasterPages}
          onPreserveDeck={preserveRasterDeck}
          onAutoPreserveAndGenerate={canAutoPreserveExistingRaster ? autoPreserveExistingRaster : undefined}
          onConfirmInventory={confirmRasterInventory}
          onApprove={approveRasterReview}
        />
      </main>
    </Wrapper>
  );

  if (generationAttemptActive) return (
    <GenerationPreparation
      status={sourceDecision ? copy.reviewSource : isSourceContentAnalyzing ? copy.analyzing : loadingState.message || t("generating")}
      busy={loadingState.isLoading && !sourceDecision}
      progressLabel={isSourceContentAnalyzing ? undefined : loadingState.progressLabel}
      detail={isSourceContentAnalyzing ? undefined : loadingState.extra_info}
      actions={<>
        {canCancelDocumentProcessing && <Button variant="outline" onClick={() => abortDocumentProcessing(decomposeAbortControllerRef.current)}>{tA2b("cancelDocumentProcessing")}</Button>}
        {!generationBusy && !sourceDecision && (rasterRetryAvailable
          ? <Button onClick={() => void retryRasterAnalysis()}>{tA2b("checkAnalysisStatusAgain")}</Button>
          : loadingState.awaitingReceipt
            ? <Button onClick={() => void recoverCreate()}>{tA2b("checkAdmissionAndContinue")}</Button>
            : <Button variant="outline" onClick={editGenerationRequest}>{tA2b("editRequest")}</Button>)}
      </>}
    >
      {sourceContentSummary && !isSourceContentAnalyzing && (
        <SourceAnalysisStatus summary={sourceContentSummary} analyzing={false} showWarnings={false} />
      )}
      {sourceDecision && (
        <section className="space-y-3 rounded-xl border border-amber-200 bg-amber-50 p-4" data-testid="source-content-loss-dialog">
          <p className="text-sm text-amber-900" role="alert">
            {imageOnlyDecision ? copy.imageOnlyRisk : copy.fallbackWarning}
          </p>
          <div className="devax-actions flex flex-wrap gap-2">
            <button type="button" className="devax-btn devax-btn--ghost" onClick={() => sourceDecision(false)} data-testid="source-content-loss-cancel">
              {tA2b("cancel")}
            </button>
            <button type="button" className="devax-btn devax-btn--primary" onClick={() => sourceDecision(true)} data-testid="source-content-loss-confirm">
              {imageOnlyDecision ? copy.reconstruct : copy.keepImages}
            </button>
          </div>
        </section>
      )}
    </GenerationPreparation>
  );

  return (
    <Wrapper className="max-w-none pb-20">
      <PreviousAttemptNotice attempt={previousGenerationAttempt} />

      <main className="px-4 sm:px-6 lg:px-10" inert={previousGenerationAttempt.blocked || generationBusy} aria-busy={previousGenerationAttempt.blocked && !previousGenerationAttempt.error}>
        <section
          className="flex flex-col items-center pt-6 md:pt-9"
          aria-labelledby="upload-hero-title"
        >
          <div className="w-full max-w-[880px] text-center">
            <h1
              id="upload-hero-title"
              className="text-[28px] font-semibold leading-tight tracking-[-0.04em] text-slate-950 md:text-[40px] md:leading-[1.2]"
            >
              {t("simplify.title")}
            </h1>
            <p className="mx-auto mt-4 max-w-xl text-sm leading-6 text-slate-500 sm:text-base">
              {t("simplify.description")}
            </p>
          </div>

          <div
            className={cn(
              "mt-5 w-full rounded-3xl border bg-white p-3 transition-colors sm:p-5",
              isDragOver
                ? "border-violet-300 ring-4 ring-violet-100/60"
                : "border-slate-200/90"
            )}
            style={{
              inlineSize: "min(880px, 100%)",
              minBlockSize: 114,
              boxShadow: "0 12px 40px -16px rgb(15 23 42 / 14%)",
            }}
            onDragOver={handleCardDragOver}
            onDragLeave={handleCardDragLeave}
            onDrop={handleCardDrop}
            data-testid="compose-card"
          >
            {isNewRequest && (
              <LocalPromptSamples prompt={config.prompt} onApply={(text, count) => {
                  changePrompt(text);
                  handleConfigChange("slides", String(count));
                  handleConfigChange("includeTitleSlide", false);
                  handleConfigChange("includeTableOfContents", false);
                }} />
            )}
            <PromptInput
              value={config.prompt}
              onChange={changePrompt}
              onSubmit={handlePrimaryGenerate}
              submitEnabled={!generationDisabled}
              label={
                sourceContentMode ? t("simplify.sourcePromptLabel") : undefined
              }
              placeholder={
                sourceContentMode
                  ? copy.sourcePrompt
                  : t("simplify.promptPlaceholder")
              }
            />

            <div className="mt-2 space-y-2">
              <SupportingDoc
                files={files}
                onFilesChange={replaceFiles}
                onFilesAdded={addFiles}
                attachmentDescriptionId={attachmentDescriptionId}
                compact
              />
              <div id={attachmentDescriptionId} aria-live="polite" aria-atomic="true">
                <p className={cn("text-xs", isDragOver ? "font-semibold text-violet-700" : "text-slate-600")}>
                  {isDragOver ? copy.dropFiles : files.length > 0 ? copy.attachmentCount(files.length) : copy.attachmentHint}
                </p>
                {attachmentIssues.length > 0 && (
                  <ul className="mt-1 list-inside list-disc text-sm text-amber-800">
                    {attachmentIssues.map((issue) => <li key={issue}>{issue}</li>)}
                  </ul>
                )}
              </div>
              {files.length > 0 && (
                <SourceAttachmentOptions
                  canPreserve={canPreserve}
                  preserving={sourceContentMode}
                  rewriting={!sourceContentMode && rewriteRequested}
                  onSelect={(preserve) => updateAttachmentDraft(files, preserve, !preserve)}
                />
              )}
              {sourceContentMode && (
                <SourceAnalysisStatus
                  summary={sourceContentSummary}
                  analyzing={isSourceContentAnalyzing}
                  masterPaused={Boolean(companyStandard)}
                />
              )}
            </div>

            <div className="mt-4 border-t border-slate-100 pt-4">
              <SelectedStyleSummary
                config={config}
                expanded={designOpen}
                onChange={() => showDesignOptions(!designOpen)}
              />
              {designIssue && (
                <p className="mb-3 text-sm text-amber-800" role="status">{designIssue}</p>
              )}
            </div>
            <div className="flex flex-col gap-3">
              <fieldset className="min-w-0">
                <legend className="mb-2 text-sm font-semibold text-slate-800">{t("simplify.generationQuality")}</legend>
                <div className="grid gap-2 sm:grid-cols-2">
                  {(["premium", "fast"] as const).map((quality) => {
                    const selected = (config.generationQuality ?? "premium") === quality;
                    return (
                      <label key={quality} className={cn(
                        "flex cursor-pointer items-start gap-2 rounded-xl border px-3 py-2 text-sm",
                        selected ? "border-violet-500 bg-violet-50 text-violet-900" : "border-slate-200 text-slate-700 hover:bg-slate-50",
                      )}>
                        <input
                          type="radio"
                          name="generation_quality"
                          value={quality}
                          checked={selected}
                          onChange={() => handleConfigChange("generationQuality", quality)}
                          className="devax-focus mt-1 accent-violet-700"
                        />
                        <span>
                          <span className="font-semibold">{t(`simplify.${quality}Quality`)}</span>
                          <span className="block text-xs text-slate-600">{t(`simplify.${quality}QualityDescription`)}</span>
                        </span>
                      </label>
                    );
                  })}
                </div>
              </fieldset>
              <div className="min-w-0">
                  <ConfigurationSelects
                    config={config}
                    onConfigChange={handleConfigChange}
                    sourceContentMode={sourceContentMode}
                    authoredStyle={authoredStyle}
                    hasCompanyStandard={Boolean(activeMaster)}
                    sourceDocumentCanvas={sourceContentCanvas}
                >
                  <label className="flex items-start gap-2 text-sm text-slate-700">
                    <input
                      type="checkbox"
                      checked={reviewBeforeGeneration}
                      onChange={(event) => setReviewBeforeGeneration(event.target.checked)}
                      data-testid="review-outline-checkbox"
                      className="devax-focus mt-1 accent-violet-700"
                    />
                    <span>
                      {t("simplify.reviewBeforeCreate")}
                    <span className="block text-xs text-slate-500">
                      {sourceContentMode && !config.svgTemplatePin && !config.sourceCanvas
                        ? t("simplify.reviewSourcePages")
                        : t("simplify.reviewBeforeCreateDescription")}
                    </span>
                    </span>
                  </label>
                  {sourceContentMode && !config.svgTemplatePin && !config.sourceCanvas && (
                    <label className="flex items-start gap-2 text-sm text-slate-700">
                      <input type="checkbox" className="mt-1" checked={rasterAdvancedReview}
                        onChange={(event) => setRasterAdvancedReview(event.target.checked)} />
                      <span>{tA2b("advancedOptionReviewEveryRegionManually")}</span>
                    </label>
                  )}
                </ConfigurationSelects>
              </div>
              <div className="flex flex-col items-stretch gap-2 sm:flex-row sm:items-center sm:justify-end">
                {!generationDisabled && (
                  <span className="hidden text-xs text-slate-600 sm:inline">{copy.createShortcut}</span>
                )}
                <button
                  type="button"
                  className="devax-btn devax-btn--primary min-h-11 justify-center"
                  onClick={handlePrimaryGenerate}
                  disabled={generationDisabled}
                  data-testid="generate-presentation-button"
                >
                  <ArrowUp className="h-4 w-4" aria-hidden="true" />
                  {loadingState.isLoading ? t("generating") : t("simplify.createPresentation")}
                </button>
              </div>
            </div>

            {masterBlocksGeneration ? (
              <div
                className="mt-3 flex flex-wrap items-center justify-between gap-3 rounded-xl border border-rose-200 bg-rose-50 px-3 py-2.5 text-sm text-rose-900"
                role="alert"
                data-testid="master-admission-error"
              >
                <span>{t("master.unavailable")}</span>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  onClick={openMasterCatalog}
                  className="shrink-0 border-rose-300 bg-white text-rose-800 hover:bg-rose-100"
                >
                  {t("master.choose")}
                </Button>
              </div>
            ) : null}
          </div>
          {recentWork && (
            <a
              href={`#${recentWork.id}`}
              className="devax-focus mt-3 inline-flex min-h-11 items-center gap-2 rounded-xl px-3 text-sm font-medium text-slate-700 hover:bg-slate-100"
            >
              {recentWork.label}
              <ArrowDown className="h-4 w-4" aria-hidden="true" />
            </a>
          )}
        </section>

        <UploadDesignGallery expanded={designOpen} onDone={() => showDesignOptions(false)}>
          <SvgTemplatePicker
            config={config}
            onConfigChange={handleConfigChange}
            sourceContentMode={sourceContentMode}
            hasCompanyMaster={Boolean(activeMaster)}
          />
          <SvgDesignReferenceInput
            config={config}
            onConfigChange={handleConfigChange}
            disabled={Boolean(config.svgTemplatePin || activeMaster)}
            templateInUse={Boolean(config.svgTemplatePin)}
          />
        {/* A source-content restyle never applies a company standard. */}
        {masterFeatureEnabled && !sourceContentMode ? (
          <section
            className="mx-auto mt-6 max-w-[1080px]"
            aria-labelledby="upload-master-title"
            data-testid="upload-master-selection"
          >
            <div className="flex flex-col gap-4 rounded-2xl border border-slate-200/80 bg-white px-5 py-4 sm:flex-row sm:items-center sm:justify-between">
              <div className="flex min-w-0 items-start gap-3">
                <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl bg-violet-50 text-violet-600">
                  <LayoutTemplate className="h-4 w-4" aria-hidden="true" />
                </span>
                <div className="min-w-0">
                  <h2 id="upload-master-title" className="text-sm font-bold text-[#242629]">
                    {t("simplify.useCompanyTemplate")}
                  </h2>
                  {companyStandard ? (
                    <p className="mt-1 break-words text-sm text-slate-500" data-testid="company-standard-summary">
                      {t("master.selected", {
                        name: companyStandard.name,
                        version: companyStandard.revision,
                        layouts: companyStandard.layoutCount,
                      })}
                    </p>
                  ) : (
                    <p className="mt-1 text-sm text-[#737780]">
                      {t("simplify.companyTemplateDescription")}
                    </p>
                  )}
                </div>
              </div>
              <div className="flex shrink-0 flex-wrap gap-2">
                <Button
                  type="button"
                  variant="outline"
                  onClick={() => { rememberAnalysis(null); openAiMasterImport(); }}
                  data-testid="ppt-ai-master-create"
                >
                  {t("master.aiCreate")}
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  onClick={openMasterCatalog}
                  data-testid="open-master-catalog"
                >
                  {companyStandard ? t("master.change") : t("master.choose")}
                </Button>
              </div>
            </div>
          </section>
        ) : null}

        <section className="mx-auto mt-10 max-w-[1080px]">
            <TemplateSelection
              comparisonText={
                designOpen && !sourceContentMode && files.length === 0 && !activeMaster &&
                !config.svgTemplatePin && !config.svgDesignSkillPin &&
                !config.svgDesignReferencePending && !config.svgDesignReferenceSnapshotId
                  ? config.prompt.trim() || undefined
                  : undefined
              }
            />
        </section>
        </UploadDesignGallery>
        {masterFeatureEnabled ? (
          <MasterCatalogDialog
            analysisSourceFile={analysisSourceFile}
            entryMode={masterCatalogEntryMode}
            open={masterCatalogOpen}
            onAnalysisIdChange={rememberAnalysis}
            onAnalysisSourceFileChange={selectAiMasterSource}
            onOpenChange={setMasterCatalogOpen}
            resumeAnalysisId={resumeAnalysisId}
            selectedMasterId={companyStandard?.masterId}
            onApply={applyMaster}
            onClear={clearMaster}
          />
        ) : null}

        <SourceContentLossDialog
          prompt={sourceContentLossPrompt}
          onDecide={resolveSourceContentLossPrompt}
        />
        <GenerationGuardDialog
          prompt={generationGuard.prompt}
          onChoose={(choice) => void generationGuard.choose(choice)}
          onDismiss={generationGuard.dismiss}
        />
      </main>
    </Wrapper>
  );
};

export default function UploadPage(props: UploadPageProps = {}) {
  const previousId = useSearchParams()?.get("previous") || null;
  return <UploadComposer key={previousId ?? ""} previousId={previousId} {...props} />;
}
