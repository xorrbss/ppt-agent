"use client";
import { useState } from "react";
import { useTranslations } from "next-intl";
import { Button } from "@/components/ui/button";
import { resolveBackendAssetUrl } from "@/utils/api";
import type { SvgTemplateCleanupCandidate, SvgTemplateCleanupSelection, SvgTemplateFrame } from "../../services/api/svg-templates";

const identity = (item: { source_part: string; shape_id: string }) => `${item.source_part}#${item.shape_id}`;

export default function SvgTemplateCleanupReview({ frame, removals, preview, disabled, onChange, canRefresh, onRefresh }: {
  frame: SvgTemplateFrame; removals: SvgTemplateCleanupSelection[]; preview?: string; disabled: boolean;
  onChange: (value: SvgTemplateCleanupSelection[]) => void; canRefresh: boolean; onRefresh: () => Promise<void>;
}) {
  const t = useTranslations("svgTemplatePicker");
  const [active, setActive] = useState<string>();
  const [selectedOnly, setSelectedOnly] = useState(false);
  const [previewFailed, setPreviewFailed] = useState(false);
  const [previewReady, setPreviewReady] = useState(false);
  const [roles, setRoles] = useState<Record<string, SvgTemplateCleanupSelection["role"]>>({});
  const receipts = frame.cleanup_receipts ?? [];
  const automatic = new Set(receipts.filter(item => item.reason === "proven_nonrendering").map(identity));
  const candidates = new Map<string, SvgTemplateCleanupCandidate | SvgTemplateCleanupSelection>();
  for (const item of frame.cleanup_candidates ?? []) if (!automatic.has(identity(item))) candidates.set(identity(item), item);
  // Historical/limited lists must still allow an existing removal to be undone.
  for (const item of removals) if (!candidates.has(identity(item))) candidates.set(identity(item), item);
  const entries = [...candidates.entries()].map(([id, item], index) => ({ id, item, index: index + 1 }));
  const selected = new Set(removals.map(identity));
  const visible = entries.filter(item => !selectedOnly || selected.has(item.id));
  const focused = visible.find(item => item.id === active) ?? visible[0];
  const bounds = focused && ("bounds" in focused.item ? focused.item.bounds : receipts.find(item => identity(item) === focused.id)?.bounds);
  const canvas = frame.source_canvas?.logicalSize;
  const canPreview = Boolean(preview && !previewFailed && canvas && canvas.width > 0 && canvas.height > 0);
  const highlight = bounds && [bounds.x, bounds.y, bounds.width, bounds.height].every(Number.isFinite)
    && bounds.width > 0 && bounds.height > 0 ? bounds : undefined;
  const applied = receipts.filter(item => item.reason !== "proven_nonrendering").length;
  return <details className="rounded border border-amber-200 bg-amber-50/40 p-2">
    <summary className="cursor-pointer text-xs font-medium">{t("cleanupTitle")}</summary>
    <p className="mt-2 text-xs text-slate-600">{t("cleanupHelp")}</p>
    <p role="status" className="mt-1 text-xs">{t("cleanupCounts", { selected: removals.length, applied, automatic: automatic.size })}</p>
    {frame.cleanup_candidates == null ? <div className="mt-2 space-y-2">
      <p className="text-xs text-slate-600">{t("cleanupNeedsAnalysis")}</p>
      <Button type="button" size="sm" variant="outline" disabled={!canRefresh} onClick={() => void onRefresh()}>{t("cleanupLoadCandidates")}</Button>
    </div> : null}
    {entries.length ? <>
      <label className="my-2 flex gap-2 text-xs"><input type="checkbox" checked={selectedOnly} onChange={event => setSelectedOnly(event.target.checked)} />{t("cleanupSelectedOnly")}</label>
      {canPreview && canvas ? <div className="relative w-full max-w-2xl overflow-hidden rounded border" style={{ aspectRatio: `${canvas.width} / ${canvas.height}` }}>
        <img src={resolveBackendAssetUrl(preview!)} alt={t("cleanupPreviewAlt")} className="block h-full w-full"
          onLoad={() => setPreviewReady(true)} onError={() => { setPreviewReady(false); setPreviewFailed(true); }} />
        {highlight && focused ? <span role="img" aria-label={t("cleanupCandidate", { index: focused.index })} className="pointer-events-none absolute border-2 border-orange-600 bg-orange-400/20"
          style={{ left: `${highlight.x / canvas.width * 100}%`, top: `${highlight.y / canvas.height * 100}%`, width: `${highlight.width / canvas.width * 100}%`, height: `${highlight.height / canvas.height * 100}%` }}>
          <span className="bg-white px-1 text-xs text-orange-900">{focused.index}</span>
        </span> : null}
      </div> : <p role="status" className="text-xs text-amber-800">{t("cleanupPreviewMissing")}</p>}
      <div className="mt-2 max-h-64 space-y-2 overflow-y-auto" aria-label={t("cleanupTitle")}>
        {visible.map(({ id, item, index }) => {
          const existing = removals.find(value => identity(value) === id);
          const role = existing?.role ?? roles[id] ?? "redundant_empty_box";
          const candidateBounds = "bounds" in item ? item.bounds : undefined;
          const selectable = canPreview && previewReady && candidateBounds && [candidateBounds.x, candidateBounds.y, candidateBounds.width, candidateBounds.height].every(Number.isFinite)
            && candidateBounds.width > 0 && candidateBounds.height > 0 && canvas
            && candidateBounds.x < canvas.width && candidateBounds.y < canvas.height
            && candidateBounds.x + candidateBounds.width > 0 && candidateBounds.y + candidateBounds.height > 0;
          return <div key={id} className={`flex flex-wrap items-center gap-2 rounded border p-2 ${focused?.id === id ? "border-orange-500" : "border-slate-200"}`}
            onMouseEnter={() => setActive(id)} onFocus={() => setActive(id)}>
            <label className="flex gap-2 text-xs"><input type="checkbox" disabled={disabled || (!existing && (!selectable || removals.length >= 500))} checked={!!existing}
              onChange={event => onChange(event.target.checked ? [...removals, { source_digest: item.source_digest,
                source_part: item.source_part, shape_id: item.shape_id, shape_digest: item.shape_digest, role }]
                : removals.filter(value => identity(value) !== id))} />{t("cleanupCandidate", { index })}</label>
            <select aria-label={t("cleanupRole", { index })} className="rounded border bg-white p-1 text-xs" disabled={disabled} value={role} onChange={event => {
              const next = event.target.value as SvgTemplateCleanupSelection["role"];
              setRoles(previous => ({ ...previous, [id]: next }));
              if (existing) onChange(removals.map(value => identity(value) === id ? { ...value, role: next } : value));
            }}><option value="redundant_empty_box">{t("cleanupBox")}</option><option value="redundant_empty_band">{t("cleanupBand")}</option></select>
          </div>;
        })}
      </div>
      {!visible.length ? <p className="mt-2 text-xs text-slate-500">{t("cleanupNoSelection")}</p> : null}
      {removals.length >= 500 ? <p className="mt-2 text-xs text-amber-800">{t("cleanupLimit")}</p> : null}
    </> : frame.cleanup_candidates != null ? <p className="mt-2 text-xs text-slate-500">{t("cleanupNoCandidates")}</p> : null}
  </details>;
}
