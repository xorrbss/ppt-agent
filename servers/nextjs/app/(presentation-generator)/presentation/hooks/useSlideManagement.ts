"use client";

import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import { useDispatch, useSelector, useStore } from "react-redux";
import { v4 as uuidv4 } from "uuid";
import { isRecord } from "@/lib/guards";
import type { RootState } from "@/store/store";
import { addNewSlide, setFlaggedSlides, setPresentationData, type PresentationData } from "@/store/slices/presentationGeneration";
import { normalizeBackendAssetUrls } from "@/utils/api";
import { MAX_NUMBER_OF_SLIDES } from "@/utils/presentationLimits";
import { notify } from "@/components/ui/sonner";
import { useLocale } from "next-intl";
import { BLANK_SLIDE_LAYOUT_GROUP, createBlankPresentationSlide, isTemplateFreePresentation } from "../../_shared/blank-slide";
import { ApiError } from "../../services/api/api-error-handler";
import { PresentationGenerationApi, type SlideLifecycleBody } from "../../services/api/presentation-generation";
import { DashboardApi } from "../../services/api/dashboard";
import { loadFonts } from "../../hooks/useFontLoad";
import type { Slide } from "../../types/slide";
import { getSlideManagementCopy } from "../components/slideManagementCopy";
import { deriveFlaggedSlideMap } from "../utils/flaggedSlides";

type SlideAction = SlideLifecycleBody["action"];
type Request = { kind: "lifecycle"; body: SlideLifecycleBody } |
  { kind: "order"; body: { expected_revision: number; slide_ids: string[] }; optimistic: boolean };
type Result = Awaited<ReturnType<typeof PresentationGenerationApi.reorderSlides>>;
type Pending = {
  request: Request;
  oldOrder: string[];
  selectedId: string;
  operationId?: string;
  result?: Result;
  rejected?: boolean;
};
type Session = { status: "idle" } | { status: "saving" | "unconfirmed" | "approval"; pending: Pending };

const idleSession: Session = { status: "idle" };
const sessions = new Map<string, Session>();
const listeners = new Set<() => void>();

function subscribe(listener: () => void) {
  listeners.add(listener);
  return () => { listeners.delete(listener); };
}

function sessionFor(id: string) {
  return sessions.get(id) ?? idleSession;
}

function updateSession(id: string, session: Session) {
  if (session.status === "idle") sessions.delete(id);
  else sessions.set(id, session);
  listeners.forEach(listener => listener());
}

function slideIds(presentation: PresentationData | null): string[] {
  return Array.isArray(presentation?.slides)
    ? presentation.slides.map((slide: Slide) => slide?.id ?? "")
    : [];
}

function sameOrder(a: string[], b: string[]) {
  return a.length === b.length && a.every((id, index) => id === b[index]);
}

function templateStructure(presentation: PresentationData | null) {
  const svg = isRecord(presentation?.theme) && isRecord(presentation.theme.svg) ? presentation.theme.svg : null;
  const snapshot = isRecord(svg?.styleSnapshot) ? svg.styleSnapshot : null;
  const selection = isRecord(snapshot?.svg_template) ? snapshot.svg_template : null;
  const storedTemplate = selection?.mode === "template-redesign";
  const slides: Slide[] = Array.isArray(presentation?.slides) ? presentation.slides : [];
  const receipts = slides.map(slide => {
    const content: unknown = slide?.content;
    return isRecord(content) && isRecord(content.svgReceipt) ? content.svgReceipt : null;
  });
  const sourceLocked = svg?.sourcePreservation != null ||
    receipts.some(receipt => receipt?.source_preservation != null || receipt?.rasterApprovalPin != null);
  const supported = storedTemplate && !sourceLocked && presentation?.profile?.driver_id === "svg-v1" &&
    presentation.profile.content_model === "svg" && slides.length > 0 &&
    slides.every((slide, index) => {
      const page = receipts[index]?.svg_template_page;
      return slide?.layout_group === "svg" && isRecord(page) && typeof page.schema_version === "string" &&
        /^svg-template-page\/v[12]$/.test(page.schema_version);
    });
  return { storedTemplate, sourceLocked, supported };
}

interface SlideManagementOptions {
  presentationId: string;
  selectedSlide: number;
  onSlideClick: (index: number, keepThumbnailsOpen?: boolean) => void;
  loading: boolean;
  mutationsEnabled: boolean;
  lifecycleEnabled: boolean;
}

export function useSlideManagement({
  presentationId, selectedSlide, onSlideClick, loading, mutationsEnabled, lifecycleEnabled,
}: SlideManagementOptions) {
  const copy = getSlideManagementCopy(useLocale());
  const dispatch = useDispatch();
  const store = useStore<RootState>();
  const { presentationData, isStreaming } = useSelector((state: RootState) => state.presentationGeneration);
  const presentation = presentationData?.id === presentationId ? presentationData : null;
  const session = useSyncExternalStore(subscribe, () => sessionFor(presentationId), () => idleSession);
  const readScopeRef = useRef<AbortController | null>(null);
  const selectionKey = presentation?.id ?? "";
  const [selection, setSelection] = useState<{ key: string; anchor: string; ids: string[] }>();
  const ids = slideIds(presentation);
  const revision = presentation?.revision ?? -1;
  const { storedTemplate, sourceLocked, supported } = templateStructure(presentation);
  const templateFree = !storedTemplate && !sourceLocked && isTemplateFreePresentation(presentation);
  const legacy = !storedTemplate && !sourceLocked && mutationsEnabled;
  const validOrder = ids.length > 0 && ids.every(Boolean) && new Set(ids).size === ids.length;
  const busy = loading || Boolean(isStreaming) || session.status !== "idle";
  const ready = validOrder && Number.isInteger(revision) && revision >= 0 && !busy;
  const canReorder = ready && ids.length > 1 && ((supported && lifecycleEnabled) || legacy);
  const activeId = ids[selectedSlide];
  const markedIds = selection?.key === selectionKey ? ids.filter(id => selection.ids.includes(id)) : [];
  const selectedIds = markedIds.length > 0 ? markedIds : activeId ? [activeId] : [];
  const actionTarget = markedIds.includes(activeId) ? activeId : markedIds.at(-1) ?? activeId;

  useEffect(() => {
    const scope = new AbortController();
    readScopeRef.current = scope;
    return () => scope.abort();
  }, [presentationId]);

  function selectSlide(index: number, mode: "single" | "toggle" | "range" = "single", navigate = true) {
    const id = ids[index];
    if (index < 0 || index >= ids.length) return;
    if (mode === "single" || !validOrder) {
      setSelection(navigate || !id ? undefined : { key: selectionKey, anchor: id, ids: [id] });
      if (navigate) onSlideClick(index);
      return;
    }
    if (mode === "toggle") {
      const next = selectedIds.includes(id) ? selectedIds.filter(item => item !== id) : [...selectedIds, id];
      if (next.length === 0) return;
      setSelection({ key: selectionKey, anchor: id, ids: next });
      if (navigate) onSlideClick(ids.indexOf(next.includes(id) ? id : next[next.length - 1]));
      return;
    }
    const anchor = selection?.key === selectionKey ? selection.anchor : activeId;
    const from = Math.max(0, ids.indexOf(anchor ?? id));
    setSelection({ key: selectionKey, anchor: ids[from], ids: ids.slice(Math.min(from, index), Math.max(from, index) + 1) });
    if (navigate) onSlideClick(index);
  }

  function selectAll() {
    if (validOrder) setSelection({ key: selectionKey, anchor: activeId ?? ids[0], ids });
  }

  function targetsFor(id: string) {
    return markedIds.includes(id) ? markedIds : [id];
  }

  function actionReason(action: SlideAction, targetId = actionTarget) {
    if (busy) return copy.busy;
    if (!supported && !(action === "add" && templateFree && legacy)) return copy.unsupported;
    if (supported && !lifecycleEnabled) return copy.unavailable;
    if (!targetId || !ids.includes(targetId) || !validOrder || (supported && !ready)) return copy.unavailable;
    if (action !== "add" && targetsFor(targetId).length !== 1) return copy.singleOnly;
    if (action === "delete" && ids.length <= 1) return copy.lastSlide;
    if (action !== "delete" && ids.length >= MAX_NUMBER_OF_SLIDES) return copy.limit(MAX_NUMBER_OF_SLIDES);
    return undefined;
  }

  function requestIsCurrent() {
    const current = store.getState().presentationGeneration;
    return sessionFor(presentationId).status === "idle" && !current.isStreaming &&
      current.presentationData?.id === presentationId && (current.presentationData.revision ?? -1) === revision &&
      sameOrder(slideIds(current.presentationData), ids);
  }

  async function refresh(pending: Pending, signal?: AbortSignal) {
    if (!signal || signal.aborted) {
      updateSession(presentationId, { status: "unconfirmed", pending });
      return;
    }
    let fresh: PresentationData | undefined;
    try {
      fresh = normalizeBackendAssetUrls<PresentationData | undefined>(
        await DashboardApi.getPresentation(presentationId, signal),
      );
    } catch {
      updateSession(presentationId, { status: "unconfirmed", pending });
      return;
    }
    const latest = store.getState().presentationGeneration.presentationData;
    if (signal.aborted || latest?.id !== presentationId) {
      updateSession(presentationId, { status: "unconfirmed", pending });
      return;
    }
    if ((latest.revision ?? -1) > (fresh?.revision ?? -1)) fresh = latest;
    const minimum = pending.result?.revision ?? pending.request.body.expected_revision;
    const freshIds = slideIds(fresh ?? null);
    if (!fresh || fresh.id !== presentationId || (fresh.revision ?? -1) < minimum ||
      freshIds.length === 0 || (fresh.revision === pending.result?.revision &&
        pending.result && !sameOrder(freshIds, pending.result.order))) {
      updateSession(presentationId, { status: "unconfirmed", pending });
      return;
    }
    if (fresh !== latest) {
      dispatch(setPresentationData(fresh));
      dispatch(setFlaggedSlides(deriveFlaggedSlideMap(fresh)));
      if (fresh.fonts) loadFonts(fresh.fonts);
    }
    updateSession(presentationId, idleSession);
    const newId = pending.result?.order.find(id => !pending.oldOrder.includes(id));
    const index = freshIds.indexOf(newId ?? pending.selectedId);
    if (pending.request.kind === "lifecycle" && pending.result) setSelection(undefined);
    onSlideClick(
      index >= 0 ? index : Math.max(0, Math.min(pending.oldOrder.indexOf(pending.selectedId), freshIds.length - 1)),
      pending.request.kind === "order",
    );
  }

  async function settle(pending: Pending, result: Result, signal?: AbortSignal) {
    const expected = pending.request.body.expected_revision;
    if (result.presentation_id !== presentationId || !Number.isInteger(result.revision) ||
      result.revision < expected || !Array.isArray(result.order) ||
      (pending.request.kind === "lifecycle" && result.revision === expected) ||
      (pending.request.kind === "order" && !sameOrder(result.order, pending.request.body.slide_ids))) {
      updateSession(presentationId, { status: "unconfirmed", pending });
      return;
    }
    if (pending.request.kind === "order" && pending.request.optimistic) {
      const latest = store.getState().presentationGeneration.presentationData;
      if (latest?.id === presentationId) {
        dispatch(setPresentationData({ ...latest, revision: Math.max(latest.revision ?? 0, result.revision) }));
      }
      updateSession(presentationId, idleSession);
      return;
    }
    const completed = { ...pending, result };
    updateSession(presentationId, { status: "saving", pending: completed });
    await refresh(completed, signal);
  }

  async function handleFailure(pending: Pending, error: unknown, signal?: AbortSignal) {
    if (error instanceof ApiError && error.code === "slide_lifecycle_awaiting_approval" && pending.operationId) {
      updateSession(presentationId, { status: "approval", pending });
      return;
    }
    const terminalOperation = error instanceof ApiError && [409, 422].includes(error.status) &&
      isRecord(error.detail) && error.detail.operation_id === pending.operationId;
    if (error instanceof ApiError && error.status >= 400 && error.status < 500 && !pending.result &&
      (!pending.operationId || terminalOperation || error.code === "slide_lifecycle_approval_changed")) {
      const rejected = { ...pending, rejected: true };
      updateSession(presentationId, { status: "saving", pending: rejected });
      if (!signal?.aborted) notify.error(copy.failed, error.status === 409 ? copy.conflict : copy.unsupported);
      await refresh(rejected, signal);
      return;
    }
    updateSession(presentationId, { status: "unconfirmed", pending });
  }

  async function submit(request: Request, selectedId: string) {
    let pending: Pending = { request, oldOrder: ids, selectedId };
    const signal = readScopeRef.current?.signal;
    if (!signal || !requestIsCurrent()) return;
    updateSession(presentationId, { status: "saving", pending });
    const onPending = (operationId: string) => {
      pending = { ...pending, operationId };
      updateSession(presentationId, { status: "saving", pending });
    };

    try {
      if (request.kind === "order") {
        if (request.optimistic && presentation) {
          const byId = new Map<string | null, Slide>(
            presentation.slides.map((slide: Slide) => [slide.id, slide] as const),
          );
          const slides = request.body.slide_ids.map((id, index) => ({ ...byId.get(id)!, index }));
          dispatch(setPresentationData({ ...presentation, slides }));
          onSlideClick(request.body.slide_ids.indexOf(selectedId), true);
        }
        const result = await PresentationGenerationApi.reorderSlides(presentationId, request.body, { onPending });
        await settle(pending, result, signal);
        return;
      }
      const result = await PresentationGenerationApi.mutateStoredTemplateSlides(presentationId, request.body, { onPending });
      if ("revision" in result) await settle(pending, result, signal);
      else updateSession(presentationId, { status: "approval", pending: { ...pending, operationId: result.operation_id } });
    } catch (error) {
      await handleFailure(pending, error, signal);
    }
  }

  function runAction(action: SlideAction, targetId = actionTarget) {
    if (actionReason(action, targetId) || !targetId || !requestIsCurrent()) return;
    if (action === "add" && templateFree && legacy) {
      const index = ids.indexOf(targetId);
      const slideData = createBlankPresentationSlide({
        id: uuidv4(), index: index + 1, presentationId, templateId: BLANK_SLIDE_LAYOUT_GROUP,
      });
      dispatch(addNewSlide({ slideData, index }));
      setSelection(undefined);
      onSlideClick(index + 1);
      return;
    }
    void submit({
      kind: "lifecycle",
      body: {
        action, expected_revision: revision,
        ...(action === "add" ? { after_slide_id: targetId, title: copy.newPage } : { slide_id: targetId }),
      },
    }, targetId);
  }

  function reorder(next: string[]) {
    if (!canReorder || sameOrder(ids, next)) return;
    void submit({ kind: "order", body: { expected_revision: revision, slide_ids: next }, optimistic: legacy }, activeId ?? ids[0]);
  }

  function dropSlide(from: string, to: string) {
    const targets = targetsFor(from);
    const target = ids.indexOf(to);
    if (!ids.includes(from) || target < 0 || targets.includes(to)) return;
    const rest = ids.filter(id => !targets.includes(id));
    const insertion = rest.indexOf(to) + Number(ids.indexOf(from) < target);
    rest.splice(insertion, 0, ...targets);
    reorder(rest);
  }

  function stepOrder(id: string, step: -1 | 1) {
    const targets = targetsFor(id);
    const next = [...ids];
    const from = step === 1 ? next.length - 2 : 1;
    const end = step === 1 ? -1 : next.length;
    for (let i = from; i !== end; i -= step) {
      const other = i + step;
      if (targets.includes(next[i]) && !targets.includes(next[other])) {
        [next[i], next[other]] = [next[other], next[i]];
      }
    }
    return next;
  }

  const approval = session.status === "approval" ? session.pending : undefined;
  const approvalAllowed = Boolean(approval && supported && lifecycleEnabled && !loading && !isStreaming &&
    approval.request.body.expected_revision === revision);

  async function decideDelete(action: "approve" | "reject") {
    const current = sessionFor(presentationId);
    const latest = store.getState().presentationGeneration;
    if (!approvalAllowed || current.status !== "approval" || latest.isStreaming || latest.presentationData?.id !== presentationId ||
      latest.presentationData.revision !== current.pending.request.body.expected_revision) return;
    const { pending } = current;
    if (pending.request.kind !== "lifecycle" || !pending.operationId) return;
    const signal = readScopeRef.current?.signal;
    updateSession(presentationId, { status: "saving", pending });
    try {
      await PresentationGenerationApi.decideSlideLifecycleApproval(presentationId, pending.request.body, pending.operationId, action);
      if (action === "reject") {
        updateSession(presentationId, idleSession);
        return;
      }
      await settle(pending, await PresentationGenerationApi.waitForSlideLifecycleOperation(
        presentationId, pending.request.body, pending.operationId,
      ), signal);
    } catch (error) {
      await handleFailure(pending, error, signal);
    }
  }

  async function confirmPending() {
    const current = sessionFor(presentationId);
    if (current.status !== "unconfirmed") return;
    const { pending } = current;
    const signal = readScopeRef.current?.signal;
    if (!pending.operationId && !pending.result && !pending.rejected) {
      window.location.reload();
      return;
    }
    updateSession(presentationId, { status: "saving", pending });
    try {
      if (pending.result || pending.rejected) {
        await refresh(pending, signal);
        return;
      }
      const result = pending.request.kind === "lifecycle"
        ? await PresentationGenerationApi.waitForSlideLifecycleOperation(presentationId, pending.request.body, pending.operationId!)
        : await PresentationGenerationApi.waitForSlideOrderOperation(presentationId, pending.request.body, pending.operationId!);
      await settle(pending, result, signal);
    } catch (error) {
      await handleFailure(pending, error, signal);
    }
  }

  return {
    copy, actionTarget, selectedIds, canReorder, selectionAvailable: validOrder,
    showActions: storedTemplate || legacy,
    session, approvalAllowed, approvalStale: Boolean(approval && approval.request.body.expected_revision !== revision),
    decideDelete, confirmPending, actionReason, runAction,
    selectSlide, selectAll, dropSlide,
    clearSelection: () => setSelection(undefined),
    canMove: (id: string, step: -1 | 1) => canReorder && ids.includes(id) && !sameOrder(ids, stepOrder(id, step)),
    move: (id: string, step: -1 | 1) => { if (canReorder && ids.includes(id)) reorder(stepOrder(id, step)); },
  };
}

export type SlideManagement = ReturnType<typeof useSlideManagement>;
