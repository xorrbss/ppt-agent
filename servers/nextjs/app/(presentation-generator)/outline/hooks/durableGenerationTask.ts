import type {
  GenerationFailure,
  GenerationProgress,
} from "../../services/api/presentation-generation";
import type { SourceContentPolicy } from "../../services/api/source-content/contract";
import type { CodexGenerationPresetId } from "@/components/codex-config";
import type { DocumentCanvas } from "@/lib/document-canvas";
import type { RasterApprovalPinWire } from "../../services/api/source-content/raster-contract";

export type DurableGenerationMode = "authored" | "svg";

export type DurableGenerationStatus =
  | "starting"
  | "pending"
  | "running"
  | "background"
  | "retryable-error";

export interface DurableGenerationTask {
  version: 1;
  idempotencyKey: string;
  taskId: string | null;
  mode: DurableGenerationMode;
  sourcePresentationId: string | null;
  requestId?: string;
  status: DurableGenerationStatus;
  createdAt: number;
  deadlineAt: number;
  progressDurationSeconds: number;
  lastProgress?: GenerationProgress;
  lastFailure?: GenerationFailure;
  // Compose-time authored settings captured at POST time. A reload wipes their
  // Redux copies, and the server 409s a same-key re-POST whose payload drifts
  // (idempotency_key_payload_conflict), so a resume must resend these exactly.
  authoredRequest?: {
    strategy?: "svg";
    commonHeaderDesign?: import("@/lib/common-header-design").CommonHeaderDesign;
  commonHeaderMode?: import("@/lib/common-header-design").CommonHeaderMode;
    commonHeaderCoverException?: boolean;
    language: string | null;
    instructions?: string | null;
    authoredStyle: string;
    /** Legacy selector, omitted for common physical-canvas documents. */
    aspectRatio?: "16:9" | "9:16" | "9:13" | "1:1" | "21:9" | "4:3";
    svgTemplatePin?: import("@/app/(presentation-generator)/services/api/svg-templates").SvgTemplatePin;
    svgTemplateMode?: import("@/app/(presentation-generator)/services/api/svg-templates").SvgTemplateMode;
    svgTemplateFrameMap?: Record<string, string>;
    svgDesignReferenceSnapshotId?: string;
    svgDesignSkillPin?: import("@/app/(presentation-generator)/services/api/svg-templates").SvgTemplatePin;
    svgCanvas?: import("../../upload/utils/svgCanvasSelection").SvgCanvasSelection;
    sourceCanvas?: boolean;
    pageSize?: "A4";
    orientation?: "landscape" | "portrait";
    /** Server-derived source geometry retained for UI/resume identity only. */
    documentCanvas?: DocumentCanvas;
    generationQuality?: import("../../services/api/presentation-generation-options").GenerationQuality;
    codexGenerationPreset?: CodexGenerationPresetId;
    masterPin?: {
      masterId: string;
      revision: number;
      digest: `sha256:${string}`;
    };
    sourceMode?: "source_content_restyle" | "raster_reconstruction";
    rasterApprovalPin?: RasterApprovalPinWire;
    referenceSnapshotIds?: string[];
    sourceContentManifestPin?: {
      manifestId: string;
      digest: `sha256:${string}`;
    };
    contentPolicy?: SourceContentPolicy;
  };
}

const STORAGE_KEY = "presenton:durable-generation-tasks:v1";
const TASK_CHANGE_EVENT = "presenton:durable-generation-task-change";

type DurableGenerationStore = Record<string, DurableGenerationTask>;

const hasBrowserStorage = () => typeof window !== "undefined";

const readStore = (): DurableGenerationStore => {
  if (!hasBrowserStorage()) return {};
  try {
    const parsed = JSON.parse(window.localStorage.getItem(STORAGE_KEY) || "{}");
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    return parsed as DurableGenerationStore;
  } catch {
    return {};
  }
};

const writeStore = (store: DurableGenerationStore) => {
  if (!hasBrowserStorage()) return;
  try {
    window.localStorage.setItem(STORAGE_KEY, JSON.stringify(store));
    window.dispatchEvent(new Event(TASK_CHANGE_EVENT));
  } catch (error) {
    // Generation can still proceed when storage is unavailable (private mode,
    // quota, or a locked-down embedded browser); it simply cannot be resumed.
    console.warn("Unable to persist presentation generation task.", error);
  }
};

const createRandomId = () => {
  if (typeof crypto !== "undefined" && "randomUUID" in crypto) {
    return crypto.randomUUID();
  }
  return `${Date.now().toString(36)}-${Math.random().toString(36).slice(2)}`;
};

export const createDurableGenerationTask = ({
  mode,
  sourcePresentationId,
  timeoutMs,
  progressDurationSeconds,
}: {
  mode: DurableGenerationMode;
  sourcePresentationId: string | null;
  timeoutMs: number;
  progressDurationSeconds: number;
}): DurableGenerationTask => {
  const createdAt = Date.now();
  return {
    version: 1,
    idempotencyKey: `ppt-generation-${createRandomId()}`,
    taskId: null,
    mode,
    sourcePresentationId,
    status: "starting",
    createdAt,
    deadlineAt: createdAt + timeoutMs,
    progressDurationSeconds,
  };
};

export const saveDurableGenerationTask = (task: DurableGenerationTask) => {
  const store = readStore();
  store[task.idempotencyKey] = task;
  writeStore(store);
  return task;
};

export const updateDurableGenerationTask = (
  task: DurableGenerationTask,
  patch: Partial<DurableGenerationTask>
) => saveDurableGenerationTask({ ...task, ...patch, version: 1 });

export const findDurableGenerationTask = (
  sourcePresentationId: string | null
): DurableGenerationTask | null => {
  if (!sourcePresentationId) return null;
  const tasks = Object.values(readStore()).filter(
    (task) =>
      task?.version === 1 &&
      task.sourcePresentationId === sourcePresentationId &&
      typeof task.idempotencyKey === "string"
  );
  return tasks.sort((left, right) => right.createdAt - left.createdAt)[0] || null;
};

// Newest interrupted-but-resumable task regardless of presentation id. Lets
// /outline rehydrate its outline shell after a reload rebuilds Redux from
// scratch (the route carries no presentation id).
export const findResumableGenerationTask =
  (): DurableGenerationTask | null => {
    const tasks = Object.values(readStore()).filter(
      (task) =>
        task?.version === 1 &&
        typeof task.idempotencyKey === "string" &&
        typeof task.taskId === "string" &&
        typeof task.sourcePresentationId === "string" &&
        task.status === "retryable-error"
    );
    return (
      tasks.sort((left, right) => right.createdAt - left.createdAt)[0] || null
    );
  };

export const clearDurableGenerationTask = (idempotencyKey: string) => {
  const store = readStore();
  if (!(idempotencyKey in store)) return;
  delete store[idempotencyKey];
  writeStore(store);
};

export const subscribeToDurableGenerationTasks = (
  listener: () => void
) => {
  if (!hasBrowserStorage()) return () => undefined;
  const handleStorage = (event: StorageEvent) => {
    if (event.key === STORAGE_KEY) listener();
  };
  window.addEventListener(TASK_CHANGE_EVENT, listener);
  window.addEventListener("storage", handleStorage);
  return () => {
    window.removeEventListener(TASK_CHANGE_EVENT, listener);
    window.removeEventListener("storage", handleStorage);
  };
};
