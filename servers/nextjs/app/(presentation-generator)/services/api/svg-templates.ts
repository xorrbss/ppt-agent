import { getApiUrl } from "@/utils/api";
import { getHeader } from "./header";
import { ApiResponseHandler } from "./api-error-handler";
import { documentCanvasRequestForConfig, type PresentationConfig, type DocumentCanvasRequest } from "../../upload/type";

export interface SvgTemplateAiImprove {
  level: "tidy" | "enhance" | "redesign";
  guidance?: string;
}
export type SvgTemplateMode = "free-design" | "template-redesign";
export type SvgTemplatePageRole = "cover" | "contents" | "section" | "body" | "ending";
export interface SvgTemplatePin { templateId: string; revision: number; digest: string }
export interface SvgTemplateDesignPreview {
  templatePin: SvgTemplatePin;
  state: "ready" | "review";
  scope: "page" | "component" | "none";
  previewUrl?: string;
  reasonCode?: string;
  selectionDigest?: string;
  guidanceRevision?: string;
  frameId?: string;
  pageDigest?: string;
  layoutDigest?: string;
  pattern?: string;
  automaticFields?: string[];
}
export interface SvgTemplateIssue { code?: string; reason_code?: string; message?: string; severity?: "blocked" | "review-required"; source_part?: string; shape_id?: string }
export interface SvgTemplateReviewEvidence {
  status?: string; reason?: string;
  renderer?: { kind?: string; version?: string; approximate?: boolean };
  frames?: Array<{ frame_id: string; status?: string; reason?: string; frame_digest?: string; source_image_digest?: string; frame_image_digest?: string; font_manifest_digest?: string }>;
}
export interface SvgTemplateCard {
  templateId: string; name: string; provider: "builtin" | "user";
  kind: "style" | "framed"; supportedModes: SvgTemplateMode[]; defaultMode: SvgTemplateMode;
  registrationState: "analyzing" | "review-required" | "ready" | "failed" | "archived";
  fontState: string; sourceCanvas: import("@/lib/document-canvas").DocumentCanvas | null;
  pin: SvgTemplatePin | null; previewUrl?: string; styleId?: string;
  headRevision?: number;
  hasDesignSkill: boolean;
  issues: Array<string | SvgTemplateIssue>; operationId?: string;
}
export interface SvgTemplateDesignInstructions {
  text: string;
  source: "user" | "extracted" | "improved" | "generated";
}
export type SvgTemplateGenerateStyleRequest = { name: string; prompt: string; requestId: string };
export type SvgTemplateUserDesignInstructions = SvgTemplateDesignInstructions & { source: "user" };
export type SvgTemplateRegistrationDesign =
  | { designInstructions?: SvgTemplateUserDesignInstructions; extractDesignSkill?: never }
  | { designInstructions?: never; extractDesignSkill: true; skillProvider?: "codex" };
export type SvgTemplateRegistrationRequest = {
  nativeFixedTextLayout?: boolean;
  /** 1-based source pages; omitted uses the server's representative-page selection. */
  sourcePages?: number[];
  name: string; referenceSnapshotId: string; conversationId?: string;
  templateId?: string; expectedHeadRevision?: number;
} & (
  | ({ registrationMode: "framed"; optimizeDesign?: boolean } & SvgTemplateRegistrationDesign)
  | { registrationMode: "style-only"; designInstructions?: SvgTemplateUserDesignInstructions; extractDesignSkill?: never }
);
export interface SvgTemplateOperation { state: string; progress?: unknown; result?: unknown; errorCode?: string }
export interface SvgTemplateCapability {
  state: "available" | "preparation-required" | "blocked";
  reasonCode: string | null; nextAction: string | null; contractDigest?: string;
}
/** Fixed decoration the converter cannot draw, kept as an image cut from a source render. */
export interface SvgTemplateRasterPreservation { renderer: string; renderer_version?: string; approximate: boolean; reasons: string[]; shape_refs: string[] }
/** An explicit replacement for a source font the server cannot use (wire shape). */
export interface SvgTemplateFontSubstitution { sourceFamily: string; targetFamily: string; targetWeight: number }
export interface SvgTemplateUnavailableFont { source_family: string; source_weight: number; suggested_family: string; suggested_weight: number }
export interface SvgTemplateCleanupSelection {
  source_digest: string; source_part: string; shape_id: string; shape_digest: string;
  role: "redundant_empty_band" | "redundant_empty_box";
}
export interface SvgTemplateCleanupCandidate extends Omit<SvgTemplateCleanupSelection, "role"> {
  bounds: { x: number; y: number; width: number; height: number }; geometry: "rect" | "roundRect";
}
export interface SvgTemplateCleanupReceipt extends Omit<SvgTemplateCleanupSelection, "role"> {
  reason: "proven_nonrendering" | SvgTemplateCleanupSelection["role"];
  bounds?: SvgTemplateCleanupCandidate["bounds"] | null;
}
export interface SvgTemplateFrameReview {
  frameId: string; fixedShapeIds: string[]; bodyRegion: { x: number; y: number; width: number; height: number }; role: SvgTemplatePageRole;
  headerFields?: Record<string, SvgTemplateHeaderField>; sharedBodyHeader?: boolean;
  cleanupRemovals?: SvgTemplateCleanupSelection[] | null;
}
export interface SvgTemplateHeaderField {
  key: "fixed" | "title" | "page_number" | "section_number" | "chapter_number" | "chapter_title" | "breadcrumb" | "breadcrumb_number" | "requirement_id" | "governing";
  text_template?: string | null;
  run_templates?: string[] | null;
  hide_when_missing?: boolean;
  fit_policy?: "shrink-wrap/v1";
}
export interface SvgTemplateFrame {
  issues?: SvgTemplateIssue[];
  frame_id: string; source_page?: number; role?: SvgTemplatePageRole; dynamic_fields?: string[];
  elements?: Array<{ element_id: string; source_part: string; source_shape_id: string; kind: string; layer: string; bounds: { x: number; y: number; width: number; height: number }; raster_preservation?: SvgTemplateRasterPreservation; header_field?: SvgTemplateHeaderField; header_typography?: { paragraphs: Array<{ run_count: number }> }; dynamic_key?: SvgTemplateHeaderField["key"] | null }>;
  source_canvas?: import("@/lib/document-canvas").DocumentCanvas;
  preview_url?: string; body_region?: { x: number; y: number; width: number; height: number };
  cleanup_candidates?: SvgTemplateCleanupCandidate[] | null;
  cleanup_receipts?: SvgTemplateCleanupReceipt[];
}
export type SvgTemplateAnalyzedPageRole = "cover" | "agenda" | "section" | "content" | "summary" | "closing" | "appendix";

interface SvgTemplateAnalysisPage {
  frameId: string;
  /** Zero-based source page index. */
  sourcePage: number;
}

export interface SvgTemplateDesignExtraction {
  schemaVersion: "svg-design-extraction/v1";
  pageCount: number;
  objectCount: number;
  groupCount: number;
  representativePages: number[];
  patternCount: number;
  unsupportedCount: number;
  verifiedPageCount: number;
  visualReviewPages?: number[];
  holdout: { trainCount: number; testCount: number };
  pages: Array<{
    qualitySelection?: {
      scope?: {
        totalText: number;
        improvedText: number;
        protectedText: number;
        /** Distinct replacement slots at risk across all stress cases. */
        stressRisk: number;
        preservedImages: number;
      };
      limits?: Array<"structure" | "image_crop" | "chart_data" | "table_cells" | "replacement" | "replacement_overflow" | "source_fit" | "text_measurement">;
      selected: "source" | "tidy" | "enhance";
      reason: "strict_gain" | "no_safe_gain" | "tie" | "source_unverified" | "missing_replay";
    };
    layout?: {
      level: "source" | "tidy" | "enhance" | "redesign";
      overflow: number | null;
      unverified: number | null;
      longOverflow: number | null;
    };
    sourcePage: number;
    role: string;
    types: string[];
    objects: number;
    groups: number;
    slots: number;
    unsupported: number;
    warnings: string[];
    representative: boolean;
  }>;
}

export interface SvgTemplateRegistrationAnalysis {
  designExtraction?: SvgTemplateDesignExtraction | null;
  designSystem: {
    palette: string[];
    fonts: { family: string; weights: number[] }[];
    textHierarchy: { role: string; sizePt: number; count: number }[];
  };
  fixedFrames: (SvgTemplateAnalysisPage & {
    frameRole: SvgTemplatePageRole;
    elementCount: number;
    masterCount: number;
    layoutCount: number;
    repeatedCount: number;
    kindCounts: Record<string, number>;
    fields: string[];
    bodyRegion: SvgTemplateFrameReview["bodyRegion"];
  })[];
  pageRoles: {
    pages: (SvgTemplateAnalysisPage & { frameRole: SvgTemplatePageRole; role: SvgTemplateAnalyzedPageRole; basis: string })[];
    distribution: Record<SvgTemplateAnalyzedPageRole, number>;
    missing: SvgTemplateAnalyzedPageRole[];
    duplicates: SvgTemplateAnalyzedPageRole[];
  };
  bodyPatterns: (SvgTemplateAnalysisPage & {
    kindCounts: Record<string, number>;
    boundsCount: number;
    kinds: string[];
    itemCounts: Record<string, number>;
    chartTypes: string[];
  })[];
  components: {
    kind: string;
    count: number;
    sourcePages: number[];
    pageCount?: number;
    basis?: "component-style" | "body";
    shape?: string;
    fill?: string;
    stroke?: string;
  }[];
  references: (SvgTemplateAnalysisPage & {
    reviewStatus: "blocked" | "review-required" | "approved" | null;
    sourcePreviewKey?: string | null;
    framePreviewKey?: string | null;
  })[];
  warnings: { code: string; frameId?: string; role?: SvgTemplateAnalyzedPageRole }[];
}

export interface SvgTemplateDraft {
  skillReview?: {
    designSummary?: Partial<Record<"typography" | "palette" | "table" | "chart" | "diagram" | "bands", string>>;
    checks?: { code: string; level: "warning" | "info"; message: string }[];
    fixedHeaderStatus: "ready" | "missing_skill" | "missing_geometry" | "overlap" | "unsupported";
    candidate: { source: "extracted"; text: string } | null;
  } | null;
  canResumeWithCodex?: boolean;
  skillReviewRequired?: boolean;
  template: SvgTemplateCard; operationId: string;
  analysis?: SvgTemplateRegistrationAnalysis | null;
  representativeFrameId?: string | null;
  frameReviews?: SvgTemplateFrameReview[];
  fontSubstitutions?: SvgTemplateFontSubstitution[];
  designInstructions?: SvgTemplateDesignInstructions | null;
  state?: string; errorCode?: string;
  source_previews?: Record<string, string>;
  reviewEvidence?: SvgTemplateReviewEvidence;
  review_evidence?: SvgTemplateReviewEvidence;
  package: { digest?: string; frames: SvgTemplateFrame[]; shared_body_frame_id?: string; body_evidence?: Array<{ source_page: number; body_shape_ids: string[]; body_bounds?: Array<{ x: number; y: number; width: number; height: number }>; body_kinds?: string[] }>; issues?: Array<string | SvgTemplateIssue>; font_manifest?: unknown;
    unavailable_fonts?: SvgTemplateUnavailableFont[]; font_substitutions?: Array<{ source_family: string; target_family: string; target_weight: number }> } | null;
}
export type SvgTemplateDetail = Omit<SvgTemplateDraft, "operationId">;
export interface SvgTemplateRevisionRequest {
  expectedHeadRevision: number; name?: string; frameReviews?: SvgTemplateFrameReview[];
  representativeFrameId?: string; fontSubstitutions?: SvgTemplateFontSubstitution[];
  designInstructions?: SvgTemplateUserDesignInstructions;
}
export interface SvgTemplateRevisionResult { template?: SvgTemplateCard; operationId?: string; registrationState?: string }
const base = "/api/v1/ppt/svg-templates/v1";
async function request<T>(path: string, body?: unknown, method?: "PATCH" | "DELETE", signal?: AbortSignal): Promise<T> {
  const response = await fetch(getApiUrl(base + path), {
    method: method ?? (body === undefined ? "GET" : "POST"), headers: getHeader(),
    signal,
    ...(body === undefined ? {} : { body: JSON.stringify(body) }), cache: "no-store",
  });
  return ApiResponseHandler.handleResponse(response, "템플릿 요청을 처리하지 못했습니다.") as Promise<T>;
}
export const SvgTemplatesApi = {
  availability: () => request<{ enabled: boolean }>("/availability"),
  list: () => request<{ templates: SvgTemplateCard[] }>(""),
  versions: (id: string) => request<{ versions: SvgTemplatePin[] }>(`/${encodeURIComponent(id)}/versions`),
  detail: (id: string) => request<SvgTemplateDetail>(`/${encodeURIComponent(id)}`),
  update: (id: string, body: SvgTemplateRevisionRequest) => request<SvgTemplateRevisionResult>(`/${encodeURIComponent(id)}`, body, "PATCH"),
  clone: (id: string, body: { name: string; expectedHeadRevision: number; aiImprove?: SvgTemplateAiImprove }) => request<{ template: SvgTemplateCard; operationId: string }>(`/${encodeURIComponent(id)}/clone`, body),
  remove: (id: string, expectedHeadRevision: number) => request<SvgTemplateCard>(`/${encodeURIComponent(id)}?expectedHeadRevision=${expectedHeadRevision}`, undefined, "DELETE"),
  register: (body: SvgTemplateRegistrationRequest) => request<{ template: SvgTemplateCard; operationId: string }>("/register", body),
  generateStyle: (body: SvgTemplateGenerateStyleRequest) => request<{ template: SvgTemplateCard; operationId: string }>("/generate-style", body),
  version: (pin: SvgTemplatePin, signal?: AbortSignal) =>
    request<{ template: SvgTemplateCard }>(`/${encodeURIComponent(pin.templateId)}/versions/${pin.revision}`, undefined, undefined, signal),
  designPreview: (templatePin: SvgTemplatePin, content: string, signal: AbortSignal) =>
    request<SvgTemplateDesignPreview>("/design-preview", { templatePin, content }, undefined, signal),
  draft: (id: string) => request<SvgTemplateDraft>(`/${encodeURIComponent(id)}/draft`),
  review: (id: string, body: Omit<SvgTemplateRevisionRequest, "name"> & {
    operationId: string; frameReviews: SvgTemplateFrameReview[]; skillProvider?: "codex";
  }) => request<{ operationId: string; registrationState: string }>(`/${encodeURIComponent(id)}/draft`, body, "PATCH"),
  publish: (id: string, body: { operationId: string; expectedHeadRevision: number; selectedFrameIds: string[]; confirmReview: boolean; styleOnly?: boolean }) => request<{ template: SvgTemplateCard }>(`/${encodeURIComponent(id)}/publish`, body),
  prepare: (body: { templatePin: SvgTemplatePin; canvas: DocumentCanvasRequest }) => request<{ operationId: string; state: string }>("/adaptations", body),
  operation: (id: string) => request<SvgTemplateOperation>(`/operations/${encodeURIComponent(id)}`),
  capability: (body: { templatePin: SvgTemplatePin; mode: SvgTemplateMode; canvas: DocumentCanvasRequest; sourceMode?: string; hasCompanyMaster?: boolean; hasCommonTitleDesign?: boolean }) => request<SvgTemplateCapability>("/capability", body),
};
export function svgTemplateCanvas(config: PresentationConfig): DocumentCanvasRequest {
  return documentCanvasRequestForConfig(config);
}
