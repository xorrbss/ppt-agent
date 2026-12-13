"use client";

import React, { useEffect, useMemo, useRef, useState } from "react";
import { useSelector } from "react-redux";
import type { RootState } from "@/store/store";
import { useTranslations } from "next-intl";
import {
  LEGACY_AUTHORED_CANVAS,
  type AuthoredCanvasContract,
} from "@/lib/authored-canvas";
import {
  buildSvgPreviewSrcDoc,
  loadSvgPreviewUploadedFonts,
  loadSvgPreviewTemplateFonts,
  svgPreviewTemplatePin,
  registerSvgPreviewFontCacheInvalidation,
  type SvgPreviewFontFace,
} from "@/lib/svg-preview-fonts";
import { buildSvgPreviewSrcDoc } from "@/lib/svg-preview-fonts";
import { EditorContext } from "./svg-direct-edit/SvgEditorHost";
import { SvgDirectEditor } from "./svg-direct-edit/SvgDirectEditor";
import { AUTH_SESSION_EXPIRED_EVENT } from "../services/api/api-error-handler";

interface SvgSlidePreviewProps {
  slideIndex: number;
  slideId?: string;
  svg?: unknown;
  revision?: string | number | null;
  imageSrc?: string;
  resolveAssets?: boolean;
  canvas?: AuthoredCanvasContract;
  fixedGlyphPreview?: unknown;
}

const previewCache = new Map<string, Promise<string>>();
const MAX_CACHED_PREVIEWS = 128;
// Materialized SVG text kept after a slide is deselected so it keeps rendering
// as SVG (not the server PNG). Bounded: each entry is a whole slide document.
const resolvedPreviewText = new Map<string, string>();
const MAX_RESOLVED_PREVIEW_TEXTS = 32;

function previewCacheKey(slideId: string, revision: string | number): string {
  return JSON.stringify([slideId, String(revision)]);
}

function rememberResolvedPreview(key: string, source: string) {
  resolvedPreviewText.delete(key);
  resolvedPreviewText.set(key, source);
  while (resolvedPreviewText.size > MAX_RESOLVED_PREVIEW_TEXTS) {
    const oldest = resolvedPreviewText.keys().next().value;
    if (oldest === undefined) break;
    resolvedPreviewText.delete(oldest);
  }
}

function peekResolvedPreview(slideId: string | undefined, revision: string): string {
  if (!slideId) return "";
  return resolvedPreviewText.get(previewCacheKey(slideId, revision)) ?? "";
}

export function prefetchSvgSlidePreview(slideId: string, revision: string | number): Promise<string> {
  const key = previewCacheKey(slideId, revision);
  const existing = previewCache.get(key);
  if (existing) return existing;
  const previewUrl = new URL(`/api/v1/ppt/slide/${encodeURIComponent(slideId)}/svg-preview`, window.location.origin);
  previewUrl.searchParams.set("revision", String(revision));
  const request = fetch(previewUrl, { credentials: "same-origin", cache: "no-store" })
    .then(async (response) => {
      if (!response.ok) throw new Error("svg_preview_unavailable");
      const text = await response.text();
      rememberResolvedPreview(key, text);
      return text;
    })
    .catch((error) => {
      if (previewCache.get(key) === request) previewCache.delete(key);
      throw error;
    });
  previewCache.set(key, request);
  if (previewCache.size > MAX_CACHED_PREVIEWS) {
    const oldest = previewCache.keys().next().value;
    if (oldest !== undefined) previewCache.delete(oldest);
  }
  return request;
}

/** SVG stays in the same unprivileged iframe/PNG boundary as authored previews. */
export function SvgSlidePreview({
  slideIndex,
  slideId,
  svg,
  revision,
  imageSrc,
  resolveAssets = false,
  canvas = LEGACY_AUTHORED_CANVAS,
  fixedGlyphPreview,
}: SvgSlidePreviewProps) {
  const t = useTranslations("a2cPreview");
  const templatePin = useSelector((state: RootState) =>
    svgPreviewTemplatePin(state.presentationGeneration.presentationData?.theme));
  const editor = React.useContext(EditorContext);
  // The app is web-only now: there is no Electron runtime branch left to
  // special-case (mirrors AuthoredSlidePreview). `runtime` stays only as a
  // post-mount gate so the SVG resolution effect below, and the srcDoc it
  // feeds, never run during server rendering.
  const [runtime, setRuntime] = useState<"unknown" | "web">("unknown");
  const [resolved, setResolved] = useState<{ key: string; svg: string } | null>(null);
  const [failedKey, setFailedKey] = useState<string | null>(null);
  const [authInvalidated, setAuthInvalidated] = useState(false);
  const [uploadedFonts, setUploadedFonts] = useState<{ source: string; pin: string | null; faces: SvgPreviewFontFace[] } | null>(null);
  const fontEpoch = useRef(0);
  const pending = useRef<AbortController | null>(null);
  const wantsFixedGlyph = fixedGlyphPreview != null;
  const fixed = typeof fixedGlyphPreview === "object" && fixedGlyphPreview !== null
    ? fixedGlyphPreview as Record<string, unknown> : null;
  const fixedDigest = fixed?.version === "svg-fixed-glyph-preview/v1"
    && typeof fixed?.screenDisplaySvgDigest === "string"
    && /^sha256:[0-9a-f]{64}$/.test(fixed.screenDisplaySvgDigest)
    && typeof fixed?.authorityDigest === "string"
    && /^sha256:[0-9a-f]{64}$/.test(fixed.authorityDigest)
    && typeof fixed?.materializerCodeDigest === "string"
    && /^sha256:[0-9a-f]{64}$/.test(fixed.materializerCodeDigest)
    ? fixed.screenDisplaySvgDigest : null;
  const revisionKey = String(revision ?? svg ?? "");
  const requestKey = JSON.stringify([slideId, revisionKey,
    wantsFixedGlyph ? fixedGlyphPreview : null]);
  const canonicalSvg = !wantsFixedGlyph && typeof svg === "string" && !svg.includes("source-slot-") ? svg.trim() : "";
  const shouldResolve = wantsFixedGlyph
    ? Boolean(slideId && revision != null && fixedDigest)
    : resolveAssets && !canonicalSvg && Boolean(slideId);
  useEffect(() => setRuntime("web"), []);
  useEffect(() => {
    if (!wantsFixedGlyph) return;
    const invalidate = () => {
      pending.current?.abort();
      setAuthInvalidated(true);
      setResolved(null);
      setFailedKey(requestKey);
    };
    window.addEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate);
    window.addEventListener("presenton:auth-logout", invalidate);
    return () => {
      pending.current?.abort();
      window.removeEventListener(AUTH_SESSION_EXPIRED_EVENT, invalidate);
      window.removeEventListener("presenton:auth-logout", invalidate);
    };
  }, [wantsFixedGlyph, requestKey]);
  useEffect(() => {
    if (runtime !== "web" || !shouldResolve || !slideId || authInvalidated) return;
    let active = true;
    setFailedKey(null);
    const controller = wantsFixedGlyph ? new AbortController() : null;
    if (controller) pending.current = controller;
    const request = controller ? (async () => {
      const previewUrl = new URL(`/api/v1/ppt/slide/${encodeURIComponent(slideId)}/svg-preview`, window.location.origin);
      previewUrl.searchParams.set("revision", revisionKey);
      const response = await fetch(previewUrl, { credentials: "same-origin", cache: "no-store", signal: controller.signal });
      if (!response.ok || response.headers.get("X-Presenton-Display-Digest") !== fixedDigest) {
        throw new Error("svg_preview_unavailable");
      }
      const source = await response.text();
      const bytes = new TextEncoder().encode(source);
      const digest = await crypto.subtle.digest("SHA-256", bytes);
      const actual = "sha256:" + Array.from(new Uint8Array(digest), value => value.toString(16).padStart(2, "0")).join("");
      if (actual !== fixedDigest) throw new Error("svg_preview_unavailable");
      return source;
    })() : prefetchSvgSlidePreview(slideId, revisionKey);
    request.then((source) => {
      if (active) setResolved({ key: requestKey, svg: source });
    }).catch(() => {
      if (active) setFailedKey(requestKey);
    });
    // Only legacy requests use the shared cache; v3 requests are scoped to this view.
    return () => { active = false; controller?.abort(); if (pending.current === controller) pending.current = null; };
  }, [runtime, shouldResolve, slideId, revisionKey, requestKey, wantsFixedGlyph, fixedDigest, authInvalidated]);
  // After deselection (`resolveAssets` false) keep rendering the materialized
  // SVG from state or the bounded cache instead of flipping back to the PNG.
  const svgSource = authInvalidated ? "" : canonicalSvg ||
    (resolved?.key === requestKey ? resolved.svg
      : !wantsFixedGlyph ? peekResolvedPreview(slideId, revisionKey) : "");
  const loading = runtime === "unknown" || (runtime === "web" && !authInvalidated
    && shouldResolve && failedKey !== requestKey && !svgSource);
  useEffect(() => {
    if (runtime !== "web" || !svgSource || wantsFixedGlyph) return;
    let active = true;
    const epoch = fontEpoch.current;
    const request = templatePin
      ? loadSvgPreviewTemplateFonts(svgSource, window.location.origin, templatePin)
      : loadSvgPreviewUploadedFonts(svgSource, window.location.origin);
    void request.then((faces) => {
      if (active && epoch === fontEpoch.current) setUploadedFonts({ source: svgSource, pin: templatePin, faces });
    });
    return () => { active = false; };
  }, [runtime, svgSource, wantsFixedGlyph, templatePin]);
  useEffect(() => {
    registerSvgPreviewFontCacheInvalidation([AUTH_SESSION_EXPIRED_EVENT, "presenton:auth-logout"]);
    const clearFonts = () => { fontEpoch.current += 1; setUploadedFonts(null); };
    window.addEventListener(AUTH_SESSION_EXPIRED_EVENT, clearFonts);
    window.addEventListener("presenton:auth-logout", clearFonts);
    return () => {
      window.removeEventListener(AUTH_SESSION_EXPIRED_EVENT, clearFonts);
      window.removeEventListener("presenton:auth-logout", clearFonts);
    };
  }, []);
  const srcDoc = useMemo(() => {
    if (!svgSource || runtime !== "web") return "";
    return buildSvgPreviewSrcDoc(svgSource, window.location.origin, wantsFixedGlyph,
      uploadedFonts?.source === svgSource && uploadedFonts.pin === templatePin ? uploadedFonts.faces : []);
  }, [runtime, svgSource, wantsFixedGlyph, uploadedFonts, templatePin]);

  return (
    <div
      data-testid={`svg-slide-preview-${slideIndex}`}
      data-svg-runtime={runtime}
      className="relative h-full w-full overflow-hidden bg-white"
      style={{ aspectRatio: `${canvas.widthPx} / ${canvas.heightPx}` }}
    >
      {srcDoc ? <iframe key={uploadedFonts?.source === svgSource && uploadedFonts?.pin === templatePin ? "fonts-ready" : "fonts-pending"} title={t("slide", { number: slideIndex + 1 })} srcDoc={srcDoc} sandbox="" loading="eager" referrerPolicy="no-referrer" tabIndex={-1} className="pointer-events-none block h-full w-full border-0" /> : !wantsFixedGlyph && imageSrc ? (
        // eslint-disable-next-line @next/next/no-img-element -- backend artifacts may use non-Next URLs.
        <img src={imageSrc} alt={t("slide", { number: slideIndex + 1 })} className="h-full w-full object-cover" draggable={false} />
      ) : loading ? <div role="status" className="flex h-full w-full items-center justify-center bg-gray-100 text-sm text-gray-600">{t("loading")}</div> : <div role="alert" className="flex h-full w-full items-center justify-center bg-gray-100 text-sm text-gray-600">{t("unavailable")}</div>}
      {editor && srcDoc && editor.slideId === slideId && editor.index === slideIndex && editor.svg === svg && (
        <SvgDirectEditor key={`${editor.slideId}:${editor.revision}`} scope={editor}
          canvas={canvas} protectedPreview={wantsFixedGlyph} />
      )}
    </div>
  );
}
