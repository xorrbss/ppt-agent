import { v4 as uuid } from "uuid";
import { getApiUrl, normalizeBackendAssetUrls } from "@/utils/api";
import { sha256Hex } from "@/lib/render-service/isomorphic-sha256";
import { resolveSvgElementEditor, tryResolveServerIssuedPresentationProfile } from "@/lib/presentation-profile";
import type { PresentationData } from "@/store/slices/presentationGeneration";
import { DashboardApi } from "../../services/api/dashboard";
import { getHeader } from "../../services/api/header";

export type Scope = {
  presentationId: string;
  slideId: string;
  index: number;
  revision: number;
  svg: string;
};
type Target = { path: number[]; tag: "text" | "tspan" | "rect" | "ellipse" | "circle" | "image" };
export type Bounds = [number, number, number, number];
export type Margins = { left: number; top: number; right: number; bottom: number };
type ImageTarget = { original_id: string; original_sha256: string };
type ImageOption = { id: string; sha256: string; png: string };
export type ImageOptions = { original: ImageOption; choices: ImageOption[] };
export type Change =
  | { action: "undo"; operation_id: string }
  | (Target & (
    | { action: "text"; old_text: string; new_text: string }
    | { action: "move"; dx: number; dy: number }
    | { action: "resize"; width: number; height: number }
    | { action: "format"; font_size?: number; weight?: string; anchor?: string; fill?: string }
    | { action: "swap_images"; other_path: number[] }
    | (ImageTarget & { action: "replace_image"; attachment_id: string; attachment_sha256: string })
    | (ImageTarget & Margins & { action: "crop_image" })
  ));

export type ElementHit = Target & {
  bounds: Bounds;
  actions: Change["action"][];
  text?: string;
  font_size?: number;
  image_tools?: boolean;
};
export type HitMap = { elements: ElementHit[]; source_digest: string; undo: string | null };
export type Attempt = { requestId: string; change: Change; operationId?: string };
export const newAttempt = (change: Change): Attempt => ({ requestId: uuid(), change });

const stale = "문서 버전이 달라졌습니다. 최신 내용을 다시 불러오세요.";
const unsupported = "현재 페이지는 원본 보호 또는 측정 정보 제한으로 직접 편집할 수 없습니다.";
const digest = (svg: string) => "sha256:" + sha256Hex(new TextEncoder().encode(svg));

export class EditError extends Error {
  constructor(message: string, readonly reload = false) { super(message); }
}

async function request(scope: Scope, suffix: string, init?: RequestInit) {
  const route = `/api/v1/ppt/slide/${encodeURIComponent(scope.slideId)}/svg-direct-edit${suffix}`;
  const response = await fetch(getApiUrl(route), {
    credentials: "include", cache: "no-store", headers: getHeader(), ...init,
  });
  if (response.status === 409) throw new EditError(stale, true);
  if (response.status === 403 || response.status === 401) throw new EditError("직접 편집 권한을 확인할 수 없습니다.");
  if (response.status === 422 && suffix.startsWith("/images/options?"))
    throw new EditError("원본을 확인할 수 없거나 보호된 이미지입니다.");
  if (response.status === 404 || response.status === 422) throw new EditError(unsupported);
  if (!response.ok) throw new Error("svg_direct_request_failed");
  const data = await response.json();
  if (data.presentation_id !== scope.presentationId || data.slide_id !== scope.slideId || data.index !== scope.index) {
    throw new EditError(stale, true);
  }
  return data;
}

export async function loadHitMap(scope: Scope, deck: PresentationData, signal: AbortSignal): Promise<HitMap> {
  const runtime = tryResolveServerIssuedPresentationProfile(deck);
  if (!runtime) throw new EditError(unsupported);
  const map = await request(scope, `?revision=${scope.revision}`, { signal });
  if (map.revision !== scope.revision || map.display_digest !== digest(scope.svg.trim()) ||
      !/^sha256:[0-9a-f]{64}$/.test(map.source_digest)) throw new EditError(stale, true);
  const permissions = resolveSvgElementEditor(runtime, map.capabilities);
  if (!Array.isArray(map.elements) || !map.elements.length || map.elements.some((hit: ElementHit) =>
    !Array.isArray(hit.path) || !hit.path.length || !hit.path.every(Number.isSafeInteger) ||
    !Array.isArray(hit.bounds) || hit.bounds.length !== 4 || !hit.bounds.every(Number.isFinite) ||
    (hit.image_tools !== undefined && (hit.image_tools !== true || hit.tag !== "image" || !permissions.element_geometry_edit)) ||
    !Array.isArray(hit.actions) || hit.actions.some(action =>
      ["text", "format"].includes(action) ? !permissions.element_text_edit :
      !["move", "resize", "swap_images"].includes(action) || !permissions.element_geometry_edit)
  )) throw new EditError(unsupported);
  return map;
}

export async function loadImageOptions(scope: Scope, hit: ElementHit, map: HitMap, signal: AbortSignal): Promise<ImageOptions> {
  if (!hit.image_tools || hit.tag !== "image") throw new EditError(unsupported);
  const query = new URLSearchParams({ revision: String(scope.revision) });
  hit.path.forEach(index => query.append("path", String(index)));
  const data = await request(scope, "/images/options?" + query, { signal });
  if (data.revision !== scope.revision || data.source_digest !== map.source_digest ||
      JSON.stringify(data.path) !== JSON.stringify(hit.path)) throw new EditError(stale, true);
  const valid = (image: ImageOption) => image && /^[\da-f-]{36}$/.test(image.id) &&
    /^[\da-f]{64}$/.test(image.sha256) && typeof image.png === "string" &&
    image.png.length < 450000 && /^iVBORw0KGgo[A-Za-z0-9+/]+=*$/.test(image.png);
  if (!valid(data.original) || !Array.isArray(data.choices) || data.choices.length > 12 ||
      !data.choices.every(valid)) throw new EditError(unsupported);
  return data;
}

export async function readCanonical(scope: Scope, minimumRevision: number): Promise<PresentationData> {
  const deck = await DashboardApi.getPresentation(scope.presentationId);
  if (!deck || deck.id !== scope.presentationId || !Number.isSafeInteger(deck.revision) ||
      deck.revision < minimumRevision || deck.lifecycle_status !== "published" ||
      !tryResolveServerIssuedPresentationProfile(deck)) throw new EditError(stale, true);
  return deck;
}

function rawSlide(scope: Scope, deck: PresentationData) {
  const slide = deck.slides?.[scope.index];
  if (!slide || slide.id !== scope.slideId || slide.index !== scope.index ||
      slide.source_format !== "svg" || typeof slide.svg_content !== "string") throw new EditError(stale, true);
  return slide;
}

/** Retain operation identity across ambiguous responses. Never synthesize a local slide. */
export async function saveChange(scope: Scope, map: HitMap, attempt: Attempt) {
  const { revision, index, slideId } = scope;
  const status = () => request(scope, "/" + encodeURIComponent(attempt.operationId!));
  let receipt;
  if (attempt.operationId) {
    receipt = await status();
  } else {
    // Redux normalizes asset strings. Bind the command to the untouched UTF-8 response.
    const deck = await readCanonical(scope, revision);
    const raw = rawSlide(scope, deck);
    if (deck.revision !== revision || digest(raw.svg_content) !== map.source_digest ||
        raw.svg_content.trim() !== scope.svg.trim()) throw new EditError(stale, true);
    receipt = await request(scope, "?request_id=" + attempt.requestId, {
      method: "POST",
      body: JSON.stringify({
        slide_id: slideId, index, expected_revision: revision,
        source_digest: map.source_digest, change: attempt.change,
      }),
    });
    if (typeof receipt.operation_id !== "string" || !receipt.operation_id) throw new Error("invalid_edit_receipt");
    attempt.operationId = receipt.operation_id;
  }
  const deadline = Date.now() + 60000;
  for (;;) {
    if (receipt.operation_id !== attempt.operationId || receipt.expected_revision !== revision) {
      throw new EditError(stale, true);
    }
    if (receipt.state === "succeeded") break;
    if (["failed", "cancelled", "deadline_exceeded", "dead_letter"].includes(receipt.state)) {
      if (["svg_direct_stale", "stale_presentation_revision"].includes(receipt.error)) throw new EditError(stale, true);
      if (receipt.error === "svg_direct_quality") throw new EditError("겹침·가독성 또는 원문 검증을 통과하지 못했습니다. 변경 내용을 조정하세요.");
      if (receipt.error === "svg_direct_occlusion") throw new EditError("본문이나 이미지가 가려질 수 있어 저장하지 않았습니다. 위치나 크기를 조정하세요.");
      if (receipt.error === "svg_direct_label_unsupported") throw new EditError("고정 제목이거나 원문과 한 곳으로 연결되지 않는 문구입니다.");
      throw new EditError("이 요소의 변경을 검증할 수 없어 저장하지 않았습니다.");
    }
    if (Date.now() > deadline) throw new Error("edit_pending");
    await new Promise(resolve => setTimeout(resolve, 750));
    receipt = await status();
  }
  if (receipt.revision !== revision + 1 || receipt.svg_digest === map.source_digest) throw new EditError(stale, true);
  const fresh = await readCanonical(scope, receipt.revision);
  const slide = rawSlide(scope, fresh);
  if (fresh.revision !== receipt.revision || digest(slide.svg_content) !== receipt.svg_digest ||
      slide.content?.svgReceipt?.bodyEdit?.operation_id !== attempt.operationId) throw new EditError(stale, true);
  return normalizeBackendAssetUrls(fresh);
}
