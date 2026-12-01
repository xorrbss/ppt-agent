"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger } from "@/components/ui/dialog";
import type { AuthoredCanvasContract } from "@/lib/authored-canvas";
import { buildSvgPreviewSrcDoc } from "@/lib/svg-preview-fonts";
import { POLL_INTERVAL_MS } from "@/lib/timeouts";
import { TemplateHeaderApi, type TemplateHeaderPreview, type TemplateHeaderSelection, type TemplateHeaderState } from "../../../services/api/template-header";
import { SvgTemplatesApi, type SvgTemplateCard } from "../../../services/api/svg-templates";
import { getWorkspaceTimeline, WorkspaceApiError } from "../../../services/api/workspace";
import type { WorkspaceOperationAnchor } from "../../workspace/types";

function headerPreviewDocument(svg: string, fontCss: string): string {
  // The preview endpoint supplies verified template font CSS and authorized
  // image data. Keep both inside the existing script-free, opaque iframe.
  return buildSvgPreviewSrcDoc(svg, window.location.origin, true)
    .replace("<style>", () => `<style>${fontCss}`);
}

export default function HeaderTemplateChanger({ presentationId, expectedRevision, canvas, disabled = false, onSaved }: {
  presentationId: string;
  expectedRevision?: number;
  canvas: AuthoredCanvasContract;
  disabled?: boolean;
  onSaved?: () => void | Promise<void>;
}) {
  const t = useTranslations("presentationHeader");
  const [open, setOpen] = useState(false);
  const [state, setState] = useState<TemplateHeaderState | null>(null);
  const [templates, setTemplates] = useState<SvgTemplateCard[]>([]);
  const [templateId, setTemplateId] = useState<string | null>(null);
  const [version, setVersion] = useState<number | null>(null);
  const [scopeConfirmed, setScopeConfirmed] = useState(false);
  const [preview, setPreview] = useState<{ result: TemplateHeaderPreview; selection: TemplateHeaderSelection } | null>(null);
  const [pending, setPending] = useState<"load" | "preview" | "apply" | "rollback" | null>(null);
  const [operationId, setOperationId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [rollbackConfirm, setRollbackConfirm] = useState(false);
  const busy = useRef(false);
  const requestId = useRef(0);
  const retryKeys = useRef(new Map<string, string>());
  const operationRetrySignatures = useRef(new Map<string, string>());
  const saved = useRef(onSaved);
  useEffect(() => { saved.current = onSaved; }, [onSaved]);
  const mutating = pending === "apply" || pending === "rollback";

  const messageFor = useCallback((failure: unknown, operationFailure = false) => {
    const rawCode = failure instanceof WorkspaceApiError ? failure.code ?? "" : typeof failure === "string" ? failure : "";
    const codes = rawCode.match(/[a-z][a-z0-9_]+/g) ?? [];
    if (["svg_template_header_body_font_incompatible", "svg_template_header_body_frame_incompatible", "svg_template_header_body_changed", "svg_template_composed_body_invalid", "svg_template_common_frame_conflict"].some((code) => codes.includes(code))) return t("templateHeaderBodyIncompatible");
    if (codes.includes("svg_template_header_asset_preview_unsupported")) return t("templateHeaderAssetsPreviewUnsupported");
    if (["revision_conflict", "workspace_expected_revision_required", "svg_template_header_revision_mismatch"].some((code) => codes.includes(code))) return t("templateHeaderRevisionConflict");
    if (codes.includes("svg_template_header_preview_stale")) return t("templateHeaderPreviewStale");
    if (failure instanceof WorkspaceApiError && [404, 422].includes(failure.status)) return t("templateHeaderUnavailable");
    return t(operationFailure ? "templateHeaderOperationFailed" : "templateHeaderFailed");
  }, [t]);

  useEffect(() => {
    if (!open) return;
    const controller = new AbortController();
    const id = ++requestId.current;
    setPending("load"); setError(null); setNotice(null); setPreview(null); setState(null);
    setRollbackConfirm(false); setScopeConfirmed(false);
    void Promise.all([TemplateHeaderApi.state(presentationId, controller.signal), SvgTemplatesApi.list()]).then(([next, catalog]) => {
      if (controller.signal.aborted || id !== requestId.current) return;
      if (next.applyScope !== "all") throw new Error("unsupported_scope");
      setState(next); setTemplateId(next.templateId); setVersion(next.templateRevision);
      setTemplates(catalog.templates.filter((item) => item.provider === "user" && item.kind === "framed" && item.registrationState === "ready" && item.pin));
    }).catch((failure) => {
      if (!controller.signal.aborted) setError(messageFor(failure));
    }).finally(() => {
      if (!controller.signal.aborted && id === requestId.current) setPending(null);
    });
    return () => { controller.abort(); requestId.current++; };
  }, [open, presentationId, messageFor]);

  useEffect(() => {
    if (!operationId) return;
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const inspect = async () => {
      try {
        const timeline = await getWorkspaceTimeline(presentationId, { limit: 100, signal: controller.signal });
        const operation = timeline.items.find((item): item is WorkspaceOperationAnchor => item.anchorType === "operation" && item.operationId === operationId);
        if (operation && ["completed", "succeeded"].includes(operation.status)) {
          operationRetrySignatures.current.delete(operationId);
          let refreshed = true;
          try { await saved.current?.(); }
          catch { refreshed = false; if (!controller.signal.aborted) setNotice(t("templateHeaderSavedRefreshFailed")); }
          if (controller.signal.aborted) return;
          setPreview(null); setState(null); setVersion(null); setPending(null); setOperationId(null);
          if (refreshed) setOpen(false);
          busy.current = false;
          return;
        }
        if (operation && ["failed", "cancelled", "rejected", "blocked", "dead_letter", "deadline_exceeded"].includes(operation.status)) {
          const signature = operationRetrySignatures.current.get(operationId);
          if (signature) retryKeys.current.delete(signature);
          operationRetrySignatures.current.delete(operationId);
          setError(messageFor(operation.error, true)); setPreview(null);
          setPending(null); setOperationId(null); busy.current = false;
          return;
        }
      } catch {
        if (controller.signal.aborted) return;
        setNotice(t("templateHeaderStatusUnavailable"));
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void inspect(), POLL_INTERVAL_MS);
    };
    void inspect();
    return () => { controller.abort(); if (timer) clearTimeout(timer); };
  }, [operationId, presentationId, t, messageFor]);

  const revisionCurrent = state !== null && (expectedRevision === undefined || state.currentRevision === expectedRevision);
  const previewCurrent = preview !== null && preview.selection.templateId === templateId && preview.selection.templateRevision === version && preview.selection.expectedRevision === state?.currentRevision;
  const changeSelection = () => { setPreview(null); setError(null); setNotice(null); setRollbackConfirm(false); };

  const selectTemplate = async (nextTemplateId: string) => {
    if (busy.current || disabled) return;
    busy.current = true;
    const id = ++requestId.current;
    changeSelection(); setTemplateId(nextTemplateId); setVersion(null); setPending("load");
    try {
      const next = await TemplateHeaderApi.state(presentationId, undefined, nextTemplateId);
      if (id !== requestId.current) return;
      if (next.applyScope !== "all" || next.selectedTemplateId !== nextTemplateId) throw new Error("unsupported_selection");
      setState(next);
      setVersion(nextTemplateId === next.templateId ? next.templateRevision : next.versions[0]?.revision ?? null);
    } catch (failure) {
      if (id === requestId.current) setError(messageFor(failure));
    } finally {
      busy.current = false;
      if (id === requestId.current) setPending(null);
    }
  };

  const makePreview = async () => {
    if (busy.current || disabled || !state || !templateId || version === null || !scopeConfirmed || !revisionCurrent) return;
    busy.current = true;
    const id = ++requestId.current;
    const selection = { expectedRevision: state.currentRevision, templateId, templateRevision: version };
    setPending("preview"); setError(null); setNotice(null); setPreview(null);
    try {
      const result = await TemplateHeaderApi.preview(presentationId, selection);
      if (!result.previewDigest || result.templateId !== selection.templateId || result.templateRevision !== selection.templateRevision || result.slides.length !== state.slides.length || state.slides.some((slide) => !result.slides.some((candidate) => candidate.id === slide.id))) {
        throw new Error("preview_incomplete");
      }
      if (id === requestId.current) setPreview({ result, selection });
    } catch (failure) {
      if (id === requestId.current) setError(messageFor(failure));
    } finally {
      busy.current = false;
      if (id === requestId.current) setPending(null);
    }
  };

  const save = async (rollback: boolean) => {
    if (busy.current || disabled || !state || !revisionCurrent || (!rollback && (!scopeConfirmed || !preview || !previewCurrent))) return;
    busy.current = true;
    setPending(rollback ? "rollback" : "apply"); setError(null); setNotice(null);
    const body = rollback ? { expectedRevision: state.currentRevision } : { ...preview!.selection, previewDigest: preview!.result.previewDigest };
    const signature = JSON.stringify({ presentationId, rollback, body });
    const idempotencyKey = retryKeys.current.get(signature) ?? crypto.randomUUID();
    retryKeys.current.set(signature, idempotencyKey);
    try {
      const receipt = rollback
        ? await TemplateHeaderApi.rollback(presentationId, { expectedRevision: state.currentRevision, idempotencyKey })
        : await TemplateHeaderApi.apply(presentationId, { ...preview!.selection, previewDigest: preview!.result.previewDigest, idempotencyKey });
      if (!receipt.operationId) throw new Error("operation_required");
      operationRetrySignatures.current.set(receipt.operationId, signature);
      setOperationId(receipt.operationId);
    } catch (failure) {
      setError(messageFor(failure)); setPending(null); busy.current = false;
    }
  };

  return <Dialog open={open} onOpenChange={(next) => { if (!mutating) setOpen(next); }}>
    <DialogTrigger asChild><Button type="button" variant="outline" size="sm" disabled={disabled || expectedRevision === undefined}>{t("templateHeaderEdit")}</Button></DialogTrigger>
    <DialogContent className="max-w-4xl" hideDefaultClose={mutating}>
      <DialogHeader><DialogTitle>{t("templateHeaderEdit")}</DialogTitle><DialogDescription>{t("templateHeaderDescription")}</DialogDescription></DialogHeader>
      {pending === "load" ? <p role="status" className="text-sm text-slate-600">{t("templateHeaderLoading")}</p> : null}
      {state ? <>
        <label className="text-sm font-medium">{t("templateHeaderTemplate")}
          <select className="mt-2 w-full rounded border p-2" value={templateId ?? ""} disabled={!!pending || disabled} onChange={(event) => void selectTemplate(event.target.value)}>
            {!templates.some((item) => item.templateId === state.templateId) ? <option value={state.templateId}>{t("templateHeaderCurrentTemplate")}</option> : null}
            {templates.map((item) => <option key={item.templateId} value={item.templateId}>{item.name}</option>)}
          </select>
        </label>
        <label className="text-sm font-medium">{t("templateHeaderVersion")}
          <select className="mt-2 w-full rounded border p-2" value={version ?? ""} disabled={!!pending || disabled} onChange={(event) => { changeSelection(); setVersion(Number(event.target.value)); }}>
            {state.versions.map((item) => <option key={item.revision} value={item.revision}>{t("templateHeaderVersionOption", { name: item.name, revision: item.revision })}</option>)}
          </select>
        </label>
        <label className="flex items-start gap-2 text-sm"><input type="checkbox" className="mt-1" checked={scopeConfirmed} disabled={!!pending || disabled} onChange={(event) => { changeSelection(); setScopeConfirmed(event.target.checked); }} />{t("templateHeaderAll", { count: state.slides.length })}</label>
        {!revisionCurrent ? <p role="alert" className="text-sm text-red-600">{t("templateHeaderRevisionConflict")}</p> : null}
        {preview && previewCurrent ? <section aria-label={t("templateHeaderPreview")} className="space-y-3">
          <p role="status" className="text-sm font-medium">{t("templateHeaderPreviewReady", { count: preview.result.changedSlides })}</p>
          <div className="grid max-h-[42vh] gap-4 overflow-y-auto sm:grid-cols-2">
            {preview.result.slides.map((slide) => <figure key={slide.id} className="space-y-2 rounded border p-2">
              <div style={{ aspectRatio: `${canvas.widthPx} / ${canvas.heightPx}` }}>
                <iframe title={t("templateHeaderPage", { number: slide.slideNumber })} srcDoc={headerPreviewDocument(slide.svg, preview.result.fontCss ?? "")} sandbox="" referrerPolicy="no-referrer" tabIndex={-1} className="pointer-events-none block h-full w-full border-0" />
              </div>
              <figcaption className="text-xs text-slate-600">{t("templateHeaderPage", { number: slide.slideNumber })}</figcaption>
            </figure>)}
          </div>
        </section> : null}
        {state.canRollback ? <div className="rounded border p-3 text-sm">
          <p>{t("templateHeaderRollbackDescription")}</p>
          {rollbackConfirm ? <div className="mt-3 flex flex-wrap items-center gap-2"><span>{t("templateHeaderRollbackConfirm")}</span><Button type="button" size="sm" variant="outline" disabled={!!pending || disabled || !revisionCurrent} onClick={() => void save(true)}>{t("templateHeaderRollbackAction")}</Button><Button type="button" size="sm" variant="ghost" disabled={!!pending} onClick={() => setRollbackConfirm(false)}>{t("templateHeaderCancel")}</Button></div> : <Button type="button" size="sm" variant="ghost" className="mt-2" disabled={!!pending || disabled || !revisionCurrent} onClick={() => setRollbackConfirm(true)}>{t("templateHeaderRollback")}</Button>}
        </div> : null}
      </> : null}
      {mutating ? <p role="status" className="text-sm text-slate-600">{t("templateHeaderSavingStatus")}</p> : null}
      {error ? <p role="alert" className="text-sm text-red-600">{error}</p> : null}
      {notice ? <p role="status" className="text-sm text-slate-600">{notice}</p> : null}
      <DialogFooter>
        <Button type="button" variant="ghost" disabled={mutating} onClick={() => setOpen(false)}>{t("commonHeaderClose")}</Button>
        <Button type="button" variant="outline" disabled={!!pending || disabled || version === null || !scopeConfirmed || !revisionCurrent} onClick={() => void makePreview()}>{pending === "preview" ? t("templateHeaderPreviewing") : t("templateHeaderPreview")}</Button>
        <Button type="button" disabled={!!pending || disabled || !scopeConfirmed || !previewCurrent || !preview || preview.result.slides.length === 0 || !revisionCurrent} onClick={() => void save(false)}>{mutating ? t("templateHeaderSaving") : t("templateHeaderApply")}</Button>
      </DialogFooter>
    </DialogContent>
  </Dialog>;
}
