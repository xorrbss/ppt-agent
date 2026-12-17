"use client";
import { useId, useState } from "react";
import { BarChart3, Columns2, Network, Palette, Table2, Type } from "lucide-react";
import { useLocale, useTranslations } from "next-intl";
import { resolveBackendAssetUrl } from "@/utils/api";
import { Button } from "@/components/ui/button";
import type { SvgTemplateDraft, SvgTemplateFrameReview, SvgTemplateUserDesignInstructions } from "../../services/api/svg-templates";
import { frameElementShapeRefs, templateIssueText } from "../../services/api/svg-template-status";
import SvgTemplateDesignInstructions from "./SvgTemplateDesignInstructions";
import SvgTemplateHeaderField from "./SvgTemplateHeaderField";
import SvgTemplateCleanupReview from "./SvgTemplateCleanupReview";
import SvgTemplateRegistrationAnalysis from "./SvgTemplateRegistrationAnalysis";

const ruleLabels = [
  ["typography", "글꼴과 글자 크기", "Typography", Type],
  ["palette", "색상", "Colors", Palette],
  ["table", "표", "Tables", Table2],
  ["chart", "차트", "Charts", BarChart3],
  ["diagram", "다이어그램", "Diagrams", Network],
  ["bands", "영역 구분", "Bands", Columns2],
] as const;

function DesignRulePreview({ review, english }: { review: SvgTemplateDraft["skillReview"]; english: boolean }) {
  const rules = ruleLabels.flatMap(([key, ko, en, Icon]) => {
    const value = review?.designSummary?.[key];
    if (typeof value !== "string" || !value.trim()) return [];
    return <div key={key} className="min-w-0 rounded border border-slate-200 bg-white p-2">
      <dt className="flex items-center gap-1.5 font-medium text-slate-600">
        <Icon aria-hidden="true" className="h-3.5 w-3.5" />{english ? en : ko}
      </dt>
      <dd lang="ko" className="mt-1 whitespace-pre-wrap break-words text-slate-900">{value}</dd>
    </div>;
  });
  const checks = review?.checks?.filter(check => check.message?.trim()) ?? [];
  if (!rules.length && !checks.length) return null;
  return <section className="space-y-2 rounded-md bg-slate-50 p-3 text-xs">
    <h3 className="text-sm font-medium text-slate-900">
      {english ? "Design rules before registration" : "등록 전 디자인 규칙 검토"}
    </h3>
    {rules.length > 0 && <dl className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3">{rules}</dl>}
    {checks.length > 0 && <ul className="space-y-1">
      {checks.map(({ code, level, message }, index) => {
        const warning = level === "warning";
        return <li key={`${code}-${index}`} className={warning ? "break-words text-amber-800" : "break-words text-sky-800"}>
          <strong>{warning ? (english ? "Warning" : "주의") : (english ? "Info" : "안내")}</strong>{" "}{message}
        </li>;
      })}
    </ul>}
  </section>;
}

export default function SvgTemplateReview({ draft, busy, onSave, onDirtyChange }: {
  draft: SvgTemplateDraft; busy: boolean;
  onDirtyChange: (dirty: boolean) => void;
  onSave: (frames: SvgTemplateFrameReview[], representativeFrameId?: string, designInstructions?: SvgTemplateUserDesignInstructions) => Promise<void>;
}) {
  const t = useTranslations("svgTemplatePicker");
  const english = useLocale().startsWith("en");
  const [reviews, setReviews] = useState<SvgTemplateFrameReview[]>(() => (draft.package?.frames ?? []).map(frame => {
    const saved = draft.frameReviews?.find(review => review.frameId === frame.frame_id);
    const headerFields = Object.fromEntries((frame.elements ?? []).filter(element => element.header_field).map(element => [element.source_part + "#" + element.source_shape_id, element.header_field!]));
    for (const [id, field] of Object.entries(saved?.headerFields ?? {})) headerFields[id] = { ...headerFields[id], ...field };
    return {
    frameId: frame.frame_id,
    fixedShapeIds: saved?.fixedShapeIds ?? [...new Set((frame.elements ?? []).flatMap(frameElementShapeRefs))],
    bodyRegion: saved?.bodyRegion ?? frame.body_region ?? { x: 0, y: 0, width: 0, height: 0 },
    role: saved?.role ?? frame.role ?? "body",
    headerFields,
    sharedBodyHeader: saved?.sharedBodyHeader ?? draft.package?.shared_body_frame_id === frame.frame_id,
    cleanupRemovals: saved?.cleanupRemovals ?? (frame.cleanup_receipts ?? []).flatMap(receipt =>
      receipt.reason === "proven_nonrendering" ? [] : [{ source_digest: receipt.source_digest,
        source_part: receipt.source_part, shape_id: receipt.shape_id, shape_digest: receipt.shape_digest,
        role: receipt.reason }]),
  }; }));
  // Omit an untouched representative so unrelated edits preserve the saved choice.
  const [representative, setRepresentative] = useState(draft.representativeFrameId ?? undefined);
  const [representativeChanged, setRepresentativeChanged] = useState(false);
  const representativeGroup = useId();
  const [changed, setChanged] = useState(false);
  const savedInstructions = draft.designInstructions?.text ?? "";
  const [instructions, setInstructions] = useState(savedInstructions);
  const [importingInstructions, setImportingInstructions] = useState(false);
  const instructionsChanged = instructions !== savedInstructions && Boolean(instructions.trim() || savedInstructions);
  const editingDisabled = busy || importingInstructions;
  const status = draft.skillReview?.fixedHeaderStatus;
  const headerMessage = {
    ready: english ? "Fixed header supported." : "고정 헤더를 사용할 수 있습니다.",
    missing_skill: english ? "Fixed header requires design instructions." : "고정 헤더를 사용하려면 디자인 지침이 필요합니다.",
    missing_geometry: english ? "Fixed header layout data is missing." : "고정 헤더에 필요한 배치 정보가 없습니다.",
    overlap: english ? "A layout overlap prevents use of the fixed header." : "배치가 겹쳐 고정 헤더를 사용할 수 없습니다.",
    unsupported: english ? "Fixed header is unsupported." : "고정 헤더를 지원하지 않습니다.",
  };
  const candidate = draft.skillReview?.candidate;
  const candidateText = candidate?.source === "extracted" && typeof candidate.text === "string" ? candidate.text : "";
  const improved = draft.designInstructions?.source === "improved";
  const updateInstructions = (text: string) => {
    setInstructions(text);
    onDirtyChange(changed || (text !== savedInstructions && Boolean(text.trim() || savedInstructions)));
  };
  const update = (id: string, patch: Partial<SvgTemplateFrameReview>) => { setReviews(previous => previous.map(review => review.frameId === id ? { ...review, ...patch } : review)); setChanged(true); onDirtyChange(true); };
  const styleInstructions = draft.template.kind === "style" && (!!draft.designInstructions ||
    (!draft.package && draft.template.registrationState === "review-required"));
  if ((!draft.package && !styleInstructions) || (draft.state && draft.state !== "succeeded")) return null;
  const invalidRegion = changed && reviews.some(review => {
    const canvas = draft.package?.frames.find(frame => frame.frame_id === review.frameId)?.source_canvas?.logicalSize;
    const { x, y, width, height } = review.bodyRegion;
    return ![x, y, width, height].every(Number.isFinite) || x < 0 || y < 0 || width <= 0 || height <= 0 || Boolean(canvas && (x + width > canvas.width || y + height > canvas.height));
  });
  const controls = <details
    className="rounded border border-slate-200 p-3"
    open={!!draft.skillReview || draft.skillReviewRequired || styleInstructions || (draft.designInstructions && draft.designInstructions.source !== "user") || undefined}
  ><summary className="cursor-pointer text-sm font-medium">{t(reviews.length ? "reviewSummary" : "designInstructionsReview")}</summary>
    <div className="mt-2 space-y-2">
      {(draft.template.kind === "framed" || draft.skillReview) && <p className="text-xs text-slate-700">
        {status && Object.hasOwn(headerMessage, status) ? headerMessage[status]
          : english ? "Fixed header compatibility is unknown for this version." : "이 버전의 고정 헤더 호환 여부는 확인되지 않았습니다."}
      </p>}
      <DesignRulePreview review={draft.skillReview} english={english} />
      {candidateText.trim() && candidateText !== savedInstructions && draft.designInstructions?.source !== "user" && (
        <Button type="button" variant="outline" size="sm"
          disabled={editingDisabled || changed || instructions !== savedInstructions}
          onClick={() => updateInstructions(candidateText)}>
          {english ? "Apply extracted candidate to editor" : "추출한 지침 후보를 편집란에 적용"}
        </Button>
      )}
      {improved && <p className="text-xs text-slate-700">
        {english
          ? "Review the AI suggestions for the slide body. The original or corrected layout shown in the analysis is separate from these instructions."
          : "본문에 적용할 AI 제안을 검토하세요. 분석 화면의 원본·보정 배치와 아래 디자인 지침은 별도로 관리됩니다."}
      </p>}
      {draft.skillReviewRequired && <p role="status" className="text-sm text-amber-800">
        {english
          ? "Review the flagged frames and save your changes. AI will extract the design skill once every frame is ready."
          : "검토가 필요한 프레임을 수정하고 저장하세요. 모든 프레임이 준비되면 AI가 디자인 스킬을 추출합니다."}
      </p>}
      <SvgTemplateDesignInstructions
        text={instructions}
        source={draft.designInstructions?.source}
        importing={importingInstructions}
        disabled={busy || draft.skillReviewRequired === true}
        onChange={updateInstructions}
        onImportingChange={active => {
          setImportingInstructions(active);
          onDirtyChange(active || changed || instructionsChanged);
        }}
      />
      {savedInstructions ? <p className="text-xs text-slate-600">{t("designInstructionsClearHelp")}</p> : null}
      {instructionsChanged && <div className="flex flex-wrap items-center gap-2 text-xs">
        <p role="status" className="text-amber-800">
          {instructions.trim()
            ? (english ? "Save your edits as user instructions before approval." : "승인 전에 수정한 내용을 사용자 지침으로 저장하세요.")
            : (english ? "Saving will remove the design instructions." : "저장하면 디자인 지침이 삭제됩니다.")}
        </p>
        <Button type="button" size="sm" variant="outline" disabled={editingDisabled}
          onClick={() => updateInstructions(savedInstructions)}>
          {english ? "Undo instruction edits" : "지침 수정 취소"}
        </Button>
      </div>}
    </div>
    {reviews.length ? <p className="mt-2 text-xs text-slate-500">{t("reviewHelp")}</p> : null}
    {reviews.map(review => {
      const frame = draft.package?.frames.find(item => item.frame_id === review.frameId);
      const bodyEvidence = draft.package?.body_evidence?.find(item => item.source_page === frame?.source_page);
      const bodyIds = bodyEvidence?.body_shape_ids ?? [];
      const preview = draft.source_previews?.[String(frame?.source_page)];
      const source = frame?.source_canvas?.logicalSize;
      const emittedCandidates = new Set([...(frame?.elements ?? []).flatMap(frameElementShapeRefs), ...bodyIds]);
      const recoveryRefs = new Set((frame?.issues ?? []).flatMap(issue => {
        if ((issue.reason_code ?? issue.code) !== "svg_template_dynamic_rich_text_unsupported"
          || typeof issue.source_part !== "string" || typeof issue.shape_id !== "string") return [];
        const ref = `${issue.source_part}#${issue.shape_id}`;
        if (!/^ppt\/(?:slides\/slide|slideLayouts\/slideLayout|slideMasters\/slideMaster)[0-9]+\.xml#[0-9]+$/.test(ref)
          || /\s/.test(ref) || emittedCandidates.has(ref)) return [];
        return [ref];
      }));
      const candidates = [...emittedCandidates, ...recoveryRefs];
      const boundsFor = (id: string) => frame?.elements?.find(item => frameElementShapeRefs(item).includes(id))?.bounds ?? bodyEvidence?.body_bounds?.[bodyIds.indexOf(id)];
      return <fieldset key={review.frameId} disabled={editingDisabled} className="mt-3 space-y-2 rounded border p-3 disabled:opacity-60"><legend className="px-1 text-xs">{t("reviewSourceLegend", { page: (frame?.source_page ?? 0) + 1 })}</legend>
        <label className="flex gap-2 text-xs"><input type="radio" name={representativeGroup} checked={representative === review.frameId} onChange={() => { setRepresentative(review.frameId); setRepresentativeChanged(true); setChanged(true); onDirtyChange(true); }} />{t("reviewRepresentative")}</label>
        <label className="block text-xs">{t("reviewRole")}<select className="ml-2 rounded border p-1" value={review.role} onChange={event => update(review.frameId, { role: event.target.value as SvgTemplateFrameReview["role"], sharedBodyHeader: event.target.value === "body" && review.sharedBodyHeader })}>{([['cover', 'reviewRoleCover'], ['contents', 'reviewRoleContents'], ['section', 'reviewRoleSection'], ['body', 'reviewRoleBody'], ['ending', 'reviewRoleEnding']] as const).map(([role, label]) => <option key={role} value={role}>{t(label)}</option>)}</select></label>
        {review.role === "body" ? <label className="flex gap-2 text-xs"><input type="checkbox" disabled={busy} checked={review.sharedBodyHeader ?? false} onChange={event => { const checked = event.target.checked; setReviews(previous => previous.map(item => ({ ...item, sharedBodyHeader: item.frameId === review.frameId && checked }))); setChanged(true); onDirtyChange(true); }} />{t("headerSharedBody")}</label> : null}
        <p className="text-xs text-slate-500">{t("headerFieldHelp")}</p>
        <p className="text-xs text-slate-500">{t("reviewFreeBodyHelp")}</p>
        {frame ? <SvgTemplateCleanupReview frame={frame} removals={review.cleanupRemovals ?? []}
          preview={preview} disabled={busy} onChange={cleanupRemovals => update(review.frameId, { cleanupRemovals })}
          canRefresh={!busy && !invalidRegion} onRefresh={() => onSave(reviews, representativeChanged ? representative : undefined)} /> : null}
        {(frame?.issues ?? []).map((issue, index) => <p key={index} role={issue.severity === "blocked" ? "alert" : "status"} className="text-xs text-amber-800">{templateIssueText(issue)}</p>)}
        {preview && source ? <div className="relative w-full" style={{ maxWidth: source.width / source.height * 288 }}><img src={resolveBackendAssetUrl(preview)} alt={t("reviewSourceImageAlt")} className="block w-full" /><span role="img" aria-label={t("bodyRegionAria")} className="pointer-events-none absolute border-2 border-blue-500 bg-blue-300/10" style={{ left: `${review.bodyRegion.x / source.width * 100}%`, top: `${review.bodyRegion.y / source.height * 100}%`, width: `${review.bodyRegion.width / source.width * 100}%`, height: `${review.bodyRegion.height / source.height * 100}%` }} />{candidates.map((id, index) => {
          const bounds = boundsFor(id);
          return bounds ? <span key={id} className={`pointer-events-none absolute border ${review.fixedShapeIds.includes(id) ? "border-violet-500 bg-violet-400/10" : "border-slate-400"}`} style={{ left: `${bounds.x / source.width * 100}%`, top: `${bounds.y / source.height * 100}%`, width: `${bounds.width / source.width * 100}%`, height: `${bounds.height / source.height * 100}%` }}><span className="bg-white/90 px-1 text-[10px] text-slate-800">{index + 1}</span></span> : null;
        })}</div> : null}
        <div className="space-y-1"><p className="text-xs font-medium">{t("reviewPreservedHeading")}</p>{candidates.map((id, index) => {
          const element = frame?.elements?.find(item => item.source_part + "#" + item.source_shape_id === id);
          const textCandidate = element?.kind === "text" || bodyEvidence?.body_kinds?.[bodyIds.indexOf(id)] === "sp" || recoveryRefs.has(id);
          const issues = (frame?.issues ?? []).filter(issue => issue.source_part && issue.shape_id && `${issue.source_part}#${issue.shape_id}` === id);
          return <div key={id}><label className="flex gap-2 text-xs"><input type="checkbox" disabled={busy || !!review.headerFields?.[id]} checked={review.fixedShapeIds.includes(id) || !!review.headerFields?.[id]} onChange={event => update(review.frameId, { fixedShapeIds: event.target.checked ? [...review.fixedShapeIds, id] : review.fixedShapeIds.filter(value => value !== id) })} />{t("reviewElementLabel", { index: index + 1, classification: recoveryRefs.has(id) ? templateIssueText("svg_template_dynamic_rich_text_unsupported") : bodyIds.includes(id) ? t("reviewClassifiedBody") : t("reviewClassifiedPreserved") })}</label>
            {issues.map((issue, index) => <p key={index} className="ml-5 text-xs text-amber-800">{templateIssueText(issue)}</p>)}
            {textCandidate ? <SvgTemplateHeaderField value={review.headerFields?.[id]} disabled={busy} runCounts={element?.header_typography?.paragraphs.map(paragraph => paragraph.run_count)} onChange={field => { const fields = { ...review.headerFields }; if (field) fields[id] = field; else delete fields[id]; update(review.frameId, { headerFields: fields, fixedShapeIds: field ? [...new Set([...review.fixedShapeIds, id])] : review.fixedShapeIds }); }} /> : null}
          </div>;
        })}</div>
        <div className="flex flex-wrap gap-2"><p className="w-full text-xs font-medium">{t("reviewBodyRegionHeading")}</p>{(["x", "y", "width", "height"] as const).map((axis, index) => <label key={axis} className="text-xs">{[t("reviewAxisX"), t("reviewAxisY"), t("reviewAxisWidth"), t("reviewAxisHeight")][index]}<input className="ml-1 w-20 rounded border p-1" type="number" min="0" step="0.01" value={review.bodyRegion[axis]} onChange={event => update(review.frameId, { bodyRegion: { ...review.bodyRegion, [axis]: Number(event.target.value) } })} /></label>)}</div>
      </fieldset>;
    })}
    {invalidRegion ? <p role="alert" className="mt-2 text-xs text-rose-700">{t("reviewRegionInvalid")}</p> : null}
    <Button className="mt-3" type="button" size="sm" variant="outline" disabled={editingDisabled || (!changed && !instructionsChanged) || invalidRegion} onClick={() => void onSave(
      changed ? reviews : [],
      representativeChanged ? representative : undefined,
      instructionsChanged ? { text: instructions.trim() ? instructions : "", source: "user" } : undefined,
    )}>{t("reviewSaveAndReanalyze")}</Button>
  </details>;
  return <div className="space-y-2">
    {draft.analysis ? <SvgTemplateRegistrationAnalysis
      analysis={draft.analysis}
      representativeFrameId={representative}
      previews={draft.source_previews}
      hasUnsavedEdits={changed || instructionsChanged}
    /> : null}
    <p className="text-xs text-slate-600">{t("managementVersionHelp")}</p>
    {controls}
  </div>;
}
