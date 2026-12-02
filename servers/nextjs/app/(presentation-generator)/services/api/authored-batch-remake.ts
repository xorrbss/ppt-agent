import { getApiUrl } from "@/utils/api";

import { ApiError, ApiResponseHandler } from "./api-error-handler";
import { getHeader } from "./header";

/** The parent fan-out task; its id is what the dialog polls for progress. */
export type AuthoredBatchRemakePreviewTask = {
  id?: string;
  status?: string;
  message?: string | null;
};

/**
 * Starts one backend fan-out task for every selected page. The batch lives in
 * its own client module because `presentation-generation.ts` is frozen at its
 * file-size baseline.
 */
export async function previewAuthoredPageRemakeBatch(
  presentationId: string,
  slideIndexes: number[],
  instruction?: string | null,
  reviewOperationId?: string,
): Promise<AuthoredBatchRemakePreviewTask> {
  if (reviewOperationId !== undefined && !reviewOperationId.trim()) {
    throw new ApiError("svg_review_remake_unavailable", {
      status: 409,
      code: "svg_review_remake_unavailable",
    });
  }
  const response = await fetch(
    getApiUrl(
      `/api/v1/ppt/presentation/${presentationId}/slides/remake/preview-batch`,
    ),
    {
      method: "POST",
      headers: getHeader(),
      body: JSON.stringify({
        slide_indexes: slideIndexes,
        instruction: instruction ?? null,
        ...(reviewOperationId !== undefined
          ? { review_operation_id: reviewOperationId }
          : {}),
      }),
    },
  );
  return ApiResponseHandler.handleResponse(
    response,
    "Failed to start batch page remake preview",
  );
}
