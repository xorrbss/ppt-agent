"use client";

import { useSyncExternalStore } from "react";
import { Copy, Plus, Trash2 } from "lucide-react";
import type { PresentationData } from "@/store/slices/presentationGeneration";
import { notify } from "@/components/ui/sonner";
import { MAX_NUMBER_OF_SLIDES } from "@/utils/presentationLimits";
import { ApiError } from "../../services/api/api-error-handler";
import {
  PresentationGenerationApi,
  type SlideLifecycleBody,
  type SlideLifecycleResult,
} from "../../services/api/presentation-generation";

type PendingChange = {
  body: SlideLifecycleBody;
  oldOrder: string[];
  selectedId: string;
  selectedIndex: number;
  operationId?: string;
  result?: SlideLifecycleResult;
};
type Session = { status: "idle" | "saving" | "unconfirmed" | "approval"; pending?: PendingChange };
const idleSession: Session = { status: "idle" };
const sessions = new Map<string, Session>();
const listeners = new Set<() => void>();
const subscribe = (listener: () => void) => { listeners.add(listener); return () => { listeners.delete(listener); }; };
const sessionFor = (id: string) => sessions.get(id) ?? idleSession;
const updateSession = (id: string, session: Session) => {
  if (session.status === "idle") sessions.delete(id);
  else sessions.set(id, session);
  listeners.forEach(listener => listener());
};

export function useSlideLifecycleSession(presentationId: string) {
  return useSyncExternalStore(subscribe, () => sessionFor(presentationId), () => idleSession);
}

export function isStoredTemplateSvgPresentation(presentation: PresentationData | null): boolean {
  return presentation?.profile?.driver_id === "svg-v1" &&
    presentation.profile.content_model === "svg" &&
    Array.isArray(presentation.slides) && presentation.slides.length > 0 &&
    presentation.slides.every(slide => slide.layout_group === "svg" &&
      /^svg-template-page\/v[12]$/.test(slide.content?.svgReceipt?.svg_template_page?.schema_version ?? ""));
}

export function StoredTemplateSlideLifecycle({
  presentation, selectedSlide, disabled, onRefresh, onSlideClick,
}: {
  presentation: PresentationData;
  selectedSlide: number;
  disabled: boolean;
  onRefresh: () => Promise<PresentationData | undefined>;
  onSlideClick: (index: number) => void;
}) {
  const session = useSlideLifecycleSession(presentation.id);
  const slides = presentation.slides as { id: string | null }[];
  const selected = slides[selectedSlide];
  const busy = session.status !== "idle";
  const unavailable = disabled || busy || !selected?.id || !Number.isInteger(presentation.revision) ||
    (presentation.revision ?? -1) < 0 || slides.some(slide => !slide.id);
  const atLimit = slides.length >= MAX_NUMBER_OF_SLIDES;

  const finish = async (pending: PendingChange, result: SlideLifecycleResult) => {
    // Once the mutation has succeeded, retry only the read if refreshing fails.
    const completed = { ...pending, result };
    updateSession(presentation.id, { status: "saving", pending: completed });
    const fresh = await onRefresh();
    if (!fresh || fresh.id !== presentation.id || (fresh.revision ?? -1) < result.revision ||
        !Array.isArray(fresh.slides)) throw new Error("slide_lifecycle_refresh_unconfirmed");
    const freshOrder = fresh.slides.map((slide: { id: string }) => slide.id);
    if (fresh.revision === result.revision &&
        (freshOrder.length !== result.order.length || freshOrder.some((id: string, index: number) => id !== result.order[index]))) {
      throw new Error("slide_lifecycle_refresh_mismatch");
    }
    const newId = result.order.find(id => !pending.oldOrder.includes(id));
    const preferred = pending.body.action === "delete" ? pending.selectedId : newId ?? pending.selectedId;
    const index = freshOrder.indexOf(preferred);
    const fallback = Math.min(pending.oldOrder.indexOf(pending.selectedId), freshOrder.length - 1);
    updateSession(presentation.id, idleSession);
    onSlideClick(index >= 0 ? index : Math.max(0, fallback));
    notify.success("페이지 변경 완료", "목록과 템플릿 헤더를 갱신했습니다.");
  };

  const fail = async (error: unknown) => {
    const current = sessionFor(presentation.id);
    if (error instanceof ApiError && error.code === "slide_lifecycle_awaiting_approval") {
      updateSession(presentation.id, { ...current, status: "approval" });
      return;
    }
    const definitive = error instanceof ApiError && error.status >= 400 && error.status < 500;
    if (definitive && !current.pending?.result) {
      updateSession(presentation.id, { ...current, status: "saving" });
      notify.error("페이지 변경 실패", error.status === 409
        ? "문서가 변경되었습니다. 최신 목록을 불러온 뒤 다시 시도해 주세요."
        : "이 페이지에는 요청한 변경을 적용할 수 없습니다.");
      const fresh = await onRefresh();
      if (!fresh || fresh.id !== presentation.id || !Array.isArray(fresh.slides) ||
          (fresh.revision ?? -1) < (current.pending?.body.expected_revision ?? 0)) {
        window.location.reload();
        return;
      }
      const selectedIndex = fresh.slides.findIndex((slide: { id: string }) => slide.id === current.pending?.selectedId);
      updateSession(presentation.id, idleSession);
      onSlideClick(selectedIndex >= 0 ? selectedIndex : Math.max(0, Math.min(selectedSlide, fresh.slides.length - 1)));
    } else {
      updateSession(presentation.id, { ...current, status: "unconfirmed" });
    }
  };

  const perform = async (action: SlideLifecycleBody["action"]) => {
    if (unavailable || sessionFor(presentation.id).status !== "idle" ||
        ((action === "add" || action === "duplicate") && atLimit) ||
        (action === "delete" && slides.length <= 1)) return;
    const pending: PendingChange = {
      body: { action, expected_revision: presentation.revision!,
        ...(action === "add" ? { after_slide_id: selected!.id!, title: "새 페이지" } : { slide_id: selected!.id! }) },
      oldOrder: slides.map(slide => slide.id!), selectedId: selected!.id!, selectedIndex: selectedSlide,
    };
    updateSession(presentation.id, { status: "saving", pending });
    try {
      const result = await PresentationGenerationApi.mutateStoredTemplateSlides(presentation.id, pending.body, {
        onPending: operationId => updateSession(presentation.id, {
          status: "saving", pending: { ...pending, operationId },
        }),
      });
      if ("state" in result && result.state === "awaiting_approval") {
        updateSession(presentation.id, { status: "approval", pending: { ...pending, operationId: result.operation_id } });
        return;
      }
      if (!("revision" in result)) throw new Error("slide_lifecycle_result_unconfirmed");
      await finish(pending, result);
    } catch (error) { await fail(error); }
  };

  const decideDelete = async (action: "approve" | "reject") => {
    const pending = sessionFor(presentation.id).pending;
    if (sessionFor(presentation.id).status !== "approval" || !pending?.operationId || disabled) return;
    updateSession(presentation.id, { status: "saving", pending });
    try {
      await PresentationGenerationApi.decideSlideLifecycleApproval(presentation.id, pending.body, pending.operationId, action);
      if (action === "reject") {
        updateSession(presentation.id, idleSession);
        return;
      }
      const result = await PresentationGenerationApi.waitForSlideLifecycleOperation(presentation.id, pending.body, pending.operationId);
      await finish(pending, result);
    } catch (error) { await fail(error); }
  };

  const confirmPending = async () => {
    const current = sessionFor(presentation.id);
    if (current.status !== "unconfirmed" || !current.pending) return;
    const pending = current.pending;
    if (!pending.operationId && !pending.result) {
      window.location.reload();
      return;
    }
    updateSession(presentation.id, { ...current, status: "saving" });
    try {
      const result = pending.result ?? await PresentationGenerationApi.waitForSlideLifecycleOperation(
        presentation.id, pending.body, pending.operationId!,
      );
      await finish(pending, result);
    } catch (error) { await fail(error); }
  };

  return <div className="shrink-0 border-t border-neutral-200 py-2" data-testid="stored-template-slide-lifecycle">
    {session.status === "approval" ? <div className="text-center text-[11px]" role="group" aria-label="페이지 삭제 승인">
      <p>{(session.pending?.selectedIndex ?? 0) + 1}페이지를 삭제할까요?</p>
      <p className="mt-1 text-[10px] text-neutral-500">문서 버전 {session.pending?.body.expected_revision}의 선택한 페이지가 삭제됩니다.</p>
      <button type="button" disabled={disabled} className="min-h-8 px-1 text-red-700 underline"
        onClick={() => void decideDelete("approve")}>삭제 승인</button>
      <button type="button" disabled={disabled} className="min-h-8 px-1 underline"
        onClick={() => void decideDelete("reject")}>취소</button>
    </div> : busy ? <div role="status" className="text-center text-[11px] text-neutral-600">
      {session.status === "saving" ? "페이지 변경 저장 중…" : "저장 결과 확인이 필요합니다."}
      {session.status === "unconfirmed" && <button type="button" onClick={() => void confirmPending()}
        className="mt-1 block w-full underline">{session.pending?.operationId || session.pending?.result ? "결과 다시 확인" : "문서 새로고침"}</button>}
    </div> : <>
      <div className="mb-1 text-center text-[10px] text-neutral-500">{selectedSlide + 1}페이지</div>
      <div className="flex flex-wrap justify-center gap-1">
        {([ ["add", Plus, "추가"], ["duplicate", Copy, "복제"], ["delete", Trash2, "삭제"] ] as const).map(([action, Icon, label]) =>
          <button key={action} type="button" data-testid={`stored-template-slide-${action}`}
            title={action !== "delete" && atLimit ? `최대 ${MAX_NUMBER_OF_SLIDES}페이지까지 추가할 수 있습니다.`
              : action === "delete" && slides.length <= 1 ? "마지막 페이지는 삭제할 수 없습니다." : `현재 페이지 ${label}`}
            aria-label={action === "add" ? "현재 페이지 다음에 빈 페이지 추가" : `현재 페이지 ${label}`}
            disabled={unavailable || (action === "delete" ? slides.length <= 1 : atLimit)}
            onClick={() => void perform(action)}
            className="flex min-h-9 min-w-6 flex-col items-center justify-center gap-0.5 rounded px-1 text-[10px] hover:bg-neutral-100 disabled:cursor-not-allowed disabled:opacity-40">
            <Icon className="h-3.5 w-3.5" aria-hidden="true" />{label}
          </button>)}
      </div>
    </>}
  </div>;
}
