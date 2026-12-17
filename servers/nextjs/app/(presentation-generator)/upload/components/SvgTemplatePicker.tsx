"use client";
import { useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { FilePlus2 } from "lucide-react";
import { templateCatalogCopy } from "./templateCatalogCopy";
import { useLocale, useTranslations } from "next-intl";
import { useDispatch, useSelector } from "react-redux";
import { Button } from "@/components/ui/button";
import { notify } from "@/components/ui/sonner";
import type { RootState } from "@/store/store";
import { setPptGenUploadState, invalidateSvgTemplateSession } from "@/store/slices/presentationGenUpload";
import { resolveBackendAssetUrl } from "@/utils/api";
import { PresentationGenerationApi } from "../../services/api/presentation-generation";
import { SvgTemplatesApi, svgTemplateCanvas, type SvgTemplateCard, type SvgTemplateDraft, type SvgTemplateCapability, type SvgTemplateMode } from "../../services/api/svg-templates";
import { AUTH_SESSION_EXPIRED_EVENT } from "../../services/api/api-error-handler";
import { templateReason, templateIssueText, templateFontText, templateRoleText, templateOperationText, templateActionText, frameReviewBlockReason, rasterPreservationLines, frameHasChapterTab } from "../../services/api/svg-template-status";
import SvgTemplateReview from "./SvgTemplateReview";
import SvgTemplateFontSubstitutions from "./SvgTemplateFontSubstitutions";
import SvgTemplateManagement from "./SvgTemplateManagement";
import SvgTemplateDesignPreview from "./SvgTemplateDesignPreview";
import SvgTemplateGenerateStyle, { styleGenerationCopy } from "./SvgTemplateGenerateStyle";
import type { SvgTemplateGenerateStyleRequest } from "../../services/api/svg-templates";
import SvgTemplateRegistrationDesignInstructions, {
  initialSvgTemplateRegistrationDesign,
  svgTemplateRegistrationDesignPayload,
} from "./SvgTemplateRegistrationDesignInstructions";
import { SvgDesignSkillCardAction, SvgDesignSkillSelection, validTemplateCard } from "./SvgDesignSkillSelection";
import type { PresentationConfig } from "../type";
import { templateSourceCanvasSelector } from "../../services/api/svg-template-canvas";
import { beginEpochRequest } from "../utils/requestEpoch";

export default function SvgTemplatePicker({ config, onConfigChange, sourceContentMode, hasCompanyMaster }: {
  config: PresentationConfig; onConfigChange: (key: keyof PresentationConfig, value: unknown) => void;
  sourceContentMode: boolean; hasCompanyMaster: boolean;
}) {
  const dispatch = useDispatch();
  const t = useTranslations("svgTemplatePicker");
  const tUpload = useTranslations("uploadExtras");
  const stateLabels = { analyzing: t("stateAnalyzing"), "review-required": t("stateReviewRequired"), ready: t("stateReady"), failed: t("stateFailed"), archived: t("stateArchived") };
  const modeLabels = { "template-redesign": t("modeTemplateRedesign"), "free-design": t("modeFreeDesign") };
  const modeDescriptions = {
    "template-redesign": t("modeTemplateRedesignDescription"),
    "free-design": t("modeFreeDesignDescription"),
  };
  // Failures this component raises itself use these codes, so their text comes from the catalog, not the backend-reason mapper.
  const localReasonText = (code?: string | null) => code === "capability_check_failed" ? t("capabilityCheckFailed") : code === "operation_status_unknown" ? t("operationStatusUnknown") : templateReason(code);
  const storedSelection = useSelector((state: RootState) => state.pptGenUpload.svgTemplateSelection);
  const selection = useMemo(() => storedSelection ?? (config.svgTemplatePin && config.svgTemplateMode ? {
    pin: config.svgTemplatePin, mode: config.svgTemplateMode, name: config.svgTemplateName ?? t("savedTemplateName"), kind: config.svgTemplateKind ?? "framed" as const,
  } : null), [storedSelection, config.svgTemplatePin, config.svgTemplateMode, config.svgTemplateName, config.svgTemplateKind, t]);
  const currentSelection = useRef(selection);
  useEffect(() => { currentSelection.current = selection; }, [selection]);
  const [available, setAvailable] = useState<boolean | null>(null);
  const [cards, setCards] = useState<SvgTemplateCard[]>([]);
  const [pilotId, setPilotId] = useState<string | null>(null);
  useEffect(() => {
    if (process.env.NODE_ENV !== "development" ||
        !["localhost", "127.0.0.1", "[::1]"].includes(window.location.hostname)) return;
    const params = new URLSearchParams(window.location.search);
    if (params.get("samples") === "1") setPilotId(params.get("testTemplate"));
  }, []);
  const pilotCard = pilotId ? cards.find(card => card.provider === "user" &&
    card.templateId === pilotId && card.registrationState !== "archived") : undefined;
  const locale = useLocale();
  const catalogCopy = templateCatalogCopy(locale);
  const styleCopy = styleGenerationCopy(locale);
  const [query, setQuery] = useState("");
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [favorites, setFavorites] = useState<Set<string>>(new Set());
  const favoriteKey = (id: string) => `presenton:svg-template:favorite:${id}`;
  useEffect(() => {
    try {
      setFavorites(new Set(cards.filter(card => localStorage.getItem(favoriteKey(card.templateId)) === "1")
        .map(card => card.templateId)));
    } catch { /* Keep in-memory choices when storage is disabled. */ }
  }, [cards]);
  const toggleFavorite = (id: string) => {
    const next = new Set(favorites);
    if (next.has(id)) next.delete(id); else next.add(id);
    setFavorites(next);
    try {
      if (next.has(id)) localStorage.setItem(favoriteKey(id), "1");
      else localStorage.removeItem(favoriteKey(id));
    } catch { /* This session only. */ }
  };
  const catalog = cards.filter(card => card.provider === "user" && card.registrationState !== "archived");
  const filterText = query.trim().normalize().toLocaleLowerCase();
  const visibleCards = catalog.filter(card => (!favoritesOnly || favorites.has(card.templateId)) &&
    card.name.normalize().toLocaleLowerCase().includes(filterText));
  const favoritesFilter = useRef<HTMLInputElement>(null);
  const [editingIds, setEditingIds] = useState<Set<string>>(new Set());
  const onEditing = useCallback((id: string, editing: boolean) => {
    setEditingIds(previous => {
      const next = new Set(previous);
      if (editing) next.add(id); else next.delete(id);
      return next;
    });
  }, []);
  const editing = editingIds.size > 0;
  const [pinnedCard, setPinnedCard] = useState<SvgTemplateCard | null>(null);
  const [error, setError] = useState<"" | "load_failed" | "availability_failed">("");
  const [loading, setLoading] = useState(true);
  const [refresh, setRefresh] = useState(0);
  const [name, setName] = useState("");
  const [file, setFile] = useState<File | null>(null);
  const [nativeFixedTextLayout, setNativeFixedTextLayout] = useState(false);
  const [optimizeDesign, setOptimizeDesign] = useState(true);
  const [sourcePages, setSourcePages] = useState("");
  const selectedSourcePages = useMemo(() => {
    if (!sourcePages.trim()) return undefined;
    const parts = sourcePages.trim().split(",");
    if (parts.length > 100 || parts.some(page => !/^[1-9]\d*$/.test(page.trim()))) return null;
    const pages = parts.map(Number);
    if (pages.some(page => !Number.isSafeInteger(page)) || new Set(pages).size !== pages.length) return null;
    return pages;
  }, [sourcePages]);
  const [referenceOnly, setReferenceOnly] = useState(false);
  const [registrationDesign, setRegistrationDesign] = useState(initialSvgTemplateRegistrationDesign);
  const [registrationDesignImporting, setRegistrationDesignImporting] = useState(false);
  const [busy, setBusy] = useState(false);
  const [addOpen, setAddOpen] = useState(false);
  const addFormId = useId();
  const [rawDraft, setDraft] = useState<SvgTemplateDraft | null>(null);
  // Generated styles return an empty package object without a frame list.
  const draft = useMemo(() => rawDraft?.template.kind === "style" && rawDraft.package && !rawDraft.package.frames
    ? { ...rawDraft, package: null } : rawDraft, [rawDraft]);
  const currentDraft = useRef(draft);
  useEffect(() => { currentDraft.current = draft; }, [draft]);
  const [selectedFrames, setSelectedFrames] = useState<string[]>([]);
  const [reviewDirty, setReviewDirty] = useState(false);
  const [confirmed, setConfirmed] = useState(false);
  const [preparation, setPreparation] = useState<{ operationId: string; state: string; errorCode?: string } | null>(null);
  const [capability, setCapability] = useState<SvgTemplateCapability | null>(null);
  const capabilityEpoch = useRef(0);
  const ownerEpoch = useRef(0);
  const preparationEpoch = useRef(0);
  const managementEpoch = useRef(0);
  const draftEpoch = useRef(0);
  const ownerAlive = useRef(true);
  const [ownerInvalidated, setOwnerInvalidated] = useState(false);
  const live = (epoch: number) => ownerAlive.current && ownerEpoch.current === epoch;
  // Every draft request takes a new draft epoch. Close, a newer draft request or a session
  // change makes it stale: a stale response must not touch the draft panel, and a stale
  // request's completion must not release the busy state that a newer request holds.
  const beginDraftRequest = () => {
    const owner = ownerEpoch.current;
    return beginEpochRequest(draftEpoch, () => live(owner));
  };
  useEffect(() => {
    ownerAlive.current = true;
    const invalidate = () => {
      ownerEpoch.current += 1; ownerAlive.current = false; capabilityEpoch.current += 1;
      setOwnerInvalidated(true); setAvailable(false); setCards([]); setPinnedCard(null); setDraft(null); setPreparation(null); setCapability(null);
      setFile(null); setFavorites(new Set()); setQuery(""); setName(""); setNativeFixedTextLayout(false); setSourcePages(""); setBusy(false); setConfirmed(false); setReviewDirty(false);
      setOptimizeDesign(true); setReferenceOnly(false);
      setRegistrationDesign(initialSvgTemplateRegistrationDesign); setRegistrationDesignImporting(false);
      dispatch(invalidateSvgTemplateSession());
      onConfigChange("svgTemplatePin", undefined); onConfigChange("svgTemplateMode", undefined);
      onConfigChange("svgTemplateFrameMap", undefined); onConfigChange("svgTemplateCapabilityState", undefined);
      onConfigChange("svgTemplateCapabilityReason", undefined);
      onConfigChange("svgDesignSkillPin", undefined); onConfigChange("svgDesignSkillName", undefined);
    };
    window.addEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate);
    window.addEventListener("presenton:auth-logout", invalidate);
    return () => { ownerEpoch.current += 1; ownerAlive.current = false; window.removeEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate); window.removeEventListener("presenton:auth-logout", invalidate); };
  // A session boundary permanently invalidates this mounted picker.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dispatch]);
  const canvas = svgTemplateCanvas(config);
  const canvasKey = JSON.stringify(canvas);
  useEffect(() => { preparationEpoch.current += 1; setPreparation(null); }, [canvasKey, selection?.pin.digest, selection?.mode]);
  const catalogSelection = cards.find(card => selection && card.templateId === selection.pin.templateId &&
    card.pin?.revision === selection.pin.revision && card.pin.digest === selection.pin.digest);
  const selected = catalogSelection ?? (selection && pinnedCard?.templateId === selection.pin.templateId &&
    pinnedCard.pin?.revision === selection.pin.revision && pinnedCard.pin.digest === selection.pin.digest ? pinnedCard : undefined);
  useEffect(() => {
    let cancelled = false;
    const owner = ownerEpoch.current;
    setPinnedCard(null);
    if (!selection || catalogSelection || !live(owner)) return;
    SvgTemplatesApi.version(selection.pin).then(result => {
      if (!cancelled && live(owner) && validTemplateCard(result.template) && result.template.provider === "user" && result.template.templateId === selection.pin.templateId &&
        result.template.pin?.revision === selection.pin.revision && result.template.pin.digest === selection.pin.digest) setPinnedCard(result.template);
    }).catch(() => { /* Capability admission remains fail closed; no head substitution. */ });
    return () => { cancelled = true; };
  // Mode availability belongs to the selected immutable revision, not the current catalogue head.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selection?.pin.templateId, selection?.pin.revision, selection?.pin.digest, catalogSelection, refresh]);
  const hasCommonTitleDesign = config.commonHeaderMode !== "free";
  // A template-redesign deck is generated only at the template's own canvas.
  const lockedCanvas = selection?.mode === "template-redesign" && selected?.sourceCanvas ? templateSourceCanvasSelector(selected.sourceCanvas) : null;
  const lockedCanvasKey = JSON.stringify(lockedCanvas);
  useEffect(() => {
    if (!lockedCanvas) return;
    for (const [key, value] of Object.entries(lockedCanvas) as Array<[keyof PresentationConfig, unknown]>) {
      if (JSON.stringify(config[key]) !== JSON.stringify(value)) onConfigChange(key, value);
    }
  // The lock and the current request canvas are the only inputs.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [lockedCanvasKey, canvasKey]);

  useEffect(() => {
    let cancelled = false;
    const owner = ownerEpoch.current;
    // Defer catalog replacement until local version editors have saved or closed.
    if (!live(owner) || editing) return;
    setLoading(true);
    let checkingAvailability = true;
    SvgTemplatesApi.availability().then(async availability => {
      if (cancelled || !live(owner)) return;
      if (typeof availability.enabled !== "boolean") throw new Error();
      checkingAvailability = false;
      setAvailable(availability.enabled); setError("");
      if (!availability.enabled) { setCards([]); setFile(null); return; }
      const result = await SvgTemplatesApi.list();
      if (!Array.isArray(result.templates) || !result.templates.every(card => validTemplateCard(card, true)) ||
          new Set(result.templates.map(card => card.templateId)).size !== result.templates.length) {
        throw new Error("invalid_template_catalog");
      }
      if (!cancelled && live(owner)) setCards(result.templates);
    })
      .catch(() => {
        if (cancelled || !live(owner)) return;
        setCards([]);
        if (checkingAvailability) {
          setAvailable(null);
          setFile(null);
          setError("availability_failed");
        } else {
          setError("load_failed");
        }
      })
      .finally(() => { if (!cancelled && live(owner)) setLoading(false); });
    return () => { cancelled = true; };
  }, [refresh, editing]);

  const availabilityFailed = available === null && error === "availability_failed";
  useEffect(() => {
    const owner = ownerEpoch.current;
    if (!live(owner)) return;
    const epoch = ++capabilityEpoch.current;
    setCapability(null);
    onConfigChange("svgTemplateCapabilityReason", undefined);
    if (!selection) { onConfigChange("svgTemplateCapabilityState", undefined); return; }
    if (availabilityFailed) {
      setCapability({ state: "blocked", reasonCode: "capability_check_failed", nextAction: null, contractDigest: "" });
      onConfigChange("svgTemplateCapabilityState", "blocked");
      onConfigChange("svgTemplateCapabilityReason", "capability_check_failed");
      return;
    }
    onConfigChange("svgTemplateCapabilityState", "checking");
    if (available === null) return;
    SvgTemplatesApi.capability({ templatePin: selection.pin, mode: selection.mode, canvas,
      ...(sourceContentMode ? { sourceMode: "source_content_restyle" } : {}),
      hasCompanyMaster, hasCommonTitleDesign,
    }).then(result => {
      if (epoch !== capabilityEpoch.current || !live(owner)) return;
      const resolved = available === false ? { ...result, state: "blocked" as const, reasonCode: "svg_template_registration_disabled", nextAction: null } : result;
      setCapability(resolved); onConfigChange("svgTemplateCapabilityState", resolved.state);
      onConfigChange("svgTemplateCapabilityReason", resolved.reasonCode);
    }).catch(() => {
      if (epoch !== capabilityEpoch.current || !live(owner)) return;
      setCapability({ state: "blocked", reasonCode: "capability_check_failed", nextAction: null, contractDigest: "" });
      onConfigChange("svgTemplateCapabilityState", "blocked");
      onConfigChange("svgTemplateCapabilityReason", "capability_check_failed");
    });
    return () => { capabilityEpoch.current += 1; };
  // Configuration updates are passed by the upload form; only capability inputs invalidate a result.
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [selection, canvasKey, sourceContentMode, hasCompanyMaster, hasCommonTitleDesign, available, availabilityFailed, refresh]);

  useEffect(() => {
    const owner = ownerEpoch.current;
    if (!live(owner) || !preparation || !["queued", "running", "pending"].includes(preparation.state)) return;
    const revision = preparationEpoch.current;
    const timer = window.setTimeout(() => {
      SvgTemplatesApi.operation(preparation.operationId).then(result => {
        if (!live(owner) || revision !== preparationEpoch.current) return;
        setPreparation({ operationId: preparation.operationId, state: result.state, errorCode: result.errorCode });
        if (["succeeded", "completed"].includes(result.state)) setRefresh(value => value + 1);
      }).catch(() => { if (live(owner) && revision === preparationEpoch.current) setPreparation({ ...preparation, state: "unknown", errorCode: "operation_status_unknown" }); });
    }, 2000);
    return () => window.clearTimeout(timer);
  }, [preparation]);
  // A draft that is still being analyzed has no result to show yet: follow it until the server leaves "analyzing".
  const analyzingTemplateId = draft?.template.registrationState === "analyzing" ? draft.template.templateId : null;
  useEffect(() => {
    if (!analyzingTemplateId) return;
    const owner = ownerEpoch.current;
    if (!live(owner)) return;
    const epoch = draftEpoch.current;
    let cancelled = false;
    const timer = window.setTimeout(() => {
      SvgTemplatesApi.draft(analyzingTemplateId).then(result => {
        if (cancelled || !live(owner) || epoch !== draftEpoch.current
          || !validTemplateCard(result.template) || result.template.provider !== "user"
          || result.template.templateId !== analyzingTemplateId || result.operationId !== draft?.operationId
          || (result.template.operationId && result.template.operationId !== result.operationId)) return;
        setDraft(result);
        if (result.template.registrationState === "analyzing") return;
        setReviewDirty(false); setConfirmed(false); setRefresh(value => value + 1);
        setSelectedFrames(result.package?.frames?.filter(frame => !frameReviewBlockReason(result, frame) &&
          (result.template.templateId !== pilotId || !result.representativeFrameId ||
            frame.frame_id === result.representativeFrameId)).map(frame => frame.frame_id) ?? []);
      }).catch(() => { /* keep the manual "분석 상태 확인" button as the fallback */ });
    }, 3000);
    return () => { cancelled = true; window.clearTimeout(timer); };
  }, [pilotId, analyzingTemplateId, draft]);
  const prepare = async () => {
    if (!selection || busy || !ownerAlive.current || available !== true) return;
    const owner = ownerEpoch.current;
    setBusy(true);
    const revision = preparationEpoch.current;
    try { const result = await SvgTemplatesApi.prepare({ templatePin: selection.pin, canvas }); if (live(owner) && revision === preparationEpoch.current) setPreparation(result); }
    catch { if (live(owner)) notify.error(t("prepareFailed")); }
    finally { if (live(owner)) setBusy(false); }
  };
  const choose = (card: SvgTemplateCard, published = false) => {
    if (!ownerAlive.current || available !== true || !validTemplateCard(card, !published) || card.provider !== "user" || !card.pin || card.registrationState === "archived" || (!published && card.registrationState !== "ready")) return;
    setPreparation(null);
    dispatch(setPptGenUploadState({ svgTemplateSelection: { pin: card.pin, mode: card.defaultMode, name: card.name, kind: card.kind } }));
    onConfigChange("svgDesignReferenceSnapshotId", undefined);
    onConfigChange("svgDesignReferencePending", false);
    if (card.kind === "framed" && card.defaultMode === "template-redesign") onConfigChange("commonHeaderMode", "free");
  };
  const changeMode = (mode: SvgTemplateMode) => {
    if (!selection || !ownerAlive.current || available !== true) return;
    setPreparation(null);
    dispatch(setPptGenUploadState({ svgTemplateSelection: { ...selection, mode } }));
    if (mode === "template-redesign") onConfigChange("commonHeaderMode", "free");
  };
  const openDraft = async (id: string) => {
    if (!ownerAlive.current) return;
    const current = beginDraftRequest();
    setBusy(true);
    try {
      const result = await SvgTemplatesApi.draft(id);
      if (!current()) return;
      if (!validTemplateCard(result.template) || result.template.provider !== "user" ||
          result.template.templateId !== id || !result.operationId ||
          (result.template.operationId && result.template.operationId !== result.operationId)) {
        notify.error(t("openDraftFailed")); return;
      }
      setDraft(result);
      setReviewDirty(false);
      setSelectedFrames(result.package?.frames?.filter(frame => !frameReviewBlockReason(result, frame) &&
          (result.template.templateId !== pilotId || !result.representativeFrameId ||
            frame.frame_id === result.representativeFrameId)).map(frame => frame.frame_id) ?? []);
      setConfirmed(false);
    }
    catch { if (current()) notify.error(t("openDraftFailed")); }
    finally { if (current()) setBusy(false); }
  };
  const generateStyle = async (request: SvgTemplateGenerateStyleRequest) => {
    if (busy || reviewDirty || !ownerAlive.current || available !== true) return;
    const current = beginDraftRequest();
    setBusy(true);
    try {
      const { template, operationId } = await SvgTemplatesApi.generateStyle(request);
      if (!current() || !template.templateId || !operationId || template.kind !== "style") return;
      // A replay may already be complete. Fetch the full draft before enabling review.
      setDraft({ template: { ...template, registrationState: "analyzing" }, operationId, package: null });
      setReviewDirty(false); setSelectedFrames([]); setConfirmed(false);
      setRefresh(value => value + 1);
      return operationId;
    } catch {
      return undefined;
    } finally {
      if (current()) setBusy(false);
    }
  };
  const register = async () => {
    if (!file || !name.trim() || (!referenceOnly && selectedSourcePages === null) || busy || reviewDirty || registrationDesignImporting || !ownerAlive.current || available !== true) return;
    const current = beginDraftRequest();
    setBusy(true);
    try {
      const admission = await PresentationGenerationApi.uploadDoc([file], `svg-template:${crypto.randomUUID()}`);
      if (!current()) return;
      const common = { name: name.trim(), referenceSnapshotId: admission.referenceSnapshotId };
      const framedOptions = { optimizeDesign };
      const result = await SvgTemplatesApi.register(referenceOnly ? {
        ...common, registrationMode: "style-only",
        ...(registrationDesign.text.trim() ? { designInstructions: { text: registrationDesign.text, source: "user" as const } } : {}),
      } : {
        ...common, registrationMode: "framed",
        ...framedOptions,
        ...svgTemplateRegistrationDesignPayload(registrationDesign),
        ...(nativeFixedTextLayout ? { nativeFixedTextLayout: true } : {}),
        ...(selectedSourcePages ? { sourcePages: selectedSourcePages } : {}),
      });
      if (!current()) return;
      setReviewDirty(false);
      if (!validTemplateCard(result.template) || result.template.provider !== "user" ||
          result.template.kind !== (referenceOnly ? "style" : "framed") || !result.operationId ||
          (result.template.operationId && result.template.operationId !== result.operationId)) {
        notify.error(t("managementConflict")); return;
      }
      setDraft({ template: result.template, operationId: result.operationId, package: null });
      setRefresh(value => value + 1); setConfirmed(false);
    } catch { if (current()) notify.error(t("registerFailed") + " " + catalogCopy.fileHelp); }
    finally { if (current()) setBusy(false); }
  };
  const framePreview = (frame: NonNullable<SvgTemplateDraft["package"]>["frames"][number]) => {
    const url = frame.preview_url || draft?.source_previews?.[String(frame.source_page)];
    if (!url) return <p className="mt-2 text-xs text-amber-800">{t("sourcePreviewMissing")}</p>;
    const source = frame.source_canvas?.logicalSize;
    const region = frame.body_region;
    const frameUrl = draft?.source_previews?.[`frame:${frame.frame_id}`];
    return <div className="mt-2 grid gap-3 sm:grid-cols-2"><div><p className="mb-1 text-xs font-medium">{t("sourceSlide")}</p><div className="relative inline-block max-w-full">
      <img src={resolveBackendAssetUrl(url)} alt={t("sourceSlideAlt", { page: (frame.source_page ?? 0) + 1 })} className="block max-h-64 max-w-full object-contain" />
      {source && region ? <span aria-label={t("bodyRegionAria")} className="pointer-events-none absolute border-2 border-blue-500 bg-blue-400/10" style={{ left: `${region.x / source.width * 100}%`, top: `${region.y / source.height * 100}%`, width: `${region.width / source.width * 100}%`, height: `${region.height / source.height * 100}%` }} /> : null}
    </div></div><div><p className="mb-1 text-xs font-medium">{t("preservedFrame")}</p>{frameUrl ? <img src={resolveBackendAssetUrl(frameUrl)} alt={t("preservedFrameAlt")} className="block max-h-64 max-w-full object-contain" /> : <p className="text-xs text-amber-800">{t("framePreviewMissing")}</p>}</div></div>;
  };
  const styleDraft = draft?.template.kind === "style";
  const generatedStyle = draft?.designInstructions?.source === "generated" || (styleDraft && !!rawDraft?.package && !rawDraft.package.frames);
  const reviewed = draft && !draft.skillReviewRequired && (!draft.state || draft.state === "succeeded")
    && ["review-required", "failed"].includes(draft.template.registrationState);
  const extraction = draft?.analysis?.designExtraction;
  const instructionLabels = {
    user: t("instructionsProvided"), extracted: t("instructionsExtracted"),
    generated: t("instructionsGenerated"), improved: t("instructionsImproved"),
  };
  const styleReviewable = styleDraft && reviewed && draft?.template.registrationState === "review-required"
    && (!generatedStyle || !!draft?.designInstructions?.text.trim());
  const closeDraft = () => {
    if (busy) return;
    if (reviewDirty && !window.confirm(locale.startsWith("en")
      ? "Discard your unsaved review changes?"
      : "저장하지 않은 검토 내용을 버리시겠습니까?")) return;
    draftEpoch.current += 1;
    setDraft(null);
    setReviewDirty(false);
    setConfirmed(false);
    setSelectedFrames([]);
  };
  const publish = async (styleOnly = false) => {
    if (draft?.skillReviewRequired) return;
    if (!draft || busy || !confirmed || reviewDirty || !ownerAlive.current || available !== true) return;
    if (draft.state && draft.state !== "succeeded") return;
    if (draft.template.kind === "style" && (!styleOnly || draft.template.registrationState !== "review-required"
      || (draft.designInstructions?.source === "generated" && !draft.designInstructions.text.trim()))) return;
    if (!styleOnly && (!selectedFrames.length || selectedFrames.some(id => {
      const frame = draft.package?.frames.find(item => item.frame_id === id);
      return !frame || Boolean(frameReviewBlockReason(draft, frame));
    }))) return;
    const owner = ownerEpoch.current;
    const epoch = draftEpoch.current;
    const templateId = draft.template.templateId;
    const operationId = draft.operationId;
    const current = () => live(owner) && epoch === draftEpoch.current
      && currentDraft.current?.template.templateId === templateId
      && currentDraft.current?.operationId === operationId;
    setBusy(true);
    try {
      const expectedHeadRevision = draft.template.headRevision ?? draft.template.pin?.revision ?? 0;
      const result = await SvgTemplatesApi.publish(templateId, {
        operationId, expectedHeadRevision, selectedFrameIds: styleOnly ? [] : selectedFrames,
        confirmReview: confirmed, ...(styleOnly ? { styleOnly: true } : {}),
      });
      if (!current()) return;
      const published = result.template;
      if (!validTemplateCard(published, true) || published.provider !== "user" ||
          published.templateId !== templateId || published.pin?.revision !== expectedHeadRevision + 1 ||
          published.registrationState !== "ready" || published.kind !== (styleOnly ? "style" : "framed")) {
        setBusy(false);
        setConfirmed(false);
        notify.error(t("managementConflict"));
        return;
      }
      setBusy(false);
      setDraft(null); setRefresh(value => value + 1); choose(published);
    } catch { if (current()) { setBusy(false); notify.error(t("publishFailed")); } }
  };

  if (ownerInvalidated) return <p role="status" className="mt-4 text-sm text-slate-500">{t("sessionChanged")}</p>;
  if (available === false && !selection && !config.svgDesignSkillPin) return null;
  return <section className="mt-4 space-y-4 rounded-xl border border-slate-200 p-4" aria-label={t("sectionTitle")}>
      {pilotCard && available && !draft && (
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-blue-200 bg-blue-50 px-4 py-3">
          <div className="min-w-0">
            <p className="text-sm font-semibold text-slate-900">{pilotCard.name}</p>
            <p className="text-xs text-slate-600">
              {pilotCard.registrationState === "ready"
                ? "개인 테스트용 템플릿을 선택하고 생성 설정을 확인하세요."
                : "원본과 프레임의 고정 영역을 비교한 후 사용할 페이지를 승인하세요."}
            </p>
          </div>
          {pilotCard.registrationState === "ready" ? (
            <Button type="button" size="sm" disabled={busy || reviewDirty || !pilotCard.pin || selection?.pin.digest === pilotCard.pin.digest}
              onClick={() => choose(pilotCard)}>
              {pilotCard.pin && selection?.pin.digest === pilotCard.pin.digest ? "선택됨" : "테스트 템플릿 선택"}
            </Button>
          ) : (
            <Button type="button" size="sm" disabled={busy || reviewDirty}
              onClick={() => void openDraft(pilotCard.templateId)}>
              {pilotCard.registrationState === "analyzing" ? "분석 상태 확인" : "프레임 검토"}
            </Button>
          )}
        </div>
      )}
    <div className="flex flex-wrap items-center justify-between gap-2"><h3 className="text-sm font-semibold">{t("sectionTitle")}</h3><Button type="button" size="sm" variant="ghost" disabled={busy || editing || loading} onClick={() => setRefresh(value => value + 1)}>{error ? t("retryLoad") : t("refresh")}</Button></div>
    {loading ? <p role="status" className="text-xs text-slate-500">{t("loading")}</p> : null}
    {available === false && <p role="status" className="text-sm text-slate-600">{t("registrationDisabled")}</p>}
    {error && !loading ? <p role="alert" className="text-sm text-rose-700">{error === "availability_failed" ? t("availabilityFailed") : t("loadFailed")}</p> : null}
    {catalog.length > 0 && <div className="flex flex-wrap items-center gap-3 text-sm">
      <input type="search" disabled={busy || editing} className="min-w-0 flex-1 rounded-md border px-3 py-2" value={query}
        aria-label={catalogCopy.search} placeholder={catalogCopy.search}
        onChange={event => setQuery(event.target.value)} />
      <label className="flex items-center gap-2"><input type="checkbox" ref={favoritesFilter} disabled={busy || editing} checked={favoritesOnly}
        onChange={event => setFavoritesOnly(event.target.checked)} />{catalogCopy.favoritesOnly}</label>
      <span role="status">{visibleCards.length} / {catalog.length}</span>
    </div>}
    {editing && <p role="status" className="text-xs text-slate-600">
      {locale.startsWith("en") ? "Save or close the template review to change filters." : "양식 검토를 저장하거나 닫으면 필터를 변경할 수 있습니다."}
    </p>}
    <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
      {available === true ? <div className="rounded-lg border border-dashed border-slate-300 p-3" data-testid="svg-template-add-card">
        <FilePlus2 className="mb-2 h-5 w-5 text-violet-600" aria-hidden="true" />
        <p className="text-sm font-medium">{t("addTemplate")}</p>
        <p className="mt-1 text-xs text-slate-500">{t("addTemplateCardDescription")}</p>
        <Button className="mt-2" type="button" variant="outline" size="sm" aria-expanded={addOpen} aria-controls={addFormId} data-testid="svg-template-add-toggle" onClick={() => setAddOpen(open => !open)}>{addOpen ? t("addTemplateHide") : t("addTemplateShow")}</Button>
        <form id={addFormId} hidden={!addOpen} aria-label={t("addTemplate")} data-testid="svg-template-add-form" onSubmit={event => { event.preventDefault(); void register(); }}>
          <p className="mt-3 text-xs text-slate-500">{t("addTemplateHint")}</p>
          <label className="mt-3 block text-sm">{t("templateName")}<input className="mt-1 block w-full rounded border p-2" value={name} disabled={busy} onChange={event => setName(event.target.value)} maxLength={160} /></label>
          <label className="mt-3 block text-sm">{t("pptxFile")}<input className="mt-1 block w-full text-xs" type="file" accept=".pptx" disabled={busy} onChange={event => { const next = event.target.files?.[0] ?? null; if (next && !/\.pptx$/i.test(next.name)) { event.target.value = ""; setFile(null); notify.error(t("pptxRequired")); return; } setFile(next); if (next && !name) setName(next.name.replace(/\.pptx$/i, "")); }} /></label>
          <fieldset className="mt-3 space-y-2 text-sm" disabled={busy || registrationDesignImporting}>
            <legend className="font-medium">{t("registrationType")}</legend>
            <label className="flex gap-2"><input type="radio" name={addFormId} checked={!referenceOnly} onChange={() => setReferenceOnly(false)} />{t("registerLayout")}</label>
            <label className="flex gap-2"><input type="radio" name={addFormId} checked={referenceOnly} onChange={() => setReferenceOnly(true)} />{t("registerReferenceOnly")}</label>
            <p className="text-xs text-slate-600">{referenceOnly ? t("referenceHelp") : t("layoutHelp")}</p>
          </fieldset>
          {!referenceOnly && <div className="mt-3 text-sm">
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={optimizeDesign} disabled={busy}
                aria-describedby={`${addFormId}-optimize-help`}
                onChange={event => setOptimizeDesign(event.target.checked)} />
              {t("optimizeDesign")}
            </label>
            <p id={`${addFormId}-optimize-help`} className="mt-1 text-xs text-slate-600">{t("optimizeDesignHelp")}</p>
          </div>}
          {!referenceOnly && <details className="mt-3 text-sm">
            <summary className="cursor-pointer">{t("analysisOptions")}</summary>
            <label className="mt-2 flex gap-2"><input type="checkbox" checked={nativeFixedTextLayout} disabled={busy} onChange={event => setNativeFixedTextLayout(event.target.checked)} />{t("preserveFixedTextLayout")}</label>
            <p className="mt-1 text-xs text-slate-500">{t("preserveFixedTextLayoutHint")}</p>
            <label className="mt-3 block">{t("analysisSourcePages")}<input className="mt-1 block w-full rounded border p-2" value={sourcePages} disabled={busy} maxLength={1000} aria-invalid={selectedSourcePages === null} aria-describedby={`${addFormId}-pages-help${selectedSourcePages === null ? ` ${addFormId}-pages-error` : ""}`} onChange={event => setSourcePages(event.target.value)} /></label>
            <p id={`${addFormId}-pages-help`} className="mt-1 text-xs text-slate-500">{t("analysisSourcePagesHint")}</p>
            {selectedSourcePages === null ? <p id={`${addFormId}-pages-error`} role="alert" className="mt-1 text-xs text-rose-700">{t("analysisSourcePagesInvalid")}</p> : null}
          </details>}
          <SvgTemplateRegistrationDesignInstructions
            value={registrationDesign}
            onChange={setRegistrationDesign}
            onImportingChange={setRegistrationDesignImporting}
            importing={registrationDesignImporting}
            referenceOnly={referenceOnly}
            canExtract={Boolean(file)}
            disabled={busy}
          />
          <Button className="mt-3" type="submit" size="sm" disabled={busy || reviewDirty || registrationDesignImporting || (!referenceOnly && selectedSourcePages === null) || !file || !name.trim()}>{busy ? t("processing") : t("startAnalysis")}</Button>
        </form>
      </div> : null}
      {available === true && <SvgTemplateGenerateStyle copy={styleCopy} onGenerate={generateStyle}
        disabled={busy || reviewDirty || draft?.template.registrationState === "analyzing"}
        failedOperationId={draft?.template.registrationState === "failed" ? draft.operationId : undefined} />}
      {visibleCards.map(card => <div key={card.templateId} role="group" aria-label={card.name} className={`min-w-0 rounded-lg border p-3 ${catalogSelection === card ? "border-violet-500 bg-violet-50" : "border-slate-200"}`}>
        <div className="mb-2 flex items-center justify-between text-xs">
          <span>{card.pin && `v${card.pin.revision}`}</span>
          <button type="button" disabled={busy || editing} className="rounded px-2 py-1 hover:bg-slate-100" aria-pressed={favorites.has(card.templateId)}
            onClick={() => {
            if (favoritesOnly) favoritesFilter.current?.focus();
            toggleFavorite(card.templateId);
          }}>
            <span aria-hidden="true">{favorites.has(card.templateId) ? "★" : "☆"}</span> {catalogCopy.favorite}
          </button>
        </div>
        {card.previewUrl ? <img loading="lazy" decoding="async" src={resolveBackendAssetUrl(card.previewUrl)} alt={t("cardPreviewAlt", { name: card.name })} className="mb-2 aspect-video w-full rounded object-contain" /> : null}
        <p className="text-sm font-medium">{card.name}</p><p className="mt-1 text-xs text-slate-500">{t("cardMeta", { kind: card.kind === "framed" ? t("kindFramed") : t("kindStyle"), state: stateLabels[card.registrationState] })}</p>
        <p className="mt-1 text-xs text-slate-500">{t("fontState", { state: templateFontText(card.fontState) })}</p>
        {card.registrationState === "ready" && <p className="text-xs text-slate-600">{card.hasDesignSkill ? t("instructionsAvailable") : t("instructionsNone")}</p>}
        {card.registrationState === "ready" && card.provider === "user" && card.kind === "framed" && (
          <div className="mt-1 space-y-1 text-xs text-slate-600">
            {card.hasDesignSkill === false && <p>
              {locale.startsWith("en")
                ? "Review extraction results in template management to check for a candidate or add text or Markdown. To extract again, register the original PPTX as a new layout with AI extraction."
                : "템플릿 관리에서 추출 결과를 열어 후보를 확인하거나 지침을 직접 입력·가져오세요. 다시 추출하려면 원본 PPTX를 새 양식으로 등록할 때 AI 추출을 선택하세요."}
            </p>}
            <p>{locale.startsWith("en")
              ? "Check fixed header compatibility in the extraction review."
              : "고정 헤더 호환 여부는 추출 결과 검토 화면에서 확인하세요."}</p>
          </div>
        )}
        <div className="mt-2 flex flex-wrap gap-2">
          {card.registrationState === "ready" ? <Button type="button" variant="outline" size="sm" disabled={busy} aria-pressed={catalogSelection === card} onClick={() => choose(card)}>{t("choose")}</Button> : <Button type="button" variant="outline" size="sm" disabled={busy || reviewDirty} onClick={() => void openDraft(card.templateId)}>{t("openAnalysis")}</Button>}
          {available === true && <SvgTemplateDesignPreview card={card} disabled={busy || loading || reviewDirty} />}
          <SvgDesignSkillCardAction card={card} config={config} onConfigChange={onConfigChange} disabled={busy} />
        </div>
        <SvgTemplateManagement key={`${card.templateId}:${card.pin?.digest ?? "draft"}:${card.name}:${card.operationId}`} onEditing={onEditing} onChoose={version => choose(version, true)} card={card}
          previewEnabled={available === true && !loading} busy={busy || reviewDirty || (loading && !editing)} beginRequest={() => {
          const owner = ownerEpoch.current;
          const epoch = ++managementEpoch.current;
          const isCurrent = () => live(owner) && epoch === managementEpoch.current;
          setBusy(true);
          return { isCurrent, finish: () => { if (isCurrent()) setBusy(false); } };
        }} onChanged={event => {
          if (!ownerAlive.current) return;
          const latestSelection = currentSelection.current;
          setRefresh(value => value + 1);
          if (event.kind === "deleted") {
            if (favorites.has(event.templateId)) toggleFavorite(event.templateId);
            if (config.svgDesignSkillPin?.templateId === event.templateId) {
              onConfigChange("svgDesignSkillPin", undefined); onConfigChange("svgDesignSkillName", undefined);
            }
            if (latestSelection?.pin.templateId === event.templateId) {
              dispatch(setPptGenUploadState({ svgTemplateSelection: null }));
              onConfigChange("svgTemplatePin", undefined); onConfigChange("svgTemplateMode", undefined);
              onConfigChange("svgTemplateName", undefined); onConfigChange("svgTemplateKind", undefined);
              onConfigChange("svgTemplateFrameMap", undefined); onConfigChange("svgTemplateCapabilityState", undefined);
              onConfigChange("svgTemplateCapabilityReason", undefined);
            }
            if (draft?.template.templateId === event.templateId) { draftEpoch.current += 1; setDraft(null); setReviewDirty(false); setConfirmed(false); }
          }
          if (event.kind === "updated" && event.name) {
            if (latestSelection?.pin.templateId === event.templateId) {
              dispatch(setPptGenUploadState({ svgTemplateSelection: { ...latestSelection, name: event.name } }));
              onConfigChange("svgTemplateName", event.name);
            }
            if (config.svgDesignSkillPin?.templateId === event.templateId) onConfigChange("svgDesignSkillName", event.name);
          }
          if (event.kind === "draft") void openDraft(event.templateId);
        }} />
      </div>)}
    </div>
    <SvgDesignSkillSelection config={config} onConfigChange={onConfigChange} />
    {selection ? <div className="space-y-3 rounded-lg bg-slate-50 p-3">
      <p className="text-xs text-violet-700">{catalogCopy.selectedVersion} · v{selection.pin.revision}</p>
      {available === true && selection.mode === "template-redesign" && selected && (
        <SvgTemplateDesignPreview card={selected} disabled={busy || loading || reviewDirty}
          historyPin={selected.registrationState === "ready" ? undefined : selection.pin} />
      )}
      <div className="flex items-center justify-between gap-2"><p className="text-sm font-medium">{selection.name}</p><Button type="button" variant="ghost" size="sm" disabled={busy} onClick={() => dispatch(setPptGenUploadState({ svgTemplateSelection: null }))}>{t("clearSelection")}</Button></div>
      {selection.kind === "framed" ? <fieldset className="space-y-2"><legend className="mb-2 text-sm font-medium">{t("generationMode")}</legend>{(["template-redesign", "free-design"] as const).map(mode => <label key={mode} className="flex gap-2 text-sm"><input type="radio" name="svg-template-mode" value={mode} checked={selection.mode === mode} disabled={busy || available !== true || (selected ? !selected.supportedModes.includes(mode) : true)} onChange={() => changeMode(mode)} /><span>{modeLabels[mode]}<span className="mt-1 block text-xs text-slate-500">{modeDescriptions[mode]}</span></span></label>)}</fieldset> : null}
      <p role="status" className={`text-xs ${capability?.state === "available" ? "text-emerald-700" : "text-amber-800"}`}>{!capability ? t("capabilityChecking") : capability.state === "available" ? t("capabilityAvailable") : capability.state === "preparation-required" ? t("capabilityPreparationRequired") : t("capabilityBlocked")}</p>
      {available === true && capability?.state === "preparation-required" ? <Button type="button" size="sm" variant="outline" disabled={busy || Boolean(preparation && ["queued", "running", "pending"].includes(preparation.state))} onClick={() => void prepare()}>{t("prepareCanvas")}</Button> : null}
      {preparation ? <p role="status" className="text-xs text-slate-600">{t("preparationStatus", { state: templateOperationText(preparation.state), reason: preparation.errorCode ? localReasonText(preparation.errorCode) : "" })}</p> : null}
      {capability && capability.state !== "available" ? <p className="text-xs text-slate-600">{localReasonText(capability.reasonCode)} {capability.reasonCode === "capability_check_failed" ? null : templateActionText(capability.nextAction)}</p> : null}
    </div> : null}
    {available === true && draft ? <div className="space-y-3 rounded-lg border border-amber-200 p-3" aria-label={t("reviewAria")}>
      {draft.canResumeWithCodex && <div className="space-y-2 text-sm">
        <p role="alert">{locale.startsWith("en")
          ? "Pricing was unavailable for the selected provider. You can keep your file and frame reviews and extract the skill with Codex."
          : "선택한 공급자의 모델 요금을 확인할 수 없습니다. 원본 파일과 프레임 검토 내용을 유지한 채 Codex로 추출할 수 있습니다."}</p>
        <Button type="button" size="sm" disabled={busy || reviewDirty} onClick={async () => {
          if (!ownerAlive.current || available !== true || busy || reviewDirty) return;
          const current = beginDraftRequest();
          setBusy(true);
          try {
            const result = await SvgTemplatesApi.review(draft.template.templateId, {
              operationId: draft.operationId, expectedHeadRevision: draft.template.headRevision ?? 0,
              frameReviews: [], skillProvider: "codex",
            });
            if (!current()) return;
            setDraft({ template: { ...draft.template, registrationState: "analyzing" }, operationId: result.operationId, package: null });
            setConfirmed(false); setRefresh(value => value + 1);
          } catch { if (current()) notify.error(t("reviewSaveFailed")); }
          finally { if (current()) setBusy(false); }
        }}>{locale.startsWith("en") ? "Extract with Codex subscription (Astra 6.3 High)" : "Codex 구독으로 추출 (Astra 6.3 High)"}</Button>
      </div>}
      {!draft.canResumeWithCodex && draft.template.registrationState === "failed" && !reviewed && <p role="alert" className="text-sm text-rose-800">
        {styleDraft ? styleCopy.failed : catalogCopy.retry}
      </p>}
      <h4 className="text-sm font-semibold">{draft.template.name} · {stateLabels[draft.template.registrationState]}</h4><details className="text-xs text-slate-500"><summary className="cursor-pointer">{t("jobInfo")}</summary><p>{t("jobId", { id: draft.operationId })}</p></details>
      {reviewed && <div className="space-y-1 text-xs text-slate-700" role="status">
        {extraction && <p>{t("analysisSummary", { pages: extraction.pageCount, patterns: extraction.patternCount, verified: extraction.verifiedPageCount })}</p>}
        <p>{draft.designInstructions?.text.trim() ? instructionLabels[draft.designInstructions.source] : t("instructionsNone")}</p>
        <p>{styleDraft ? t("referenceHelp") : t("approvalHelp")}</p>
      </div>}
      <p className="text-xs">{t("fontPreparation", { state: templateFontText(draft.template.fontState) })}</p>{draft.errorCode ? <p role="alert" className="text-xs text-rose-700">{templateReason(draft.errorCode)}</p> : null}
      {[...(draft.template.issues ?? []), ...(draft.package?.issues ?? [])].map((issue, index) => <p className="text-xs text-amber-800" key={index}>{templateIssueText(issue)}</p>)}
      {(draft.reviewEvidence ?? draft.review_evidence)?.renderer?.approximate ? <p role="status" className="text-xs text-amber-800">{tUpload("approximateSourcePreview")}</p> : null}
      {(draft.reviewEvidence ?? draft.review_evidence)?.status === "blocked" ? <p role="alert" className="text-xs text-amber-800">{templateReason((draft.reviewEvidence ?? draft.review_evidence)?.reason)}</p> : null}
      {draft.package?.frames.map(frame => {
        const blockedReason = frameReviewBlockReason(draft, frame);
        return <div key={frame.frame_id} className="rounded border p-2 text-sm"><label className="flex items-center gap-2"><input type="checkbox" disabled={busy || Boolean(blockedReason)} checked={!blockedReason && selectedFrames.includes(frame.frame_id)} onChange={event => { setConfirmed(false); setSelectedFrames(previous => event.target.checked ? [...previous, frame.frame_id] : previous.filter(id => id !== frame.frame_id)); }} /> {templateRoleText(frame.role)} · {t("sourcePage", { page: (frame.source_page ?? 0) + 1 })}</label>{framePreview(frame)}
          {(frame.issues ?? []).map((issue, index) => <p className="mt-1 text-xs text-amber-800" key={index}>{templateIssueText(issue)}</p>)}
          {rasterPreservationLines(frame).map((line, index) => <p className="mt-1 text-xs text-slate-600" key={`raster-${index}`}>{line}</p>)}
          {frameHasChapterTab(frame) ? <p className="mt-1 text-xs text-slate-600">{tUpload("chapterTabFilled")}</p> : null}
          {blockedReason ? <p role="status" className="mt-1 text-xs text-amber-800">{blockedReason}</p> : null}
        </div>;
      })}
      <SvgTemplateFontSubstitutions key={`fonts:${draft.operationId}:${draft.package?.digest ?? "pending"}`} draft={draft} busy={busy || reviewDirty} onApply={async fontSubstitutions => {
        if (!ownerAlive.current || available !== true) return false;
        const current = beginDraftRequest();
        setBusy(true);
        try {
          const result = await SvgTemplatesApi.review(draft.template.templateId, { operationId: draft.operationId, expectedHeadRevision: draft.template.headRevision ?? draft.template.pin?.revision ?? 0, frameReviews: [], fontSubstitutions });
          if (!current()) return false;
          setDraft({ template: { ...draft.template, registrationState: "analyzing" }, operationId: result.operationId, package: null });
          setConfirmed(false); setRefresh(value => value + 1);
          return true;
        } catch (error) { if (current()) throw error; return false; }
        finally { if (current()) setBusy(false); }
      }} />
      <SvgTemplateReview key={`${draft.operationId}:${draft.package?.digest ?? draft.template.registrationState}`} draft={draft} busy={busy} onDirtyChange={dirty => { setReviewDirty(dirty); setConfirmed(false); }} onSave={async (frames, representativeFrameId, designInstructions) => {
        if (!ownerAlive.current || available !== true) return;
        const current = beginDraftRequest();
        setBusy(true);
        try {
          const result = await SvgTemplatesApi.review(draft.template.templateId, { operationId: draft.operationId, expectedHeadRevision: draft.template.headRevision ?? draft.template.pin?.revision ?? 0, frameReviews: frames, representativeFrameId, designInstructions });
          if (!current()) return;
          setReviewDirty(false);
          setDraft({ template: { ...draft.template, registrationState: "analyzing" }, operationId: result.operationId, package: null });
          setConfirmed(false); setRefresh(value => value + 1);
        } catch { if (current()) notify.error(t("reviewSaveFailed")); }
        finally { if (current()) setBusy(false); }
      }} />
      {reviewDirty ? <p role="status" className="text-xs text-amber-800">{t("reviewDirty")}</p> : null}
      {styleDraft ? <>
        {styleReviewable && <>
          <p className="text-xs text-slate-500">{styleCopy.guide}</p>
          <label className="flex gap-2 text-xs"><input type="checkbox" checked={confirmed} disabled={busy || reviewDirty}
            onChange={event => setConfirmed(event.target.checked)} />{generatedStyle ? styleCopy.confirm : t("confirmReference")}</label>
        </>}
        <div className="flex flex-wrap gap-2">
          <Button type="button" size="sm" variant="outline" disabled={busy || reviewDirty} onClick={() => void openDraft(draft.template.templateId)}>{t("checkStatus")}</Button>
          {styleReviewable && <Button type="button" size="sm" disabled={busy || reviewDirty || !confirmed} onClick={() => void publish(true)}>{generatedStyle ? styleCopy.publish : t("registerReferenceOnly")}</Button>}
          <Button type="button" size="sm" variant="ghost" disabled={busy} onClick={closeDraft}>{t("close")}</Button>
        </div>
      </> : <>
      {draft.package?.frames.length ? <p className="text-xs text-slate-500">{t("reviewGuide")}</p> : null}
      <label className="flex gap-2 text-xs"><input type="checkbox" checked={confirmed} disabled={busy || reviewDirty || !reviewed} onChange={event => setConfirmed(event.target.checked)} />{draft.package?.frames.some(frame => !frameReviewBlockReason(draft, frame)) ? t("confirmCompared") : t("confirmReference")}</label>
      <div className="flex flex-wrap gap-2"><Button type="button" size="sm" variant="outline" disabled={busy || reviewDirty} onClick={() => void openDraft(draft.template.templateId)}>{t("checkStatus")}</Button><Button type="button" size="sm" disabled={busy || reviewDirty || !reviewed || !confirmed || !selectedFrames.length || selectedFrames.some(id => { const frame = draft.package?.frames.find(item => item.frame_id === id); return !frame || Boolean(frameReviewBlockReason(draft, frame)); })} onClick={() => void publish()}>{t("registerSelected")}</Button>{reviewed ? <Button type="button" size="sm" variant="outline" disabled={busy || reviewDirty || !confirmed} onClick={() => void publish(true)}>{t("registerReferenceOnly")}</Button> : null}<Button type="button" size="sm" variant="ghost" disabled={busy} onClick={closeDraft}>{t("close")}</Button></div>
      </>}
    </div> : null}
  </section>;
}
