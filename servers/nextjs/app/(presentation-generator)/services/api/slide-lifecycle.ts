import { getApiUrl } from "@/utils/api";
import { ApiError, ApiResponseHandler } from "./api-error-handler";
import { getHeader } from "./header";
import { getWorkspaceTimeline, postWorkspaceOperationAction } from "./workspace-commands";
import type { WorkspaceOperationAnchor } from "../../presentation/workspace/types";

export type SlideLifecycleBody = {
  action: "add" | "delete" | "duplicate";
  expected_revision: number;
  slide_id?: string;
  after_slide_id?: string;
  title?: string;
};

export type SlideLifecycleResult = {
  presentation_id: string;
  revision: number;
  order: string[];
  operation_id: string;
};
export type SlideLifecycleApproval = {
  presentation_id: string;
  operation_id: string;
  state: "awaiting_approval";
};

type PollOptions = { signal?: AbortSignal; onPending?: (operationId: string) => void };

export async function mutateStoredTemplateSlides(
  presentationId: string, body: SlideLifecycleBody, options: PollOptions = {},
): Promise<SlideLifecycleResult | SlideLifecycleApproval> {
  const response = await fetch(getApiUrl(`/api/v1/ppt/presentation/${presentationId}/slides/lifecycle`), {
    method: "POST", headers: getHeader(), body: JSON.stringify(body),
    cache: "no-cache", signal: options.signal,
  });
  try {
    const result: SlideLifecycleResult | SlideLifecycleApproval = await ApiResponseHandler.handleResponse(response, "페이지 변경을 저장하지 못했습니다");
    if (result.presentation_id !== presentationId || typeof result.operation_id !== "string") {
      throw new ApiError("페이지 변경 결과를 확인하지 못했습니다", { code: "slide_lifecycle_result_mismatch" });
    }
    if ("state" in result) {
      if (body.action !== "delete" || result.state !== "awaiting_approval") {
        throw new ApiError("페이지 변경 상태를 확인하지 못했습니다", { code: "slide_lifecycle_result_mismatch" });
      }
    } else if (!Number.isInteger(result.revision) || result.revision <= body.expected_revision ||
        !Array.isArray(result.order) || !result.order.length || !result.order.every(id => typeof id === "string") ||
        new Set(result.order).size !== result.order.length) {
      throw new ApiError("페이지 변경 결과를 확인하지 못했습니다", { code: "slide_lifecycle_result_mismatch" });
    }
    return result;
  } catch (error) {
    const operationId = response.headers.get("X-Workspace-Operation-ID");
    if (!(error instanceof ApiError) || error.status !== 503 ||
        error.code !== "slide_order_still_running" || !operationId ||
        !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i.test(operationId)) throw error;
    options.onPending?.(operationId);
    return waitForSlideLifecycleOperation(presentationId, body, operationId, options.signal);
  }
}

function matchesLifecycleOperation(operation: WorkspaceOperationAnchor, presentationId: string, body: SlideLifecycleBody) {
  return operation.operationType === "presentation.slides.reorder" &&
    operation.target?.presentation_id === presentationId &&
    operation.expectedRevision === body.expected_revision &&
    operation.target?.context?.action === body.action &&
    (!body.slide_id || operation.target?.context?.slide_id === body.slide_id) &&
    (!body.after_slide_id || operation.target?.context?.after_slide_id === body.after_slide_id) &&
    (!body.title || operation.target?.context?.title === body.title);
}

export async function decideSlideLifecycleApproval(
  presentationId: string, body: SlideLifecycleBody, operationId: string, action: "approve" | "reject",
) {
  let beforePosition: number | undefined;
  do {
    const page = await getWorkspaceTimeline(presentationId, { limit: 200, beforePosition });
    const operation = page.items.find(item => item.anchorType === "operation" && item.operationId === operationId);
    if (operation?.anchorType === "operation") {
      if (!matchesLifecycleOperation(operation, presentationId, body)) {
        throw new ApiError("삭제 승인 상태가 변경되었습니다", { status: 409, code: "slide_lifecycle_approval_changed" });
      }
      if (action === "approve" && ["queued", "running", "succeeded"].includes(operation.status)) return;
      if (action === "reject" && ["rejected", "cancelled"].includes(operation.status)) return;
      if (operation.status !== "awaiting_approval" || !Number.isInteger(operation.version)) {
        throw new ApiError("삭제 승인 상태가 변경되었습니다", { status: 409, code: "slide_lifecycle_approval_changed" });
      }
      await postWorkspaceOperationAction(operationId, {
        action, expectedRevision: body.expected_revision, expectedOperationVersion: operation.version,
        idempotencyKey: `slide-lifecycle:${operationId}:${action}`,
      });
      return;
    }
    if (!page.hasMore || page.nextBeforePosition === undefined ||
        (beforePosition !== undefined && page.nextBeforePosition >= beforePosition)) break;
    beforePosition = page.nextBeforePosition;
  } while (true);
  throw new ApiError("삭제 승인 작업을 확인하지 못했습니다", { code: "slide_lifecycle_approval_unconfirmed" });
}

export async function waitForSlideLifecycleOperation(
  presentationId: string, body: SlideLifecycleBody, operationId: string, signal?: AbortSignal,
): Promise<SlideLifecycleResult> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  signal?.addEventListener("abort", abort, { once: true });
  if (signal?.aborted) abort();
  const timeout = window.setTimeout(abort, 60_000);
  const unconfirmed = () => new ApiError("페이지 변경 상태를 확인하지 못했습니다", {
    code: "slide_lifecycle_unconfirmed", detail: { operation_id: operationId },
  });
  try {
    while (!controller.signal.aborted) {
      let beforePosition: number | undefined;
      do {
        const page = await getWorkspaceTimeline(presentationId, {
          limit: 200, beforePosition, signal: controller.signal,
        });
        const operation = page.items.find(item => item.anchorType === "operation" && item.operationId === operationId);
        if (operation?.anchorType === "operation") {
          if (!matchesLifecycleOperation(operation, presentationId, body)) throw unconfirmed();
          if (operation.status === "awaiting_approval") {
            throw new ApiError("삭제 승인이 필요합니다", { code: "slide_lifecycle_awaiting_approval" });
          }
          if (operation.status === "succeeded") {
            const order = operation.result?.order;
            const revision = operation.resultRevision;
            if (operation.result?.action !== body.action || !Array.isArray(order) || !order.length || !order.every(id => typeof id === "string") ||
                new Set(order).size !== order.length || !Number.isInteger(revision) ||
                (revision as number) <= body.expected_revision) throw unconfirmed();
            return { presentation_id: presentationId, revision: revision as number,
              order: order as string[], operation_id: operationId };
          }
          if (["failed", "cancelled", "rejected", "expired", "deadline_exceeded", "dead_letter"].includes(operation.status)) {
            throw new ApiError("페이지 변경 작업이 완료되지 않았습니다", {
              status: operation.error?.startsWith("stale_") ? 409 : 422,
              code: operation.error || "slide_lifecycle_failed", detail: { operation_id: operationId },
            });
          }
          break;
        }
        if (!page.hasMore) break;
        if (page.nextBeforePosition === undefined ||
            (beforePosition !== undefined && page.nextBeforePosition >= beforePosition)) throw unconfirmed();
        beforePosition = page.nextBeforePosition;
      } while (!controller.signal.aborted);
      await new Promise<void>((resolve, reject) => {
        const finish = () => { controller.signal.removeEventListener("abort", cancel); resolve(); };
        const timer = window.setTimeout(finish, 1_000);
        const cancel = () => { window.clearTimeout(timer); reject(unconfirmed()); };
        controller.signal.addEventListener("abort", cancel, { once: true });
        if (controller.signal.aborted) cancel();
      });
    }
    throw unconfirmed();
  } catch (error) {
    if (error instanceof ApiError) throw error;
    throw unconfirmed();
  } finally {
    window.clearTimeout(timeout);
    signal?.removeEventListener("abort", abort);
  }
}
