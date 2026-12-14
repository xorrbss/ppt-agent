"use client";
import { Loader2, AlertTriangle } from "lucide-react";
import React, { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { useDispatch, useSelector } from "react-redux";

import { RootState } from "@/store/store";
import { usePresentationUndoRedo } from "../hooks/PresentationUndoRedo";
import ToolTip from "@/components/ToolTip";
import {
  clearPresentationData,
  updateTitle,
} from "@/store/slices/presentationGeneration";
import { clearHistory } from "@/store/slices/undoRedoSlice";
import NewSlideButton from "./header/NewSlideButton";
import { cn } from "@/lib/utils";
import CommonHeaderDesignChanger, { existingHeaderDesignReferences, existingHeaderDocumentValues, fullPageHeaderLocked } from "./header/CommonHeaderDesignChanger";
import HeaderTemplateChanger from "./header/HeaderTemplateChanger";
import { resolveAuthoredCanvas } from "@/lib/authored-canvas";
import { isRecord } from "@/lib/guards";
import ExportMenu from "./header/ExportMenu";
import { exportUnavailableReason } from "../workspace/exportAvailability";
import { useWorkspaceExportDownloadView } from "../workspace/WorkspaceExportDownloads";
import HeaderToolbar from "./header/HeaderToolbar";
import GenerationMetrics from "./header/GenerationMetrics";
import HeaderMoreMenu from "./header/HeaderMoreMenu";
import { isSvgPresentation } from "../utils/presentationSource";
import type { SlideManagement } from "../hooks/useSlideManagement";
import { getSlideManagementCopy } from "./slideManagementCopy";
import { useLocale } from "next-intl";
import DashboardNavigationButton from "./header/DashboardNavigationButton";
import PresentationTitleEditor from "./header/PresentationTitleEditor";
import RegenerateConfirmDialog from "./header/RegenerateConfirmDialog";
import ExportReviewConfirmDialog from "./header/ExportReviewConfirmDialog";
import { hasUnreviewedDeckFlow } from "../utils/flaggedSlides";
import { presentationReviewEvidence } from "../workspace/reviewEvidence";
import type { PresentationHeaderFeatureSlots } from "./presentationHeaderTypes";
export type { PresentationHeaderFeatureSlots } from "./presentationHeaderTypes";
import type {
  ExportOperationType,
  WorkspaceCommandDispatcher,
  WorkspacePageRemakeRequester,
  WorkspaceQualityReviewRequester,
} from "../workspace";


const PresentationHeader = ({
  presentation_id,
  isPresentationSaving,
  isPresentationSaveFailed = false,
  currentSlide,
  mutationsEnabled = true,
  workspaceCommandsEnabled = false,
  onWorkspaceCommand,
  onWorkspaceQualityReviewRequest,
  onWorkspacePageRemakeRequest,
  activeExportOperation = null,
  onCanonicalSaved,
  headerFeatures,
  slideManagement,
}: {
  presentation_id: string;
  isPresentationSaving: boolean;
  isPresentationSaveFailed?: boolean;
  currentSlide?: number;
  mutationsEnabled?: boolean;
  workspaceCommandsEnabled?: boolean;
  onWorkspaceCommand?: WorkspaceCommandDispatcher;
  onWorkspaceQualityReviewRequest?: WorkspaceQualityReviewRequester;
  onWorkspacePageRemakeRequest?: WorkspacePageRemakeRequester;
  activeExportOperation?: ExportOperationType | null;
  onCanonicalSaved?: () => void | Promise<void>;
  headerFeatures?: PresentationHeaderFeatureSlots;
  slideManagement?: SlideManagement;
}) => {
  const slideCopy = getSlideManagementCopy(useLocale());
  const router = useRouter();
  const [isEditingTitle, setIsEditingTitle] = useState(false);
  const [isRegenerateConfirmOpen, setIsRegenerateConfirmOpen] = useState(false);
  const [draftTitle, setDraftTitle] = useState("");
  const titleInputRef = useRef<HTMLInputElement>(null);
  /** Avoid committing on blur when Save/Cancel was used (focus/click ordering) */
  const titleBlurIntentRef = useRef<"none" | "save" | "cancel">("none");

  const dispatch = useDispatch();

  const { presentationData, isStreaming } = useSelector(
    (state: RootState) => state.presentationGeneration,
  );
  const expectedRevision =
    typeof presentationData?.revision === "number"
      ? presentationData.revision
      : undefined;
  const svgTheme = isRecord(presentationData?.theme) && isRecord(presentationData.theme.svg)
    ? presentationData.theme.svg : null;
  const styleSnapshot = isRecord(svgTheme?.styleSnapshot) ? svgTheme.styleSnapshot : null;
  const templateSnapshot = isRecord(styleSnapshot?.svg_template) ? styleSnapshot.svg_template : null;
  const hasTemplateHeader = templateSnapshot?.mode === "template-redesign";

  // Compatibility facade for isolated header consumers. The presentation page
  // always supplies the server-derived projection; this fallback is removable
  // once those stories/tests consume PresentationShell as well.
  const resolvedHeaderFeatures: PresentationHeaderFeatureSlots =
    headerFeatures ?? { exportActions: true };

  const slideChangeInFlight = Boolean(slideManagement && slideManagement.session.status !== "idle");
  const workspaceHistoryEnabled =
    workspaceCommandsEnabled && Boolean(onWorkspaceCommand) && !slideChangeInFlight;
  const { onUndo, onRedo, canUndo, canRedo } = usePresentationUndoRedo(
    false,
    workspaceHistoryEnabled ? onWorkspaceCommand : undefined,
  );

  useEffect(() => {
    if (isEditingTitle) {
      titleInputRef.current?.focus();
      titleInputRef.current?.select();
    }
  }, [isEditingTitle]);

  useEffect(() => {
    if (!mutationsEnabled) {
      setIsEditingTitle(false);
      setIsRegenerateConfirmOpen(false);
    }
  }, [mutationsEnabled]);

  const beginTitleEdit = () => {
    if (!mutationsEnabled || isStreaming || !presentationData) return;
    setDraftTitle(presentationData.title || "");
    setIsEditingTitle(true);
  };

  const commitTitleEdit = () => {
    if (!mutationsEnabled) {
      setIsEditingTitle(false);
      return;
    }
    if (!presentationData) {
      setIsEditingTitle(false);
      return;
    }
    const trimmed = draftTitle.trim();
    const next = trimmed || presentationData.title || "발표자료";
    if (next !== presentationData.title) {
      dispatch(updateTitle(next));
    }
    setIsEditingTitle(false);
  };

  const cancelTitleEdit = () => {
    setDraftTitle(presentationData?.title || "");
    setIsEditingTitle(false);
  };

  const handleTitleBlur = () => {
    queueMicrotask(() => {
      const intent = titleBlurIntentRef.current;
      titleBlurIntentRef.current = "none";
      if (intent === "cancel" || intent === "save") return;
      commitTitleEdit();
    });
  };

  const onTitleSaveMouseDown = (e: React.MouseEvent) => {
    e.preventDefault();
    titleBlurIntentRef.current = "save";
  };

  const onTitleCancelMouseDown = (e: React.MouseEvent) => {
    e.preventDefault();
    titleBlurIntentRef.current = "cancel";
  };

  // Exports of a deck with pages still flagged for review ask first.
  const reviewRequiredCount = presentationReviewEvidence(presentationData).pages.length;
  const exportView = useWorkspaceExportDownloadView();
  const [pendingExport, setPendingExport] = useState<{
    format: "pdf" | "pptx";
    presentationId: string;
    revision: number;
  } | null>(null);
  const requestExport = async (format: "pdf" | "pptx", confirmed = false) => {
    if (exportDisabled || !presentationData || expectedRevision === undefined ||
        !onWorkspaceCommand || exportView?.active ||
        exportUnavailableReason(presentationData, format, exportView?.pdfUnavailable)) return;
    if (!confirmed && reviewRequiredCount > 0) {
      setPendingExport({ format, presentationId: presentationData.id, revision: expectedRevision });
      return;
    }
    try {
      await onWorkspaceCommand(format === "pdf" ? "PDF로 내보내기" : "PPTX로 내보내기", {
        commandType: format === "pdf" ? "export.pdf" : "export.pptx",
        reviewedExportRevision: expectedRevision,
        context: { format },
      });
    } catch {
      // The durable timeline owns request errors and explicit retry UI.
    }
  };

  const handleExportPptx = () => requestExport("pptx");
  const handleExportPdf = () => requestExport("pdf");

  const handleQualityReview = () => {
    if (
      !workspaceCommandsEnabled ||
      !onWorkspaceQualityReviewRequest ||
      isStreaming || slideChangeInFlight
    )
      return;
    onWorkspaceQualityReviewRequest(currentSlide);
  };
  const handleReGenerate = () => {
    if (!mutationsEnabled || slideChangeInFlight) return;
    setIsRegenerateConfirmOpen(false);
    dispatch(clearPresentationData());
    dispatch(clearHistory());
    // regenerate=true forces the stream to re-run generation; without it the
    // stream now replays existing slides idempotently (so a refresh can't wipe edits).
    router.push(
      `/presentation?id=${presentation_id}&stream=true&regenerate=true`,
    );
  };

  const handleStartPresentation = () => {
    const to = `?id=${presentation_id}&mode=present&slide=${currentSlide || 0}`;
    router.push(to);
  };

  const exportOperationInFlight = activeExportOperation !== null;
  const exportDisabled =
    !resolvedHeaderFeatures.exportActions ||
    !Number.isSafeInteger(expectedRevision) ||
    isPresentationSaving || isPresentationSaveFailed ||
    isStreaming === true ||
    !workspaceCommandsEnabled ||
    !onWorkspaceCommand ||
    slideChangeInFlight ||
    exportOperationInFlight;
  const addSlideDisabledReason = isStreaming || isPresentationSaving || exportOperationInFlight || isPresentationSaveFailed
    ? slideCopy.busy
    : slideManagement ? slideManagement.actionReason("add") : slideCopy.unavailable;

  const titleBlock = (
    <div
      className={cn(
        "min-w-0 flex-1 transition-[box-shadow] duration-200",
        isEditingTitle && "relative z-[60]",
      )}
    >
      <PresentationTitleEditor
        isEditingTitle={isEditingTitle}
        draftTitle={draftTitle}
        setDraftTitle={setDraftTitle}
        titleInputRef={titleInputRef}
        titleBlurIntentRef={titleBlurIntentRef}
        handleTitleBlur={handleTitleBlur}
        commitTitleEdit={commitTitleEdit}
        cancelTitleEdit={cancelTitleEdit}
        beginTitleEdit={beginTitleEdit}
        onTitleSaveMouseDown={onTitleSaveMouseDown}
        onTitleCancelMouseDown={onTitleCancelMouseDown}
        mutationsEnabled={mutationsEnabled}
        isStreaming={isStreaming}
        presentationData={presentationData}
      />
    </div>
  );

  return (
    <>
      <div className="devax-editor-header sticky top-0 z-50 flex min-h-14 w-full min-w-0 flex-wrap items-center justify-between gap-2 border-b border-[#EBEBEC] bg-white px-3 py-2 font-syne shadow-none lg:flex-nowrap lg:gap-4 lg:px-4">
        <div className="flex min-w-0 flex-1 items-center gap-3">
          <DashboardNavigationButton onNavigate={() => router.push("/dashboard")} />
          {mutationsEnabled &&
          presentationData &&
          !isStreaming &&
          !isEditingTitle ? (
            <ToolTip content="발표자료 이름 변경">{titleBlock}</ToolTip>
          ) : (
            titleBlock
          )}
        </div>

        <div className="devax-actions w-full !flex-nowrap overflow-x-auto pb-1 pr-1 lg:w-auto lg:max-w-[74vw]">
          {isPresentationSaving && (
            <div className="devax-status" role="status" aria-label={slideCopy.saving}>
              <Loader2 className="size-3.5 animate-spin" aria-hidden="true" />
            </div>
          )}
          {isPresentationSaveFailed && !isPresentationSaving && (
            <div
              className="devax-status devax-status--error"
              role="status"
            >
              <AlertTriangle className="w-3.5 h-3.5" />
              <span className="text-xs font-medium">저장 안 됨</span>
            </div>
          )}

          {presentationData && (
            <NewSlideButton
              label={slideCopy.newSlide}
              disabledReason={addSlideDisabledReason}
              onAdd={slideManagement ? () => slideManagement.runAction("add") : undefined}
            />
          )}

          <HeaderToolbar
            presentationData={presentationData}
            isStreaming={isStreaming}
            historyEnabled={workspaceHistoryEnabled}
            canUndo={canUndo}
            canRedo={canRedo}
            onUndo={onUndo}
            onRedo={onRedo}
            handleStartPresentation={handleStartPresentation}
          />

          {resolvedHeaderFeatures.exportActions && (
            <ExportMenu
              exportDisabled={exportDisabled}
              workspaceCommandsEnabled={workspaceCommandsEnabled}
              onExportPptx={handleExportPptx}
              onExportPdf={handleExportPdf}
              exportOperationInFlight={exportOperationInFlight}
              presentation={presentationData}
            />
          )}

          {presentationData && <GenerationMetrics id={presentation_id} presentation={presentationData} />}
          {presentationData && (
            <HeaderMoreMenu
              presentationId={presentation_id}
              canRemakePage={presentationData?.capabilities?.editor?.slide_image_regenerate === true}
              isSvgDeck={isSvgPresentation(presentationData)}
              currentSlide={currentSlide}
              isStreaming={isStreaming}
              isPresentationSaving={isPresentationSaving || slideChangeInFlight}
              mutationsEnabled={mutationsEnabled && !slideChangeInFlight}
              historyEnabled={workspaceHistoryEnabled}
              workspaceCommandsEnabled={workspaceCommandsEnabled}
              onWorkspaceCommand={onWorkspaceCommand}
              onWorkspaceQualityReviewRequest={onWorkspaceQualityReviewRequest}
              onWorkspacePageRemakeRequest={onWorkspacePageRemakeRequest}
              onQualityReview={handleQualityReview}
              onRegenerate={() => setIsRegenerateConfirmOpen(true)}
            />
          )}

          {presentationData && isSvgPresentation(presentationData) && hasTemplateHeader ? (
            <HeaderTemplateChanger
              key={`template-header-${presentation_id}`}
              presentationId={presentation_id}
              expectedRevision={expectedRevision}
              canvas={resolveAuthoredCanvas(presentationData.theme)}
              disabled={!workspaceCommandsEnabled || isStreaming === true || isPresentationSaving || isPresentationSaveFailed || slideChangeInFlight || fullPageHeaderLocked(presentationData)}
              onSaved={onCanonicalSaved}
            />
          ) : null}

          {presentationData && isSvgPresentation(presentationData) ? (
            <CommonHeaderDesignChanger
              key={presentation_id}
              presentationId={presentation_id}
              expectedRevision={expectedRevision}
              disabled={!workspaceCommandsEnabled || isStreaming === true || isPresentationSaving || slideChangeInFlight || fullPageHeaderLocked(presentationData)}
              unavailableReason={fullPageHeaderLocked(presentationData) ? "원본 화면 전체를 보존하는 페이지에는 상단을 덧씌울 수 없습니다." : undefined}
              referenceSnapshotIds={existingHeaderDesignReferences(presentationData)}
              documentValues={existingHeaderDocumentValues(presentationData)}
              onSaved={onCanonicalSaved}
            />
          ) : null}
        </div>
      </div>
      <ExportReviewConfirmDialog
        open={pendingExport !== null}
        count={reviewRequiredCount}
        flowUnreviewed={hasUnreviewedDeckFlow(presentationData?.theme)}
        onCancel={() => setPendingExport(null)}
        onConfirm={() => {
          setPendingExport(null);
          if (pendingExport && pendingExport.presentationId === presentationData?.id &&
              pendingExport.revision === expectedRevision) {
            void requestExport(pendingExport.format, true);
          }
        }}
      />
      <RegenerateConfirmDialog
        open={mutationsEnabled && isRegenerateConfirmOpen}
        setIsRegenerateConfirmOpen={setIsRegenerateConfirmOpen}
        handleReGenerate={handleReGenerate}
      />
    </>
  );
};

export default PresentationHeader;
