"use client";
import { useTranslations as useA2bTranslations } from "next-intl";
import { useEffect, useMemo, useRef, useState, type RefObject } from "react";
import { useRouter, useSearchParams } from "next/navigation";
import { useDispatch, useSelector } from "react-redux";
import {
  LanguageType,
  PresentationConfig,
  ToneType,
  VerbosityType,
} from "../../type";
import { notify } from "@/components/ui/sonner";
import { hasCommonHeader } from "@/lib/common-header-design";
import {
  sourceContentSelectionErrorMessage,
  validateSourceContentFiles,
} from "../../../services/api/source-content/contract";
import {
  setPptGenUploadState,
  type CompanyStandardSelection,
} from "@/store/slices/presentationGenUpload";
import { RootState } from "@/store/store";
import AuthoredStylesApi from "../../../services/api/authored";
import { SvgTemplatesApi, svgTemplateCanvas } from "../../../services/api/svg-templates";
import { templateReason } from "../../../services/api/svg-template-status";
import { abortDocumentProcessing } from "./abortDocumentProcessing";
import {
  fileIdentityOf,
  useSourceContentAdmission,
  type SourceContentAdmission,
} from "./useSourceContentAdmission";
import { LoadingState } from "./types";
import { AuthoredVnextMasterClient } from "@/lib/authored-vnext/master/client";
import {
  isAuthoredVnextMasterEnabled,
  type MasterRevisionEnvelope,
} from "@/lib/authored-vnext/master/contracts";
import { masterSelectionFromPublished } from "@/lib/authored-vnext/master/selection-storage";
import { createUploadGenerationHandlers } from "./uploadGenerationHandlers";
import { useGenerationWorkspace } from "../../../generation-workspace/GenerationWorkspaceProvider";
import { PresentationGenerationApi } from "../../../services/api/presentation-generation";
import { clearOutlines, setPresentationId } from "@/store/slices/presentationGeneration";
import { AUTH_SESSION_EXPIRED_EVENT } from "../../../services/api/api-error-handler";
import { usePreviousGenerationAttempt } from "./usePreviousGenerationAttempt";
import { rasterReviewSummary } from "../../../services/api/source-content/raster-contract";
import type { RasterReviewRecovery } from "./raster-review-recovery";
import { useRasterHandoff } from "./useRasterHandoff";
import { useRasterReviewActions } from "./useRasterReviewActions";
import { useRasterBatchPreserve } from "./useRasterBatchPreserve";
import { useRasterSessionRecovery } from "./useRasterSessionRecovery";
import { createRasterRedesignStarter } from "./createRasterRedesignStarter";
import { useGenerationGuard } from "./useGenerationGuard";
import { svgDesignSkillConflict } from "../../utils/svgDesignSkillSelection";
import { useUploadComposerCopy } from "./useUploadComposerCopy";

const masterClient = new AuthoredVnextMasterClient();

export type UploadMasterAdmissionError = "required" | "unavailable";

interface UseUploadPageStateArgs {
  files: File[];
  filesRef?: RefObject<File[]>;
  rewriteRequested?: boolean;
  selectedThemeId: string | null;
  masterFeatureEnabled?: boolean;
  onMasterRequired?: () => void;
}

/**
 * Owns the presentation configuration form state and the generation workflow
 * (validation, document processing, direct generation, error handling). The
 * raster-review (image-only source redesign) sub-flow is split across
 * useRasterHandoff, useRasterReviewActions, useRasterBatchPreserve,
 * useRasterSessionRecovery and createRasterRedesignStarter.
 */
export const useUploadPageState = ({
  files,
  filesRef,
  rewriteRequested = false,
  selectedThemeId,
  masterFeatureEnabled = isAuthoredVnextMasterEnabled(),
  onMasterRequired,
}: UseUploadPageStateArgs) => {
  const tA2b = useA2bTranslations("uploadExtras");
  const copy = useUploadComposerCopy();
  const tTemplate = useA2bTranslations("svgTemplatePicker");
  const tSkill = useA2bTranslations("svgDesignSkill");
  // Allocate the server-visible deck id before the create command so the
  // workspace operation and its retries hash the exact same stable id.
  const [pendingPresentationId, setPendingPresentationId] = useState<string>(
    () => crypto.randomUUID(),
  );
  const router = useRouter();
  const generationGuard = useGenerationGuard();
  const workspace = useGenerationWorkspace();
  const [generationAttemptActive, setGenerationAttemptActive] = useState(false);
  const [rasterRecovery, setRasterRecovery] = useState<RasterReviewRecovery | null>(null);
  const [imageOnlyDecision, setImageOnlyDecision] = useState<((accepted: boolean) => void) | null>(null);
  const [rasterAdvancedReview, setRasterAdvancedReview] = useState(false);
  const recoverCreateRef = useRef<(() => Promise<void>) | null>(null);
  const previousAttemptIdRef = useRef<string | null>(null);
  const recoveringPersistedAdmissionRef = useRef(false);
  const lifecycleEpochRef = useRef(0);
  const aliveRef = useRef(true);
  useEffect(() => {
    aliveRef.current = true;
    const invalidate = () => {
      aliveRef.current = false;
      lifecycleEpochRef.current += 1;
      recoverCreateRef.current = null;
    };
    window.addEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate);
    window.addEventListener("presenton:auth-logout", invalidate);
    return () => {
      invalidate();
      window.removeEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate);
      window.removeEventListener("presenton:auth-logout", invalidate);
    };
  }, []);
  const dispatch = useDispatch();
  const llmConfig = useSelector((state: RootState) => state.userConfig.llm_config);
  const companyStandard = useSelector(
    (state: RootState) => state.pptGenUpload.companyStandard,
  );
  const svgTemplateSelection = useSelector((state: RootState) => state.pptGenUpload.svgTemplateSelection);
  const authoredStyle = useSelector(
    (state: RootState) => state.pptGenUpload.authoredStyle,
  );
  const sourceContentMode = useSelector(
    (state: RootState) => state.pptGenUpload.sourceContentMode,
  );
  const sourceContentGate = useSourceContentAdmission({
    pendingPresentationId,
    setLoadingState: (state) => setLoadingState(state),
  });
  const [masterAdmissionError, setMasterAdmissionError] =
    useState<UploadMasterAdmissionError | null>(null);
  const [isMasterResolving, setIsMasterResolving] = useState(false);

  const sampleMode = useSearchParams().get("samples") === "1";
  const samplePreset = process.env.NODE_ENV === "development" && sampleMode &&
    process.env.NEXT_PUBLIC_LOCAL_CODEX_PRESET === "astra63-low";
  const [draftConfig, setConfig] = useState<PresentationConfig>({
    slides: "8",
    language: LanguageType.Korean,
    prompt: "",
    tone: ToneType.Default,
    verbosity: VerbosityType.Standard,
    instructions: "",
    includeTableOfContents: false,
    includeTitleSlide: false,
    webSearch: false,
    commonHeaderMode: "uniform",
    commonHeaderCoverException: false,
    pageSize: "A4",
    orientation: "landscape",
    aspectRatio: "16:9",
    generationQuality: "premium",
    codexGenerationPreset: samplePreset ? "astra63-low" : ["codex", "chatgpt"].includes(llmConfig.LLM || "")
      ? "sol6-medium"
      : null,
  });
  useEffect(() => {
    setConfig(previous => ({ ...previous,
      svgTemplatePin: svgTemplateSelection?.pin,
      svgTemplateMode: svgTemplateSelection?.mode,
      svgTemplateFrameMap: svgTemplateSelection?.pin.digest === previous.svgTemplatePin?.digest ? previous.svgTemplateFrameMap : undefined,
      svgTemplateName: svgTemplateSelection?.name,
      svgTemplateKind: svgTemplateSelection?.kind,
      svgTemplateCapabilityState: svgTemplateSelection ? "checking" : undefined,
      svgTemplateCapabilityReason: undefined,
    }));
  }, [svgTemplateSelection]);
  const previousGenerationAttempt = usePreviousGenerationAttempt(setConfig, Boolean(workspace?.pendingAdmission));

  // Project the settings for this request only. Recovery with no local files
  // must replay its saved settings, and leaving source mode reveals the draft.
  const preserving = sourceContentMode && files.length > 0;
  const [reviewHeader, setReviewHeader] = useState<Partial<Pick<PresentationConfig,
    "commonHeaderMode" | "commonHeaderCoverException" | "commonHeaderDesign">>>({});
  const config = useMemo<PresentationConfig>(() => {
    const templateHeader = draftConfig.svgTemplatePin && draftConfig.svgTemplateMode === "template-redesign";
    if (!preserving && !templateHeader) return draftConfig;
    return {
      ...draftConfig,
      commonHeaderMode: "free",
      commonHeaderCoverException: false,
      commonHeaderDesign: undefined,
      ...(preserving ? {
        slides: null, includeTitleSlide: false, includeTableOfContents: false, webSearch: false,
        ...(draftConfig.sourceCanvas ? { pageSize: undefined, orientation: undefined } : {}),
        ...(generationAttemptActive && rasterRecovery && !templateHeader ? reviewHeader : {}),
      } : {}),
    };
  }, [draftConfig, preserving, generationAttemptActive, rasterRecovery, reviewHeader]);

  const handoffRasterGeneration = useRasterHandoff(router, setRasterRecovery);

  const [loadingState, setLoadingState] = useState<LoadingState>({
    isLoading: false,
    message: "",
    duration: 4,
    showProgress: false,
    extra_info: "",
  });
  const selectedFileIdentity = fileIdentityOf(files);
  const sourceFile = files[0];
  useEffect(() => {
    setRasterAdvancedReview(false);
  }, [selectedFileIdentity, sourceFile]);
  const decomposeAbortControllerRef = useRef<AbortController | null>(null);
  const companyStandardRef = useRef(companyStandard);

  const startInFlightRef = useRef(false);
  const [canCancelDocumentProcessing, setCanCancelDocumentProcessing] =
    useState(false);

  const { handleDocumentProcessing, handleDirectPresentationGeneration,
    handleGenerationError, ensureStockImageProviderReady } = createUploadGenerationHandlers({
      config, sourceContentMode, pendingPresentationId, selectedThemeId,
      previousPresentationId: previousGenerationAttempt.presentationId,
      authoredStyle, llmConfig, router,
      dispatch, setLoadingState, setCanCancelDocumentProcessing, decomposeAbortControllerRef,
      setPendingPresentationId, recoverCreateRef,
      onPresentationCreated: workspace?.bindPresentation,
      saveAdmission: workspace?.saveAdmission,
      captureLiveness: () => {
        const epoch = lifecycleEpochRef.current;
        return () => aliveRef.current && lifecycleEpochRef.current === epoch;
      },
    });

  const rasterReviewState = useRasterReviewActions({
    rasterRecovery,
    setRasterRecovery,
    pendingPresentationId,
    config,
    authoredStyle,
    aliveRef,
    startInFlightRef,
    setLoadingState,
    handoffRasterGeneration,
    handleGenerationError,
  });
  const { selectRecommendedRasterPages, preserveRasterDeck } = useRasterBatchPreserve({
    rasterOperation: rasterReviewState.rasterOperation,
    setRasterOperation: rasterReviewState.setRasterOperation,
    rasterPage: rasterReviewState.rasterPage,
    setRasterPage: rasterReviewState.setRasterPage,
  });

  useRasterSessionRecovery({
    setRasterAdvancedReview,
    setPendingPresentationId,
    setRasterRecovery,
    setConfig,
    dispatch,
    setGenerationAttemptActive,
    setLoadingState,
    setRasterRetryAvailable: rasterReviewState.setRasterRetryAvailable,
    setRasterOperation: rasterReviewState.setRasterOperation,
    setRasterPage: rasterReviewState.setRasterPage,
    handoffRasterGeneration,
  });

  useEffect(() => {
    const recovery = workspace?.pendingAdmission;
    if (!recovery || startInFlightRef.current || recoverCreateRef.current) return;
    recoveringPersistedAdmissionRef.current = true;
    setPendingPresentationId(recovery.presentationId);
    setConfig(recovery.config);
    previousAttemptIdRef.current = recovery.presentationId;
    setGenerationAttemptActive(true);
    setLoadingState({ isLoading: false, message: "이전 요청의 접수 확인이 필요합니다. 같은 요청으로 계속할 수 있습니다.", awaitingReceipt: true, showProgress: false });
    recoverCreateRef.current = async () => {
      const epoch = lifecycleEpochRef.current;
      if (!aliveRef.current) return;
      const created = await PresentationGenerationApi.createPresentation(recovery.request);
      if (!aliveRef.current || lifecycleEpochRef.current !== epoch) return;
      dispatch(setPptGenUploadState({ ...recovery.uploadState, config: recovery.config }));
      dispatch(clearOutlines());
      dispatch(setPresentationId(created.id));
      workspace.bindPresentation(created.id);
      router.push(`/outline?${recovery.auto ? "auto=1&" : ""}id=${encodeURIComponent(created.id)}`);
      recoverCreateRef.current = null;
      workspace.saveAdmission(null);
    };
  }, [workspace?.pendingAdmission, workspace?.bindPresentation, workspace?.saveAdmission, dispatch, router]);

  // A queued decomposition keeps running on FastAPI until it is explicitly
  // cancelled. Abort it when this upload screen unmounts (navigation/close).
  useEffect(() => {
    return () => abortDocumentProcessing(decomposeAbortControllerRef.current);
  }, []);

  useEffect(() => {
    if (recoveringPersistedAdmissionRef.current) return;
    sourceContentGate.reset();
    setReviewHeader({});
    if (!sourceContentMode) {
      setConfig(previous => previous.sourceCanvas ? { ...previous, sourceCanvas: undefined } : previous);
    }
    rasterReviewState.setRasterOperation(null);
    rasterReviewState.setRasterPage(null);
    dispatch(setPptGenUploadState({ sourceContentAdmission: null }));
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dispatch, selectedFileIdentity, sourceFile, sourceContentMode]);

  useEffect(() => {
    setMasterAdmissionError(null);
  }, [
    companyStandard?.masterId,
    companyStandard?.revision,
    companyStandard?.digest,
  ]);

  companyStandardRef.current = companyStandard;

  const resolveMasterForGeneration = async (): Promise<
    CompanyStandardSelection | null | undefined
  > => {
    if (!masterFeatureEnabled || sourceContentMode) return undefined;
    // A master is an optional structural layer.  Authored styles still own
    // the full-canvas path when no master was selected, so do not make the
    // ordinary template-only flow wait for a catalog choice.
    if (!companyStandard) return undefined;

    setIsMasterResolving(true);
    setMasterAdmissionError(null);
    try {
      // The preference stores identity only. Pin the owner's current published
      // pointer at the explicit generate click so a newly published revision is
      // used by this new document while existing documents keep their old pin.
      // Applying a different catalog card while this request is pending must
      // never let the older response overwrite the new choice. Resolve again
      // until the response matches the identity that is currently selected.
      for (;;) {
        const requested = companyStandardRef.current;
        if (!requested) {
          return undefined;
        }
        let published: MasterRevisionEnvelope;
        try {
          published = await masterClient.getPublished(requested.masterId);
        } catch (error) {
          if (companyStandardRef.current?.masterId !== requested.masterId) continue;
          throw error;
        }
        if (companyStandardRef.current?.masterId !== requested.masterId) continue;
        const selection = masterSelectionFromPublished(published);
        companyStandardRef.current = selection;
        dispatch(setPptGenUploadState({ companyStandard: selection }));
        return selection;
      }
    } catch {
      setMasterAdmissionError("unavailable");
      onMasterRequired?.();
      return null;
    } finally {
      setIsMasterResolving(false);
    }
  };

  const handleConfigChange = (key: keyof PresentationConfig, value: unknown) => {
    if (preserving) {
      if (key === "commonHeaderMode" || key === "commonHeaderDesign" || key === "commonHeaderCoverException") {
        if (generationAttemptActive && rasterRecovery) {
          setReviewHeader(previous => ({ ...previous, [key]: value }));
        }
        return;
      }
      // The advanced dialog submits these fields even when hidden.
      if (key === "slides" || key === "includeTableOfContents" || key === "includeTitleSlide" || key === "webSearch") return;
    }
    setConfig((prev) => ({ ...prev, [key]: value } as PresentationConfig));
  };

  /**
   * Validates the current configuration and files
   * @returns boolean indicating if the configuration is valid
   */
  const validateConfiguration = (selectedFiles: File[]): boolean => {
    const skillConflict = svgDesignSkillConflict(config);
    if (skillConflict) {
      notify.warning(tSkill("conflictTitle"), tSkill(skillConflict));
      return false;
    }
    if (sourceContentMode && hasCommonHeader(config.commonHeaderMode)) {
      notify.warning(tA2b("commonHeaderModeRequired"), tA2b("commonHeaderSourcePreservationNote"));
      return false;
    }
    if (config.svgTemplatePin && config.svgTemplateCapabilityState !== "available") {
      notify.warning(tTemplate("capabilityRequiredTitle"), config.svgTemplateCapabilityReason
        ? config.svgTemplateCapabilityReason === "capability_check_failed" ? tTemplate("capabilityCheckFailed") : templateReason(config.svgTemplateCapabilityReason)
        : tTemplate("capabilityRequiredBody")); return false;
    }
    if (config.svgDesignReferencePending) {
      notify.warning(tA2b("svgReferenceRegistrationRequired"), tA2b("svgReferenceRegistrationRequiredBody")); return false;
    }
    if (config.svgDesignReferenceSnapshotId && companyStandard && !sourceContentMode) {
      notify.warning(tA2b("svgReferenceSelectionConflict"), tA2b("svgReferenceSelectionConflictBody")); return false;
    }
    if (sourceContentMode) {
      const sourceContentError = validateSourceContentFiles(selectedFiles);
      if (sourceContentError) {
        notify.warning(
          tA2b("fileLimitForSourceContentPreservation"),
          sourceContentSelectionErrorMessage(sourceContentError),
        );
        return false;
      }
      // Source SVG binds its canvas from the analysed source manifest. The
      // form's default A4 settings (or a prior aspect ratio) do not override it.
      // Check server capability and the analysed canvas in startPresentation.
      return true;
    }
    if (!config.language) {
      notify.warning("언어를 선택해 주세요", "언어를 선택해 주세요.");
      return false;
    }

    if (selectedFiles.length > 0 && config.language === LanguageType.Auto) {
      notify.warning("언어를 선택해 주세요", "업로드한 문서를 처리하기 전에 언어를 선택해 주세요.");
      return false;
    }

    if (!config.prompt.trim() && selectedFiles.length === 0) {
      notify.warning("입력이 필요합니다", "프롬프트를 입력하거나 문서를 하나 이상 업로드해 주세요.");
      return false;
    }
    return true;
  };

  /**
   * Handles the presentation generation process
   */
  const startPresentation = async (auto: boolean) => {
    const runConfig = config;
    if (!aliveRef.current || startInFlightRef.current || previousGenerationAttempt.blocked) return;
    const selectedFiles = filesRef?.current ?? files;
    // Never submit a newly attached file using the previous render's role.
    if (selectedFiles !== files || (selectedFiles.length > 0 && !sourceContentMode && !rewriteRequested)) return;
    if (previousGenerationAttempt.info?.attachment_file_names.length && selectedFiles.length === 0) {
      notify.error(tA2b("pleaseCheckTheAttachments"), tA2b("attachTheFilesForTheRevisedRequest"));
      return;
    }
    if (!validateConfiguration(selectedFiles)) return;
    startInFlightRef.current = true;
    // Single entry for every user-initiated start (document, direct and raster
    // paths all continue below). The recovery/resume path does not come here.
    if (!(await generationGuard.confirmStart()) || !aliveRef.current || (filesRef && filesRef.current !== selectedFiles)) {
      startInFlightRef.current = false;
      return;
    }
    if (runConfig.svgTemplatePin) {
      try {
        if (!runConfig.svgTemplateMode) {
          notify.warning(tTemplate("capabilityRequiredTitle"), tTemplate("capabilityRequiredBody"));
          startInFlightRef.current = false;
          return;
        }
        const capability = await SvgTemplatesApi.capability({
          templatePin: runConfig.svgTemplatePin,
          mode: runConfig.svgTemplateMode,
          canvas: svgTemplateCanvas(runConfig),
          ...(sourceContentMode ? { sourceMode: "source_content_restyle" } : {}),
          hasCompanyMaster: Boolean(companyStandard),
          hasCommonTitleDesign: hasCommonHeader(runConfig.commonHeaderMode),
        });
        if (capability.state !== "available") {
          notify.warning(tTemplate("capabilityRequiredTitle"), templateReason(capability.reasonCode));
          startInFlightRef.current = false;
          return;
        }
      } catch {
        notify.warning(tTemplate("capabilityRequiredTitle"), tTemplate("capabilityCheckFailed"));
        startInFlightRef.current = false;
        return;
      }
    }
    if (sourceContentMode && !runConfig.svgTemplatePin && config.pageSize !== "A4") {
      setLoadingState({
        isLoading: true,
        message: "SVG 원본 보존 지원을 확인하고 있습니다.",
        showProgress: false,
      });
      const capability = await AuthoredStylesApi.getDocumentCanvasCapabilities({
        generationStrategy: "svg",
        authoredStyle,
        sourceContentMode: true,
        hasCompanyStandard: false,
      });
      if (!capability.sourceContentSvg.enabled) {
        notify.warning(
          tA2b("svgSourcePreservationGenerationLimitation"),
          tA2b("sourceContentPreservingSvgGenerationIsNot"),
        );
        setLoadingState({ isLoading: false, message: "", showProgress: false });
        startInFlightRef.current = false;
        return;
      }
    }
    if (!aliveRef.current || (filesRef && filesRef.current !== selectedFiles)) {
      startInFlightRef.current = false;
      if (aliveRef.current) setLoadingState({ isLoading: false, message: "", showProgress: false });
      return;
    }
    setGenerationAttemptActive(true);
    workspace?.beginSession({
      presentationId: pendingPresentationId,
      prompt: config.prompt,
      files: selectedFiles.map((file) => ({ name: file.name, size: file.size })),
      settings: sourceContentMode
        ? [copy.preserve, config.svgTemplateName ?? authoredStyle]
        : [config.slides ? copy.slideCount(config.slides) : copy.automatic, config.language ?? "", config.svgTemplateName ?? authoredStyle],
    }, previousAttemptIdRef.current ?? previousGenerationAttempt.presentationId);
    previousAttemptIdRef.current = pendingPresentationId;
    setLoadingState({ isLoading: true, message: "요청과 생성 설정을 확인하고 있습니다.", showProgress: false });
    // The analysis raises the progress overlay and the generation keeps it up,
    // so every path that gives up in between has to lower it again. Going
    // through one helper is what keeps a new early return from stranding the
    // screen on "analysing" forever.
    const abandonRun = (reason: string) => {
      setLoadingState({
        isLoading: false,
        message: reason,
        duration: 0,
        showProgress: false,
      });
      startInFlightRef.current = false;
    };
    // One click carries the source-content run all the way through: analyse,
    // then generate. The analysis is still a gate, but it only stops the run
    // when it found something the user would not want to lose silently --
    // `admitted` is read from the return value because the state setter behind
    // it has not re-rendered within this same click.
    let admitted: SourceContentAdmission | null = sourceContentMode
      ? sourceContentGate.admission
      : null;
    if (sourceContentMode) {
      try {
        admitted = await sourceContentGate.analyze(selectedFiles, {
          // The extractor revision is sealed into the manifest identity. Re-run
          // source SVG analysis on the owned snapshot so a browser-cached pin
          // never masks a newer extractor after a server restart.
          forceFresh: true,
        });
      } catch (error) {
        handleGenerationError(error);
        startInFlightRef.current = false;
        return;
      }
      if (!admitted) {
        abandonRun("원본 자료를 분석하지 못해 생성을 시작하지 않았습니다. 첨부파일을 확인해 주세요.");
        return;
      }
    }
    const imageOnlySource = Boolean(admitted &&
      admitted.analysis.summary.sourceUnits > 0 &&
      admitted.analysis.summary.textBlocks === 0 &&
      admitted.analysis.summary.tables === 0 &&
      admitted.analysis.summary.charts === 0 &&
      admitted.analysis.summary.imageOccurrences >= admitted.analysis.summary.sourceUnits);
    // Raster redesign has no template pin field. Keep a pinned deck on
    // the source SVG path with its verified template and frame map.
    if (sourceContentMode && !config.sourceCanvas && !runConfig.svgTemplatePin && imageOnlySource && admitted) {
      const skillConflict = svgDesignSkillConflict(runConfig, true);
      if (skillConflict) {
        const message = tSkill(skillConflict);
        notify.warning(tSkill("conflictTitle"), message);
        abandonRun(message);
        return;
      }
      // Turning image pixels into editable content can alter wording and
      // numbers. The default source choice is not consent to OCR.
      setLoadingState({ isLoading: false, message: copy.reviewSource, showProgress: false });
      const accepted = await new Promise<boolean>((resolve) => setImageOnlyDecision(() => resolve));
      if (!aliveRef.current) return;
      setImageOnlyDecision(null);
      if (!accepted) {
        abandonRun(copy.cancelled);
        setGenerationAttemptActive(false);
        return;
      }
      await createRasterRedesignStarter({
        config,
        authoredStyle,
          // Image-only sources have fixed page order. Honor the requested
          // review before generation through the page review step.
          rasterAdvancedReview: rasterAdvancedReview || !auto,
        selectedThemeId,
        pendingPresentationId,
        previousPresentationId: previousGenerationAttempt.presentationId,
        bindPresentation: workspace?.bindPresentation,
        dispatch,
        setRasterOperation: rasterReviewState.setRasterOperation,
        setRasterPage: rasterReviewState.setRasterPage,
        setRasterRecovery,
        setRasterRetryAvailable: rasterReviewState.setRasterRetryAvailable,
        setLoadingState,
        aliveRef,
        handoffRasterGeneration,
        handleGenerationError,
        abandonRun,
      })(admitted);
      startInFlightRef.current = false;
      return;
    }
    if (sourceContentMode && !runConfig.svgTemplatePin && config.pageSize === "A4") {
      const capability = await AuthoredStylesApi.getDocumentCanvasCapabilities({
        generationStrategy: "svg",
        authoredStyle,
        sourceContentMode: true,
        hasCompanyStandard: false,
      });
      if (!capability.sourceContentSvg.enabled) {
        notify.warning(tA2b("svgSourcePreservationGenerationLimitation"), tA2b("sourceContentPreservingSvgGenerationIsNot"));
        abandonRun("원본 SVG 생성을 시작하지 않았습니다. 자료와 생성 방식을 확인해 주세요.");
        return;
      }
    }
    // Source admission validates chart support against the pinned manifest.
    if (admitted && admitted.analysis.summary.rasterFallbackBlocks > 0) {
      const accepted = await sourceContentGate.confirmLosses(admitted.analysis.summary);
      if (!aliveRef.current) return;
      if (!accepted) {
        abandonRun(copy.cancelled);
        setGenerationAttemptActive(false);
        return;
      }
      setLoadingState({ isLoading: true, message: copy.preserve, showProgress: false });
    }
    const resolvedMaster = await resolveMasterForGeneration();
    if (resolvedMaster === null) {
      abandonRun("회사 표준 마스터를 확인하지 못해 생성을 시작하지 않았습니다. 회사 표준 설정을 확인해 주세요.");
      return;
    }
    if (!sourceContentMode) {
      // Check even before the settings effect has upgraded the initial config.
      const capability = await AuthoredStylesApi.getDocumentCanvasCapabilities({
        generationStrategy: "svg",
        authoredStyle,
        sourceContentMode,
        // Match stageAutoAuthoredGeneration: source restyle omits masterPin.
        hasCompanyStandard: Boolean(resolvedMaster) && !sourceContentMode,
      });
      if (capability.a4.reason === "document_canvas_capability_unavailable") {
        notify.warning(tA2b("couldNotCheckPageSettings"), tA2b("couldNotCheckTheServerSPaper"));
        abandonRun("서버의 용지 지원 정보를 확인하지 못해 생성을 시작하지 않았습니다. 잠시 후 다시 시도해 주세요.");
        return;
      }
      if (runConfig.pageSize === "A4" && (!capability.a4.enabled || capability.a4.selection?.enabled !== true)) {
        notify.warning(tA2b("a4GenerationLimitation"), tA2b("a4GenerationIsNotReadyForThe"));
        abandonRun("선택한 생성 방식과 회사 표준 조합은 A4 생성을 지원하지 않아 시작하지 않았습니다. 생성 방식과 회사 표준 설정을 확인해 주세요.");
        return;
      }
    }


    const isStockProviderReady = sourceContentMode || await ensureStockImageProviderReady();
    if (!isStockProviderReady) {
      abandonRun("이미지 공급자에 연결할 수 없어 생성을 시작하지 않았습니다. 이미지 공급자 설정과 연결을 확인해 주세요.");
      return;
    }

    try {
      const hasUploadedAssets = selectedFiles.length > 0;

      if (hasUploadedAssets) {
        await handleDocumentProcessing(
          selectedFiles,
          auto,
          resolvedMaster,
          admitted,
          runConfig,
        );
      } else {
        await handleDirectPresentationGeneration(auto, resolvedMaster, runConfig);
      }
    } catch (error) {
      handleGenerationError(error);
    } finally {
      startInFlightRef.current = false;
    }
  };

  const handleGeneratePresentation = () => startPresentation(true);
  const handleReviewOutline = () => startPresentation(false);

  const recoverCreate = async () => {
    if (!aliveRef.current || startInFlightRef.current || !recoverCreateRef.current) return;
    startInFlightRef.current = true;
    setLoadingState({ isLoading: true, message: "같은 요청의 접수 상태를 확인하고 있습니다.", showProgress: false });
    try { await recoverCreateRef.current(); }
    catch (error) { if (aliveRef.current) handleGenerationError(error); }
    finally { startInFlightRef.current = false; }
  };

  const editGenerationRequest = () => {
    if (startInFlightRef.current || loadingState.awaitingReceipt) return;
    setGenerationAttemptActive(false);
  };

  return {
    config,
    previousGenerationAttempt,
    generationAttemptActive,
    recoverCreate,
    rasterRetryAvailable: rasterReviewState.rasterRetryAvailable,
    rasterAdvancedReview,
    setRasterAdvancedReview,
    retryRasterAnalysis: rasterReviewState.retryRasterAnalysis,
    editGenerationRequest,
    handleConfigChange,
    loadingState,
    canCancelDocumentProcessing,
    decomposeAbortControllerRef,
    handleGeneratePresentation,
    handleReviewOutline,
    generationGuard,
    masterAdmissionError,
    isMasterResolving,
    sourceContentSummary: sourceContentGate.summary,
    sourceContentCanvas: sourceContentGate.admission?.analysis.documentCanvas ?? null,
    isSourceContentAnalyzing: sourceContentGate.isAnalyzing,
    imageOnlyDecision,
    sourceContentLossPrompt: sourceContentGate.lossPrompt,
    resolveSourceContentLossPrompt: sourceContentGate.resolveLossPrompt,
    rasterReview: rasterReviewState.rasterOperation ? rasterReviewSummary(rasterReviewState.rasterOperation) : null,
    rasterAnalysisMode: rasterRecovery?.analysisMode ?? null,
    canAutoPreserveExistingRaster: Boolean(rasterReviewState.rasterOperation && rasterRecovery &&
      (rasterRecovery.referenceSnapshotId || rasterReviewState.rasterOperation.reference_snapshot_id) &&
      rasterRecovery.analysisMode !== "auto_preserve"),
    autoPreserveExistingRaster: rasterReviewState.autoPreserveExistingRaster,
    rasterPage: rasterReviewState.rasterPage,
    isRasterPageLoading: rasterReviewState.isRasterPageLoading,
    loadRasterPage: rasterReviewState.loadRasterPage,
    saveRasterReview: rasterReviewState.saveRasterReview,
    setRasterPageMode: rasterReviewState.setRasterPageMode,
    selectRecommendedRasterPages,
    preserveRasterDeck,
    confirmRasterInventory: rasterReviewState.confirmRasterInventory,
    approveRasterReview: rasterReviewState.approveRasterReview,
  };
};
