import { getApiUrl } from "@/utils/api";
import { getHeader } from "./header";
import { parseResponse } from "./workspace-core";

export interface TemplateHeaderState {
  currentRevision: number;
  templateId: string;
  templateRevision: number;
  selectedTemplateId: string;
  versions: Array<{ revision: number; name: string }>;
  slides: Array<{ id: string; slideNumber: number; title: string }>;
  canRollback: boolean;
  rollbackTemplateId: string | null;
  rollbackTemplateRevision: number | null;
  applyScope: "all";
}

export interface TemplateHeaderSelection {
  expectedRevision: number;
  templateRevision: number;
  templateId?: string;
}

export interface TemplateHeaderOperationReceipt { operationId: string; status: string; duplicate: boolean }

export interface TemplateHeaderPreview {
  previewDigest: string;
  fontCss?: string;
  slides: Array<{ id: string; slideNumber: number; svg: string }>;
  changedSlides: number;
  templateId: string;
  templateRevision: number;
}

async function request<T>(presentationId: string, action = "", body?: unknown, signal?: AbortSignal): Promise<T> {
  const response = await fetch(getApiUrl(`/api/v1/ppt/presentation/${encodeURIComponent(presentationId)}/template-header${action}`), {
    method: body === undefined ? "GET" : "POST",
    headers: getHeader(),
    credentials: "same-origin",
    cache: "no-store",
    signal,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }),
  });
  return await parseResponse(response) as T;
}

export const TemplateHeaderApi = {
  state: (id: string, signal?: AbortSignal, templateId?: string) => request<TemplateHeaderState>(id, templateId ? `?templateId=${encodeURIComponent(templateId)}` : "", undefined, signal),
  preview: (id: string, body: TemplateHeaderSelection, signal?: AbortSignal) => request<TemplateHeaderPreview>(id, "/preview", body, signal),
  apply: (id: string, body: TemplateHeaderSelection & { previewDigest: string; idempotencyKey: string }) => request<TemplateHeaderOperationReceipt>(id, "/apply", body),
  rollback: (id: string, body: { expectedRevision: number; idempotencyKey: string }) => request<TemplateHeaderOperationReceipt>(id, "/rollback", body),
};
